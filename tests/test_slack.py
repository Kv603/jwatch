"""Exercise delivery and persistent message identity without a Slack workspace."""

import argparse
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from slack_sdk.errors import SlackApiError

import monitor
from jwatch.events import Event, record
from jwatch.poll import Sample

PORT = "ge-0/0/7"
UP = Event("link", PORT, "UP")
DOWN = Event("link", PORT, "DOWN")
POWER = Event("poe", "1.8", "deliveringPower")
FAULT = Event("poe", "1.8", "fault")


class SlackCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = {
            "host": "192.0.2.1",
            "switch_name": "east",
            "state_dir": self.root,
            "slack_channel": "C01",
            "slack_token": "fake-token",
            "poe_port_offset": -1,
            "flap_limit": 2,
        }
        self.inventory = {PORT: {"name": PORT, "alias": "Lobby camera", "index": "42", "oper": "1"}}
        self.saved = self.root / "east_slack.json"
        self.clock = self.enterContext(patch("time.time", return_value=1704067200))
        self.client = self.enterContext(patch("slack_sdk.WebClient")).return_value
        self.client.chat_postMessage.side_effect = [
            {"ok": True, "channel": "C01", "ts": f"1704067200.00000{n}"} for n in range(1, 10)
        ]
        self.client.chat_update.return_value = {
            "ok": True,
            "channel": "C01",
            "ts": "1704067200.000001",
        }

    def trap(self, event, cfg=None):
        record(cfg or self.cfg, [event])

    def saved_message(self):
        self.assertTrue(self.saved.is_file())
        return json.loads(self.saved.read_text())


class PortMessages(SlackCase):
    def test_first_inventory_resolves_numeric_trap_to_same_port(self):
        self.trap(Event("link", "ifIndex:42", "DOWN"))
        record(self.cfg, [UP, POWER], inventory=self.inventory)
        self.assertEqual(self.client.chat_postMessage.call_count, 1)
        self.assertEqual(self.saved_message()["port"], PORT)
        self.assertIn("Lobby camera", self.saved_message()["text"])

    def test_unmapped_poe_never_overwrites_named_port(self):
        self.cfg.pop("poe_port_offset")
        record(self.cfg, [UP, POWER], inventory=self.inventory)
        self.trap(DOWN)
        self.trap(FAULT)
        self.assertEqual(self.client.chat_postMessage.call_count, 2)
        self.assertIn("1.8", self.saved_message()["text"])
        self.assertNotIn("Lobby camera", self.saved_message()["text"])

    def test_slack_write_failure_logs_filename_and_preserves_prior_json(self):
        self.trap(DOWN)
        before = self.saved_message()
        replace = os.replace

        def reject_slack(src, dst):
            if dst == self.saved:
                raise OSError("disk full")
            replace(src, dst)

        with (
            patch("os.replace", side_effect=reject_slack),
            self.assertLogs("notifications", "ERROR") as logs,
        ):
            self.trap(UP)
        self.assertIn("east_slack.json", str(logs.output))
        self.assertIn("disk full", str(logs.output))
        self.assertEqual(self.saved_message(), before)

    def test_deleted_slack_message_posts_replacement(self):
        self.trap(DOWN)
        self.client.chat_update.side_effect = SlackApiError(
            "missing", response={"ok": False, "error": "message_not_found"}
        )
        self.trap(UP)
        self.assertEqual(self.saved_message()["ts"], "1704067200.000002")

    def test_interleaved_switches_edit_correct_message(self):
        record(self.cfg, [UP, POWER], inventory=self.inventory)
        self.trap(DOWN)
        self.trap(DOWN, {**self.cfg, "host": "192.0.2.2", "switch_name": "west"})
        self.clock.return_value += 60
        self.trap(FAULT)
        self.assertEqual(self.client.chat_postMessage.call_count, 2)
        update = self.client.chat_update.call_args.kwargs
        self.assertEqual((update["channel"], update["ts"]), ("C01", "1704067200.000001"))
        for fragment in ("east", PORT, "Lobby camera", "DOWN", "fault"):
            self.assertIn(fragment, update["text"])
        self.assertNotIn(self.cfg["host"], update["text"])
        data = self.saved_message()
        self.assertEqual(
            (data["ts"], data["text"], data["port"]), (update["ts"], update["text"], PORT)
        )
        self.assertEqual(data["posted_at"], 1704067200)
        self.assertEqual(data["updated_at"], 1704067260)
        self.assertNotIn(self.cfg["slack_token"], self.saved.read_text())
        self.assertEqual(
            json.loads((self.root / "west_slack.json").read_text())["ts"], "1704067200.000002"
        )

    def test_other_port_and_changed_channel_start_new_posts(self):
        self.trap(DOWN)
        self.trap(Event("link", "ge-0/0/8", "UP"))
        self.trap(UP)
        self.assertEqual(self.saved_message()["ts"], "1704067200.000003")
        self.cfg["slack_channel"] = "C99"
        self.client.chat_postMessage.side_effect = [
            {"ok": True, "channel": "C99", "ts": "5.123000"}
        ]
        self.trap(DOWN)
        self.assertEqual(self.saved_message()["channel"], "C99")
        self.client.chat_update.assert_not_called()

    def test_flap_edits_and_silent_pairs(self):
        record(self.cfg, [UP, POWER], inventory=self.inventory)
        for event in [DOWN, UP, DOWN]:
            self.trap(event)
        self.assertEqual(self.client.chat_update.call_count, 2)
        self.assertIn("FLAPPING", self.saved_message()["text"])
        self.trap(Event("poe", "1.8", "searching"))
        self.assertIn("FLAPPING", self.saved_message()["text"])
        self.trap(Event("poe", "1.8", "otherFault"))
        self.trap(Event("poe", "1.8", "searching"))
        self.assertEqual(self.client.chat_update.call_count, 3)
        self.assertEqual(self.client.chat_postMessage.call_count, 1)

    def test_parallel_changes_for_same_port_post_once(self):
        record(self.cfg, [UP, POWER], inventory=self.inventory)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(self.trap, [DOWN, FAULT]))
        self.assertEqual(self.client.chat_postMessage.call_count, 1)
        self.assertEqual(self.client.chat_update.call_count, 1)
        for state in ("DOWN", "fault"):
            self.assertIn(state, self.saved_message()["text"])

    def test_failed_edit_preserves_record_and_does_not_retry_as_post(self):
        self.trap(DOWN)
        before = self.saved_message()
        self.client.chat_update.side_effect = TimeoutError("fake-token")
        with self.assertLogs(level="ERROR") as logs:
            self.trap(UP)
        self.assertNotIn("fake-token", str(logs.output))
        self.assertEqual(self.saved_message(), before)
        self.assertEqual(self.client.chat_postMessage.call_count, 1)


