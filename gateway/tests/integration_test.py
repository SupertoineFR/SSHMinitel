"""Gateway end to end, without the phone line: a simulated Minitel on the
gateway's TCP port, logging in to a real SSH server.

    set MINITEL_TEST_HOST=192.168.1.144
    set MINITEL_TEST_USER=user
    set MINITEL_TEST_PASSWORD=...        (never written to disk by this test)
    python -m unittest tests.integration_test -v      (from gateway/)

Uses a temporary known_hosts and log, so it starts from "unknown host".
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2] / "tools"))

from minitel_gateway import config  # noqa: E402
from minitel_gateway.server import serve  # noqa: E402
from sim_minitel import Minitel  # noqa: E402

HOST = os.environ.get("MINITEL_TEST_HOST", "192.168.1.144")
USER = os.environ.get("MINITEL_TEST_USER", "user")
PASSWORD = os.environ.get("MINITEL_TEST_PASSWORD")
PORT = 2399
CPS = 40  # faster than a real Minitel (7.5) to keep the test short


@unittest.skipUnless(PASSWORD, "set MINITEL_TEST_PASSWORD to run against a real host")
class GatewayEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        (tmp / "gw.toml").write_text(
            f"""
[listen]
port = {PORT}
[line]
chars_per_second = 400
[login]
prompt_timeout = 20
max_attempts = 3
[ssh]
connect_timeout = 4
known_hosts = "known_hosts"
[log]
file = "gateway.log"
level = "DEBUG"
""",
            encoding="utf-8",
        )
        cls.cfg = config.load(tmp / "gw.toml")
        cls.logfile = tmp / "gateway.log"
        handler = logging.FileHandler(cls.logfile, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("paramiko").setLevel(logging.WARNING)
        cls.handler = handler
        cls.stop = threading.Event()
        cls.server = threading.Thread(target=serve, args=(cls.cfg, cls.stop), daemon=True)
        cls.server.start()
        time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        cls.stop.set()
        cls.server.join(5)
        logging.getLogger().removeHandler(cls.handler)
        cls.handler.close()
        log = cls.logfile.read_text(encoding="utf-8")
        cls.tmp.cleanup()
        # Passwords must never reach the log. (A very short real password
        # would match unrelated text, so it is only checked when long.)
        assert "wrong-password" not in log, "PASSWORD FOUND IN LOG"
        if len(PASSWORD) >= 6:
            assert PASSWORD not in log, "PASSWORD FOUND IN LOG"

    def call(self) -> Minitel:
        m = Minitel("127.0.0.1", PORT, cps=CPS)
        self.addCleanup(m.close)
        return m

    def login(self, m: Minitel, password: str = PASSWORD) -> None:
        m.expect("Remote IP: ")
        m.type(HOST + "\r")
        m.expect("Username: ")
        m.type(USER + "\r")
        m.expect("Password: ")
        m.type(password + "\r")

    def test_1_first_call_validation_hostkey_wrong_password_shell(self):
        m = self.call()
        got = m.expect("MINITEL LINUX GATEWAY")
        self.assertIn("\x1b:1}", got, "teleinformatique switch sent first")
        # Validation, with Correction (ESC O l) used to fix a typo.
        m.expect("Remote IP: ")
        m.type("999.1.1.1\r")
        m.expect("Not a valid IP address")
        m.expect("Remote IP: ")
        m.type(HOST + "9")  # a typo...
        m.send(b"\x1bOl")  # ...fixed with Correction
        m.type("\r")
        m.expect("Username: ")
        m.type("root\r")
        m.expect("not allowed")
        m.expect("Username: ")
        m.type(USER + "\r")
        m.expect("Password: ")
        m.type("wrong-password\r")
        echoed = m.expect("Connecting...")
        self.assertNotIn("wrong-password", echoed)
        self.assertIn("*" * len("wrong-password"), echoed)
        # Unknown host: the ssh-style question.
        m.expect(f"The authenticity of host '{HOST} ({HOST})' can't be established.")
        m.expect("key fingerprint is SHA256:")
        m.expect("Are you sure you want to continue connecting (yes/no/once/[fingerprint])? ")
        m.type("maybe\r")
        m.expect("Please type 'yes', 'no', 'once' or the fingerprint: ")
        m.type("yes\r")
        m.expect(f"Permanently added '{HOST}'")
        m.expect("Permission denied, please try again.")
        m.expect("Password: ")
        m.type(PASSWORD + "\r")
        m.expect("Connected.")
        m.expect("$ ", timeout=30)
        m.type("echo TERM=$TERM MARK$((6*7))\r")
        m.expect("TERM=minitel2-80 MARK42")
        m.type("printf 'caf\\303\\251 \\033[31mred\\033[0m \\033]0;t\\007ok\\n'\r")
        out = m.expect("ok\r\n")
        self.assertIn("cafe ", out)
        self.assertNotIn("\x1b[31m", out)
        self.assertNotIn("\x1b]", out)
        m.type("exit\r")
        m.expect(f"Connection to {HOST} closed.")
        self.assertTrue(m.wait_closed(10), "gateway hangs up after the shell exits")
        self.assertEqual(m.bad_parity, 0, "every byte sent with even parity")
        self.assertTrue(bytes(m.screen).endswith(b"\x1b[?{"), "Minitel returned to Videotex at the end")

    def test_2_known_host_ctrl_c_and_ctrl_d(self):
        m = self.call()
        self.login(m)
        got = m.expect("Connected.")
        self.assertNotIn("authenticity", got, "host key now known: no question")
        m.expect("$ ", timeout=30)
        m.type("seq 1 100000\r")
        m.expect("\n5", timeout=20)
        m.send(b"\x03")  # Ctrl-C
        m.type("echo BACK\r")
        t0 = time.monotonic()
        m.expect("BACK\r\n", timeout=60)
        self.assertLess(time.monotonic() - t0, 60)
        m.send(b"\x04")  # Ctrl-D
        m.expect(f"Connection to {HOST} closed.")
        self.assertTrue(m.wait_closed(10))

    def test_3_unreachable_host_then_too_many_attempts(self):
        m = self.call()
        for i in range(3):
            m.expect("Remote IP: ")
            m.type("127.0.0.1\r")
            m.expect("Username: ")
            m.type(USER + "\r")
            m.expect("Password: ")
            m.type("x\r")
            m.expect("Connecting...\r\n")
            got = m.expect(".\r\n", timeout=20)
            self.assertTrue(any(w in got for w in ("refused", "timed out", "No route")), got)
        m.expect("Too many failed attempts. Goodbye.")
        self.assertTrue(m.wait_closed(10))

    def test_4_caller_hangs_up_mid_login(self):
        m = self.call()
        m.expect("Remote IP: ")
        m.type("192.")
        m.close()
        time.sleep(1.5)
        self.assertIn("caller hung up", self.logfile.read_text(encoding="utf-8"))

    def test_5_hangup_during_shell_closes_ssh(self):
        m = self.call()
        self.login(m)
        m.expect("$ ", timeout=30)
        m.close()
        time.sleep(2)
        log = self.logfile.read_text(encoding="utf-8")
        self.assertIn("shell ended: caller hung up", log)


if __name__ == "__main__":
    unittest.main()
