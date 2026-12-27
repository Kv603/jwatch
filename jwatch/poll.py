"""Collect one switch's interface and optional PoE tables."""

import asyncio
import logging
import re
from typing import NamedTuple

from .events import Event
from .oids import IF_NAME, POE_BUDGET, POE_CONSUMPTION, POE_DETECTION, POE_STATUS, UPTIME

log = logging.getLogger("monitor")
COLUMNS = {
    "name": IF_NAME,
    "alias": "1.3.6.1.2.1.31.1.1.1.18",
    "admin": "1.3.6.1.2.1.2.2.1.7",
    "oper": "1.3.6.1.2.1.2.2.1.8",
    "last_change": "1.3.6.1.2.1.2.2.1.9",
}


class Sample(NamedTuple):
    ports: dict
    poe: dict
    uptime: int | None
    budget: dict
    consumption: dict


def observations(ports, poe):
    statuses = {"1": "UP", "2": "DOWN"}
    events = [
        Event("link", name, statuses[info["oper"]])
        for name, info in ports.items()
        if info.get("oper") in statuses
    ]
    if not events:
        raise ValueError("No usable physical interface status returned")
    events.extend(Event("poe", port, POE_STATUS[code]) for port, code in poe.items())
    return events


def snmp_inventory(columns):
    ports = {}
    for index, name in columns["name"].items():
        if "/" not in name or "." in name:
            continue
        item = {key: values.get(index) for key, values in columns.items()}
        item["index"] = index
        item["alias"] = item.get("alias") or ""
        ports[name] = item
    return ports


def checked(reply):
    error, status, _, bindings = reply
    if error:
        from pysnmp.proto.errind import RequestTimedOut

        if isinstance(error, RequestTimedOut):
            raise TimeoutError(str(error))
        raise RuntimeError(str(error))
    if status:
        raise RuntimeError(status.prettyPrint())
    return bindings


async def poll_snmp(cfg):
    from pysnmp.hlapi.v3arch.asyncio import (
        CommunityData,
        ContextData,
        ObjectIdentity,
        ObjectType,
        SnmpEngine,
        UdpTransportTarget,
        bulk_walk_cmd,
        get_cmd,
    )

    if not cfg.get("community"):
        raise ValueError("Set a polling community in the configuration")
    target = await UdpTransportTarget.create(
        (cfg["host"], cfg.get("snmp_port", 161)), timeout=5, retries=1
    )
    engine = SnmpEngine()
    session = (engine, CommunityData(cfg["community"], mpModel=1), target, ContextData())

    async def walk(oid):
        result = {}
        async for reply in bulk_walk_cmd(
            *session,
            0,
            25,
            ObjectType(ObjectIdentity(oid)),
            lexicographicMode=False,
            lookupMib=False,
        ):
            for name, value in checked(reply):
                # Preserve both indexes of the POWER-ETHERNET-MIB table.
                index = str(name).removeprefix(oid + ".")
                result[index] = str(value).rstrip("\0")
        return result

    try:
        tick_reply = await get_cmd(*session, ObjectType(ObjectIdentity(UPTIME)), lookupMib=False)
        uptime = int(checked(tick_reply)[0][1])
        columns = {key: await walk(oid) for key, oid in COLUMNS.items()}

        async def optional(oid):
            try:
                return await walk(oid)
            except Exception as exc:  # noqa: BLE001 - optional tables fail independently
                log.warning("PoE query %s failed for %s: %s", oid, cfg["host"], exc)
                return {}

        poe = {
            k: int(v)
            for k, v in (await optional(POE_DETECTION)).items()
            if re.fullmatch(r"\d+\.\d+", k) and v.isdigit() and int(v) in POE_STATUS
        }

        async def watts(oid):
            rows = await optional(oid)
            return {k: int(v) for k, v in rows.items() if k.isdigit() and v.isdigit()}

        return Sample(
            snmp_inventory(columns),
            poe,
            uptime,
            await watts(POE_BUDGET),
            await watts(POE_CONSUMPTION),
        )
    finally:
        engine.close_dispatcher()


def pyez_inventory(xml):
    ports = {}
    codes = {
        "up": "1",
        "down": "2",
        "testing": "3",
        "unknown": "4",
        "dormant": "5",
        "notpresent": "6",
        "lowerlayerdown": "7",
    }
    for row in xml.findall(".//physical-interface"):
        name = (row.findtext("name") or "").strip()
        if not name.startswith(("ge-", "mge-", "xe-", "et-")):
            continue
        ports[name] = {
            "name": name,
            "alias": (row.findtext("description") or "").strip(),
            "index": (row.findtext("snmp-index") or "").strip(),
            "oper": codes.get((row.findtext("oper-status") or "").strip()),
            "admin": codes.get((row.findtext("admin-status") or "").strip()),
        }
    return ports


def pyez_poe(text):
    rows = {}
    for line in text.splitlines():
        match = re.search(
            r"(?:pethPsePortDetectionStatus|"
            + re.escape(POE_DETECTION)
            + r")\.(\d+\.\d+)\s*=\s*(?:INTEGER:\s*)?(\w+)",
            line,
        )
        if not match:
            continue
        for code, label in POE_STATUS.items():
            if match[2] in (str(code), label):
                rows[match[1]] = code
    return rows


def pyez_watts(text, oid, label):
    pattern = rf"(?:{label}|{re.escape(oid)})\.(\d+)\s*=\s*(?:\w+:\s*)?(\d+)\b"
    return {group: int(watts) for group, watts in re.findall(pattern, text)}


def poll_pyez(cfg):
    from jnpr.junos import Device

    with Device(
        host=cfg["host"],
        user=cfg["username"],
        passwd=cfg["password"],
        port=cfg.get("netconf_port", 22),
        gather_facts=False,
        hostkey_verify=cfg.get("hostkey_verify", True),
    ) as dev:
        ports = pyez_inventory(dev.rpc.get_interface_information(media=True))

        def optional(oid):
            try:
                reply = dev.rpc.cli(f"show snmp mib walk {oid}", format="text")
                return "".join(reply.itertext())
            except Exception as exc:  # noqa: BLE001 - optional tables fail independently
                log.warning("PoE query %s failed for %s: %s", oid, cfg["host"], exc)
                return ""

        return Sample(
            ports,
            pyez_poe(optional(POE_DETECTION)),
            None,
            pyez_watts(optional(POE_BUDGET), POE_BUDGET, "pethMainPsePower"),
            pyez_watts(optional(POE_CONSUMPTION), POE_CONSUMPTION, "pethMainPseConsumptionPower"),
        )


def poll_switch(cfg):
    if not cfg.get("username"):
        return asyncio.run(poll_snmp(cfg))
    from jnpr.junos.exception import (
        ConnectClosedError,
        ConnectRefusedError,
        ConnectTimeoutError,
        ConnectUnknownHostError,
        ProbeError,
        RpcTimeoutError,
    )

    try:
        return poll_pyez(cfg)
    except (
        ConnectTimeoutError,
        ConnectClosedError,
        ConnectRefusedError,
        ConnectUnknownHostError,
        RpcTimeoutError,
        ProbeError,
    ) as exc:
        raise ConnectionError(type(exc).__name__) from exc
