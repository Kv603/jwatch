import logging
import os
import re
import sys
from pathlib import Path

import yaml


def configure_logging(debug=False):
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # Library debug logs can include credentials and full request bodies.
    for name in ("paramiko", "ncclient", "urllib3", "slack_sdk", "filelock"):
        logging.getLogger(name).setLevel(logging.WARNING)


def load_config(path=None, host=None):
    path = Path(path or os.getenv("JWATCH_CONFIG", "config.yaml"))
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        # A YAML diagnostic can echo the offending line, including secrets.
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ValueError(f"Invalid YAML in {path}{where}") from None
    if not isinstance(cfg, dict) or not (host or cfg.get("host")):
        raise ValueError(f"Missing switch host in {path}")
    if host and host != cfg.get("host"):
        cfg["host"] = host
        cfg.pop("switch_name", None)
    name = cfg.get("switch_name") or cfg["host"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise ValueError("Set switch_name to a safe filename without spaces or slashes")
    cfg["switch_name"] = name
    cfg["state_dir"] = Path(os.getenv("JWATCH_DATA", cfg.get("state_dir", "data")))
    for key, default, minimum in [("check_interval_seconds", 60, 1), ("flap_limit", 2, 0)]:
        value = cfg.setdefault(key, default)
        if type(value) is not int or value < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}")
    return cfg


def check_storage(cfg):
    directory = cfg["state_dir"]
    directory.mkdir(parents=True, exist_ok=True)
    if not os.access(directory, os.W_OK | os.X_OK):
        raise PermissionError(f"State directory is not writable: {directory}")
