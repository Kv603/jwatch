import unittest
from unittest.mock import patch

from jwatch.events import Event
from jwatch.notifications import notify


class NotificationTests(unittest.TestCase):
    @patch("jwatch.notifications.iotplotter")
    @patch("jwatch.notifications.mqtt")
    @patch("jwatch.notifications.slack")
    def test_destinations(self, slack, mqtt, iot):
        cfg = {
            "switch_name": "edge",
            "slack_token": "test",
            "mqtt_host": "broker",
            "iot_api_key": "key",
        }
        for event, measurement, series, value in [
            (Event("link", "ge-0/0/1", "DOWN"), "port_trap", "ge-0/0/1", -2),
            (Event("poe", "1.8", "fault"), "poe_port", "poe_edge_1_8", 4),
            (Event("budget", "1", "above"), "poe_budget", "poe_budget_edge_1", 1),
        ]:
            notify(cfg, event, "trap", "", 12, False)
            self.assertIn(event.status, slack.call_args.args[1])
            self.assertEqual(mqtt.call_args.args[1]["measurement"], measurement)
            self.assertEqual(iot.call_args.args[1][series][0]["value"], value)

    @patch("jwatch.notifications.mqtt")
    def test_slack_failure_does_not_block_mqtt(self, mqtt):
        cfg = {"switch_name": "edge", "slack_token": "never-log-this", "mqtt_host": "broker"}
        with self.assertLogs("notifications", "ERROR") as logs:
            notify(cfg, Event("link", "ge-0/0/1", "UP"), "poll", "", None, False)
        self.assertNotIn(cfg["slack_token"], str(logs.output))
        mqtt.assert_called_once()
