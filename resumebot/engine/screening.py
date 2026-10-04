"""Screen the backlog of new jobs on demand (works with automation on or off)."""
from __future__ import annotations

import asyncio

from sqlmodel import func, select

from .. import db
from ..models import Job, JobStatus
from . import pipeline

_task: asyncio.Task | None = None
_progress: dict = {}


def waiting() -> int:
    with db.session() as s:
        return s.exec(select(func.count()).select_from(Job).where(Job.status == JobStatus.NEW)).one()


def running() -> bool:
    return _task is not None and not _task.done()


def status() -> dict:
    return {"running": running(), "waiting": waiting(), **_progress}


def start(batch: int = 25, via: str = "dashboard") -> str:
    """Screen everything waiting, in batches. Rule filters first; only survivors use the AI."""
    global _task
    if running():
        return f"Already screening — {waiting()} job(s) left."
    total = waiting()
    if not total:
        return "No jobs are waiting for screening."
    _progress.clear()
    _progress.update(total=total, done=0)

    async def run():
        screened = 0
        try:
            while waiting():
                result = await pipeline.triage_new(limit=batch)
                # Count what this batch screened; discovery may add new jobs faster than we clear them, so a
                # waiting-count comparison would call that "no progress" and stop.
                digits = [int(x) for x in result.split() if x.isdigit()]
                batch_done = digits[0] if result.startswith(("Screened", "Paused")) and digits else 0
                screened += batch_done
                _progress["done"] = screened
                if result.startswith("Paused") or batch_done == 0:
                    db.log("Screening stopped: " + ("AI allowance exhausted" if result.startswith("Paused")
                                                    else "no progress (is Claude reachable?)"), level="warning", kind="score")
                    break
            db.log(f"Screening finished: {screened} job(s) screened", kind="score", level="success")
        except Exception as error:  # noqa: BLE001
            db.log(f"Screening failed: {error}", level="error", kind="score")

    _task = asyncio.create_task(run(), name="screen-backlog")
    db.log(f"Screening {total} waiting job(s) (via {via})", kind="score")
    return f"Screening {total} waiting job(s). Rule filters run first; only matches use Claude."
