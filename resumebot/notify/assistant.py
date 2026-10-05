"""Natural-language control over Telegram: a plain sentence becomes one of the bot's actions.

"pause greenhouse", "find more jobs", "approve the Okta one", "answer 412 with No", "what applied today?" are
mapped by the fast model to a fixed action list and executed through the same functions the commands use.
Anything outside that list ("add Wealthsimple's board", "write a cover letter for GreenShield", "why did Sophos
fail?") goes to Claude Code working in this repository (engine.claude_agent).
"""
from __future__ import annotations

import json
import re
from typing import Any

from .. import db
from ..llm import complete_json
from ..models import Job, JobStatus, ReviewItem

ACTIONS = """status | today | queue (pending review items) | jobs (available jobs) | cards (manual cards waiting for him)
find_jobs (search every source and screen the results) | screen (score waiting jobs) | run (apply now, skip the wait)
pause {source} | resume {source}   — source: all, greenhouse, lever, ashby, linkedin, indeed, …
pause_all | resume_all | automation {on: true|false} | restart (reload code/config; drains open forms first)
queue_job {job_id} | skip_job {job_id} | mark_applied {job_id} (he submitted a card himself) | rescreen_job {job_id}
approve_review {item_id} | skip_review {item_id} | answer_question {item_id, answer}
ask_claude {request}  — anything else: code/config changes, boards, cover letters, explanations, analysis"""

SYSTEM = """You turn a message from the bot's owner into exactly one action for his job-application bot.
Return JSON only: {"action": "<name>", "args": {...}, "say": "<one short line, optional>", "confidence": 0.0-1.0}.
Use the CONTEXT to resolve references like "the Okta one" or "that question" to the right id.
If no listed action fits, or you are unsure, use ask_claude with the owner's request passed through verbatim."""


def _context() -> str:
    from ..engine import stats
    s = stats.overview()
    lines = [f"Today applied {s['today']}, week {s['week']}, total {s['total']}; queued {s['queued']}; "
             f"review items {s['pending_reviews']}"]
    with db.session() as se:
        jobs = se.exec(db.select(Job).where(Job.status.in_([JobStatus.QUEUED, JobStatus.REVIEW, JobStatus.APPLYING]))
                       .order_by(Job.updated_at.desc()).limit(25)).all()
        items = se.exec(db.select(ReviewItem).where(ReviewItem.status == "pending", ReviewItem.kind == "question")
                        .order_by(ReviewItem.created_at.desc()).limit(10)).all()
        cards = se.exec(db.select(ReviewItem).where(ReviewItem.status == "pending", ReviewItem.kind == "manual")
                        .order_by(ReviewItem.created_at.desc()).limit(15)).all()
    lines.append("JOBS (job_id | status | title @ company | score): " + "; ".join(
        f"{j.id} | {j.status} | {j.title} @ {j.company} | {j.match_score}" for j in jobs))
    lines.append("QUESTIONS (item_id | job_id | question): " + "; ".join(
        f"{i.id} | {i.job_id} | {i.question[:90]}" for i in items))
    card_jobs = {}
    if cards:
        with db.session() as se:
            card_jobs = {j.id: j for j in se.exec(db.select(Job).where(Job.id.in_([c.job_id for c in cards])))}
    lines.append("CARDS (item_id | job_id | title @ company): " + "; ".join(
        f"{c.id} | {c.job_id} | {card_jobs[c.job_id].title} @ {card_jobs[c.job_id].company}"
        for c in cards if c.job_id in card_jobs))
    return "\n".join(lines)


async def interpret(text: str) -> dict[str, Any]:
    """Map a message to an action; errors and low confidence fall through to ask_claude."""
    if re.match(r"^\s*(claude|ask claude|hey claude)\b[,:]?\s*", text, re.I):
        return {"action": "ask_claude", "args": {"request": re.sub(r"^\s*(claude|ask claude|hey claude)\b[,:]?\s*", "", text, flags=re.I)}}
    try:
        result = await complete_json(f"ACTIONS:\n{ACTIONS}\n\nCONTEXT:\n{_context()}\n\nMESSAGE: {text}",
                                     system=SYSTEM, max_tokens=400, fast=True)
    except Exception as e:  # noqa: BLE001 — the model is a convenience; Claude Code is the safety net
        db.log(f"Assistant could not interpret a message: {e}"[:300], level="warning", kind="notify")
        return {"action": "ask_claude", "args": {"request": text}}
    if not isinstance(result, dict) or not result.get("action"):
        return {"action": "ask_claude", "args": {"request": text}}
    if float(result.get("confidence", 1) or 0) < 0.6 and result["action"] != "ask_claude":
        return {"action": "ask_claude", "args": {"request": text}}
    result.setdefault("args", {})
    return result


