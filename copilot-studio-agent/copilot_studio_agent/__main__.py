from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

from .aw import AgentApi
from .collector import Collector
from .config import ConfigError, load_config
from .exporter import OtlpExporter
from .microsoft import MicrosoftClient
from .state import State

log = logging.getLogger("copilot_studio_agent")


def main() -> int:
    parser = argparse.ArgumentParser(prog="copilot-studio-agent")
    parser.add_argument("--config", default=None)
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except ConfigError as error:
        print(f"config error: {error}", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=config.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())

    state = State(":memory:" if config.dry_run else config.collector.state_file)
    exporter = (
        None
        if config.dry_run
        else OtlpExporter(
            config.trace_server,
            config.insightfinder.username,
            config.insightfinder.license_key,
        )
    )
    collector = Collector(
        config,
        MicrosoftClient(config.microsoft),
        AgentApi(config.insightfinder, config.microsoft.environment_id),
        exporter,
        state,
    )
    log.info("started, dry run: %s", config.dry_run)
    try:
        while True:
            healthy = collector.run_once()
            if args.once:
                return 0 if healthy else 1
            if stop.wait(config.collector.poll_interval_seconds):
                log.info("stopping")
                return 0
    finally:
        if exporter is not None:
            exporter.close()
        state.close()


if __name__ == "__main__":
    sys.exit(main())
