"""Long-running loops: discovery, triage, per-source apply loops, inbox, Telegram."""
from __future__ import annotations

import asyncio
import random
from datetime import timedelta

from .. import db
from ..config import env, settings
from ..models import Job, JobStatus, utcnow
from ..diagnostics import redact
from ..notify import telegram
from . import pipeline, runtime
from .pacing import Gate

BROWSER_SOURCES = {"linkedin", "indeed"}


PORTAL_LANES = 3
# Greenhouse asks for an emailed human-check code on every application; the bot hands each one to you
# (ats_boards HANDOFF_MINUTES), so it runs parallel lanes like the other portals.
SINGLE_LANE_SOURCES: set[str] = {"workday"}  # one candidate-home sign-in at a time


async def _guard(name: str, coro_fn, interval: float):
    """Run coro_fn forever with a pause between runs; never let one crash kill the bot."""
    while True:
        runtime.update(name, phase="running", message="Checking", started_at=utcnow(), next_at=None)
        try:
            result = await coro_fn()
            runtime.update(name, phase="waiting", message=str(result or "Check complete"), last_ok=utcnow())
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            runtime.update(name, phase="error", message=redact(f"{type(e).__name__}: {e}")[:300])
            db.log(f"{name} loop error: {type(e).__name__}: {e}", level="error", kind="system")
        delay = interval * random.uniform(0.85, 1.15)
        runtime.update(name, next_at=utcnow() + timedelta(seconds=delay))
        await asyncio.sleep(delay)


async def discovery_loop():
    async def run():
        if db.kv_get("global_pause"):
            return "Global pause is on"
        for name, cfg in settings().pacing.sources.items():
            if not cfg.enabled:
                continue
            st = db.source_state(name)
            if st.paused:
                continue
            due = st.last_discover_at is None or st.last_discover_at < utcnow() - timedelta(hours=cfg.discover_every_hours)
            if not due:
                continue
            if name in BROWSER_SOURCES:
                # Browser discovery only during that source's active hours, via the same gate.
                d = Gate(name).check()
                if not d.ok and d.reason not in ("waiting (human gap)",) and "cap" not in d.reason:
                    continue
            runtime.update("discovery", message=f"Finding jobs on {name}")
            try:
                await pipeline.discover(name)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — one source's bad day must not skip the others
                db.log(f"Discovery failed on {name}: {type(e).__name__}: {redact(str(e))[:200]}", level="warning",
                       source=name, kind="discover")
    await _guard("discovery", run, 300)


async def triage_loop():
    async def run():
        if db.kv_get("global_pause"):
            return "Global pause is on"
        return await pipeline.triage_new()
    await _guard("triage", run, 60)


async def source_loop(name: str, lane: int = 0):
    # Each parallel lane reports under its own name (apply:ashby, apply:ashby:2, …) on the dashboard.
    worker = f"apply:{name}" + (f":{lane + 1}" if lane else "")

    async def run():
        if db.kv_get("global_pause"):
            return "Global pause is on"
        return await (pipeline.tick_source(name, worker) if lane else pipeline.tick_source(name))
    await _guard(worker, run, 30)


async def inbox_loop():
    from ..inbox import gmail_api
    if not (gmail_api.configured() or (env().gmail_address and env().gmail_app_password)):
        runtime.update("inbox", phase="disabled", message="Gmail is not configured")
        return
    from ..inbox import gmail
    # Wake every 30 min; check_inbox reads the inbox only when inbox.poll_minutes have passed since the last check.
    await _guard("inbox", gmail.check_inbox, min(settings().inbox.poll_minutes, 30) * 60)


