#!/usr/bin/env python3
"""Handle one SNMP notification supplied on stdin by snmptrapd."""

import argparse
import logging
import sys
import time

from jwatch.config import configure_logging, load_config
from jwatch.events import record
from jwatch.traps import check_source, parse_trap

log = logging.getLogger("trap")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    args = parser.parse_args()
    configure_logging()
    started = time.time()
    source = "(unknown)"
    try:
        cfg = load_config(args.config)
        source, uptime, event = parse_trap(sys.stdin.read())
        cfg = check_source(cfg, source)
        if event is None:
            log.info("Ignored unsupported trap from %s", source)
            return 0
        log.info("Received trap from %s switch=%s %s", source, cfg["switch_name"], event)
        record(cfg, [event], started=started, uptime=uptime)
        return 0
    except Exception as exc:  # noqa: BLE001 - report every handler failure to snmptrapd's stderr
        log.error("Trap handling failed for %s: %s: %s", source, type(exc).__name__, exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
