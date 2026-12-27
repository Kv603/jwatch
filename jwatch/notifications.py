"""Optional destinations. A failed destination must not prevent the others."""

import json
import logging
import time

from .oids import POE_STATUS
from .slack import slack

log = logging.getLogger("notifications")


def mqtt(cfg, data):
    import paho.mqtt.client as paho

    client = paho.Client(paho.CallbackAPIVersion.VERSION2)
    client.connect_timeout = 5
    client.connect(cfg["mqtt_host"], int(cfg.get("mqtt_port", 1883)))
    client.loop_start()
    try:
        result = client.publish(cfg.get("mqtt_topic", "network/switches/ports"), json.dumps(data))
        result.wait_for_publish(timeout=5)
        if not result.is_published():
            raise TimeoutError("MQTT publish timed out")
    finally:
        client.disconnect()
        client.loop_stop()


def iotplotter(cfg, data):
    import requests

    response = requests.post(
        f"https://iotplotter.com/api/v2/feed/{cfg['iot_feed_id']}",
        headers={"api-key": cfg["iot_api_key"]},
        json={"data": data},
        timeout=5,
    )
    response.raise_for_status()


def notify(cfg, event, source, alias, duration, flapping, *, context=None):
    switch = cfg["switch_name"]
    port = event.port
    now = int(time.time())
    label = port + (f" ({alias})" if alias else "")
    if event.kind == "link":
        measurement = "port_trap"
        series = port
        up = event.status == "UP"
        fields = {"oper": int(up), "alias": alias}
        value = 0 if up else (-3 if flapping else -2)
        title = f"Link {label}"
    elif event.kind == "poe":
        measurement = "poe_port"
        series = f"poe_{switch}_{port}".replace(".", "_")
        value = next(n for n, name in POE_STATUS.items() if name == event.status)
        fields = {"detection": value, "state": event.status}
        group, number = port.split(".")
        title = f"PoE group {group}, port {number}"
    else:
        measurement = "poe_budget"
        series = f"poe_budget_{switch}_{port}".replace(".", "_")
        value = int(event.status == "above")
        fields = {"above_threshold": value}
        title = f"PoE power threshold group {port}"

    tags = {"port": port, "switch": switch, "status": "flapping" if flapping else "normal"}
    payload = {"time": now, "measurement": measurement, "tags": tags, "fields": fields}
    message = f"{switch} · {title} · {event.status} ({source})"
    if context:
        name = context["port"]
        if name.startswith("poe:"):
            name = f"PoE port {event.port}"
        if alias:
            name += f" ({alias})"
        states = [f"Link {context['link']}"] if context["link"] else []
        if context["poe"]:
            states.append(f"PoE {context['poe']}")
        message = " · ".join([switch, name, *states]) + f" ({source})"
    if duration is not None:
        message += f" · previous state lasted {duration}s"
    link_flapping = flapping or bool(context and context.get("link_muted"))
    if link_flapping:
        message += " · FLAPPING, link alerts muted until next hour"
    if cfg.get("slack_token"):
        slack(
            cfg,
            message,
            kind=event.kind,
            source=source,
            status=event.status,
            description=alias,
            flapping=link_flapping,
            **(context or {}),
        )
    for key, send, body in (
        ("mqtt_host", mqtt, payload),
        ("iot_api_key", iotplotter, {series: [{"value": value, "at": now}]}),
    ):
        if cfg.get(key):
            try:
                send(cfg, body)
            except Exception as exc:  # noqa: BLE001 - isolate independent notification clients
                # Do not log request bodies, API tokens or authentication headers.
                log.error(
                    "%s delivery failed for %s %s: %s",
                    send.__name__,
                    switch,
                    port,
                    type(exc).__name__,
                )
