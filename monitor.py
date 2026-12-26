#!/usr/bin/env python3
"""Poll one switch once. The Compose scheduler invokes this program repeatedly."""

import argparse
import logging
import time

from jwatch.config import check_storage, configure_logging, load_config
from jwatch.events import record
from jwatch.poll import observations, poll_switch

log = logging.getLogger("monitor")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="override the switch in the configuration")
    parser.add_argument("--config")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--debug", "-d", action="store_true")
    args = parser.parse_args(argv)
    configure_logging(args.debug)
    target = args.host or "(configuration)"
    try:
        cfg = load_config(args.config, args.host)
        target = cfg["host"]
        check_storage(cfg)
        started = time.time()
        ports, poe, uptime = poll_switch(cfg)
        events = observations(ports, poe)
        if not poe:
            log.warning("No PoE status available on %s, PoE fallback unavailable", target)
        if args.verbose or args.debug:
            for event in events:
                log.info("%s observed %s", target, event)
        record(cfg, events, inventory=ports, started=started, uptime=uptime)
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
