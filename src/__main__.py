from __future__ import annotations

import logging
import os
import signal
import sys
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from dotenv import load_dotenv

from src.sync import load_config_from_env, sync_once

logger = logging.getLogger("on-call-sync")

HEALTHCHECK_FILE = Path("/tmp/last_sync_ok")


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
    )
    # APScheduler logs every tick at INFO by default — bump it to WARNING.
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def run_sync_tick() -> None:
    cfg = load_config_from_env()
    try:
        sync_once(cfg)
    except Exception:
        logger.exception("sync tick failed")
        return
    HEALTHCHECK_FILE.touch()


def main() -> None:
    load_dotenv()
    setup_logging()

    interval_minutes = int(os.environ.get("SYNC_INTERVAL_MINUTES", "60"))
    logger.info("starting on-call-sync, interval=%d min", interval_minutes)

    run_sync_tick()

    scheduler = BlockingScheduler(timezone=os.environ.get("TZ", "Asia/Tbilisi"))
    scheduler.add_job(
        run_sync_tick,
        trigger="interval",
        minutes=interval_minutes,
        max_instances=1,
        coalesce=True,
        id="sync",
    )

    def shutdown(signum, _frame):
        logger.info("received signal %s, shutting down", signum)
        scheduler.shutdown(wait=False)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    scheduler.start()


if __name__ == "__main__":
    main()
