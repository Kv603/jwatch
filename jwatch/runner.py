"""Foreground container processes for the poller and the Net-SNMP receiver."""

import logging
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .config import check_storage, configure_logging, load_config

log = logging.getLogger("jwatch")
ROOT = Path(__file__).resolve().parent.parent


def log_startup():
    """Report the container identity and mount metadata before reading any configuration."""
    if os.name == "posix":
        log.info("Startup effective uid=%d gid=%d", os.geteuid(), os.getegid())
    for label, path in (
        ("config", Path(os.getenv("JWATCH_CONFIG", "config.yaml"))),
        ("data", Path(os.getenv("JWATCH_DATA", "data"))),
    ):
        try:
            info = path.stat()
        except OSError as exc:
            log.warning("Startup %s path=%s stat failed: %s", label, path, exc)
            continue
        log.info(
            "Startup %s path=%s uid=%d gid=%d mode=%04o (%s)",
            label,
            path,
            info.st_uid,
            info.st_gid,
            stat.S_IMODE(info.st_mode),
            stat.filemode(info.st_mode),
        )


def schedule():
    while True:
        interval = 60
        try:
            interval = load_config()["check_interval_seconds"]
            # Inherit stdout and stderr. Isolate each poll and never overlap runs.
            result = subprocess.run([sys.executable, str(ROOT / "monitor.py")], check=False)
            if result.returncode:
                log.error(
                    "Poll exited with status %d, retrying in %ds", result.returncode, interval
                )
        except (OSError, ValueError, TypeError) as exc:
            log.error("Poll failed to start: %s, retrying in %ds", exc, interval)
        time.sleep(interval)


def trap_config(community):
    if not isinstance(community, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,32}", community):
        raise ValueError("Set trap_community to 1-32 letters, digits, dots, underscores or hyphens")
    template = (ROOT / "snmptrapd.conf").read_text(encoding="utf-8")
    return template.replace("@TRAP_COMMUNITY@", community)


def listen():
    cfg = load_config()
    check_storage(cfg)
    config = trap_config(cfg.get("trap_community"))
    # The container's /tmp is a tmpfs. Do not expose the community in argv.
    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".conf") as f:
        f.write(config)
    log.info("Starting snmptrapd on UDP 16200, state directory %s", cfg["state_dir"])
    os.execlp(
        "snmptrapd",
        "snmptrapd",
        "-f",
        "-Le",
        "-C",
        "-c",
        f.name,
        "-n",
        "-On",
        "-Oe",
        "-Ot",
        "udp:16200",
    )


if __name__ == "__main__":
    configure_logging()
    log_startup()
    if sys.argv[1:] == ["poll"]:
        schedule()
    elif sys.argv[1:] == ["listen"]:
        try:
            listen()
        except (OSError, ValueError, TypeError) as exc:
            log.error("Listener startup failed: %s", exc)
            raise SystemExit(1)
    else:
        raise SystemExit("Usage: python -m jwatch.runner {listen|poll}")
