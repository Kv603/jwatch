import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from jwatch.events import Event, record, save_json
from jwatch.traps import parse_trap

PORT = "ge-0/0/1"
DOWN = Event("link", PORT, "DOWN")
UP = Event("link", PORT, "UP")
POE = Event("poe", "1.8", "fault")


def packet(oid, *varbinds):
    return "\n".join(
        [
            "edge",
            "UDP: [192.0.2.1]:5524->[192.0.2.2]:16200",
            ".1.3.6.1.2.1.1.3.0 12345",
            f".1.3.6.1.6.3.1.1.4.1.0 {oid}",
            *varbinds,
        ]
    )


class EventTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg = {"switch_name": "edge", "state_dir": self.root, "flap_limit": 2}
        self.history = self.root / "edge_traps.json"
        self.inventory = self.root / "edge.json"
        self.ports = {PORT: {"alias": "Office", "name": PORT, "index": "12", "oper": "1"}}
        self.send = patch("jwatch.events.notify").start()
        self.addCleanup(patch.stopall)

    def poll(self, *events, **kwargs):
        record(self.cfg, events, inventory=self.ports, **kwargs)

    def trap(self, event, **kwargs):
        record(self.cfg, [event], **kwargs)

    def test_baseline_poll_first_and_trap_first(self):
        self.poll(UP)
        self.assertFalse(self.send.called)
        self.poll(DOWN)
        self.trap(DOWN)
        self.assertEqual(self.send.call_count, 1)
        self.trap(UP)
        self.poll(UP)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("Office", str(self.send.call_args))

    def test_trap_before_inventory_and_concurrent_duplicates(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.trap, [DOWN] * 6))
        self.poll(DOWN)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(json.loads(self.history.read_text())["counts"][PORT], 1)

    def test_stale_poll_and_trap(self):
        self.poll(UP, started=1000, uptime=10000)
        self.trap(DOWN, started=1002, uptime=10200)
        self.poll(UP, started=1001, uptime=10100)
        self.trap(UP, started=1003, uptime=10150)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(json.loads(self.history.read_text())["last_status"][PORT][0], "DOWN")

    def test_initial_index_only_trap_and_recovery_by_poll(self):
        self.trap(Event("link", "ifIndex:12", "DOWN"))
        self.poll(UP)
        self.trap(UP)
        self.assertEqual(self.send.call_count, 2)
        state = json.loads(self.history.read_text())
        self.assertNotIn("ifIndex:12", state["last_status"])
        self.assertEqual(state["counts"][PORT], 2)

    def test_simultaneous_poll_and_trap(self):
        self.poll(UP)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(action, DOWN) for action in (self.poll, self.trap)]
            for result in results:
                result.result()
        self.send.assert_called_once()
        self.assertEqual(json.loads(self.history.read_text())["last_status"][PORT][0], "DOWN")

    def test_poe_does_not_count_as_link_flap(self):
        self.poll(UP, Event("poe", "1.8", "deliveringPower"))
        self.trap(POE)
        self.poll(UP, POE)
        self.assertEqual(self.send.call_count, 1)
        state = json.loads(self.history.read_text())
        self.assertFalse(state["counts"])
        self.assertEqual(state["last_status"][PORT][0], "UP")

    def test_poe_description_uses_exact_interface_not_position(self):
        self.cfg["poe_port_offset"] = -1
        self.poll(UP)
        self.trap(Event("poe", "1.2", "fault"))
        self.assertEqual(self.send.call_args.args[3], "Office")
        self.trap(POE)
        self.assertEqual(self.send.call_args.args[3], "")
        self.cfg["poe_port_map"] = {"1.8": PORT}
        self.trap(Event("poe", "1.8", "deliveringPower"))
        self.assertEqual(self.send.call_args.args[3], "Office")

    def test_unverified_poe_number_does_not_borrow_alias(self):
        self.poll(UP)
        self.trap(Event("poe", "1.2", "fault"))
        self.assertEqual(self.send.call_args.args[3], "")

    def test_poe_searching_other_fault_round_trip_is_silent(self):
        searching = Event("poe", "1.8", "searching")
        other_fault = Event("poe", "1.8", "otherFault")
        self.poll(searching, started=100)
        self.trap(other_fault, started=110)
        self.assertEqual(
            json.loads(self.history.read_text())["last_status"]["poe:1.8"], ["otherFault", 110]
        )
        self.poll(searching, started=120)
        self.trap(searching, started=121)
        self.send.assert_not_called()
        self.assertEqual(
            json.loads(self.history.read_text())["last_status"]["poe:1.8"], ["searching", 120]
        )

    def test_other_poe_transitions_still_alert(self):
        power = Event("poe", "1.8", "deliveringPower")
        other_fault = Event("poe", "1.8", "otherFault")
        searching = Event("poe", "1.8", "searching")
        self.poll(power)
        self.trap(other_fault)
        self.trap(searching)
        self.poll(other_fault)
        self.trap(POE)
        self.poll(searching)
        self.trap(power)
        self.assertEqual(
            [call.args[1] for call in self.send.call_args_list],
            [other_fault, POE, searching, power],
        )

    def test_flap_limit_and_recovery(self):
        self.poll(UP)
        for event in (DOWN, UP, DOWN, UP):
            self.trap(event)
        self.assertEqual(self.send.call_count, 3)
        state = json.loads(self.history.read_text())
        self.assertEqual(state["last_status"][PORT][0], "UP")
        state["hour"] = "previous"
        save_json(self.history, state)
        self.trap(DOWN)
        self.assertEqual(self.send.call_count, 4)

    def test_failed_replacement_preserves_old_state(self):
        self.poll(UP)
        old = self.history.read_bytes()
        with (
            patch("os.replace", side_effect=OSError("disk full")),
            self.assertRaisesRegex(OSError, "edge_traps.json.*disk full"),
        ):
            self.trap(DOWN)
        self.assertEqual(self.history.read_bytes(), old)
        self.assertFalse(self.send.called)
        self.poll(DOWN)
        self.send.assert_called_once()

    def test_broken_json_is_not_silently_reset(self):
        self.history.write_text("{")
        with self.assertRaisesRegex(ValueError, "edge_traps.json"):
            self.trap(DOWN)
        self.assertEqual(self.history.read_text(), "{")
        self.assertFalse(self.send.called)


