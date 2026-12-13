package app.kav;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.media.Ringtone;
import android.media.RingtoneManager;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.os.VibrationEffect;
import android.os.Vibrator;

import org.json.JSONObject;

import java.util.ArrayDeque;
import java.util.Locale;

/**
 * Kav in the background. While the app is open the call screen (WebView) talks to the PC; when it's closed or the
 * screen is off this service takes over: it streams your speech to the PC, which waits for "Hey Kav" (the PC does
 * the recognising), plays Kav's answers, turns the PC's notifications, reminders and approval requests into real
 * phone notifications, and sends the phone's location now and then (for location reminders).
 * The PC allows one phone connection at a time, so the service only connects while the app is hidden.
 */
public class KavService extends Service {
    static final String ACT_UI_SHOWN = "app.kav.UI_SHOWN", ACT_UI_HIDDEN = "app.kav.UI_HIDDEN",
            ACT_STOP = "app.kav.STOP", ACT_ALLOW = "app.kav.ALLOW", ACT_DENY = "app.kav.DENY",
            ACT_RING_OFF = "app.kav.RING_OFF";
    private static final int N_LISTEN = 1, N_MSG = 2, N_CONFIRM = 3;
    private static final int RATE_IN = 16000, RATE_OUT = 24000, FRAME = 1280;   // 80 ms frames, like the browser

    private final Handler main = new Handler(Looper.getMainLooper());
    private volatile Ws ws;
    private volatile boolean uiShown = true, running, foreground;
    private volatile String pcState = "idle";
    private Thread micThread;
    private AudioTrack track;
    private volatile long playUntil;                // SystemClock.elapsedRealtime() when Kav's voice ends
    private PowerManager.WakeLock wake;
    private LocationManager lm;
    private LocationListener locListener;
    private Ringtone ringtone;
    private int retryMs = 2000;
    private String status = "";

