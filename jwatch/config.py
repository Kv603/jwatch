import ipaddress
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
    if not isinstance(cfg, dict):
        raise TypeError(f"Expected a mapping in {path}")
    cfg["state_dir"] = Path(os.getenv("JWATCH_DATA", cfg.get("state_dir", "data")))
    _positive_integer(cfg, "check_interval_seconds", 60)
    if "switches" not in cfg:
        if host and host != cfg.get("host"):
            cfg["host"] = host
            cfg.pop("switch_name", None)
        return _switch(cfg)

    entries = cfg.pop("switches")
    if not isinstance(entries, list) or not entries:
        raise ValueError("switches must be a nonempty list")
    if {"host", "switch_name", "trap_source"} & cfg.keys():
        raise ValueError("Put host, switch_name and trap_source inside each switches entry")
    switches = []
    addresses, senders, files = set(), set(), set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise TypeError("Expected a mapping for each switch")
        if {"switches", "state_dir", "check_interval_seconds", "trap_community"} & entry.keys():
            raise ValueError("Set state_dir, check_interval_seconds and trap_community globally")
        switch = _switch({**cfg, **entry})
        address = str(ipaddress.IPv4Address(switch["host"]))
        sender = str(ipaddress.IPv4Address(switch.get("trap_source") or address))
        if address in addresses or sender in senders:
            raise ValueError(f"Duplicate switch host or trap source for {address}")
        addresses.add(address)
        senders.add(sender)
        name = switch["switch_name"].casefold()
        paths = {name + suffix for suffix in ("", "_traps", "_health", "_slack")}
        if paths & files:
            raise ValueError(f"State filename collision for {name}")
        files.update(paths)
        switches.append(switch)
    if host:
        for switch in switches:
            if host == switch["host"]:
                return switch
        raise ValueError(f"Unknown switch host {host}")
    return {**cfg, "switches": switches}


def _positive_integer(cfg, key, default, minimum=1):
    value = cfg.setdefault(key, default)
    if type(value) is not int or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}")


def _switch(cfg):
    if not isinstance(cfg.get("host"), str) or not cfg["host"]:
        raise ValueError("Missing switch host")
    name = cfg.get("switch_name") or cfg["host"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise ValueError("Set switch_name to a safe filename without spaces or slashes")
    cfg["switch_name"] = name
    _positive_integer(cfg, "flap_limit", 2, 0)
    _positive_integer(cfg, "failure_threshold", 2)
    if cfg.get("poe_port_offset") is not None and type(cfg["poe_port_offset"]) is not int:
        raise ValueError("poe_port_offset must be an integer or null")
    mapping = cfg.get("poe_port_map", {})
    if (
        not isinstance(mapping, dict)
        or not all(
            isinstance(k, str)
            and re.fullmatch(r"\d+\.\d+", k)
            and isinstance(v, str)
            and re.fullmatch(r"(?:m?ge|xe|et)-0/0/\d+", v)
            for k, v in mapping.items()
        )
        or len(set(mapping.values())) != len(mapping)
    ):
        raise ValueError('poe_port_map needs unique interfaces and quoted keys such as "1.8"')
    return cfg


def check_storage(cfg):
    directory = cfg["state_dir"]
    directory.mkdir(parents=True, exist_ok=True)
    if not os.access(directory, os.W_OK | os.X_OK):
        raise PermissionError(f"State directory is not writable: {directory}")
