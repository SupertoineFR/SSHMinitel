"""A simulated Minitel on the gateway's TCP port, for testing without a call.

It sends what a Minitel 2 in teleinformatique mode sends (7 bits + even
parity, Correction = ESC O l, Envoi = ESC O M) at about the speed a 75 bit/s
line allows, and shows what the gateway sends with the parity removed.

Interactive (Windows console):

    python tools/sim_minitel.py [--port 2323]

    Backspace -> Correction, Enter -> CR, arrows -> ESC [ A..D,
    Ctrl+letters as themselves, F10 quits.

Scripted, for tests (see tests/integration_test.py):

    from sim_minitel import Minitel
    m = Minitel("127.0.0.1", 2323); m.expect("Remote IP:"); m.type("192.168.1.144\\r")
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time


def even(b: int) -> int:
    b &= 0x7F
    return b | 0x80 if bin(b).count("1") % 2 else b


class Minitel:
    def __init__(self, host: str = "127.0.0.1", port: int = 2323, cps: float = 7.5, echo: bool = False) -> None:
        self.sock = socket.create_connection((host, port), timeout=10)
        self.cps = cps
        self.echo = echo
        self.screen = bytearray()  # everything received, parity stripped
        self._mark = 0
        self.closed = False
        self.bad_parity = 0
        self._lock = threading.Condition()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self) -> None:
        try:
            while True:
                data = self.sock.recv(1024)
                if not data:
                    break
                self.bad_parity += sum(1 for b in data if bin(b).count("1") % 2)
                clean = bytes(b & 0x7F for b in data)
                if self.echo:
                    sys.stdout.write(clean.decode("ascii", "replace"))
                    sys.stdout.flush()
                with self._lock:
                    self.screen += clean
                    self._lock.notify_all()
        except OSError:
            pass
        with self._lock:
            self.closed = True
            self._lock.notify_all()

    def send(self, data: bytes) -> None:
        for b in data:
            self.sock.sendall(bytes([even(b)]))
            if self.cps:
                time.sleep(1 / self.cps)

    def type(self, text: str) -> None:
        self.send(text.encode("ascii"))

    def expect(self, text: str, timeout: float = 30.0) -> str:
        """Wait until `text` appears after the previous expect; return what
        arrived up to and including it."""
        want = text.encode()
        end = time.monotonic() + timeout
        with self._lock:
            while True:
                i = self.screen.find(want, self._mark)
                if i >= 0:
                    got = bytes(self.screen[self._mark : i + len(want)])
                    self._mark = i + len(want)
                    return got.decode("ascii", "replace")
                left = end - time.monotonic()
                if left <= 0 or self.closed:
                    tail = bytes(self.screen[self._mark :]).decode("ascii", "replace")
                    raise AssertionError(f"did not see {text!r} ({'closed' if self.closed else 'timeout'}); got {tail!r}")
                self._lock.wait(left)

    def wait_closed(self, timeout: float = 30.0) -> bool:
        end = time.monotonic() + timeout
        with self._lock:
            while not self.closed and time.monotonic() < end:
                self._lock.wait(end - time.monotonic())
        return self.closed

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def interactive(host: str, port: int) -> None:
    import msvcrt

    if os.name == "nt":
        os.system("")  # enable VT processing in the console
    m = Minitel(host, port, cps=0, echo=True)
    special = {
        "H": b"\x1b[A", "P": b"\x1b[B", "K": b"\x1b[D", "M": b"\x1b[C",
        "D": None,  # F10
    }
    while not m.closed:
        if not msvcrt.kbhit():
            time.sleep(0.02)
            continue
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            if code == "D":
                break
            seq = special.get(code)
            if seq:
                m.send(seq)
            continue
        if ch == "\x08":
            m.send(b"\x1bOl")  # Correction
        elif ch == "\r":
            m.send(b"\r")
        elif ord(ch) < 0x80:
            m.send(ch.encode())
    m.close()
    print("\n[sim_minitel: disconnected]")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=2323)
    a = ap.parse_args()
    interactive(a.host, a.port)
