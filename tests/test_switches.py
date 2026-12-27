"""Two switches sharing port names and one state directory."""

import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import monitor
from jwatch.config import load_config
from jwatch.poll import Sample

PORT = "ge-0/0/7"


class SwitchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = self.root / "switches.yml"
        self.enterContext(
            patch.dict(os.environ, JWATCH_DATA=str(self.root), JWATCH_CONFIG=str(self.config))
        )
        self.switches = [
            {"host": "192.0.2.1", "switch_name": "east"},
            {"host": "192.0.2.2", "trap_source": "192.0.2.22", "flap_limit": 4},
        ]
        self.save()

    def save(self):
        self.config.write_text(
            yaml.safe_dump(
                {
                    "community": "test-only",
                    "switches": self.switches,
                    "poe_port_offset": -1,
                    "flap_limit": 3,
                }
            )
        )

    def test_inheritance_and_single_target(self):
        config = load_config()
        east, west = config["switches"]
        self.assertEqual([east["flap_limit"], west["flap_limit"]], [3, 4])
        self.assertEqual(west["community"], "test-only")
        self.assertEqual(west["switch_name"], "192.0.2.2")
        self.assertEqual(east["poe_port_offset"], -1)
        self.assertEqual(load_config(host="192.0.2.1")["switch_name"], "east")
        with self.assertRaises(ValueError):
            load_config(host="192.0.2.55")

    def test_reject_ambiguous_sources_and_overlapping_filenames(self):
        for key, value in [
            ("trap_source", "192.0.2.1"),
            ("switch_name", "east"),
            ("switch_name", "east_traps"),
            ("switch_name", "EAST_slack"),
        ]:
            with self.subTest(key=key, value=value):
                self.switches[1][key] = value
                self.save()
                with self.assertRaisesRegex(ValueError, "Duplicate|collision"):
                    load_config()
                self.switches[1].pop(key)

    def test_both_switches_keep_distinct_history(self):
        def poll(cfg):
            return Sample(
                {PORT: {"name": PORT, "oper": "1" if cfg["switch_name"] == "east" else "2"}},
                {},
                None,
                {},
                {},
            )

        with patch("monitor.poll_switch", side_effect=poll):
            self.assertEqual(monitor.main([]), 0)
        for switch, status in [("east", "UP"), ("192.0.2.2", "DOWN")]:
            state = json.loads((self.root / f"{switch}_traps.json").read_text())
            self.assertEqual(state["last_status"][PORT][0], status)

    def test_failed_peer_does_not_discard_healthy_poll(self):
        def poll(cfg):
            if cfg["switch_name"] == "east":
                raise TimeoutError()
            return Sample({PORT: {"name": PORT, "oper": "1"}}, {}, None, {}, {})

        with patch("monitor.poll_switch", side_effect=poll):
            self.assertEqual(monitor.main([]), 1)
        self.assertTrue((self.root / "192.0.2.2.json").exists())
        self.assertFalse((self.root / "east.json").exists())

    def test_trap_routed_by_transport_source(self):
        handler = runpy.run_path(str(Path(monitor.__file__).with_name("port-trap.py")))["main"]
        for sender, want in [("192.0.2.2", 1), ("192.0.2.22", 0)]:
            packet = (
                f"east\nUDP: [{sender}]:5524->[192.0.2.4]:16200\n"
                ".1.3.6.1.6.3.1.1.4.1.0 .1.3.6.1.6.3.1.1.5.3\n"
                ".1.3.6.1.2.1.31.1.1.1.1.12 ge-0/0/7"
            )
            with (
                patch.object(sys, "argv", ["port-trap.py"]),
                patch.object(sys, "stdin", io.StringIO(packet)),
            ):
                self.assertEqual(handler(), want)
        self.assertTrue((self.root / "192.0.2.2_traps.json").exists())
        self.assertFalse((self.root / "east_traps.json").exists())
