"""Configuration: gateway.toml, with defaults for everything."""

from __future__ import annotations

import ipaddress
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .keys import parse_key_spec

TERM_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


@dataclass
class Config:
    # [listen]
    listen_host: str = "127.0.0.1"
    listen_port: int = 2323
    max_sessions: int = 4
    # [line]
    parity: str = "even"
    telnet: bool = False
    chars_per_second: float = 105.0
    minitel_teleinfo: bool = True
    minitel_restore: bool = True
    minitel_charset: str = "us"
    # [login]
    title: str = "MINITEL LINUX GATEWAY"
    prompt_timeout: float = 90.0
    login_timeout: float = 300.0
    max_attempts: int = 3
    deny_users: list[str] = field(default_factory=lambda: ["root"])
    allowed_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = field(default_factory=list)
    ssh_port: int = 22
    # [ssh]
    connect_timeout: float = 15.0
    auth_timeout: float = 30.0
    known_hosts: Path = Path("known_hosts")
    terms: list[str] = field(default_factory=lambda: ["minitel2-80", "minitel1b-80", "vt100"])
    probe_term: bool = True
    cols: int = 80
    rows: int = 24
    env: dict[str, str] = field(default_factory=lambda: {"LC_ALL": "C"})
    keepalive: int = 30
    idle_timeout: float = 0.0
    window_size: int = 2048
    flush_on_interrupt: bool = True
    # [keys]
    keys: dict[bytes, bytes] = field(default_factory=dict)
    esc_timeout: float = 0.6
    # [log]
    log_file: Path | None = Path("logs/gateway.log")
    log_level: str = "INFO"


DEFAULT_KEYS = {
    "\\eOl": "^?",  # Correction -> DEL (the erase character)
    "\\eOM": "\\r",  # Envoi -> Enter
    "\\eOQ": "^U",  # Annulation -> kill line
    "\\eOS": "^L",  # RÃ©pÃ©tition -> redraw
}


def load(path: Path) -> Config:
    raw: dict = {}
    if path.exists():
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    base = path.parent
    c = Config()
    listen = raw.get("listen", {})
    c.listen_host = str(listen.get("host", c.listen_host))
    c.listen_port = int(listen.get("port", c.listen_port))
    c.max_sessions = int(listen.get("max_sessions", c.max_sessions))

    line = raw.get("line", {})
    c.parity = str(line.get("parity", c.parity))
    if c.parity not in ("even", "none"):
        raise ValueError("[line] parity is 'even' or 'none'")
    c.telnet = bool(line.get("telnet", c.telnet))
    c.chars_per_second = float(line.get("chars_per_second", c.chars_per_second))
    c.minitel_teleinfo = bool(line.get("minitel_teleinfo", c.minitel_teleinfo))
    c.minitel_restore = bool(line.get("minitel_restore", c.minitel_restore))
    c.minitel_charset = str(line.get("minitel_charset", c.minitel_charset))
    if c.minitel_charset not in ("us", "keep"):
        raise ValueError("[line] minitel_charset is 'us' or 'keep'")

    login = raw.get("login", {})
    c.title = str(login.get("title", c.title))
    c.prompt_timeout = float(login.get("prompt_timeout", c.prompt_timeout))
    c.login_timeout = float(login.get("login_timeout", c.login_timeout))
    c.max_attempts = max(1, int(login.get("max_attempts", c.max_attempts)))
    c.deny_users = [str(u) for u in login.get("deny_users", c.deny_users)]
    c.allowed_networks = [ipaddress.ip_network(n, strict=False) for n in login.get("allowed_networks", [])]
    c.ssh_port = int(login.get("ssh_port", c.ssh_port))

    ssh = raw.get("ssh", {})
    c.connect_timeout = float(ssh.get("connect_timeout", c.connect_timeout))
    c.auth_timeout = float(ssh.get("auth_timeout", c.auth_timeout))
    kh = Path(ssh.get("known_hosts", str(c.known_hosts)))
    c.known_hosts = kh if kh.is_absolute() else base / kh
    c.terms = [str(t) for t in ssh.get("terms", c.terms)]
    for t in c.terms:
        if not TERM_NAME.match(t):
            raise ValueError(f"[ssh] terms: {t!r} is not a terminal name")
    if not c.terms:
        raise ValueError("[ssh] terms must name at least one terminal type")
    c.probe_term = bool(ssh.get("probe_term", c.probe_term))
    c.cols = int(ssh.get("cols", c.cols))
    c.rows = int(ssh.get("rows", c.rows))
    c.env = {str(k): str(v) for k, v in ssh.get("env", c.env).items()}
    for k in c.env:
        if not ENV_NAME.match(k):
            raise ValueError(f"[ssh] env: {k!r} is not a variable name")
    c.keepalive = int(ssh.get("keepalive", c.keepalive))
    c.idle_timeout = float(ssh.get("idle_timeout", c.idle_timeout))
    c.window_size = max(1024, int(ssh.get("window_size", c.window_size)))
    c.flush_on_interrupt = bool(ssh.get("flush_on_interrupt", c.flush_on_interrupt))

    keys = raw.get("keys", {})
    c.esc_timeout = float(keys.get("esc_timeout", c.esc_timeout))
    mapping = dict(DEFAULT_KEYS)
    mapping.update({k: v for k, v in keys.get("map", {}).items()})
    c.keys = {parse_key_spec(k): parse_key_spec(v) for k, v in mapping.items()}

    log = raw.get("log", {})
    lf = log.get("file", str(c.log_file))
    if lf:
        p = Path(lf)
        c.log_file = p if p.is_absolute() else base / p
    else:
        c.log_file = None
    c.log_level = str(log.get("level", c.log_level)).upper()
    return c
