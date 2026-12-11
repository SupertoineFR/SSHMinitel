"""One call: the login form, the SSH connection, the shell.

Security notes, since this puts a shell on a telephone line:

* Credentials are checked by the remote host's sshd, nowhere else. The gateway
  keeps no password database and stores no password: the one typed is held in
  a local variable for the authentication attempt and then dropped. It never
  appears in logs, process arguments or files.
* Host keys are verified against the gateway's own known_hosts file (see
  hostkeys.py). A changed key is refused; an unknown one is shown to the
  caller and accepted only on an explicit answer.
* The login form only takes an address, a user name and a password, each
  validated; nothing typed there is ever executed by the gateway.
* Each call has its own SSH transport, channel and threads; nothing is shared
  between calls except the known_hosts file.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import shlex
import socket
import threading
import time

import paramiko

from . import hostkeys
from .config import Config
from .keys import KeyDecoder, KeyMap
from .link import Link, LinkClosed
from .termfilter import OutputFilter
from .ui import PromptTimeout, Screen

USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}\$?$")
IP_CHARS = "0123456789abcdefABCDEF.:"


class LoginFailed(Exception):
    """This attempt is over; the message says why (shown to the caller)."""


class Hangup(Exception):
    """End the call now; the message is shown to the caller."""


def validate_address(text: str, cfg: Config) -> str:
    text = text.strip()
    if not text:
        raise ValueError("Please enter an IP address.")
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        raise ValueError("Not a valid IP address (example: 192.168.1.10).") from None
    if addr.is_unspecified or addr.is_multicast or (addr.version == 4 and int(addr) == 0xFFFFFFFF):
        raise ValueError("That address cannot be used.")
    if cfg.allowed_networks and not any(addr in net for net in cfg.allowed_networks):
        raise ValueError("That address is not allowed by this gateway.")
    return str(addr)


def validate_user(text: str, cfg: Config) -> str:
    text = text.strip()
    if not text:
        raise ValueError("Please enter a user name.")
    if not USER_RE.match(text):
        raise ValueError("Not a valid user name.")
    if text.lower() in (u.lower() for u in cfg.deny_users):
        raise ValueError("Login as that user is not allowed here.")
    return text


def connect_error(e: BaseException) -> str:
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "Connection timed out."
    if isinstance(e, ConnectionRefusedError):
        return "Connection refused (is SSH running on that host?)."
    win = getattr(e, "winerror", None)
    if win in (10051, 10065):
        return "No route to host."
    if win == 10060:
        return "Connection timed out."
    if win == 10061:
        return "Connection refused (is SSH running on that host?)."
    if isinstance(e, paramiko.SSHException):
        return f"SSH negotiation failed: {e}"
    return f"Cannot connect: {e.__class__.__name__}"


class CallSession:
    def __init__(self, cfg: Config, link: Link, known: hostkeys.KnownHosts, call_id: int) -> None:
        self.cfg = cfg
        self.link = link
        self.known = known
        self.log = logging.LoggerAdapter(logging.getLogger("gateway.call"), {"call": call_id})
        self.screen = Screen(link, cfg.esc_timeout, cfg.minitel_charset)
        self.transport: paramiko.Transport | None = None

    # -- the call ----------------------------------------------------------

    def run(self) -> None:
        started = time.monotonic()
        try:
            if self.cfg.minitel_teleinfo:
                self.screen.enter_teleinfo()
            self._login_and_shell()
        except LinkClosed:
            self.log.info("caller hung up")
        except PromptTimeout:
            self.log.info("login timed out")
            self._say_quietly("\n\nTimed out. Goodbye.\n")
        except Hangup as e:
            self.log.info("ending call: %s", e)
            self._say_quietly(f"\n{e}\n")
        except Exception:
            self.log.exception("unexpected error")
            self._say_quietly("\n\nInternal gateway error. Goodbye.\n")
        finally:
            self._close_transport()
            if self.cfg.minitel_restore and not self.link.closed:
                try:
                    self.screen.leave_teleinfo()
                    time.sleep(0.3)
                except LinkClosed:
                    pass
            self.link.close()
            self.log.info(
                "call over after %.0f s (%d bytes in, %d out)",
                time.monotonic() - started,
                self.link.bytes_in,
                self.link.bytes_out,
            )

    def _say_quietly(self, text: str) -> None:
        try:
            self.screen.write(text)
        except LinkClosed:
            pass

    def _header(self) -> None:
        s = self.screen
        s.clear()
        title = self.cfg.title
        s.write(f"{title}\n{'=' * len(title)}\n\n")

    def _login_and_shell(self) -> None:
        cfg = self.cfg
        s = self.screen
        deadline = time.monotonic() + cfg.login_timeout
        failures = 0
        self._header()
        while failures < cfg.max_attempts:
            prompt = dict(timeout=cfg.prompt_timeout, deadline=deadline)
            address = self._ask("Remote IP: ", lambda t: validate_address(t, cfg), max_len=45, allowed=IP_CHARS, **prompt)
            user = self._ask("Username: ", lambda t: validate_user(t, cfg), max_len=33, **prompt)
            password = s.read_line("Password: ", secret=True, max_len=128, **prompt)
            s.write("\nConnecting...\n")
            self.log.info("login attempt: %s@%s:%d", user, address, cfg.ssh_port)
            try:
                self._connect(address)
                ok = self._authenticate(user, password, deadline)
            except LoginFailed as e:
                failures += 1
                self.log.info("attempt failed: %s", e)
                s.write(f"{e}\n\n")
                self._close_transport()
                continue
            finally:
                password = None  # noqa: F841 -- drop the reference now
            if ok:
                self.log.info("authenticated %s@%s", user, address)
                s.write("\nConnected.\n\n")
                self._shell(address)
                return
            failures = cfg.max_attempts
        raise Hangup("Too many failed attempts. Goodbye.")

    def _ask(self, label: str, check, **kw) -> str:
        while True:
            text = self.screen.read_line(label, **kw)
            try:
                return check(text)
            except ValueError as e:
                self.screen.write(f"  {e}\n")

    # -- SSH ---------------------------------------------------------------

    def _connect(self, address: str) -> None:
        cfg = self.cfg
        port = cfg.ssh_port
        hid = hostkeys.host_id(address, port)
        try:
            sock = socket.create_connection((address, port), timeout=cfg.connect_timeout)
        except OSError as e:
            raise LoginFailed(connect_error(e)) from None
        try:
            t = paramiko.Transport(sock)
            t.banner_timeout = cfg.connect_timeout
            t.handshake_timeout = cfg.connect_timeout
            t.auth_timeout = cfg.auth_timeout
            # As OpenSSH does: ask for the key types already on file for this
            # host first, so a known host is checked against the key we have.
            known = self.known.known_types(hid)
            if known:
                opts = t.get_security_options()
                ordered = [k for k in opts.key_types if k in known or (k.startswith("rsa-sha2") and "ssh-rsa" in known)]
                opts.key_types = tuple(ordered + [k for k in opts.key_types if k not in ordered])
            t.start_client(timeout=cfg.connect_timeout)
        except (paramiko.SSHException, OSError, EOFError) as e:
            sock.close()
            raise LoginFailed(connect_error(e)) from None
        self.transport = t
        key = t.get_remote_server_key()
        self._verify_host_key(hid, address, key)

    def _verify_host_key(self, hid: str, address: str, key: paramiko.PKey) -> None:
        s = self.screen
        fp = hostkeys.fingerprint(key)
        label = hostkeys.key_label(key)
        state = self.known.check(hid, key)
        if state == hostkeys.KnownHosts.KNOWN:
            self.log.info("host key %s %s matches known_hosts", label, fp)
            return
        if state == hostkeys.KnownHosts.CHANGED:
            self.log.warning("HOST KEY MISMATCH for %s: offered %s %s; refusing", hid, label, fp)
            s.write(
                "\n@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
                "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
                "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
                "IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!\n"
                f"The {label} key sent by the remote host is\n{fp}.\n"
                "The gateway administrator must update its known_hosts file.\n"
            )
            raise LoginFailed("Host key verification failed.")
        # Unknown: ask, as ssh does.
        self.log.info("unknown host key for %s: %s %s; asking the caller", hid, label, fp)
        s.write(
            f"The authenticity of host '{address} ({address})' can't be established.\n"
            f"{label} key fingerprint is {fp}.\n"
        )
        others = [n for n in self.known.other_names(key) if n != hid]
        if others:
            s.write("This host key is known by the following other names/addresses:\n")
            for n in others[:5]:
                s.write(f"    {self.known.path.name}: {n}\n")
        else:
            s.write("This key is not known by any other names.\n")
        question = "Are you sure you want to continue connecting (yes/no/once/[fingerprint])? "
        while True:
            answer = s.read_line(question, max_len=64, timeout=self.cfg.prompt_timeout).strip()
            lower = answer.lower()
            if lower == "yes" or answer == fp or "SHA256:" + answer == fp:
                self.known.add(hid, key)
                self.log.info("caller accepted host key for %s; saved", hid)
                s.write(f"Warning: Permanently added '{hid}' ({label}) to the list of known hosts.\n")
                return
            if lower == "once":
                self.log.info("caller accepted host key for %s for this call only", hid)
                return
            if lower == "no":
                self.log.info("caller refused host key for %s", hid)
                raise LoginFailed("Host key verification failed.")
            if answer.startswith("SHA256:"):
                s.write("Warning: the fingerprint you specified does not match.\n")
                question = "Please type 'yes', 'no', 'once' or the fingerprint: "
                continue
            question = "Please type 'yes', 'no', 'once' or the fingerprint: "

    def _authenticate(self, user: str, password: str, deadline: float) -> bool:
        """True once authenticated. Wrong passwords re-ask the password on
        the same connection, as ssh does; each counts as a failed attempt."""
        t = self.transport
        assert t is not None
        tries = 0
        while True:
            try:
                self._auth_once(t, user, password)
                return True
            except paramiko.AuthenticationException as e:
                if isinstance(e, paramiko.BadAuthenticationType):
                    raise LoginFailed(
                        "The server does not accept passwords (it allows: " + ", ".join(e.allowed_types) + ")."
                    ) from None
                tries += 1
                self.log.info("authentication failed for %s (%d)", user, tries)
                if tries >= self.cfg.max_attempts or not t.is_active():
                    raise LoginFailed("Permission denied.") from None
                self.screen.write("Permission denied, please try again.\n")
                password = self.screen.read_line(
                    "Password: ", secret=True, max_len=128, timeout=self.cfg.prompt_timeout, deadline=deadline
                )
            except (paramiko.SSHException, OSError, EOFError) as e:
                raise LoginFailed(f"Connection lost during login: {e.__class__.__name__}.") from None
            finally:
                pass

    @staticmethod
    def _auth_once(t: paramiko.Transport, user: str, password: str) -> None:
        try:
            t.auth_password(user, password, fallback=False)
        except paramiko.BadAuthenticationType as e:
            if "keyboard-interactive" not in e.allowed_types:
                raise

            def answer(title, instructions, prompts):
                return [password if not echo else "" for (_, echo) in prompts]

            t.auth_interactive(user, answer)

    def _close_transport(self) -> None:
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
            self.transport = None

    def _probe_term(self) -> str:
        """The first of the configured TERMs the remote host has a terminfo
        entry for. A fixed command from the config, never caller input."""
        cfg = self.cfg
        if not cfg.probe_term or len(cfg.terms) == 1:
            return cfg.terms[0]
        names = " ".join(cfg.terms)  # validated against TERM_NAME
        script = (
            f"for t in {names}; do "
            'f=$(printf %s "$t" | cut -c1); '
            'for d in "$HOME/.terminfo" /etc/terminfo /lib/terminfo /usr/share/terminfo /usr/lib/terminfo; do '
            '[ -e "$d/$f/$t" ] && { echo "$t"; exit 0; }; '
            'h=$(printf %x "\'$f"); [ -e "$d/$h/$t" ] && { echo "$t"; exit 0; }; '
            "done; "
            'infocmp "$t" >/dev/null 2>&1 && { echo "$t"; exit 0; }; '
            "done; exit 1"
        )
        try:
            ch = self.transport.open_session(timeout=10)
            ch.settimeout(10)
            ch.exec_command("sh -c " + shlex.quote(script))
            out = b""
            while True:
                data = ch.recv(256)
                if not data:
                    break
                out += data
            ch.close()
            found = out.decode("ascii", "replace").strip().splitlines()
            if found and found[0] in cfg.terms:
                return found[0]
        except Exception as e:  # probing is best effort
            self.log.info("TERM probe failed (%s); using %s", e.__class__.__name__, cfg.terms[-1])
        return cfg.terms[-1]

    def _shell(self, address: str) -> None:
        cfg = self.cfg
        t = self.transport
        assert t is not None
        if cfg.keepalive:
            t.set_keepalive(cfg.keepalive)
        term = self._probe_term()
        self.log.info("TERM=%s", term)
        chan = t.open_session(window_size=cfg.window_size, timeout=15)
        chan.get_pty(term=term, width=cfg.cols, height=cfg.rows)
        for k, v in cfg.env.items():
            try:
                chan.set_environment_variable(k, v)
            except paramiko.SSHException:
                self.log.info("server refused environment variable %s", k)
        chan.invoke_shell()

        stop = threading.Event()
        interrupt = threading.Event()
        last_activity = [time.monotonic()]
        flt = OutputFilter()

        def output_pump() -> None:
            chan.settimeout(0.3)
            try:
                while not stop.is_set():
                    if interrupt.is_set():
                        # Ctrl-C: drop the output that was already waiting
                        # to be shown, as a tty does on an interrupt. What the
                        # remote sends from now on (the new prompt) is kept.
                        interrupt.clear()
                        while chan.recv_ready():
                            chan.recv(65536)
                        flt.reset()
                        self.link.send(b"\x1b[m")
                    try:
                        data = chan.recv(512)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    out = flt.feed(data)
                    if out:
                        # Abandoned between escape sequences if Ctrl-C comes.
                        self.link.send(out, abort=interrupt.is_set)
            except (LinkClosed, OSError, EOFError):
                pass
            finally:
                stop.set()

        pump = threading.Thread(target=output_pump, name="ssh-output", daemon=True)
        pump.start()
        keys = KeyDecoder(cfg.esc_timeout)
        keymap = KeyMap(cfg.keys)
        reason = "the remote shell exited"
        try:
            while not stop.is_set():
                data = self.link.recv(0.2)
                tokens = keys.feed(data) + keys.flush()
                if tokens:
                    last_activity[0] = time.monotonic()
                out = b"".join(keymap.translate(tok) for tok in tokens)
                if out:
                    if cfg.flush_on_interrupt and b"\x03" in out:
                        interrupt.set()
                    chan.sendall(out)
                if cfg.idle_timeout and time.monotonic() - last_activity[0] > cfg.idle_timeout:
                    reason = "idle timeout"
                    self.screen.write("\n\nIdle too long; disconnecting.\n")
                    break
        except LinkClosed:
            reason = "caller hung up"
            raise
        except (OSError, EOFError, paramiko.SSHException) as e:
            reason = f"SSH error: {e.__class__.__name__}"
        finally:
            stop.set()
            pump.join(timeout=5)
            status = chan.recv_exit_status() if chan.exit_status_ready() else None
            chan.close()
            self.log.info("shell ended: %s (exit status %s)", reason, status)
        self.screen.write(f"\x1b[m\nConnection to {address} closed.\n")
