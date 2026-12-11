"""Output translation: what Linux sends, made safe for a Minitel 2.

The Minitel 2 in téléinformatique mode is an 80x24 ISO 6429 terminal with a
7-bit character set. The remote side is told TERM=minitel2-80 when it has that
terminfo entry, so well-behaved programs already send only what it supports.
Plenty of programs are not well-behaved: bash turns bracketed paste on
whatever TERM says, prompts set xterm titles, git and systemd print colour,
and everything prints UTF-8. Anything the Minitel does not understand shows up
on its screen as junk, so this filter passes only what the minitel2-80
terminfo entry uses and drops or translates the rest:

* control characters: BEL BS HT LF CR SO SI pass; FF becomes clear-screen;
  the rest are dropped;
* CSI sequences: cursor motion (A B C D H f), erase (J K), insert/delete
  (L M @ P), SGR with only 0/1/4/5/7/22/24/25/27, modes 4 and 12, DSR 6n;
  ?25 l/h becomes the Minitel's cursor off/on (CSI < 1 h/l); s/u become
  ESC 7/8; everything else (colours, scroll regions, private modes,
  bracketed paste, alternate screen) is dropped;
* ESC 7 8 D M E and ESC ) 0 pass; other designations and ESC x are dropped;
* OSC, DCS, APC, PM and SOS strings are dropped whole;
* non-ASCII text is transliterated (é -> e, box drawing -> + - |, smart
  quotes -> plain) or shown as '?'.

The filter is incremental: a sequence split across two reads is held until it
is complete.
"""

from __future__ import annotations

import codecs
import unicodedata

KEEP_C0 = {0x07, 0x08, 0x09, 0x0A, 0x0D, 0x0E, 0x0F}
SGR_KEEP = {"0", "1", "4", "5", "7", "22", "24", "25", "27"}
CSI_PASS = set("ABCDHfJKLMP@n")

TRANSLIT = {
    " ": " ", " ": " ", " ": " ",
    "‘": "'", "’": "'", "‚": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    "…": "...", "•": "*", "·": ".", "×": "x", "÷": "/",
    "€": "EUR", "£": "GBP", "©": "(c)", "®": "(R)", "™": "TM",
    "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
    "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "ð": "d", "þ": "th",
    "←": "<-", "→": "->", "↑": "^", "↓": "v", "⇒": "=>",
    "✓": "v", "✔": "v", "✗": "x", "✘": "x", "°": "o",
    "▶": ">", "◀": "<", "●": "*", "○": "o", "■": "#", "□": "#",
    "﻿": "",
}


def _box(ch: str) -> str | None:
    """Box drawing and block elements -> ASCII art."""
    o = ord(ch)
    if 0x2500 <= o <= 0x257F:
        name = unicodedata.name(ch, "")
        if "HORIZONTAL" in name and "VERTICAL" not in name:
            return "-"
        if "VERTICAL" in name and "HORIZONTAL" not in name and "AND" not in name:
            return "|"
        return "+"
    if 0x2580 <= o <= 0x259F:
        return "#"
    return None


def transliterate(ch: str) -> str:
    if ch in TRANSLIT:
        return TRANSLIT[ch]
    box = _box(ch)
    if box is not None:
        return box
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf"):
        return ""  # combining marks, zero-width format characters
    decomposed = unicodedata.normalize("NFKD", ch)
    ascii_only = "".join(c for c in decomposed if ord(c) < 0x80 and unicodedata.category(c) != "Mn")
    if ascii_only and all(0x20 <= ord(c) < 0x7F for c in ascii_only):
        return ascii_only
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return "??"  # keep the column count right
    return "?"


