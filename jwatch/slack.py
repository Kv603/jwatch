"""Serialize Slack decisions per switch, separately from the event history lock."""

import logging
import time

from filelock import FileLock

from .storage import read_json, save_json

log = logging.getLogger("notifications")
DAY = 86400


def slack(cfg, text, *, kind, port=None, **details):
    """Keep the last confirmed message. An ambiguous delivery must not cause a second post."""
    if not cfg.get("slack_token"):
        return
    switch = cfg["switch_name"]
    try:
        path = cfg["state_dir"] / f"{switch}_slack.json"
        with FileLock(str(path.with_suffix(".lock")), timeout=30):
            last = read_json(path)
            if last.get("switch") != switch or last.get("destination") != cfg["slack_channel"]:
                last = {}
            _deliver(cfg, path, last, text, kind, port, details)
    except Exception as exc:  # noqa: BLE001 - never log Slack payloads or block other destinations
        log.error("Slack delivery failed for %s: %s", switch, type(exc).__name__)


def _deliver(cfg, path, last, text, kind, port, details):
    from slack_sdk import WebClient
    from slack_sdk.errors import SlackApiError

    now = time.time()
    switch = cfg["switch_name"]
    # The initial trap can precede the inventory that resolves its numeric identifier.
    identities = {port}
    if details.get("if_index"):
        identities.add(f"ifIndex:{details['if_index']}")
    if details.get("poe_id"):
        identities.add(f"poe:{details['poe_id']}")
    same_port = port is not None and last.get("port") in identities
    if same_port and details.get("revision", 0) < last.get("revision", 0):
        log.info("Skipping stale Slack edit for %s %s", switch, port)
        return
    edit = same_port
    if kind == "summary":
        if last and now < last["next_summary"]:
            return
        edit = last.get("kind") == "summary"
    client = WebClient(token=cfg["slack_token"], timeout=5, retry_handlers=[])
    if edit:
        try:
            response = client.chat_update(
                channel=last["channel"], ts=last["ts"], text=text, mrkdwn=False
            )
        except SlackApiError as exc:
            if exc.response.get("error") != "message_not_found":
                raise
            edit = False
    if not edit:
        response = client.chat_postMessage(channel=cfg["slack_channel"], text=text, mrkdwn=False)
    if not response.get("ok"):
        raise ValueError("Slack did not confirm delivery")
    posted = last["posted_at"] if edit else now
    deadline = last["next_summary"] if edit else posted + DAY
    if kind == "summary" and edit:
        # Refresh once after missed intervals, staying on the original schedule.
        deadline += (1 + (now - deadline) // DAY) * DAY
    message = dict(
        switch=switch,
        destination=cfg["slack_channel"],
        channel=last["channel"] if edit else response["channel"],
        ts=last["ts"] if edit else response["ts"],
        kind=kind,
        port=port,
        text=text,
        posted_at=posted,
        updated_at=now,
        next_summary=deadline,
        **details,
    )
    try:
        save_json(path, message)
    except OSError as exc:
        log.error("Slack accepted a message for %s but its record was not saved: %s", switch, exc)
        return
    log.info(
        "Slack %s switch=%s kind=%s port=%s", "updated" if edit else "posted", switch, kind, port
    )