class PollMessages(SlackCase):
    def setUp(self):
        super().setUp()
        self.cfg["community"] = "test"
        self.sample = Sample(
            {
                **self.inventory,
                "ge-0/0/9": {"oper": "2"},
                "mge-0/0/10": {"oper": "4"},
                "xe-0/1/0": {"oper": "1"},
                "ge-0/0/7.0": {"oper": "1"},
            },
            {"1.8": 3, "1.10": 2},
            None,
            {"1": 370},
            {"1": 148},
        )

    def poll(self, result=None, advance=0):
        self.clock.return_value += advance
        failed = isinstance(result, Exception)
        with patch(
            "monitor.poll_switch",
            side_effect=result if failed else None,
            return_value=result or self.sample,
        ):
            code = monitor.poll_one(self.cfg, argparse.Namespace(debug=False, verbose=False))
        self.assertEqual(code, int(failed))

    def test_summary_first_poll_and_daily_refresh(self):
        self.poll()
        first = self.saved_message()
        self.assertEqual(first["kind"], "summary")
        for fragment in (
            "3 total",
            "1 up",
            "1 down",
            "1 unknown",
            "1 powered",
            "148 W",
            "370 W",
            "40%",
        ):
            self.assertIn(fragment, first["text"])
        self.poll(advance=86399)
        self.client.chat_update.assert_not_called()
        self.poll(advance=1)
        self.poll(advance=10)
        self.assertEqual(self.client.chat_update.call_count, 1)
        self.assertEqual(self.saved_message()["ts"], first["ts"])
        self.poll(advance=3 * 86400)
        self.poll(advance=60)
        self.assertEqual(self.client.chat_update.call_count, 2)
        self.assertEqual(self.client.chat_postMessage.call_count, 1)
        self.assertEqual(self.saved_message()["next_summary"], 1704067200 + 5 * 86400)

    def test_port_edits_do_not_delay_summary(self):
        self.poll()
        self.clock.return_value += 100
        self.trap(DOWN)
        self.clock.return_value += 200
        self.trap(UP)
        self.poll(advance=86400 - 201)
        self.assertEqual(self.client.chat_postMessage.call_count, 2)
        self.poll(advance=1)
        self.assertEqual(self.client.chat_postMessage.call_count, 3)
        self.assertEqual(self.saved_message()["kind"], "summary")

    def test_missing_values_keep_per_reading_times(self):
        self.poll()
        self.poll(self.sample._replace(poe={}, consumption={}, budget={}), advance=86400)
        text = self.saved_message()["text"]
        for fragment in ("2024-01-01", "last known", "148 W", "40%", "1 powered"):
            self.assertIn(fragment, text)
        self.poll(self.sample._replace(consumption={"1": 0}), advance=86400)
        text = self.saved_message()["text"]
        self.assertIn("0 W", text)
        self.assertIn("0%", text)
        self.assertNotIn("last known", text)
        self.poll(self.sample._replace(budget={"1": 0}), advance=86400)
        self.assertNotIn("%", self.saved_message()["text"])

    def test_zero_budget_with_missing_consumption_never_shows_old_percent(self):
        self.poll()
        self.poll(self.sample._replace(budget={"1": 0}, consumption={}), 86400)
        text = self.saved_message()["text"]
        self.assertIn("148 W", text)
        self.assertIn("last known", text)
        self.assertNotIn("%", text)

    def test_cache_survives_failed_summary_and_retries_on_next_poll(self):
        self.poll()
        before = self.saved_message()
        self.client.chat_update.side_effect = TimeoutError()
        with self.assertLogs("notifications", "ERROR"):
            self.poll(advance=86400)
        self.assertEqual(self.saved_message(), before)
        self.client.chat_update.side_effect = None
        self.poll(advance=60)
        self.assertEqual(self.client.chat_update.call_count, 2)
        self.assertEqual(self.saved_message()["next_summary"], 1704067200 + 2 * 86400)

    def test_disk_errors_do_not_increment_outage_counter(self):
        self.poll()
        before = self.saved_message()
        with (
            patch("monitor.record", side_effect=OSError("disk full")),
            patch("monitor.poll_switch", return_value=self.sample),
            self.assertLogs("monitor", "ERROR"),
        ):
            for _ in range(2):
                self.assertEqual(
                    monitor.poll_one(self.cfg, argparse.Namespace(debug=False, verbose=False)), 1
                )
        self.assertEqual(self.saved_message(), before)
        self.assertEqual(json.loads((self.root / "east_health.json").read_text())["failures"], 0)

    def test_never_observed_is_not_zero(self):
        self.poll(self.sample._replace(poe={}, budget={}, consumption={}))
        text = self.saved_message()["text"].lower()
        self.assertIn("unavailable", text)
        self.assertNotIn("0 w", text)
        self.assertNotIn("0 powered", text)

    def test_unreachable_persists_until_first_success(self):
        self.poll()
        self.poll(TimeoutError(), 60)
        self.assertEqual(self.client.chat_postMessage.call_count, 1)
        self.poll(TimeoutError(), 60)
        self.assertIn("Switch unreachable", self.saved_message()["text"])
        self.poll(TimeoutError(), 60)
        self.assertEqual(self.client.chat_postMessage.call_count, 2)
        self.poll(TimeoutError(), 86400)
        text = self.saved_message()["text"]
        for fragment in ("24h", "last known", "148 W", "2024-01-01"):
            self.assertIn(fragment, text)
        self.poll(advance=60)
        self.poll(advance=60)
        self.assertEqual(self.client.chat_postMessage.call_count, 4)
        self.assertIn("recover", self.saved_message()["text"].lower())

    def test_explicit_poll_rejection_and_custom_threshold(self):
        self.cfg["failure_threshold"] = 1
        self.poll(ValueError("no usable interface data"))
        self.assertIn("Polling failed", self.saved_message()["text"])
        self.assertNotIn("unreachable", self.saved_message()["text"])
        self.poll(advance=60)
        self.assertIn("recover", self.saved_message()["text"].lower())

    def test_success_resets_counter_and_no_optional_data_is_not_an_outage(self):
        self.poll()
        self.poll(TimeoutError(), 60)
        self.poll(self.sample._replace(poe={}, consumption={}), 60)
        self.poll(TimeoutError(), 60)
        self.assertEqual(self.client.chat_postMessage.call_count, 1)
        health = json.loads((self.root / "east_health.json").read_text())
        self.assertEqual(health["failures"], 1)
        self.assertEqual(health["last_success"], 1704067320)
