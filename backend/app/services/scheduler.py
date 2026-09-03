"""Background jobs: periodic Gmail/Calendar sync and the automatic daily brief.

Duplicate-instance safety
-------------------------
Running uvicorn with several workers would otherwise start one scheduler per
worker and sync N times. `SchedulerLock` is a heartbeat row in SQLite: the
first process to claim `lifeos-scheduler` owns it, refreshes the heartbeat
every 30s, and any other process refuses to start its scheduler and says so.
A crashed owner's lock goes stale after LOCK_STALE_SECONDS and is reclaimed.

The safest deployment is still ENABLE_SCHEDULER=false on the API and one
separate `python -m backend.app.services.scheduler_runner` process; the lock is
there so getting it wrong degrades to "one scheduler" instead of "N schedulers".
"""

from __future__ import annotations

import os
import socket
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from backend.app.core.config import get_settings
from backend.app.core.database import get_connection
from backend.app.core.logging import get_logger
from backend.app.services import timeutils

logger = get_logger(__name__)

LOCK_NAME = "lifeos-scheduler"
LOCK_STALE_SECONDS = 120
HEARTBEAT_SECONDS = 30


class SchedulerLock:
    def __init__(self, name: str = LOCK_NAME):
        self.name = name
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._timer: Optional[threading.Timer] = None
        self.acquired = False

    def acquire(self) -> bool:
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(seconds=LOCK_STALE_SECONDS)).isoformat()
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT owner, heartbeat_at FROM scheduler_locks WHERE name = ?", (self.name,)
            ).fetchone()
            if row is not None and str(row["heartbeat_at"]) > cutoff and row["owner"] != self.owner:
                return False
            conn.execute(
                """
                INSERT INTO scheduler_locks(name, owner, acquired_at, heartbeat_at)
                VALUES (?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET
                    owner=excluded.owner, acquired_at=excluded.acquired_at,
                    heartbeat_at=excluded.heartbeat_at
                """,
                (self.name, self.owner, now.isoformat(), now.isoformat()),
            )
        self.acquired = True
        self._schedule_heartbeat()
        return True

    def _schedule_heartbeat(self) -> None:
        self._timer = threading.Timer(HEARTBEAT_SECONDS, self._heartbeat)
        self._timer.daemon = True
        self._timer.start()

    def _heartbeat(self) -> None:
        if not self.acquired:
            return
        try:
            with get_connection() as conn:
                conn.execute(
                    "UPDATE scheduler_locks SET heartbeat_at = ? WHERE name = ? AND owner = ?",
                    (datetime.now(timezone.utc).isoformat(), self.name, self.owner),
                )
        except Exception as exc:
            logger.warning("scheduler heartbeat failed", extra={"reason": exc.__class__.__name__})
        self._schedule_heartbeat()

    def release(self) -> None:
        if self._timer:
            self._timer.cancel()
        if not self.acquired:
            return
        try:
            with get_connection() as conn:
                conn.execute(
                    "DELETE FROM scheduler_locks WHERE name = ? AND owner = ?",
                    (self.name, self.owner),
                )
        except Exception:
            pass
        self.acquired = False


# --------------------------------------------------------------------- jobs
def target_users() -> List[str]:
    """Users worth syncing: anyone with Google connected, plus the local user
    when running in demo mode."""
    from backend.app.services.user_store import LOCAL_USER_ID, UserStore

    store = UserStore()
    settings = get_settings()
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT user_id FROM google_credentials WHERE status = 'connected'"
        ).fetchall()
    users = [str(row["user_id"]) for row in rows]
    if settings.data_mode == "demo":
        store.ensure_local_user()
        if LOCAL_USER_ID not in users:
            users.append(LOCAL_USER_ID)
    return users


def job_sync_gmail() -> Dict[str, Any]:
    from backend.app.services.sync import SyncService

    outcomes = {}
    for user_id in target_users():
        try:
            outcomes[user_id] = SyncService(user_id).sync_emails()
        except Exception as exc:
            logger.exception("gmail sync job failed", extra={"user_id": user_id})
            outcomes[user_id] = {"ok": False, "error": exc.__class__.__name__}
    return outcomes


