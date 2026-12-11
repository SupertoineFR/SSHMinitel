"""python -m minitel_gateway [--config gateway.toml] [--check]"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
from pathlib import Path

from . import __version__
from .config import load
from .server import serve


class CallFilter(logging.Filter):
    """Gives every record a `call` field, so the format can show it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "call"):
            record.call = "-"
        return True


def main(argv: list[str] | None = None) -> int:
    default = Path(__file__).resolve().parents[2] / "config" / "gateway.toml"
    ap = argparse.ArgumentParser(prog="minitel_gateway", description="Minitel-to-Linux SSH dial-in gateway")
    ap.add_argument("--config", type=Path, default=default, help=f"configuration file (default {default})")
    ap.add_argument("--check", action="store_true", help="load the configuration, print it and exit")
    args = ap.parse_args(argv)

    try:
        cfg = load(args.config)
    except (ValueError, OSError) as e:
        print(f"configuration error in {args.config}: {e}", file=sys.stderr)
        return 2

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [call %(call)s] %(name)s: %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if cfg.log_file:
        cfg.log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(cfg.log_file, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
        )
    root = logging.getLogger()
    root.setLevel(cfg.log_level)
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(CallFilter())
        root.addHandler(h)
    # paramiko's own DEBUG log can include authentication details; keep it quiet.
    logging.getLogger("paramiko").setLevel(logging.WARNING)

    if args.check:
        for k, v in vars(cfg).items():
            print(f"{k} = {v!r}")
        return 0

    logging.getLogger("gateway").info("minitel_gateway %s starting, config %s", __version__, args.config)
    try:
        serve(cfg)
    except KeyboardInterrupt:
        pass
    except OSError as e:
        logging.getLogger("gateway").error("cannot listen: %s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