async def prefetch_loop(ahead: int = 4):
    """Tailor resumes for the next queued portal jobs while a form is being filled (runs in parallel)."""
    from ..models import Job, JobStatus
    from . import drafts

    async def run():
        if db.kv_get("global_pause") or pipeline.ai_waiting():
            return "Waiting (paused or AI cooling down)"
        with db.session() as s:
            jobs = list(s.exec(db.select(Job).where(Job.status == JobStatus.QUEUED,
                                                    Job.source.in_(list(pipeline.BRISK_SOURCES)))
                               .order_by(Job.match_score.desc(), Job.discovered_at).limit(10)))
        todo = [j for j in jobs if (drafts.get(j.id) or {}).get("status") not in ("ready", "preparing")][:ahead]
        for job in todo:
            runtime.update("prefetch", message=f"Tailoring ahead: #{job.id} {job.title} @ {job.company}", job_id=job.id)
            try:
                await drafts.prepare(job)
            except Exception as error:  # noqa: BLE001
                if pipeline.ai_unavailable(error):
                    return "AI allowance exhausted"
                db.log(f"Tailoring ahead failed for #{job.id}: {error}", level="warning", kind="tailor", job_id=job.id)
        return f"{len(todo)} resume(s) prepared ahead" if todo else "Nothing to prepare"
    await _guard("prefetch", run, 30)


async def daily_summary_loop():
    async def run():
        from .pacing import local_now
        from . import stats
        now = local_now()
        key = f"summary_sent_{now.date()}"
        week_key = f"weekly_report_sent_{now.isocalendar()[1]}_{now.year}"
        if now.weekday() == 0 and now.hour >= 9 and not db.kv_get(week_key):
            await telegram.send(stats.weekly_report())
            db.kv_set(week_key, True)
        gap_key = f"gap_digest_sent_{now.date()}"
        if now.hour >= 9 and not db.kv_get(gap_key):
            from . import gaps
            await gaps.send_digest()
            db.kv_set(gap_key, True)
        if now.hour >= 20 and not db.kv_get(key):
            s = stats.overview()
            await telegram.send(f"📊 <b>Daily summary</b>\nApplied today: {s['today']} · week: {s['week']} · "
                                f"total: {s['total']}\nResponses: {s['responses']} ({s['response_rate']}%) · "
                                f"interviews: {s['interviews']}\nReview queue: {s['pending_reviews']} · "
                                f"manual: {s['manual']}")
            db.kv_set(key, True)
    await _guard("summary", run, 600)


# ---------------- automation on/off (live, no restart) ----------------

_always: list[asyncio.Task] = []       # Telegram listener: runs even when automation is off
_automation: list[asyncio.Task] = []   # discovery, screening, applying, inbox, summary


def _automation_tasks() -> list[asyncio.Task]:
    tasks = [
        asyncio.create_task(discovery_loop(), name="discovery"),
        asyncio.create_task(triage_loop(), name="triage"),
        asyncio.create_task(inbox_loop(), name="inbox"),
        asyncio.create_task(daily_summary_loop(), name="summary"),
        asyncio.create_task(prefetch_loop(), name="prefetch"),
    ]
    for name, cfg in settings().pacing.sources.items():
        if cfg.enabled and cfg.mode != "manual":
            # Company portals: several applications at once, each in its own tab (different jobs;
            # a job is claimed in SQLite before any await, so two lanes never take the same one).
            lanes = PORTAL_LANES if name in pipeline.BRISK_SOURCES - SINGLE_LANE_SOURCES else 1
            for lane in range(lanes):
                tasks.append(asyncio.create_task(source_loop(name, lane), name=f"apply:{name}" + (f":{lane + 1}" if lane else "")))
    return tasks


def automation_running() -> bool:
    return any(not t.done() for t in _automation)


def all_tasks() -> list[asyncio.Task]:
    return [*_always, *_automation]


def _requeue_orphans() -> list[int]:
    """At boot nothing can be mid-application: a job still marked APPLYING was claimed by a process that died
    (a kill -9, a crash, a reboot). Put it back in the queue instead of leaving it frozen (2026-10-13: five jobs
    sat as 'applying' for an hour after a direct restart)."""
    orphans = []
    with db.session() as s:
        for job in s.exec(db.select(Job).where(Job.status == JobStatus.APPLYING)):
            job.status, job.status_reason = JobStatus.QUEUED, "requeued at startup (the previous process stopped mid-application)"
            s.add(job)
            orphans.append(job.id)
        s.commit()
    if orphans:
        db.log(f"Requeued {len(orphans)} job(s) left mid-application by the previous process: "
               f"{', '.join(f'#{i}' for i in orphans)}", kind="system", level="warning")
    return orphans


