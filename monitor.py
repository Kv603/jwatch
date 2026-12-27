#!/usr/bin/env python3
"""Poll all configured switches once, or select a single target with --host."""

import argparse
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from jwatch.config import check_storage, configure_logging, load_config
from jwatch.events import record
from jwatch.health import report_poll
from jwatch.poll import observations, poll_switch

log = logging.getLogger("monitor")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="select a host, or override a single-switch configuration")
    parser.add_argument("--config")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--debug", "-d", action="store_true")
    args = parser.parse_args(argv)
    configure_logging(args.debug)
    try:
        cfg = load_config(args.config, args.host)
        check_storage(cfg)
    except Exception as exc:
        log.error("Poll failed during setup: %s", exc, exc_info=args.debug)
        return 1
    switches = cfg.get("switches", [cfg])
    if len(switches) == 1:
        return poll_one(switches[0], args)
    with ThreadPoolExecutor(max_workers=min(16, len(switches))) as workers:
        return max(workers.map(lambda switch: poll_one(switch, args), switches))


def poll_one(cfg, args):
    target = cfg["host"]
    try:
        if not cfg.get("username") and not cfg.get("community"):
            raise ValueError("Set a polling community in the configuration")
        if cfg.get("username") and not cfg.get("password"):
            raise ValueError("Set a polling password in the configuration")
        started = time.time()
        try:
            sample = poll_switch(cfg)
            events = observations(sample.ports, sample.poe)
        except Exception as exc:
            failure = (
                "Switch unreachable"
                if isinstance(exc, (TimeoutError, ConnectionError))
                else "Polling failed"
            )
            report_poll(cfg, started, failure=failure)
            raise
        ports, poe, uptime = sample.ports, sample.poe, sample.uptime
        if not poe:
            log.warning("No PoE status available on %s, PoE fallback unavailable", target)
        if poe and (not sample.budget or sample.budget.keys() != sample.consumption.keys()):
            log.warning("Incomplete PoE power readings on %s", target)
        if args.verbose or args.debug:
            for event in events:
                log.info("%s observed %s", target, event)
        record(cfg, events, inventory=ports, started=started, uptime=uptime)
        report_poll(cfg, started, sample=sample)
        log.info(
            "Poll succeeded switch=%s host=%s interfaces=%d poe_ports=%d",
            cfg["switch_name"],
            target,
            len(ports),
            len(poe),
        )
        return 0
    except Exception as exc:
        log.error(
            "Poll failed for %s: %s: %s", target, type(exc).__name__, exc, exc_info=args.debug
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
