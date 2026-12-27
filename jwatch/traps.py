"""Read the numeric Net-SNMP traphandle format, including its transport header."""

import ipaddress
import logging
import re
import socket

from .events import Event
from .oids import IF_NAME, POE_CONSUMPTION, POE_DETECTION, POE_STATUS, UPTIME

log = logging.getLogger("trap")
TRAP_OID = "1.3.6.1.6.3.1.1.4.1.0"
IF_INDEX = "1.3.6.1.2.1.2.2.1.1"
LEGACY_POWER = "1.3.6.1.2.1.105.1.3.1.4"
LINK = {"1.3.6.1.6.3.1.1.5.3": "DOWN", "1.3.6.1.6.3.1.1.5.4": "UP"}
POE_TRAP = "1.3.6.1.2.1.105.0."


def check_source(cfg, source):
    if "switches" in cfg:
        for switch in cfg["switches"]:
            if source == (switch.get("trap_source") or switch["host"]):
                return switch
        raise ValueError(f"Unexpected trap source {source}")
    expected = cfg.get("trap_source") or cfg["host"]
    if source not in socket.gethostbyname_ex(expected)[2]:
        raise ValueError(f"Unexpected trap source {source}, expected {expected}")
    return cfg


def integer(value):
    match = re.search(r"\((\d+)\)", value)
    return int(match[1] if match else value)


def table_row(values, column, index_pattern):
    for key, value in values.items():
        index = key.removeprefix(column + ".")
        if index != key and re.fullmatch(index_pattern, index):
            return index, value
    return None, None


def parse_trap(payload):
    lines = payload.splitlines()
    if len(lines) < 3:
        raise ValueError("Truncated trap header")
    address = re.search(r"\[([0-9.]+)\]", lines[1])
    source = str(ipaddress.IPv4Address(address[1] if address else lines[0].strip()))
    values = {}
    for line in lines[2:]:
        match = re.fullmatch(r"\.?([\d.]+)\s+(?:=\s*)?(?:[\w-]+:\s*)?(.*)", line.strip())
        if match:
            values[match[1]] = match[2].strip().strip('"')
    oid = values.get(TRAP_OID, "").lstrip(".")
    uptime = integer(values[UPTIME]) if UPTIME in values else None
    event = None
    if oid in LINK:
        _, name = table_row(values, IF_NAME, r"\d+")
        _, index = table_row(values, IF_INDEX, r"\d+")
        if name:
            port = name.split(".")[0]
        elif index and index.isdigit():
            port = f"ifIndex:{index}"
        else:
            raise ValueError(f"Missing ifName and ifIndex in link trap from {source}")
        event = Event("link", port, LINK[oid])
    elif oid == POE_TRAP + "1":
        port, status = table_row(values, POE_DETECTION, r"\d+\.\d+")
        if not port or integer(status) not in POE_STATUS:
            raise ValueError(f"Invalid PoE detection status from {source}")
        event = Event("poe", port, POE_STATUS[integer(status)])
    elif oid in (POE_TRAP + "2", POE_TRAP + "3"):
        group, _ = table_row(values, POE_CONSUMPTION, r"\d+")
        if not group:
            group, _ = table_row(values, LEGACY_POWER, r"\d+")
        if not group:
            raise ValueError(f"Missing PoE group from {source}")
        event = Event("budget", group, "above" if oid.endswith(".2") else "cleared")
    elif not oid:
        raise ValueError(f"Missing numeric snmpTrapOID.0 from {source}")
    return source, uptime, event
