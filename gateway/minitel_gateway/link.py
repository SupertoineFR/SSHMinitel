"""The byte stream to and from the softmodem: parity, telnet, pacing.

One `Link` per call. It hides three things from everything above it:

* **Parity.** A Minitel sends and expects 7 data bits + even parity. The
  softmodem (BinModem) passes the 8-bit characters through unchanged, so the
  parity bit arrives as the top bit. Incoming bytes have it stripped; outgoing
  bytes get it computed. `parity = "none"` sends 7-bit bytes with a zero top
  bit, for softmodems that frame 7E1 themselves.
* **Telnet**, optional, for softmodems that put a call through to a board as a
  telnet client (`binmodem --answer --bbs` on a sound card does). Options are
  refused except ECHO/SGA, which we offer, and IAC is escaped on output.
* **Pacing.** The line carries about 120 characters a second. Sending faster
  only fills buffers between here and the modem, and everything buffered has
  to drain before a Ctrl-C can take effect. So output is paced to the line
  rate and the socket's send buffer is kept small.
"""

from __future__ import annotations

import select
import socket
import threading
import time

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
OPT_ECHO, OPT_SGA = 1, 3


def even_parity(byte: int) -> int:
    byte &= 0x7F
    return byte | 0x80 if bin(byte).count("1") & 1 else byte


_EVEN = bytes(even_parity(b) for b in range(256))
_STRIP = bytes(b & 0x7F for b in range(256))


def safe_chunks(data: bytes, size: int):
    """Split into pieces of about `size` bytes, never inside an escape
    sequence, so output can be abandoned between any two pieces."""
    start = 0
    i = 0
    n = len(data)
    while i < n:
        if data[i] == 0x1B:
            j = i + 1
            if j < n and data[j] == 0x5B:  # CSI ... final
                j += 1
                while j < n and not (0x40 <= data[j] <= 0x7E):
                    j += 1
                j += 1
            elif j < n and data[j] in b"()":  # designation: 3 bytes
                j += 2
            else:
                j += 1
            i = min(j, n)
        else:
            i += 1
        if i - start >= size:
            yield data[start:i]
            start = i
    if start < n:
        yield data[start:]


class LinkClosed(Exception):
    """The call is gone."""


class Link:
    def __init__(
        self,
        sock: socket.socket,
        *,
        parity: str = "even",
        telnet: bool = False,
        chars_per_second: float = 120.0,
        burst: int = 32,
    ) -> None:
        self.sock = sock
        self.parity = parity
        self.telnet = telnet
        self.cps = chars_per_second
        self.burst = burst
        self._tokens = float(burst)
        self._last = time.monotonic()
        self._send_lock = threading.Lock()
        self._tn_state = 0  # 0 data, 1 IAC, 2 option verb, 3 SB, 4 SB IAC
        self._tn_verb = 0
        self.closed = False
        self.bytes_in = 0
        self.bytes_out = 0
        sock.settimeout(None)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024)
        except OSError:
            pass
        if telnet:
            self._raw_send(bytes([IAC, WILL, OPT_ECHO, IAC, WILL, OPT_SGA, IAC, DO, OPT_SGA]))

    # -- receiving ---------------------------------------------------------

    def recv(self, timeout: float | None) -> bytes:
        """Up to 256 bytes from the caller, 7-bit. b"" on timeout.

        Raises LinkClosed when the call has ended.
        """
        if self.closed:
            raise LinkClosed()
        try:
            # The socket stays blocking (another thread may be in sendall);
            # the timeout is select's.
            ready, _, _ = select.select([self.sock], [], [], timeout)
            if not ready:
                return b""
            data = self.sock.recv(256)
        except (OSError, ValueError) as e:
            self.closed = True
            raise LinkClosed(str(e)) from e
        if not data:
            self.closed = True
            raise LinkClosed("the call ended")
        self.bytes_in += len(data)
        if self.telnet:
            data = self._telnet_in(data)
        return data.translate(_STRIP)

    def _telnet_in(self, data: bytes) -> bytes:
        out = bytearray()
        replies = bytearray()
        for b in data:
            st = self._tn_state
            if st == 0:
                if b == IAC:
                    self._tn_state = 1
                else:
                    out.append(b)
            elif st == 1:
                if b == IAC:
                    out.append(IAC)
                    self._tn_state = 0
                elif b in (DO, DONT, WILL, WONT):
                    self._tn_verb = b
                    self._tn_state = 2
                elif b == SB:
                    self._tn_state = 3
                else:
                    self._tn_state = 0
            elif st == 2:
                verb = self._tn_verb
                if verb == DO and b not in (OPT_ECHO, OPT_SGA):
                    replies += bytes([IAC, WONT, b])
                elif verb == WILL and b != OPT_SGA:
                    replies += bytes([IAC, DONT, b])
                self._tn_state = 0
            elif st == 3:
                if b == IAC:
                    self._tn_state = 4
            elif st == 4:
                self._tn_state = 0 if b == SE else 3
        if replies:
            self._raw_send(bytes(replies))
        return bytes(out)

    # -- sending -----------------------------------------------------------

    def send(self, data: bytes | str, paced: bool = True, abort=None) -> bool:
        """Send 7-bit data to the Minitel, with parity, at the line's pace.

        `abort`, if given, is checked between chunks; when it returns true the
        rest is dropped and False is returned."""
        if isinstance(data, str):
            data = data.encode("ascii", "replace")
        data = bytes(b & 0x7F for b in data)
        if not paced or self.cps <= 0:
            self._raw_send(self._encode(data))
            return True
        for chunk in safe_chunks(data, 16):
            if abort is not None and abort():
                return False
            self._wait_for(len(chunk))
            self._raw_send(self._encode(chunk))
        return True

    def _encode(self, data: bytes) -> bytes:
        if self.parity == "even":
            data = data.translate(_EVEN)
        if self.telnet:
            data = data.replace(b"\xff", b"\xff\xff")
        return data

    def _wait_for(self, n: int) -> None:
        while True:
            now = time.monotonic()
            self._tokens = min(self.burst, self._tokens + (now - self._last) * self.cps)
            self._last = now
            if self._tokens >= n or self._tokens >= self.burst:
                self._tokens -= n
                return
            time.sleep((n - self._tokens) / self.cps)

    def _raw_send(self, data: bytes) -> None:
        if self.closed:
            raise LinkClosed()
        with self._send_lock:
            try:
                self.sock.sendall(data)
                self.bytes_out += len(data)
            except OSError as e:
                self.closed = True
                raise LinkClosed(str(e)) from e

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
