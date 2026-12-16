"""Started by Claude Code as Kav's MCP server (stdio). It only relays: JSON-RPC lines from Claude Code go to the
running Kav over a socket on 127.0.0.1, and Kav's replies come back. The port and a one-time key come in the
environment (KAV_BRIDGE_PORT, KAV_BRIDGE_KEY), set by Kav when it starts Claude Code."""
import os
import socket
import sys
import threading


def main():
    port, key = int(os.environ["KAV_BRIDGE_PORT"]), os.environ["KAV_BRIDGE_KEY"]
    sock = socket.create_connection(("127.0.0.1", port))
    sock.sendall(key.encode() + b"\n")
    out = sys.stdout.buffer

    def back():                                    # Kav -> Claude Code
        f = sock.makefile("rb")
        for line in f:
            out.write(line)
            out.flush()
        os._exit(0)
    threading.Thread(target=back, daemon=True).start()
    for line in sys.stdin.buffer:                  # Claude Code -> Kav
        if line.strip():
            sock.sendall(line if line.endswith(b"\n") else line + b"\n")
    os._exit(0)


if __name__ == "__main__":
    main()