class TrapTests(unittest.TestCase):
    def test_numeric_link(self):
        payload = packet(".1.3.6.1.6.3.1.1.5.4", '.1.3.6.1.2.1.31.1.1.1.1.12 STRING: "ge-0/0/1.0"')
        source, uptime, event = parse_trap(payload)
        self.assertEqual((source, uptime, event), ("192.0.2.1", 12345, UP))

    def test_index_only(self):
        payload = packet(".1.3.6.1.6.3.1.1.5.3", ".1.3.6.1.2.1.2.2.1.1.12 12")
        self.assertEqual(parse_trap(payload)[2], Event("link", "ifIndex:12", "DOWN"))

    def test_ignore_unrelated_oid_even_with_ifname(self):
        payload = packet(".1.3.6.1.6.3.1.1.5.40", '.1.3.6.1.2.1.31.1.1.1.1.12 "ge-0/0/1"')
        self.assertIsNone(parse_trap(payload)[2])

    def test_poe_and_group_threshold_without_ifname(self):
        payload = packet(".1.3.6.1.2.1.105.0.1", ".1.3.6.1.2.1.105.1.1.1.6.1.8 INTEGER: fault(4)")
        self.assertEqual(parse_trap(payload)[2], POE)
        for number, status in [(2, "above"), (3, "cleared")]:
            payload = packet(f".1.3.6.1.2.1.105.0.{number}", ".1.3.6.1.2.1.105.1.3.1.4.1 35")
            self.assertEqual(parse_trap(payload)[2], Event("budget", "1", status))

    def test_standard_power_consumption_oid(self):
        payload = packet(".1.3.6.1.2.1.105.0.2", ".1.3.6.1.2.1.105.1.3.1.1.4.1 Gauge32: 148")
        self.assertEqual(parse_trap(payload)[2], Event("budget", "1", "above"))