class OutputFilter:
    GROUND, ESC, CSI, STRING, STRING_ESC, DESIGNATE = range(6)

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._state = self.GROUND
        self._seq = ""
        self._designator = ""

    def feed(self, data: bytes) -> bytes:
        text = self._decoder.decode(data)
        out: list[str] = []
        for ch in text:
            o = ord(ch)
            st = self._state
            if st == self.GROUND:
                if o == 0x1B:
                    self._state = self.ESC
                elif o == 0x9B:  # C1 CSI, as a character
                    self._state, self._seq = self.CSI, ""
                elif o < 0x20:
                    if o in KEEP_C0:
                        out.append(ch)
                    elif o == 0x0C:
                        out.append("\x1b[H\x1b[J")
                elif o == 0x7F:
                    pass
                elif o < 0x7F:
                    out.append(ch)
                elif 0x80 <= o < 0xA0:
                    pass  # other C1 controls
                else:
                    out.append(transliterate(ch))
            elif st == self.ESC:
                self._state = self.GROUND
                if ch == "[":
                    self._state, self._seq = self.CSI, ""
                elif ch in "]PX^_":
                    self._state = self.STRING
                elif ch in "()*+-./":
                    self._state, self._designator = self.DESIGNATE, ch
                elif ch in "78DME":
                    out.append("\x1b" + ch)
                elif ch == "c":
                    out.append("\x1b[m\x1b[H\x1b[J")
                elif o == 0x1B:
                    self._state = self.ESC
                # ESC = ESC > ESC # ESC % and the rest: dropped
            elif st == self.DESIGNATE:
                self._state = self.GROUND
                if self._designator == ")" and ch == "0":
                    out.append("\x1b)0")
            elif st == self.CSI:
                if 0x40 <= o <= 0x7E:
                    self._state = self.GROUND
                    out.append(self._csi(self._seq, ch))
                elif 0x20 <= o <= 0x3F:
                    self._seq += ch
                    if len(self._seq) > 32:
                        self._state = self.GROUND
                elif o == 0x1B:
                    self._state = self.ESC
                elif o == 0x18 or o == 0x1A:  # CAN / SUB abort a sequence
                    self._state = self.GROUND
                # other controls inside a CSI: ignored
            elif st == self.STRING:
                if o == 0x07:
                    self._state = self.GROUND
                elif o == 0x1B:
                    self._state = self.STRING_ESC
                elif o == 0x9C:
                    self._state = self.GROUND
            elif st == self.STRING_ESC:
                self._state = self.GROUND if ch == "\\" else self.STRING
        return "".join(out).encode("ascii", "replace")

    @staticmethod
    def _csi(params: str, final: str) -> str:
        if params.startswith("?"):
            if final in "hl" and "25" in params[1:].split(";"):
                return "\x1b[<1l" if final == "h" else "\x1b[<1h"
            return ""
        if params and params[0] in "<=>":
            return ""
        if any(c in params for c in " !\"#$%&'()*+,-./"):
            return ""  # intermediates: nothing the Minitel has
        if final == "m":
            if not params:
                return "\x1b[m"
            parts = params.split(";")
            kept: list[str] = []
            i = 0
            while i < len(parts):
                p = parts[i].split(":")[0]
                n = p.lstrip("0") or "0"
                if n in ("38", "48", "58"):
                    # Extended colour: 38;5;n or 38;2;r;g;b -- skip its arguments.
                    sub = parts[i + 1] if i + 1 < len(parts) else ""
                    i += 3 if sub == "5" else 5 if sub == "2" else 1
                    continue
                if n in SGR_KEEP:
                    kept.append(n)
                i += 1
            return "\x1b[" + ";".join(kept) + "m" if kept else ""
        if final in "hl":
            keep = [p for p in params.split(";") if p in ("4", "12")]
            return "\x1b[" + ";".join(keep) + final if keep else ""
        if final == "n":
            return "\x1b[6n" if params == "6" else ""
        if final == "s":
            return "\x1b7" if not params else ""
        if final == "u":
            return "\x1b8" if not params else ""
        if final in CSI_PASS:
            return "\x1b[" + params + final
        return ""
