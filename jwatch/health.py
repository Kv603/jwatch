"""Per-switch poll outcomes and last good measurements for Slack summaries."""

import logging
import re
from collections import Counter
from datetime import UTC, datetime

from filelock import FileLock

from .slack import slack
from .storage import read_json, save_json

log = logging.getLogger("monitor")
OPER = {
    "1": "up",
    "2": "down",
    "3": "testing",
    "4": "unknown",
    "5": "dormant",
    "6": "not present",
    "7": "lower layer down",
}
ACCESS = re.compile(r"(?:m?ge|xe|et)-0/0/\d+")


def _timestamp(when):
    return datetime.fromtimestamp(when, UTC).strftime("%Y-%m-%d %H:%M UTC")


def _duration(seconds):
    hours, remainder = divmod(max(0, int(seconds)), 3600)
    return f"{hours}h {remainder // 60}m"


def _measure(state, sample, now):
    """Optional tables can fail independently. Keep a timestamp with each good value."""
    readings = state.setdefault("readings", {})
    counts = Counter(
        OPER.get(port.get("oper"), "unknown")
        for name, port in sample.ports.items()
        if ACCESS.fullmatch(name)
    )
    readings["ports"] = [dict(counts), now]
    if sample.poe:
        readings["powered"] = [sum(value == 3 for value in sample.poe.values()), now]
    if sample.budget:
        readings["budget"] = [sum(sample.budget.values()), now]
    if sample.consumption:
        readings["consumption"] = [sum(sample.consumption.values()), now]
    if sample.budget:
        budget = sum(sample.budget.values())
        if not budget:
            readings.pop("percent", None)
        elif sample.budget.keys() == sample.consumption.keys():
            readings["percent"] = [100 * sum(sample.consumption.values()) / budget, now]


def _summary(switch, state, now):
    old = state.get("outage")
    lines = [f"{switch} · Switch status · {_timestamp(now)}"]
    if old:
        lines.append(f"{old} for {_duration(now - state['since'])}")
        if "last_success" in state:
            lines.append(f"Last successful poll · {_timestamp(state['last_success'])}")
    readings = state.get("readings", {})

    def field(key, render):
        if key not in readings:
            return "unavailable"
        value, at = readings[key]
        suffix = f" (last known {_timestamp(at)})" if old or at != now else ""
        return render(value) + suffix

    def ports(counts):
        return " · ".join(
            [
                f"{sum(counts.values())} total",
                *(
                    f"{counts.get(label, 0)} {label}"
                    for label in OPER.values()
                    if label in counts or label in ("up", "down")
                ),
            ]
        )

    lines.append("Access ports · " + field("ports", ports))
    lines.append("PoE · " + field("powered", lambda n: f"{n} powered ports"))
    used = field("consumption", lambda n: f"{n} W")
    budget = field("budget", lambda n: f"{n} W")
    percent = field("percent", lambda n: f"{round(n, 1):g}%")
    lines.append(f"Power · {used} of {budget} · {percent}")
    return "\n".join(lines)


def report_poll(cfg, started, *, sample=None, failure=None):
    """Count only switch polls. Never treat notification or disk failures as outages."""
    switch = cfg["switch_name"]
    path = cfg["state_dir"] / f"{switch}_health.json"
    transition = None
    with FileLock(str(path.with_suffix(".lock")), timeout=10):
        state = read_json(path)
        if state.get("checked_at", 0) > started:
            return
        state["checked_at"] = started
        if failure:
            state["failures"] = state.get("failures", 0) + 1
            state.setdefault("since", started)
            state["cause"] = failure
            if not state.get("outage") and state["failures"] >= cfg.get("failure_threshold", 2):
                state["outage"] = failure
                transition = f"{failure} after {state['failures']} consecutive failed polls"
        else:
            if state.pop("outage", None):
                transition = f"Polling recovered after {_duration(started - state['since'])}"
            state.pop("since", None)
            state.pop("cause", None)
            state.update(failures=0, last_success=started)
            _measure(state, sample, started)
        save_json(path, state)

    if transition:
        log.info("Switch=%s %s", switch, transition)
        slack(
            cfg,
            f"{switch} · {transition}",
            kind="outage" if failure else "recovery",
            status=transition,
            source="poll",
        )
    elif cfg.get("slack_token") and (not failure or state.get("outage")):
        slack(cfg, _summary(switch, state, started), kind="summary", source="poll")
