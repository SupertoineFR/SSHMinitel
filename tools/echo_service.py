"""Phase 2 test service: stands where the gateway will, on the modem's TCP port.

Each connection (one per call) gets a banner, then every byte the caller sends
is echoed back with its parity bit stripped and re-added as even parity, so a
Minitel (7E1) sees its own keystrokes. Typing BYE (or Ctrl-D) ends the call.
Received bytes are logged in hex so the line can be checked byte for byte.

    python tools/echo_service.py [--port 2323] [--no-parity]
"""

import argparse
import socket
import threading
import time


def even(b: int) -> int:
    b &= 0x7F
    return b | 0x80 if bin(b).count("1") % 2 else b


def serve(conn: socket.socket, addr, parity: bool) -> None:
    enc = (lambda data: bytes(even(b) for b in data)) if parity else (lambda data: data)
    print(f"{time.strftime('%H:%M:%S')} call from {addr}", flush=True)
    conn.sendall(enc(b"\r\nECHO TEST - type text, BYE to hang up\r\n> "))
    seen = b""
    try:
        while True:
            data = conn.recv(256)
            if not data:
                print("  caller gone", flush=True)
                return
            print("  rx", data.hex(" "), repr(bytes(b & 0x7F for b in data)), flush=True)
            clean = bytes(b & 0x7F for b in data)
            out = clean.replace(b"\r", b"\r\n> ")
            conn.sendall(enc(out))
            seen = (seen + clean.upper())[-8:]
            if b"BYE" in seen or b"\x04" in clean:
                conn.sendall(enc(b"\r\nGoodbye.\r\n"))
                print("  hanging up", flush=True)
                return
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=2323)
    ap.add_argument("--no-parity", action="store_true")
    a = ap.parse_args()
    srv = socket.create_server(("127.0.0.1", a.port))
    print(f"echo service on 127.0.0.1:{a.port}", flush=True)
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=serve, args=(conn, addr, not a.no_parity), daemon=True).start()


if __name__ == "__main__":
    main()
