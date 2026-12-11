import unittest
from pathlib import Path

from minitel_gateway import config, keys, link, session, termfilter


class Parity(unittest.TestCase):
    def test_even_parity(self):
        self.assertEqual(link.even_parity(ord("A")), 0x41)  # 2 ones: even already
        self.assertEqual(link.even_parity(ord("C")), 0xC3)  # 3 ones: parity bit set
        self.assertEqual(link.even_parity(0x7F), 0xFF)
        for b in range(128):
            self.assertEqual(bin(link.even_parity(b)).count("1") % 2, 0)

    def test_safe_chunks_never_split_sequences(self):
        data = b"hello \x1b[12;34H world \x1b[1;7m x \x1b)0abc" * 5
        chunks = list(link.safe_chunks(data, 4))
        self.assertEqual(b"".join(chunks), data)
        for c in chunks:
            if b"\x1b" in c:
                i = c.rindex(b"\x1b")
                self.assertTrue(
                    c[i:].startswith(b"\x1b)0") or (c[i + 1 : i + 2] == b"[" and 0x40 <= c[-1] <= 0x7E) or c[i + 1 :][:1] not in (b"", b"["),
                    c,
                )


class Keys(unittest.TestCase):
    def test_teleinfo_keys(self):
        d = keys.KeyDecoder()
        toks = d.feed(b"ab\x1bOl\x1b[A\r\x1bOM\x7f", now=0)
        self.assertEqual(toks, [b"a", b"b", b"\x1bOl", b"\x1b[A", b"\r", b"\x1bOM", b"\x7f"])

    def test_split_sequence_and_lone_esc(self):
        d = keys.KeyDecoder(esc_timeout=0.5)
        self.assertEqual(d.feed(b"\x1b", now=0), [])
        self.assertEqual(d.flush(now=0.2), [])
        self.assertEqual(d.feed(b"O", now=0.3), [])
        self.assertEqual(d.feed(b"l", now=0.4), [b"\x1bOl"])
        self.assertEqual(d.feed(b"\x1b", now=1.0), [])
        self.assertEqual(d.flush(now=1.6), [b"\x1b"])

    def test_videotex_keys(self):
        d = keys.KeyDecoder()
        self.assertEqual(d.feed(b"x\x13G\x13A", now=0), [b"x", b"\x1bOl", b"\x1bOM"])

    def test_form_actions(self):
        self.assertEqual(keys.form_action(b"\x1bOl"), keys.BACKSPACE)
        self.assertEqual(keys.form_action(b"\x7f"), keys.BACKSPACE)
        self.assertEqual(keys.form_action(b"\x1bOM"), keys.ENTER)
        self.assertEqual(keys.form_action(b"\x1bOQ"), keys.CANCEL)

    def test_key_spec(self):
        self.assertEqual(keys.parse_key_spec("\\eOl"), b"\x1bOl")
        self.assertEqual(keys.parse_key_spec("^?"), b"\x7f")
        self.assertEqual(keys.parse_key_spec("^U"), b"\x15")
        self.assertEqual(keys.parse_key_spec("\\x41\\r"), b"A\r")


class Filter(unittest.TestCase):
    def f(self, data: bytes) -> bytes:
        return termfilter.OutputFilter().feed(data)

    def test_plain_and_controls(self):
        self.assertEqual(self.f(b"ls\r\n\x07\x08\t"), b"ls\r\n\x07\x08\t")
        self.assertEqual(self.f(b"\x00\x01\x7f"), b"")
        self.assertEqual(self.f(b"\x0c"), b"\x1b[H\x1b[J")

    def test_bash_noise_dropped(self):
        self.assertEqual(self.f(b"\x1b[?2004huser@h:~$ \x1b[?2004l"), b"user@h:~$ ")
        self.assertEqual(self.f(b"\x1b]0;user@host: ~\x07$ "), b"$ ")
        self.assertEqual(self.f(b"\x1b]0;title\x1b\\$ "), b"$ ")

    def test_sgr(self):
        self.assertEqual(self.f(b"\x1b[01;34mdir\x1b[0m"), b"\x1b[1mdir\x1b[0m")
        self.assertEqual(self.f(b"\x1b[32mgreen\x1b[39m"), b"green")
        self.assertEqual(self.f(b"\x1b[38;5;196mred\x1b[m"), b"red\x1b[m")
        self.assertEqual(self.f(b"\x1b[7;38;2;1;2;3m"), b"\x1b[7m")

    def test_cursor_passes(self):
        for s in (b"\x1b[H", b"\x1b[12;40H", b"\x1b[J", b"\x1b[K", b"\x1b[3A", b"\x1b[2P", b"\x1b[L"):
            self.assertEqual(self.f(s), s)
        self.assertEqual(self.f(b"\x1b[1;24r"), b"")
        self.assertEqual(self.f(b"\x1b[?1049h"), b"")
        self.assertEqual(self.f(b"\x1b[?25l"), b"\x1b[<1h")
        self.assertEqual(self.f(b"\x1b(B\x1b)0x"), b"\x1b)0x")
        self.assertEqual(self.f(b"\x1b=\x1b>"), b"")

    def test_split_across_reads(self):
        flt = termfilter.OutputFilter()
        out = flt.feed(b"a\x1b[3") + flt.feed(b"1mb\xc3") + flt.feed(b"\xa9c")
        self.assertEqual(out, b"abec")

    def test_unicode(self):
        self.assertEqual(self.f("Fichier créé à l’été…".encode()), b"Fichier cree a l'ete...")
        self.assertEqual(self.f("┌─┐│└┘".encode()), b"+-+|++")
        self.assertEqual(self.f("日本".encode()), b"????")


class Validation(unittest.TestCase):
    cfg = config.Config()

    def test_address(self):
        self.assertEqual(session.validate_address(" 192.168.1.144 ", self.cfg), "192.168.1.144")
        for bad in ("", "192.168.1", "999.1.1.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "host"):
            with self.assertRaises(ValueError, msg=bad):
                session.validate_address(bad, self.cfg)

    def test_allowed_networks(self):
        import ipaddress

        cfg = config.Config()
        cfg.allowed_networks = [ipaddress.ip_network("192.168.1.0/24")]
        session.validate_address("192.168.1.144", cfg)
        with self.assertRaises(ValueError):
            session.validate_address("10.0.0.1", cfg)

    def test_user(self):
        self.assertEqual(session.validate_user("user", self.cfg), "user")
        for bad in ("", "root", "ROOT", "a b", "-x", "x;rm", "$(id)", "a" * 40):
            with self.assertRaises(ValueError, msg=bad):
                session.validate_user(bad, self.cfg)


class Config(unittest.TestCase):
    def test_shipped_config_loads(self):
        path = Path(__file__).resolve().parents[2] / "config" / "gateway.toml"
        cfg = config.load(path)
        self.assertEqual(cfg.listen_port, 2323)
        self.assertEqual(cfg.terms[0], "minitel2-80")
        self.assertEqual(cfg.keys[b"\x1bOl"], b"\x7f")
        self.assertEqual(cfg.keys[b"\x1bOM"], b"\r")


if __name__ == "__main__":
    unittest.main()
