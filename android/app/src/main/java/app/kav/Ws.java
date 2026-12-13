package app.kav;

import android.util.Base64;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/** A small WebSocket client (RFC 6455): enough for the Kav server, without a library. */
final class Ws {
    interface Listener {
        void onOpen();
        void onText(String text);
        void onBinary(byte[] data);
        void onClose(String why);
    }

    private final Listener listener;
    private Socket socket;
    private OutputStream out;
    private volatile boolean closed;
    private final SecureRandom rnd = new SecureRandom();
    // every write goes through one thread: Android forbids network on the main thread, and frames mustn't interleave
    private final java.util.concurrent.ExecutorService writer = java.util.concurrent.Executors.newSingleThreadExecutor();

    Ws(Listener listener) { this.listener = listener; }

    /** Connects and reads on a new thread; listener calls come from that thread. */
    void connect(String url) {
        Thread t = new Thread(() -> {
            try {
                run(url);
            } catch (Exception e) {
                if (!closed) listener.onClose(e.getMessage() == null ? e.toString() : e.getMessage());
                closed = true;
                quietClose();
                writer.shutdown();
                return;
            }
            if (!closed) listener.onClose("closed");
            closed = true;
            quietClose();
            writer.shutdown();
        }, "kav-ws");
        t.setDaemon(true);
        t.start();
    }

    private void run(String url) throws IOException {
        URI u = URI.create(url);
        boolean tls = "wss".equals(u.getScheme());
        int port = u.getPort() > 0 ? u.getPort() : (tls ? 443 : 80);
        Socket s = new Socket();
        s.connect(new InetSocketAddress(u.getHost(), port), 10000);
        if (tls) {
            // TLS over the connected socket, with the host name (SNI), and the certificate checked for that name
            SSLSocket ss = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault())
                    .createSocket(s, u.getHost(), port, true);
            ss.startHandshake();
            if (!HttpsURLConnection.getDefaultHostnameVerifier().verify(u.getHost(), ss.getSession())) {
                ss.close();
                throw new IOException("certificate doesn't match " + u.getHost());
            }
            s = ss;
        }
        s.setTcpNoDelay(true);
        s.setSoTimeout(60000);               // the server pings every 20 s
        socket = s;
        out = s.getOutputStream();
        InputStream in = s.getInputStream();

        byte[] key = new byte[16];
        rnd.nextBytes(key);
        String path = (u.getRawPath() == null || u.getRawPath().isEmpty() ? "/" : u.getRawPath())
                + (u.getRawQuery() != null ? "?" + u.getRawQuery() : "");
        String req = "GET " + path + " HTTP/1.1\r\n"
                + "Host: " + u.getHost() + (u.getPort() > 0 ? ":" + u.getPort() : "") + "\r\n"
                + "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                + "Sec-WebSocket-Key: " + Base64.encodeToString(key, Base64.NO_WRAP) + "\r\n"
                + "Sec-WebSocket-Version: 13\r\nUser-Agent: KavApp\r\n\r\n";
        synchronized (this) {
            out.write(req.getBytes(StandardCharsets.US_ASCII));
            out.flush();
        }
        String head = readHead(in);
        String status = head.split("\r\n", 2)[0];
        if (!status.contains(" 101")) throw new IOException(status.contains(" 403") ? "pairing refused (403)" : status);
        listener.onOpen();

