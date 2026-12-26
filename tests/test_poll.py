"""Exercise real SNMPv2c queries over loopback, without a physical switch."""

import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import yaml
from lxml import etree
from pyasn1.codec.ber import decoder, encoder
from pysnmp.proto.api import v2c as snmp

import monitor
from jwatch import poll, runner
from jwatch.oids import POE_DETECTION, UPTIME

ROOT = Path(__file__).resolve().parents[1]


class SNMPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        request, _ = decoder.decode(data, asn1Spec=snmp.Message())
        pdu = snmp.apiMessage.get_pdu(request)
        response = snmp.apiMessage.get_response(request)
        query = str(snmp.apiPDU.get_varbinds(pdu)[0][0])
        table = self.server.table
        if pdu.tagSet == snmp.GetRequestPDU.tagSet:
            values = [(query, table[query])]
        else:
            values = [(k, v) for k, v in table.items() if k.startswith(query + ".")]
            values.append(("1.3.6.1.4.1.1", snmp.Integer(0)))
        snmp.apiPDU.set_varbinds(snmp.apiMessage.get_pdu(response), values)
        sock.sendto(encoder.encode(response), self.client_address)


@contextmanager
def snmp_server():
    with socketserver.UDPServer(("127.0.0.1", 0), SNMPHandler) as server:
        server.table = {
            UPTIME: snmp.TimeTicks(12345),
            poll.COLUMNS["name"] + ".12": snmp.OctetString("ge-0/0/1"),
            poll.COLUMNS["alias"] + ".12": snmp.OctetString("Office"),
            poll.COLUMNS["oper"] + ".12": snmp.Integer(1),
            poll.COLUMNS["admin"] + ".12": snmp.Integer(1),
            poll.COLUMNS["last_change"] + ".12": snmp.TimeTicks(100),
            POE_DETECTION + ".1.8": snmp.Integer(3),
        }
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class PollTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "config.yaml"
        self.cfg = {
            "switch_name": "test",
            "host": "127.0.0.1",
            "community": "local-test",
            "state_dir": str(self.root / "shared state"),
        }
        self.env = {
            **os.environ,
            "JWATCH_CONFIG": str(self.config),
            "JWATCH_DATA": self.cfg["state_dir"],
        }

    def command(self, script="monitor.py", payload=""):
        self.config.write_text(yaml.safe_dump(self.cfg))
        return subprocess.run(
            [sys.executable, str(ROOT / script)],
            check=False,
            env=self.env,
            input=payload,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_real_snmp_and_restarted_processes(self):
        with snmp_server() as server:
            self.cfg["snmp_port"] = server.server_address[1]
            first = self.command()
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn("Poll succeeded", first.stderr)
            self.assertNotIn("Alert switch=", first.stderr)
            folder = Path(self.cfg["state_dir"])
            ports = json.loads((folder / "test.json").read_text())
            self.assertEqual(ports["ge-0/0/1"]["alias"], "Office")
            self.assertEqual(ports["ge-0/0/1"]["index"], "12")
            server.table[poll.COLUMNS["oper"] + ".12"] = snmp.Integer(2)
            server.table[POE_DETECTION + ".1.8"] = snmp.Integer(4)
            second = self.command()
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("type=link port=ge-0/0/1 status=DOWN", second.stderr)
            self.assertIn("type=poe port=1.8 status=fault", second.stderr)
            duplicate = self.command(
                "port-trap.py",
                (
                    "localhost\nUDP: [127.0.0.1]:40101->[127.0.0.1]:16200\n"
                    ".1.3.6.1.6.3.1.1.4.1.0 .1.3.6.1.6.3.1.1.5.3\n"
                    ".1.3.6.1.2.1.2.2.1.1.12 12\n"
                ),
            )
            self.assertEqual(duplicate.returncode, 0, duplicate.stderr)
            self.assertIn("Duplicate trap", duplicate.stderr)
            self.assertNotIn("Alert switch=", duplicate.stderr)

    def test_empty_result_fails_on_stderr(self):
        with snmp_server() as server:
            self.cfg["snmp_port"] = server.server_address[1]
            del server.table[poll.COLUMNS["oper"] + ".12"]
            result = self.command()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Poll failed", result.stderr)
            self.assertIn("No usable", result.stderr)
            self.assertFalse(list(Path(self.cfg["state_dir"]).glob("*.json")))

    def test_missing_poe_table_still_saves_links(self):
        with snmp_server() as server:
            self.cfg["snmp_port"] = server.server_address[1]
            del server.table[POE_DETECTION + ".1.8"]
            result = self.command()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PoE fallback unavailable", result.stderr)
            self.assertTrue((Path(self.cfg["state_dir"]) / "test.json").is_file())

    def test_trap_failure_and_wrong_source_on_stderr(self):
        packet = (
            "localhost\nUDP: [127.0.0.1]:40101->[127.0.0.1]:16200\n"
            ".1.3.6.1.6.3.1.1.4.1.0 .1.3.6.1.6.3.1.1.5.4\n"
            ".1.3.6.1.2.1.2.2.1.1.12 12\n"
        )
        denied = self.command(
            "port-trap.py", packet.replace("[127.0.0.1]:40101", "[192.0.2.34]:40101")
        )
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("Unexpected trap source", denied.stderr)
        folder = Path(self.cfg["state_dir"])
        folder.mkdir()
        (folder / "test_traps.json").write_text("{")
        broken = self.command("port-trap.py", packet)
        self.assertNotEqual(broken.returncode, 0)
        self.assertIn("Cannot read JSON", broken.stderr)
        self.assertIn("test_traps.json", broken.stderr)
        self.assertNotIn("Alert switch=", broken.stderr)

    def test_poll_errors_and_no_writes(self):
        self.config.write_text(yaml.safe_dump(self.cfg))
        with (
            patch.dict(os.environ, self.env),
            patch("monitor.poll_switch", side_effect=TimeoutError("unreachable")),
            self.assertLogs("monitor", "ERROR") as logs,
        ):
            self.assertEqual(monitor.main([]), 1)
        self.assertIn("unreachable", str(logs.output))
        self.assertFalse(list(Path(self.cfg["state_dir"]).glob("*.json")))

    def test_poll_write_error_on_stderr(self):
        with snmp_server() as server:
            self.cfg["snmp_port"] = server.server_address[1]
            (Path(self.cfg["state_dir"]) / "test.json").mkdir(parents=True)
            result = self.command()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Cannot write JSON", result.stderr)
            self.assertIn("test.json", result.stderr)
            self.assertNotIn("Poll succeeded", result.stderr)

    def test_scheduler_retries_after_failure(self):
        with (
            patch.object(runner, "load_config", return_value={"check_interval_seconds": 23}),
            patch.object(
                runner.subprocess,
                "run",
                side_effect=[
                    subprocess.CompletedProcess([], 1),
                    subprocess.CompletedProcess([], 0),
                ],
            ) as run,
            patch.object(runner.time, "sleep", side_effect=[None, SystemExit()]) as sleep,
            self.assertLogs("jwatch", "ERROR"),
            self.assertRaises(SystemExit),
        ):
            runner.schedule()
        self.assertEqual(run.call_count, 2)
        self.assertEqual(sleep.call_args.args, (23,))

    def test_pyez_data_and_unknown_link(self):
        xml = etree.fromstring("""<interface-information>
          <physical-interface><name>xe-0/1/0</name><snmp-index>550</snmp-index>
          <oper-status>up</oper-status><description>Lab</description></physical-interface>
          <physical-interface><name>ge-0/0/3</name><oper-status>unknown</oper-status></physical-interface>
        </interface-information>""")
        ports = poll.pyez_inventory(xml)
        poe = poll.pyez_poe("pethPsePortDetectionStatus.2.4 = deliveringPower(3)")
        self.assertEqual(poe, {"2.4": 3})
        self.assertEqual(ports["xe-0/1/0"]["index"], "550")
        self.assertEqual(len(poll.observations(ports, poe)), 2)

    def test_trap_community_must_be_one_token(self):
        self.assertIn("log,execute test-key", runner.trap_config("test-key"))
        for bad in ("", None, "foo\nbar", "a b", "a#"):
            with self.assertRaises(ValueError):
                runner.trap_config(bad)
