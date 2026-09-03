"""Standalone scheduler process.

    python -m backend.app.services.scheduler_runner

Run exactly one of these when the API runs with more than one worker, and keep
ENABLE_SCHEDULER=false on the API processes. (The SQLite lock in
services/scheduler.py protects you either way.)
"""

from __future__ import annotations

import signal
import sys
import threading

from backend.app.core.config import get_settings
from backend.app.core.database import init_db
from backend.app.core.logging import configure_logging, get_logger
from backend.app.services.scheduler import get_scheduler

logger = get_logger(__name__)


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    init_db()

    if not settings.enable_scheduler:
        logger.error("ENABLE_SCHEDULER is false; set it to true to run the scheduler process")
        return 2

    scheduler = get_scheduler()
    status = scheduler.start()
    if not status["running"]:
        logger.error("scheduler did not start", extra={"reason": status["reason"]})
        return 1

    stop = threading.Event()

    def _handle(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)
    logger.info("scheduler process ready", extra={"jobs": [job["id"] for job in status["jobs"]]})
    stop.wait()
    scheduler.shutdown()
    logger.info("scheduler process stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