async def handle(text: str) -> str | tuple[str, list]:
    """Interpret and execute one message; returns the reply (text or (text, buttons))."""
    from ..engine import findjobs, outcomes, review, scheduler, screening
    from ..engine.pacing import Gate
    from ..sources import SOURCES
    from . import telegram

    plan = await interpret(text)
    action, args = plan["action"], plan.get("args") or {}
    say = (plan.get("say") or "").strip()

    def _int(key: str) -> int | None:
        try:
            return int(str(args.get(key, "")).strip("# "))
        except ValueError:
            return None

    prefix = f"{telegram.esc(say)}\n" if say else ""
    if action == "status":
        return (prefix + await telegram._status_text()), telegram.pause_button()
    if action in ("today", "queue", "jobs", "run", "screen"):
        return prefix + str((await telegram.handle_command("/" + action)))
    if action == "cards":
        with db.session() as s:
            cards = s.exec(db.select(ReviewItem).where(ReviewItem.status == "pending", ReviewItem.kind == "manual")
                           .order_by(ReviewItem.created_at.desc()).limit(25)).all()
            jobs = {j.id: j for j in s.exec(db.select(Job).where(Job.id.in_([c.job_id for c in cards])))} if cards else {}
        if not cards:
            return prefix + "No manual cards waiting."
        return prefix + f"{len(cards)} card(s) waiting for you (/job ID for the resume and buttons):\n" + "\n".join(
            f"#{c.job_id} · {telegram.esc(jobs[c.job_id].title)} — {telegram.esc(jobs[c.job_id].company)}"
            f" ({jobs[c.job_id].match_score})" for c in cards if c.job_id in jobs)
    if action == "find_jobs":
        return prefix + findjobs.start(via="Telegram")
    if action in ("pause", "resume"):
        source = str(args.get("source", "all")).lower()
        targets = list(SOURCES) if source == "all" else [source]
        if any(t not in SOURCES for t in targets):
            return prefix + f"Unknown source '{telegram.esc(source)}'. Sources: {', '.join(SOURCES)}"
        for t in targets:
            Gate.set_paused(t, action == "pause", "paused via Telegram")
        db.log(f"{action.title()}d {source} via Telegram (natural language)", kind="control")
        return prefix + f"{'Paused' if action == 'pause' else 'Resumed'}: {source}"
    if action in ("pause_all", "resume_all"):
        return prefix + outcomes.set_global_pause(action == "pause_all", via="Telegram"), telegram.pause_button()
    if action == "automation":
        on = str(args.get("on", "")).lower() in ("true", "1", "on", "yes")
        message = await (scheduler.start_automation(via="Telegram", announce=False) if on
                         else scheduler.stop_automation(via="Telegram"))
        return prefix + telegram.esc(message), telegram.pause_button()
    if action == "restart":
        return prefix + scheduler.schedule_restart(via="Telegram")
    if action in ("queue_job", "skip_job", "mark_applied", "rescreen_job"):
        job_id = _int("job_id")
        if job_id is None:
            return prefix + "Which job? Give me the job id (see /jobs)."
        key = {"queue_job": "queue", "skip_job": "not_interested", "mark_applied": "applied", "rescreen_job": "rescreen"}[action]
        try:
            return prefix + outcomes.record_job(job_id, key, via="Telegram")
        except (outcomes.OutcomeError, ValueError) as error:
            return prefix + str(error)
    if action in ("approve_review", "skip_review", "answer_question"):
        item_id = _int("item_id")
        if item_id is None:
            return prefix + "Which review item? Give me its id (see /queue)."
        verb = {"approve_review": "approve", "skip_review": "skip", "answer_question": "answer"}[action]
        return prefix + telegram.esc(review.resolve(item_id, verb, str(args.get("answer", ""))))
    if action == "ask_claude":
        request = str(args.get("request") or text)
        return prefix + await _ask_claude(request)
    return prefix + f"I understood '{telegram.esc(action)}' but don't know how to do that yet. Try /help."


async def _ask_claude(request: str) -> str:
    """Run the request through Claude Code in the background; the answer arrives as its own message."""
    import asyncio
    from ..engine import claude_agent
    from . import telegram

    if not claude_agent.available():
        return "Claude Code isn't available on this Mac, so I can only do the built-in actions (/help)."

    async def later():
        answer = await claude_agent.run(request, via="Telegram")
        for i in range(0, len(answer), 3900):
            await telegram.send(telegram.esc(answer[i:i + 3900]))
    asyncio.get_running_loop().create_task(later())
    return "🧠 Passing that to Claude Code in the bot's folder — this can take several minutes; I'll reply here."
