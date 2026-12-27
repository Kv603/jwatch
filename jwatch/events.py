"""Shared state for trap and poll observations. Never hold a lock over network I/O."""

import logging
import time
from dataclasses import dataclass

from filelock import FileLock

from .config import check_storage
from .notifications import notify
from .storage import read_json, save_json

log = logging.getLogger("events")


@dataclass(frozen=True)
class Event:
    kind: str
    port: str
    status: str


def resolve_link(event, ports):
    # Older SNMP inventories used ifIndex keys. PyEZ used base interface names.
    if event.port.startswith("ifIndex:"):
        index = event.port.split(":")[1]
        for key, info in ports.items():
            if str(info.get("index") or key) == index and info.get("name"):
                return Event("link", info["name"], event.status)
    return event


def poe_interfaces(cfg, ports, statuses):
    """Match physical suffixes, never the position in a possibly sparse inventory."""
    overrides = cfg.get("poe_port_map", {})
    mapping = dict(overrides)
    offset = cfg.get("poe_port_offset")
    if offset is None:
        return mapping
    reserved = set(overrides.values())
    for key in statuses:
        if not key.startswith("poe:1."):
            continue
        row = key[4:]
        if row in overrides:
            continue
        number = int(row.split(".")[1]) + offset
        matches = ports.keys() & {f"{prefix}-0/0/{number}" for prefix in ("ge", "mge", "xe", "et")}
        if len(matches) == 1 and matches.isdisjoint(reserved):
            mapping[row] = matches.pop()
    return mapping


def transition(state, event, source, started, uptime, limit):
    """Return (duration, flapping) for a new alert, or None for a silent update."""
    key = event.port if event.kind == "link" else f"{event.kind}:{event.port}"
    last = state["last_status"]
    seen = state["seen"]
    previous = last.get(key)
    observed, ticks = seen.get(key, [0, None])
    # A slow poll may complete after a trap. A lesser uptime can also mean
    # a reboot or a counter wrap since the last sample.
    elapsed = started - observed
    if elapsed < 0 or (
        ticks is not None and uptime is not None and uptime < ticks and uptime > (elapsed + 2) * 100
    ):
        log.info("Skipped stale %s %s", source, event)
        return None
    seen[key] = [started, uptime]
    if previous and previous[0] == event.status:
        if source == "trap":
            log.info("Duplicate trap %s", event)
        return None
    last[key] = [event.status, started]
    if not previous and source == "poll":
        return None
    if (
        event.kind == "poe"
        and previous
        and {previous[0], event.status} == {"searching", "otherFault"}
    ):
        log.info("Suppressed PoE alert for %s: %s -> %s", event.port, previous[0], event.status)
        return None

    flapping = False
    if event.kind == "link" and limit:
        count = state["counts"].get(key, 0)
        if count > limit:
            log.info("Link alert muted until next hour: %s", event)
            return None
        state["counts"][key] = count + 1
        flapping = count == limit
    duration = None
    if previous and isinstance(previous[1], (float, int)):
        duration = max(0, int(started - previous[1]))
    return duration, flapping


def record(cfg, events, *, inventory=None, started=None, uptime=None):
    """Polls supply a complete inventory. Traps only update transition history."""
    check_storage(cfg)
    switch = cfg["switch_name"]
    root = cfg["state_dir"]
    history = root / f"{switch}_traps.json"
    snapshot = root / f"{switch}.json"
    source = "trap" if inventory is None else "poll"
    started = time.time() if started is None else started
    alerts = []
    with FileLock(str(root / f"{switch}.lock"), timeout=10):
        state = read_json(history)
        for key in ("counts", "last_status", "seen"):
            if not isinstance(state.setdefault(key, {}), dict):
                raise TypeError(f"Invalid {key} in {history}")
        hour = time.strftime("%Y-%m-%d-%H")
        if state.get("hour") != hour:
            state.update(hour=hour, counts={})

        ports = read_json(snapshot) if inventory is None else inventory
        by_name = {p.get("name", k): p for k, p in ports.items()}
        # A trap may have arrived with only an ifIndex before the initial poll.
        # Adopt that history once we can give the interface a name.
        if inventory is not None:
            for name, info in ports.items():
                key = f"ifIndex:{info.get('index')}"
                if key in state["last_status"]:
                    for field in ("seen", "last_status", "counts"):
                        if key in state[field]:
                            state[field].setdefault(name, state[field].pop(key))
        for event in events:
            if event.kind == "link":
                event = resolve_link(event, ports)
            decision = transition(state, event, source, started, uptime, cfg["flap_limit"])
            if decision:
                alerts.append((event, *decision))
        if inventory is not None:
            save_json(snapshot, inventory)
        if alerts:
            state["revision"] = state.get("revision", 0) + 1
        save_json(history, state)

    mapping = poe_interfaces(cfg, by_name, state["last_status"])
    reverse = {name: row for row, name in mapping.items()}
    for event, duration, flapping in alerts:
        interface = mapping.get(event.port) if event.kind == "poe" else event.port
        alias = by_name.get(interface, {}).get("alias", "")
        log.info(
            "Alert switch=%s source=%s type=%s port=%s status=%s%s",
            switch,
            source,
            event.kind,
            event.port,
            event.status,
            " flapping" if flapping else "",
        )
        context = {}
        if event.kind in ("link", "poe"):
            row = event.port if event.kind == "poe" else reverse.get(interface)
            context = {
                "port": interface or f"poe:{row}",
                "link": state["last_status"].get(interface, [None])[0],
                "poe": state["last_status"].get(f"poe:{row}", [None])[0],
                "poe_id": row,
                "if_index": by_name.get(interface, {}).get("index"),
                "link_muted": bool(
                    cfg["flap_limit"] and state["counts"].get(interface, 0) > cfg["flap_limit"]
                ),
                "revision": state["revision"],
            }
        notify(cfg, event, source, alias, duration, flapping, context=context)