def job_sync_calendar() -> Dict[str, Any]:
    from backend.app.services.sync import SyncService

    outcomes = {}
    for user_id in target_users():
        try:
            outcomes[user_id] = SyncService(user_id).sync_calendar(days=7)
        except Exception as exc:
            logger.exception("calendar sync job failed", extra={"user_id": user_id})
            outcomes[user_id] = {"ok": False, "error": exc.__class__.__name__}
    return outcomes


def job_daily_brief() -> Dict[str, Any]:
    from backend.app.agents.brief_workflow import DailyBriefWorkflow

    outcomes = {}
    for user_id in target_users():
        try:
            brief = DailyBriefWorkflow(user_id).run(trigger="scheduled")
            outcomes[user_id] = {
                "ok": True,
                "brief_id": brief.get("id"),
                "focus_items": len(brief.get("focus_items", [])),
            }
            logger.info("scheduled brief generated", extra={"user_id": user_id})
        except Exception as exc:
            logger.exception("daily brief job failed", extra={"user_id": user_id})
            outcomes[user_id] = {"ok": False, "error": exc.__class__.__name__}
    return outcomes


# ---------------------------------------------------------------- scheduler
class LifeOSScheduler:
    def __init__(self, settings: Optional[Any] = None):
        self.settings = settings or get_settings()
        self.lock = SchedulerLock()
        self.scheduler = None
        self.started = False
        self.reason = "not started"

    def start(self) -> Dict[str, Any]:
        if self.started:
            return self.status()
        if not self.settings.enable_scheduler:
            self.reason = "ENABLE_SCHEDULER is false"
            return self.status()
        if not self.lock.acquire():
            self.reason = (
                "another LifeOS process already owns the scheduler lock; "
                "this process will not run background jobs"
            )
            logger.info("scheduler lock not acquired", extra={"reason": self.reason})
            return self.status()

        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        from apscheduler.triggers.interval import IntervalTrigger

        tz = timeutils.user_timezone(self.settings.user_timezone)
        self.scheduler = BackgroundScheduler(
            timezone=tz,
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
        )
        brief_time = timeutils.parse_hhmm(self.settings.daily_brief_time, "08:00")

        self.scheduler.add_job(
            job_sync_gmail,
            IntervalTrigger(minutes=max(1, self.settings.gmail_sync_interval_minutes)),
            id="gmail_sync",
            replace_existing=True,
        )
        self.scheduler.add_job(
            job_sync_calendar,
            IntervalTrigger(minutes=max(1, self.settings.calendar_sync_interval_minutes)),
            id="calendar_sync",
            replace_existing=True,
        )
        self.scheduler.add_job(
            job_daily_brief,
            CronTrigger(hour=brief_time.hour, minute=brief_time.minute, timezone=tz),
            id="daily_brief",
            replace_existing=True,
        )
        self.scheduler.start()
        self.started = True
        self.reason = "running"
        logger.info(
            "scheduler started",
            extra={
                "owner": self.lock.owner,
                "gmail_minutes": self.settings.gmail_sync_interval_minutes,
                "calendar_minutes": self.settings.calendar_sync_interval_minutes,
                "daily_brief_time": self.settings.daily_brief_time,
                "timezone": str(tz),
            },
        )
        return self.status()

    def shutdown(self) -> None:
        if self.scheduler is not None:
            try:
                self.scheduler.shutdown(wait=False)
            except Exception:
                pass
        self.lock.release()
        self.started = False
        self.reason = "stopped"

    def status(self) -> Dict[str, Any]:
        jobs: List[Dict[str, Any]] = []
        if self.scheduler is not None:
            for job in self.scheduler.get_jobs():
                jobs.append(
                    {
                        "id": job.id,
                        "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
                        "trigger": str(job.trigger),
                    }
                )
        return {
            "enabled": self.settings.enable_scheduler,
            "running": self.started,
            "reason": self.reason,
            "owner": self.lock.owner if self.lock.acquired else None,
            "timezone": self.settings.user_timezone,
            "daily_brief_time": self.settings.daily_brief_time,
            "gmail_sync_interval_minutes": self.settings.gmail_sync_interval_minutes,
            "calendar_sync_interval_minutes": self.settings.calendar_sync_interval_minutes,
            "jobs": jobs,
        }


_SCHEDULER: Optional[LifeOSScheduler] = None


def get_scheduler() -> LifeOSScheduler:
    global _SCHEDULER
    if _SCHEDULER is None:
        _SCHEDULER = LifeOSScheduler()
    return _SCHEDULER
