"""SSH host keys: the gateway's own known_hosts file, OpenSSH format.

Behaviour follows OpenSSH's StrictHostKeyChecking=ask:

* a key that matches the file: accepted;
* a host in the file with a *different* key: refused, always;
* a host not in the file: the fingerprint is shown and the caller is asked
  (yes / no / once / the fingerprint itself), as `ssh` asks in a console.
"""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
import threading
from pathlib import Path

import paramiko

KEY_LABELS = {
    "ssh-ed25519": "ED25519",
    "ssh-rsa": "RSA",
    "rsa-sha2-256": "RSA",
    "rsa-sha2-512": "RSA",
    "ecdsa-sha2-nistp256": "ECDSA",
    "ecdsa-sha2-nistp384": "ECDSA",
    "ecdsa-sha2-nistp521": "ECDSA",
    "ssh-dss": "DSA",
}


def fingerprint(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def key_label(key: paramiko.PKey) -> str:
    return KEY_LABELS.get(key.get_name(), key.get_name().upper())


def host_id(address: str, port: int) -> str:
    if port == 22:
        return address
    return f"[{address}]:{port}"


class KnownHosts:
    UNKNOWN, KNOWN, CHANGED = "unknown", "known", "changed"

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> paramiko.HostKeys:
        hk = paramiko.HostKeys()
        if self.path.exists():
            hk.load(str(self.path))
        return hk

    def known_types(self, host: str) -> list[str]:
        with self._lock:
            entry = self._load().lookup(host)
        return list(entry.keys()) if entry else []

    def check(self, host: str, key: paramiko.PKey) -> str:
        with self._lock:
            entry = self._load().lookup(host)
        if not entry:
            return self.UNKNOWN
        stored = entry.get(key.get_name())
        if stored is not None and stored == key:
            return self.KNOWN
        # The host is in the file but not with this key: a different key of
        # the same type, or only keys of other types. OpenSSH refuses both.
        return self.CHANGED

    def other_names(self, key: paramiko.PKey) -> list[str]:
        with self._lock:
            hk = self._load()
        names = []
        for name in hk.keys():
            try:
                if hk[name].get(key.get_name()) == key:
                    names.append(name)
            except KeyError:
                continue
        return names

    def add(self, host: str, key: paramiko.PKey) -> None:
        with self._lock:
            hk = self._load()
            hk.add(host, key.get_name(), key)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".known_hosts.")
            os.close(fd)
            try:
                hk.save(tmp)
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
