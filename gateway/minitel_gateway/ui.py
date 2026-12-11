"""The Minitel screen during login: text out, edited lines in."""

from __future__ import annotations

import time

from .keys import BACKSPACE, CANCEL, ENTER, KeyDecoder, form_action
from .link import Link

# Minitel protocol sequences (STUM 1B / Minitel 2 technical specification).
PRO2_TELEINFO = b"\x1b\x3a\x31\x7d"  # ESC : 1 }  Vidéotex/mixte -> téléinformatique
TELEINFO_TO_VIDEOTEX = b"\x1b\x5b\x3f\x7b"  # CSI ? {    téléinformatique -> Vidéotex
ECHO_OFF = b"\x1b[12h"  # SRM set: no local echo (also minitel2-80's is2)
CLEAR = "\x1b[H\x1b[J"
# Character sets. Entering téléinformatique remotely keeps whichever ASCII
# set the terminal had, often the French one, where @ [ \ ] { | } ~ show as
# à ° ç § é ù è ¨. Fnct+T A picks the American set by hand; this asks for it
# remotely: G0 = US ASCII (ISO 2022 "ESC ( B"), then SI to make G0 current.
CHARSETS = {
    "us": b"\x1b(B\x0f",
    "keep": b"",
}


class PromptTimeout(Exception):
    """Nobody typed for too long."""


class Screen:
    def __init__(self, link: Link, esc_timeout: float = 0.6, charset: str = "us") -> None:
        self.link = link
        self.charset = CHARSETS[charset]
        self.keys = KeyDecoder(esc_timeout)
        self._tokens: list[bytes] = []

    def write(self, text: str) -> None:
        self.link.send(text.replace("\r\n", "\n").replace("\n", "\r\n"))

    def clear(self) -> None:
        self.link.send(CLEAR)

    def enter_teleinfo(self) -> None:
        """Switch a Minitel in Vidéotex/mixte mode to téléinformatique (80
        columns, ISO 6429, ASCII), and turn local echo off."""
        self.link.send(PRO2_TELEINFO, paced=False)
        time.sleep(0.6)  # the Minitel redraws for the new mode
        self.link.send(ECHO_OFF + self.charset + b"\x1b[m" + CLEAR.encode(), paced=False)
        self.drain(0.3)

    def leave_teleinfo(self) -> None:
        self.link.send(b"\x1b[m\r\n" + TELEINFO_TO_VIDEOTEX, paced=False)

    def drain(self, seconds: float) -> None:
        """Discard whatever the Minitel sends for a moment (mode-change
        acknowledgements, a key pressed while the line came up)."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.link.recv(left)
        self.keys = KeyDecoder(self.keys.esc_timeout)
        self._tokens.clear()

    def next_token(self, timeout: float) -> bytes | None:
        end = time.monotonic() + timeout
        while not self._tokens:
            left = end - time.monotonic()
            if left <= 0:
                return None
            data = self.link.recv(min(left, 0.2))
            self._tokens.extend(self.keys.feed(data))
            self._tokens.extend(self.keys.flush())
        return self._tokens.pop(0)

    def read_line(
        self,
        prompt: str,
        *,
        secret: bool = False,
        max_len: int = 64,
        timeout: float = 90.0,
        deadline: float | None = None,
        allowed: str | None = None,
    ) -> str:
        """An edited line. Echoes as typed ('*' for each character when
        secret). Correction / Ctrl+left / BS / DEL erase, Annulation or
        Ctrl-U clear, Enter or Envoi finish. Raises PromptTimeout."""
        self.write(prompt)
        buf: list[str] = []
        while True:
            wait = timeout
            if deadline is not None:
                wait = min(wait, deadline - time.monotonic())
            token = self.next_token(max(0.0, wait))
            if token is None:
                raise PromptTimeout()
            action = form_action(token)
            if action == ENTER:
                self.write("\n")
                return "".join(buf)
            if action == BACKSPACE:
                if buf:
                    buf.pop()
                    self.link.send(b"\x08 \x08")
                continue
            if action == CANCEL:
                if buf:
                    self.link.send(b"\x08 \x08" * len(buf))
                    buf.clear()
                continue
            if len(token) != 1:
                continue  # other function keys and sequences: ignored here
            ch = chr(token[0])
            if not (" " <= ch <= "~"):
                continue
            if allowed is not None and ch not in allowed:
                self.link.send(b"\x07")
                continue
            if len(buf) >= max_len:
                self.link.send(b"\x07")
                continue
            buf.append(ch)
            self.link.send("*" if secret else ch)
