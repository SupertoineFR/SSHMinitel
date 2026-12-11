"""Minitel keyboard input: bytes in, keys out.

In the téléinformatique standard (which the gateway selects on connect) the
Minitel 2 keyboard sends, per the Philips manual's "Jeu ASCII" tables:

=============  ============  =======================================
key            bytes         meaning here
=============  ============  =======================================
Envoi          ESC O M       Enter
Retour         ESC O R
Répétition     ESC O S
Guide          ESC O m
Annulation     ESC O Q       cancel / kill line
Sommaire       ESC O P
Correction     ESC O l       backspace (also terminfo kbs of minitel2-80)
Suite          ESC O n
arrows         ESC [ A..D
Ctrl+←         DEL (7/F)     backspace
Enter (↵)      CR
Ctrl+letter    0x01..0x1A
=============  ============  =======================================

If the terminal stayed in Vidéotex mode (the mode switch is optional), the
function keys arrive as SEP (0x13) + a letter instead; those are understood
too.

The decoder needs a timeout for a lone ESC: at 75 bit/s the byte after ESC
takes 133 ms to arrive, so an ESC is only taken as the Esc key when nothing
followed it within `esc_timeout` seconds.
"""

from __future__ import annotations

import time

ESC = 0x1B
SEP = 0x13

# Names for the sequences the login form cares about.
ENTER = "enter"
BACKSPACE = "backspace"
CANCEL = "cancel"

# Vidéotex function keys: SEP + this byte.
VIDEOTEX_KEYS = {
    0x41: b"\x1bOM",  # Envoi
    0x42: b"\x1bOR",  # Retour
    0x43: b"\x1bOS",  # Répétition
    0x44: b"\x1bOm",  # Guide
    0x45: b"\x1bOQ",  # Annulation
    0x46: b"\x1bOP",  # Sommaire
    0x47: b"\x1bOl",  # Correction
    0x48: b"\x1bOn",  # Suite
}

# What the login form does with each token.
FORM_ACTIONS = {
    b"\r": ENTER,
    b"\n": ENTER,
    b"\x1bOM": ENTER,
    b"\x08": BACKSPACE,
    b"\x7f": BACKSPACE,
    b"\x1bOl": BACKSPACE,
    b"\x1b[D": BACKSPACE,
    b"\x1bOQ": CANCEL,
    b"\x15": CANCEL,  # Ctrl-U
}


class KeyDecoder:
    """Splits the incoming byte stream into tokens: one character, or one
    whole escape sequence (ESC O x, ESC [ ... final, ESC x), or a Vidéotex
    SEP key translated to its téléinformatique sequence."""

    def __init__(self, esc_timeout: float = 0.6) -> None:
        self.esc_timeout = esc_timeout
        self._pending = bytearray()
        self._pending_since = 0.0

    def feed(self, data: bytes, now: float | None = None) -> list[bytes]:
        now = time.monotonic() if now is None else now
        tokens: list[bytes] = []
        if data and not self._pending:
            self._pending_since = now
        for b in data:
            if self._pending:
                self._pending.append(b)
                done = self._complete()
                if done is not None:
                    tokens.extend(done)
                    self._pending.clear()
                    self._pending_since = now
                continue
            if b in (ESC, SEP):
                self._pending.append(b)
                self._pending_since = now
            elif b == 0:
                continue  # NUL: padding, never a key
            else:
                tokens.append(bytes([b]))
        return tokens

    def flush(self, now: float | None = None) -> list[bytes]:
        """Tokens held back waiting for more bytes, if they have waited long
        enough: a lone ESC becomes the Esc key."""
        now = time.monotonic() if now is None else now
        if self._pending and now - self._pending_since >= self.esc_timeout:
            out = [bytes(self._pending)]
            self._pending.clear()
            return out
        return []

    @property
    def waiting(self) -> bool:
        return bool(self._pending)

    def _complete(self) -> list[bytes] | None:
        p = self._pending
        if p[0] == SEP:
            # Vidéotex function key; anything else after SEP is passed as is.
            key = VIDEOTEX_KEYS.get(p[1])
            return [key] if key else [bytes(p)]
        # ESC ...
        if len(p) == 2:
            if p[1] in (ord("["), ord("O")):
                return None
            return [bytes(p)]
        if p[1] == ord("O"):
            return [bytes(p)]
        # CSI: parameters 0x30-0x3F, intermediates 0x20-0x2F, final 0x40-0x7E.
        last = p[-1]
        if 0x40 <= last <= 0x7E:
            return [bytes(p)]
        if last < 0x20 or len(p) > 16:
            return [bytes(p)]  # malformed: give it up as it is
        return None


def form_action(token: bytes) -> str | None:
    return FORM_ACTIONS.get(token)


class KeyMap:
    """Translates tokens for the remote shell, per the config's [keys]."""

    def __init__(self, mapping: dict[bytes, bytes]) -> None:
        self.mapping = mapping

    def translate(self, token: bytes) -> bytes:
        return self.mapping.get(token, token)


def parse_key_spec(text: str) -> bytes:
    """Config notation: \\e (ESC), \\r, \\n, \\t, \\xNN, ^X (control), \\\\."""
    out = bytearray()
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            n = text[i + 1]
            if n == "x" and i + 4 <= len(text):
                out.append(int(text[i + 2 : i + 4], 16))
                i += 4
                continue
            out += {"e": b"\x1b", "r": b"\r", "n": b"\n", "t": b"\t", "\\": b"\\", "^": b"^"}.get(n, n.encode())
            i += 2
        elif c == "^" and i + 1 < len(text):
            n = text[i + 1]
            out.append(0x7F if n == "?" else ord(n.upper()) & 0x1F)
            i += 2
        else:
            out += c.encode("ascii")
            i += 1
    return bytes(out)
