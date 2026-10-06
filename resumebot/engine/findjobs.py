"""Fill the queue on demand: discover on every source, then screen everything found (Telegram /findjobs)."""
from __future__ import annotations

import asyncio

from sqlmodel import func, select

from .. import db
from ..config import settings
from ..models import Job, JobStatus
from . import pipeline, screening

_task: asyncio.Task | None = None

# Browser-driven sources trip bot checks when hammered; a pause on them is deliberate, so leave them alone.
BROWSER_SOURCES = {"linkedin", "indeed"}


def running() -> bool:
    return _task is not None and not _task.done()


def sources_to_search() -> list[str]:
    out = []
    for name, cfg in settings().pacing.sources.items():
        if not cfg.enabled or (cfg.mode == "manual" and name != "workday"):
            continue
        if name in BROWSER_SOURCES and db.source_state(name).paused:
            continue
        out.append(name)
    return out


def _counts() -> dict[str, int]:
    with db.session() as s:
        rows = s.exec(select(Job.status, func.count()).where(
            Job.status.in_([JobStatus.NEW, JobStatus.QUEUED, JobStatus.REVIEW])).group_by(Job.status)).all()
    return {status: n for status, n in rows}


def start(via: str = "Telegram") -> str:
    """Kick off discovery on all sources and screening of the results; reports back when done."""
    global _task
    if running():
        return "Already finding jobs — I'll report when it's done."
    names = sources_to_search()
    if not names:
        return "No sources are available to search (all paused or disabled)."

    async def run():
        from ..notify import telegram
        before = _counts()
        found = 0
        for name in names:
            try:
                found += await pipeline.discover(name)
            except Exception as e:  # noqa: BLE001 — one source's failure must not stop the others
                db.log(f"Find jobs: {name} failed: {type(e).__name__}: {e}"[:300], level="warning",
                       source=name, kind="discover")
        waiting = screening.waiting()
        await telegram.send(f"🔎 Searched {len(names)} sources: {found} new posting(s). Screening {waiting} now…")
        screening.start(via=via)
        while screening.running():
            await asyncio.sleep(10)
        after = _counts()
        queued = after.get(JobStatus.QUEUED, 0) - before.get(JobStatus.QUEUED, 0)
        review = after.get(JobStatus.REVIEW, 0) - before.get(JobStatus.REVIEW, 0)
        await telegram.send(f"✅ Done: {found} new posting(s) found, {max(queued, 0)} added to the queue, "
                            f"{max(review, 0)} sent to review. Queue now: {after.get(JobStatus.QUEUED, 0)}.")

    _task = asyncio.create_task(run(), name="find-jobs")
    db.log(f"Find jobs on {len(names)} sources (via {via})", kind="control")
    return (f"🔎 Searching {len(names)} sources ({', '.join(names)}) and screening what they return. "
            "I'll message you when the queue is updated.")