async def start_background(automatic: bool) -> list[asyncio.Task]:
    """Called once at startup: always listen on Telegram; start automation if requested."""
    _requeue_orphans()
    if not any(not t.done() for t in _always):
        _always[:] = [asyncio.create_task(telegram.poll_forever(), name="telegram")]
    if automatic:
        await start_automation(via="startup", announce=True)
    else:
        db.kv_set("automatic_mode", False)
        runtime.register(all_tasks())
    return all_tasks()


async def start_automation(via: str = "dashboard", announce: bool = True) -> str:
    if automation_running():
        return "Automation is already running."
    _automation[:] = _automation_tasks()
    db.kv_set("automatic_mode", True)
    db.kv_set("global_pause", False)  # turning automation on means you want it working
    runtime.register(all_tasks())
    message = "🤖 Automation on — finding, screening, and applying on each source's schedule."
    db.log(f"{message} (via {via})", kind="system", level="success")
    if announce:
        await telegram.send(message + " /status for details.")
    return message


async def stop_automation(via: str = "dashboard") -> str:
    """Stop background work; the dashboard and Telegram keep running."""
    from ..browser.session import browsers
    from ..models import Job, JobStatus
    from . import actions
    tasks, _automation[:] = list(_automation), []
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    db.kv_set("automatic_mode", False)
    # A form interrupted mid-way must not be retried blindly: park it for your review.
    interrupted = []
    with db.session() as s:
        for job in s.exec(db.select(Job).where(Job.status == JobStatus.APPLYING)):
            if not actions.busy(job.id):
                job.status, job.status_reason = JobStatus.REVIEW, "interrupted when automation stopped — check before re-applying"
                s.add(job)
                interrupted.append(job.id)
        s.commit()
    if tasks and not actions._tasks:
        await browsers.close()
    runtime.register(all_tasks())
    message = "⏹ Automation off — the dashboard and Telegram still work; nothing applies automatically."
    if interrupted:
        message += f" Interrupted job(s) moved to review: {', '.join(f'#{i}' for i in interrupted)}."
    db.log(f"{message} (via {via})", kind="system", level="warning")
    return message


_restart_task: asyncio.Task | None = None
RESTART_DRAIN_MINUTES = 25


def schedule_restart(via: str = "Telegram") -> str:
    """Reload code and config: pause new work, wait for open forms (and 🔐 hand-offs) to finish, then re-exec.
    Never cuts off a form that is waiting on Ammar: if something is still applying after the drain window, it
    gives up and says so instead."""
    global _restart_task
    if _restart_task is not None and not _restart_task.done():
        return "A restart is already pending — waiting for open forms to finish."

    async def run():
        import os
        import sys
        from ..models import Job, JobStatus
        from ..notify import telegram
        from . import outcomes
        outcomes.set_global_pause(True, via=f"{via} restart")
        for _ in range(RESTART_DRAIN_MINUTES * 6):
            with db.session() as s:
                open_forms = s.exec(db.select(Job.id).where(Job.status == JobStatus.APPLYING)).all()
            if not open_forms:
                break
            await asyncio.sleep(10)
        else:
            outcomes.set_global_pause(False, via=f"{via} restart cancelled")
            await telegram.send(f"⚠️ Restart cancelled: {len(open_forms)} form(s) still open after "
                                f"{RESTART_DRAIN_MINUTES} min (probably waiting on you). Finish them and send /restart again.")
            return
        db.log(f"Restarting the bot process (via {via})", kind="system", level="warning")
        await telegram.send("🔄 Restarting with the current code and config — back in about 20 seconds.")
        os.execv(sys.executable, [sys.executable, *sys.argv])

    _restart_task = asyncio.create_task(run(), name="restart")
    return ("🔄 Restart scheduled: new work is paused; I restart as soon as no form is open (up to "
            f"{RESTART_DRAIN_MINUTES} min) and tell you when I'm back.")


async def shutdown() -> None:
    tasks, _automation[:], _always[:] = all_tasks(), [], []
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def run_all() -> list[asyncio.Task]:
    """Start everything (Telegram + automation). Kept for callers and tests."""
    return await start_background(True)
