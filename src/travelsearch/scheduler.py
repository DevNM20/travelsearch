"""Scheduled runner: fire the pipeline on a cron interval (APScheduler)."""

from __future__ import annotations

from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from . import db
from .config import Settings
from .context import AgentContext
from .pipeline import run_all


def run_once(settings: Settings, use_llm: bool) -> int:
    """One full sweep across all routes. Returns the number of deals alerted."""
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    ctx = AgentContext.build(settings, conn, use_llm=use_llm)
    try:
        digests = run_all(ctx)
        for d in digests:
            print(f"[deal] {d.title}")
        if not digests:
            print("[watch] no deals this sweep")
        return len(digests)
    finally:
        conn.close()


def start(settings: Settings, use_llm: bool, cron: str = "0 */6 * * *") -> None:
    """Run the pipeline now, then on a cron schedule (default: every 6 hours)."""
    print(f"[scheduler] starting; cron='{cron}'. Running an initial sweep now…")
    run_once(settings, use_llm)

    scheduler = BlockingScheduler()
    scheduler.add_job(
        lambda: run_once(settings, use_llm),
        CronTrigger.from_crontab(cron),
        id="travelsearch_sweep",
        max_instances=1,
        coalesce=True,
    )
    print(f"[scheduler] scheduled. Next runs per cron. Started at {datetime.now():%Y-%m-%d %H:%M}.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("\n[scheduler] stopped.")