    static boolean tr() { return "tr".equals(Locale.getDefault().getLanguage()); }
    static String t(String en, String trk) { return tr() ? trk : en; }

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override
    public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("listen", t("Listening for Hey Kav", "Hey Kav dinleniyor"),
                NotificationManager.IMPORTANCE_LOW));
        NotificationChannel msg = new NotificationChannel("kav", "Kav", NotificationManager.IMPORTANCE_HIGH);
        msg.enableVibration(true);
        nm.createNotificationChannel(msg);
        PowerManager pm = getSystemService(PowerManager.class);
        wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "kav:listen");
        wake.setReferenceCounted(false);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // no intent = Android restarted the service after it was killed: the app isn't open, so keep listening
        String a = intent == null ? ACT_UI_HIDDEN : intent.getAction() != null ? intent.getAction() : ACT_UI_SHOWN;
        if (!foreground) {                             // once, while the app is visible
            if (!goForeground()) { stopSelf(); return START_NOT_STICKY; }
            foreground = true;
        }
        switch (a) {
            case ACT_STOP:
                Prefs.of(this).edit().putBoolean("background", false).apply();
                stopAll(); stopForeground(STOP_FOREGROUND_REMOVE); stopSelf();
                return START_NOT_STICKY;
            case ACT_ALLOW: case ACT_DENY:
                send("{\"type\":\"confirm\",\"ok\":" + ACT_ALLOW.equals(a) + "}");
                getSystemService(NotificationManager.class).cancel(N_CONFIRM);
                break;
            case ACT_RING_OFF: stopRing(); break;
            case ACT_UI_HIDDEN:
                uiShown = false;
                if (Prefs.of(this).getBoolean("background", true)) startAll();
                break;
            default:                                   // the call screen is open: it does the talking
                uiShown = true;
                stopAll();
                setStatus(t("Kav app is open", "Kav uygulaması açık"));
        }
        return START_STICKY;
    }

    /** Must run while the app is visible (Android only lets a visible app start the microphone in the background). */
    private boolean goForeground() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return false;
        int types = ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
        if (hasLocation()) types |= ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION;
        try {
            startForeground(N_LISTEN, listenNote(status.isEmpty() ? t("Starting…", "Başlıyor…") : status), types);
            return true;
        } catch (RuntimeException e) {          // e.g. started from the background on Android 14+
            return false;
        }
    }

    private boolean hasLocation() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    // ------------------------------------------------------------------ connection
    private void startAll() {
        if (running) return;
        running = true;
        retryMs = 2000;
        wake.acquire(12 * 3600 * 1000L);
        connect();
        startLocation();
    }

    private void stopAll() {
        running = false;
        main.removeCallbacksAndMessages(null);
        Ws w = ws; ws = null;
        if (w != null) { w.sendText("{\"type\":\"call_end\"}"); w.close(); }
        stopMic();
        stopTrack();
        stopLocation();
        if (wake.isHeld()) wake.release();
    }

    private void connect() {
        if (!running || uiShown) return;
        String base = Prefs.of(this).getString("url", ""), token = Prefs.of(this).getString("token", "");
        if (base.isEmpty() || token.isEmpty()) { setStatus(t("Not paired: open the app", "Eşleşmemiş: uygulamayı aç")); return; }
        String url = base.replaceFirst("^http", "ws").replaceAll("/+$", "") + "/ws?token=" + token;
        setStatus(t("Connecting to the PC…", "Bilgisayara bağlanıyor…"));
        Ws w = new Ws(new Ws.Listener() {
            @Override public void onOpen() {
                retryMs = 2000;
                pcState = "idle";
                send("{\"type\":\"call_start\",\"standby\":true}");
                setStatus(t("Say “Hey Kav”", "“Hey Kav” de"));
                startMic();
                sendLocation(null);
            }
            @Override public void onText(String text) { onEvent(text); }
            @Override public void onBinary(byte[] data) { play(data); }
            @Override public void onClose(String why) {
                main.post(() -> {
                    if (ws == null || !running) return;
                    ws = null;
                    stopMic();
                    setStatus(why != null && why.contains("403")
                            ? t("Pairing refused: open the app and pair again", "Eşleşme reddedildi: uygulamayı açıp yeniden eşle")
                            : t("Can't reach the PC — trying again", "Bilgisayara ulaşılamıyor, tekrar deneniyor"));
                    main.postDelayed(KavService.this::connect, retryMs);
                    retryMs = Math.min(retryMs * 2, 60000);
                });
            }
        });
        ws = w;
        w.connect(url);
    }

    private void send(String json) {
        Ws w = ws;
        if (w != null) w.sendText(json);
    }

    private void onEvent(String text) {
        try {
            JSONObject ev = new JSONObject(text);
            switch (ev.optString("type")) {
                case "state": pcState = ev.optString("value", "idle"); break;
                case "hello": pcState = ev.optString("state", "idle"); break;
                case "stop_audio": stopTrack(); break;
                case "response": {
                    String r = plain(ev.optString("text"));
                    if (!r.isEmpty()) message("Kav", r, false);
                    break;
                }
                case "notify": message(ev.optString("title", "Kav"), ev.optString("text"), false); break;
                case "reminder": message("📍 Kav", ev.optString("text"), true); break;
                case "security_alert": message(t("🚨 Security alert", "🚨 Güvenlik uyarısı"), ev.optString("text"), true); break;
                case "confirm_request": confirmNote(ev.optString("text")); break;
                case "confirm_done": getSystemService(NotificationManager.class).cancel(N_CONFIRM); break;
                case "ring": main.post(this::ring); break;
                case "locate": main.post(() -> sendLocation(null)); break;
                default: break;
            }
        } catch (Exception ignored) { }
    }

    // ------------------------------------------------------------------ microphone -> PC
    private void startMic() {
        if (micThread != null) return;
        Thread t = new Thread(this::micLoop, "kav-mic");
        micThread = t;
        t.start();
    }

    private void stopMic() {
        Thread t = micThread;
        micThread = null;
        if (t != null) t.interrupt();
    }

    @SuppressWarnings("MissingPermission")
    private void micLoop() {
        int min = AudioRecord.getMinBufferSize(RATE_IN, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord rec;
        try {
            rec = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE_IN, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, Math.max(min, FRAME * 8));
            rec.startRecording();
        } catch (Exception e) {
            setStatus(t("Microphone unavailable", "Mikrofon kullanılamıyor"));
            return;
        }
        short[] s = new short[FRAME];
        byte[] b = new byte[FRAME * 2];
        ArrayDeque<byte[]> pre = new ArrayDeque<>();
        double noise = 0.003;
        int hang = 0;
        try {
            while (micThread == Thread.currentThread() && !Thread.interrupted()) {
                int got = 0;
                while (got < FRAME) {
                    int n = rec.read(s, got, FRAME - got);
                    if (n <= 0) throw new IllegalStateException("mic read " + n);
                    got += n;
                }
                double sum = 0;
                for (int i = 0; i < FRAME; i++) {
                    sum += (double) s[i] * s[i];
                    b[2 * i] = (byte) s[i];
                    b[2 * i + 1] = (byte) (s[i] >> 8);
                }
                double v = Math.sqrt(sum / FRAME) / 32768.0;
                Ws w = ws;
                if (w == null) continue;
                if (SystemClock.elapsedRealtime() < playUntil + 350) { pre.clear(); continue; }   // Kav's own voice
                if (!"idle".equals(pcState)) { w.sendBinary(b, b.length); continue; }        // Kav is listening
                // idle: only speech goes to the PC (with ~0.5 s before it and 1.6 s after)
                boolean loud = v > Math.max(noise * 3, 0.008);
                if (loud) {
                    for (byte[] p : pre) w.sendBinary(p, p.length);
                    pre.clear();
                    hang = 20;
                    w.sendBinary(b, b.length);
                    continue;
                }
                noise = Math.min(0.02, noise * 0.97 + v * 0.03);
                if (hang > 0) { hang--; w.sendBinary(b, b.length); continue; }
                pre.addLast(b.clone());
                if (pre.size() > 6) pre.removeFirst();
            }
        } catch (Exception ignored) {
        } finally {
            try { rec.stop(); } catch (Exception ignored) { }
            rec.release();
        }
    }

    // ------------------------------------------------------------------ Kav's voice (24 kHz int16 from the PC)
    private synchronized void play(byte[] pcm) {
        if (track == null) {
            int min = AudioTrack.getMinBufferSize(RATE_OUT, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT);
            track = new AudioTrack.Builder()
                    .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANT)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                    .setAudioFormat(new AudioFormat.Builder().setSampleRate(RATE_OUT)
                            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
                    .setBufferSizeInBytes(Math.max(min, RATE_OUT * 2))
                    .setTransferMode(AudioTrack.MODE_STREAM).build();
            track.play();
        }
        long now = SystemClock.elapsedRealtime();
        playUntil = Math.max(playUntil, now) + pcm.length / 2 * 1000L / RATE_OUT;
        track.write(pcm, 0, pcm.length, AudioTrack.WRITE_NON_BLOCKING);
    }

    private synchronized void stopTrack() {
        playUntil = 0;
        if (track != null) {
            try { track.pause(); track.flush(); track.release(); } catch (Exception ignored) { }
            track = null;
        }
    }

    // ------------------------------------------------------------------ location (for location reminders)
    @SuppressWarnings("MissingPermission")
    private void startLocation() {
        if (!hasLocation() || locListener != null) return;
        lm = getSystemService(LocationManager.class);
        locListener = this::sendLocation;
        for (String p : new String[]{LocationManager.NETWORK_PROVIDER, LocationManager.GPS_PROVIDER}) {
            try {
                if (lm.isProviderEnabled(p)) lm.requestLocationUpdates(p, 60000, 50, locListener, Looper.getMainLooper());
            } catch (Exception ignored) { }
        }
    }

    private void stopLocation() {
        if (lm != null && locListener != null) lm.removeUpdates(locListener);
        locListener = null;
    }

    @SuppressWarnings("MissingPermission")
    private void sendLocation(Location l) {
        if (!hasLocation()) return;
        if (l == null) {
            LocationManager m = getSystemService(LocationManager.class);
            for (String p : new String[]{LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER}) {
                try {
                    Location x = m.getLastKnownLocation(p);
                    if (x != null && (l == null || x.getTime() > l.getTime())) l = x;
                } catch (Exception ignored) { }
            }
            if (l == null) return;
        }
        send(String.format(Locale.US, "{\"type\":\"location\",\"lat\":%.6f,\"lon\":%.6f,\"acc\":%d}",
                l.getLatitude(), l.getLongitude(), Math.round(l.getAccuracy())));
    }

    // ------------------------------------------------------------------ notifications
    private PendingIntent self(String action, int code) {
        return PendingIntent.getService(this, code, new Intent(this, KavService.class).setAction(action),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private PendingIntent openApp() {
        return PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), PendingIntent.FLAG_IMMUTABLE);
    }

    private Notification listenNote(String text) {
        return new Notification.Builder(this, "listen")
                .setSmallIcon(R.drawable.ic_kav).setContentTitle("Kav").setContentText(text)
                .setOngoing(true).setContentIntent(openApp())
                .addAction(new Notification.Action.Builder(null, t("Stop listening", "Dinlemeyi kapat"), self(ACT_STOP, 1)).build())
                .build();
    }

    private void setStatus(String s) {
        status = s;
        getSystemService(NotificationManager.class).notify(N_LISTEN, listenNote(s));
    }

    private void message(String title, String text, boolean buzz) {
        if (uiShown || text == null || text.isEmpty()) return;      // the open app shows it itself
        Notification n = new Notification.Builder(this, "kav")
                .setSmallIcon(R.drawable.ic_kav).setContentTitle(title).setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setAutoCancel(true).setContentIntent(openApp()).build();
        getSystemService(NotificationManager.class).notify(N_MSG, n);
        if (buzz) vibrate(new long[]{0, 300, 150, 300});
    }

    private void confirmNote(String text) {
        Notification n = new Notification.Builder(this, "kav")
                .setSmallIcon(R.drawable.ic_kav).setContentTitle(t("Kav asks for your OK", "Kav onay istiyor"))
                .setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(openApp()).setAutoCancel(true)
                .addAction(new Notification.Action.Builder(null, t("Allow", "İzin ver"), self(ACT_ALLOW, 2)).build())
                .addAction(new Notification.Action.Builder(null, t("Deny", "Reddet"), self(ACT_DENY, 3)).build())
                .build();
        getSystemService(NotificationManager.class).notify(N_CONFIRM, n);
    }

    private void vibrate(long[] pattern) {
        Vibrator v = getSystemService(Vibrator.class);
        if (v != null) v.vibrate(VibrationEffect.createWaveform(pattern, -1));
    }

    /** "Find my phone": the alarm sound for up to 45 s, or until the notification is tapped. */
    private void ring() {
        stopRing();
        ringtone = RingtoneManager.getRingtone(this, RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM));
        if (ringtone == null) return;
        ringtone.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).build());
        ringtone.play();
        vibrate(new long[]{0, 600, 300, 600, 300, 600});
        Notification n = new Notification.Builder(this, "kav").setSmallIcon(R.drawable.ic_kav)
                .setContentTitle(t("Kav is ringing your phone", "Kav telefonunu çaldırıyor"))
                .setContentText(t("Tap to stop", "Durdurmak için dokun")).setAutoCancel(true)
                .setContentIntent(self(ACT_RING_OFF, 4)).build();
        getSystemService(NotificationManager.class).notify(N_MSG, n);
        main.postDelayed(this::stopRing, 45000);
    }

    private void stopRing() {
        if (ringtone != null) { ringtone.stop(); ringtone = null; }
    }

    static String plain(String md) {
        return md.replaceAll("```[\\s\\S]*?```", "").replaceAll("[*_`#>]", "").trim();
    }

    @Override
    public void onDestroy() {
        stopAll();
        stopRing();
        super.onDestroy();
    }

    // ------------------------------------------------------------------ settings
    static final class Prefs {
        static SharedPreferences of(Context c) { return c.getSharedPreferences("kav", MODE_PRIVATE); }
    }
}
