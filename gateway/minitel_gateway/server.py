"""The TCP service the softmodem puts each call through to."""

from __future__ import annotations

import itertools
import logging
import socket
import threading

from .config import Config
from .hostkeys import KnownHosts
from .link import Link, LinkClosed
from .session import CallSession

log = logging.getLogger("gateway")


def serve(cfg: Config, stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    known = KnownHosts(cfg.known_hosts)
    slots = threading.BoundedSemaphore(cfg.max_sessions)
    counter = itertools.count(1)
    srv = socket.create_server((cfg.listen_host, cfg.listen_port), reuse_port=False)
    srv.settimeout(0.5)
    log.info(
        "listening on %s:%d (parity %s, telnet %s, known_hosts %s)",
        cfg.listen_host,
        cfg.listen_port,
        cfg.parity,
        "on" if cfg.telnet else "off",
        cfg.known_hosts,
    )
    try:
        while not stop.is_set():
            try:
                conn, peer = srv.accept()
            except (socket.timeout, TimeoutError):
                continue
            call_id = next(counter)
            link = Link(conn, parity=cfg.parity, telnet=cfg.telnet, chars_per_second=cfg.chars_per_second)
            if not slots.acquire(blocking=False):
                log.warning("call %d from %s refused: %d sessions already", call_id, peer, cfg.max_sessions)
                try:
                    link.send("\r\nGateway busy, please call again later.\r\n")
                except LinkClosed:
                    pass
                link.close()
                continue
            log.info("call %d: connection from %s:%d", call_id, *peer[:2])

            def run(link=link, call_id=call_id) -> None:
                try:
                    CallSession(cfg, link, known, call_id).run()
                finally:
                    slots.release()

            threading.Thread(target=run, name=f"call-{call_id}", daemon=True).start()
    finally:
        srv.close()
        log.info("stopped listening")