        ByteArrayOutputStream frag = null;
        int fragOp = 0;
        while (!closed) {
            int b0 = in.read();
            if (b0 < 0) return;
            int b1 = readByte(in);
            boolean fin = (b0 & 0x80) != 0;
            int op = b0 & 0x0f;
            long len = b1 & 0x7f;
            if (len == 126) len = (readByte(in) << 8) | readByte(in);
            else if (len == 127) {
                len = 0;
                for (int i = 0; i < 8; i++) len = (len << 8) | readByte(in);
            }
            if (len > (8 << 20)) throw new IOException("frame too big");
            byte[] mask = null;
            if ((b1 & 0x80) != 0) { mask = new byte[4]; readFully(in, mask); }
            byte[] data = new byte[(int) len];
            readFully(in, data);
            if (mask != null) for (int i = 0; i < data.length; i++) data[i] ^= mask[i & 3];

            if (op == 0x9) { post(0xA, data); continue; }       // ping -> pong
            if (op == 0xA) continue;
            if (op == 0x8) return;                               // close
            if (op == 0x0) {                                     // continuation
                if (frag == null) continue;
                frag.write(data);
                if (!fin) continue;
                data = frag.toByteArray();
                op = fragOp;
                frag = null;
            } else if (!fin) {
                frag = new ByteArrayOutputStream();
                frag.write(data);
                fragOp = op;
                continue;
            }
            if (op == 0x1) listener.onText(new String(data, StandardCharsets.UTF_8));
            else if (op == 0x2) listener.onBinary(data);
        }
    }

    private static String readHead(InputStream in) throws IOException {
        StringBuilder sb = new StringBuilder();
        while (sb.length() < 16384) {
            int c = in.read();
            if (c < 0) throw new IOException("connection closed during handshake");
            sb.append((char) c);
            int n = sb.length();
            if (n >= 4 && sb.charAt(n - 4) == '\r' && sb.charAt(n - 3) == '\n' && sb.charAt(n - 2) == '\r' && sb.charAt(n - 1) == '\n')
                return sb.toString();
        }
        throw new IOException("bad handshake");
    }

    private static int readByte(InputStream in) throws IOException {
        int b = in.read();
        if (b < 0) throw new IOException("connection closed");
        return b;
    }

    private static void readFully(InputStream in, byte[] buf) throws IOException {
        int off = 0;
        while (off < buf.length) {
            int n = in.read(buf, off, buf.length - off);
            if (n < 0) throw new IOException("connection closed");
            off += n;
        }
    }

    /** Queued; safe from any thread. */
    void sendText(String text) { post(0x1, text.getBytes(StandardCharsets.UTF_8)); }

    void sendBinary(byte[] data, int len) { post(0x2, java.util.Arrays.copyOf(data, len)); }

    private void post(int op, byte[] data) {
        if (closed) return;
        try { writer.execute(() -> send(op, data)); } catch (java.util.concurrent.RejectedExecutionException ignored) { }
    }

    private boolean send(int op, byte[] data) {
        if (out == null || socket == null || socket.isClosed()) return false;
        try {
            byte[] mask = new byte[4];
            rnd.nextBytes(mask);
            int len = data.length;
            int hl = 2 + (len < 126 ? 0 : len < 65536 ? 2 : 8) + 4;
            byte[] f = new byte[hl + len];
            f[0] = (byte) (0x80 | op);
            int p;
            if (len < 126) { f[1] = (byte) (0x80 | len); p = 2; }
            else if (len < 65536) { f[1] = (byte) (0x80 | 126); f[2] = (byte) (len >> 8); f[3] = (byte) len; p = 4; }
            else {
                f[1] = (byte) (0x80 | 127);
                for (int i = 0; i < 8; i++) f[2 + i] = (byte) (((long) len) >> (56 - 8 * i));
                p = 10;
            }
            System.arraycopy(mask, 0, f, p, 4);
            p += 4;
            for (int i = 0; i < len; i++) f[p + i] = (byte) (data[i] ^ mask[i & 3]);
            synchronized (this) {
                out.write(f);
                out.flush();
            }
            return true;
        } catch (IOException e) {
            quietClose();                    // the reader thread notices and reports the close
            return false;
        }
    }

    void close() {
        if (closed) return;
        closed = true;
        try {
            writer.execute(() -> {           // after what's already queued (e.g. call_end)
                try { send0Close(); } catch (Exception ignored) { }
                quietClose();
            });
            writer.shutdown();
        } catch (java.util.concurrent.RejectedExecutionException e) {
            quietClose();                    // the reader already stopped the writer
        }
    }

    private void send0Close() throws IOException {
        if (out == null) return;
        byte[] f = {(byte) 0x88, (byte) 0x80, 0, 0, 0, 0};
        synchronized (this) { out.write(f); out.flush(); }
    }

    private void quietClose() {
        try { if (socket != null) socket.close(); } catch (IOException ignored) { }
    }

    boolean isOpen() { return !closed && out != null; }
}
