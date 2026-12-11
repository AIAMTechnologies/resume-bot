"""Gap loop (Ammar, 2026-10-07): posting keywords the master profile cannot support become questions, not claims.

After tailoring, the ATS report's missing keywords are split into "known" (already in the profile — the model just
didn't use them), "declined" (he answered No before) and "askable". Askable terms become one pending question each
("Have you done X? Yes + one line on where and when / No."), counted across postings and sent as ONE Telegram digest
a day (top 15). A Yes adds the term plus his one-liner to the master profile; a No is remembered forever.

Hold and submit: a draft under ats.target_score (90) that could reach it with every askable Yes is held up to
ats.hold_hours (48) for answers, then submitted at the best truthful score. A draft that can't reach
ats.min_potential_score (80) even then is flagged as a weaker fit (review) instead of being padded.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlmodel import select

from .. import db
from ..config import settings
from ..models import Job, JobStatus, ProfileItem, ReviewItem, utcnow
from ..profile import master
from ..resume import ats

PREFIX = "profile-gap:"
KV_NO = "profile_gap_no"
CONFIRMED_TITLE = "Confirmed experience (gap questions)"


def norm(term: str) -> str:
    return ats.normalize(term).strip()


def _evidence() -> str:
    return ats.normalize(" ".join(" ".join([i.title, *i.bullets, *i.skills]) for i in master.all_items()))


def known(term: str, evidence: str | None = None) -> bool:
    ev = evidence if evidence is not None else _evidence()
    n = norm(term)
    if not n:
        return True
    return ats.has_keyword(f" {ev} ", term)


def declined(term: str) -> bool:
    return norm(term) in set(db.kv_get(KV_NO, []) or [])


def potential_score(matched: int, missing: int, askable: int) -> int:
    total = matched + missing
    return 100 if not total else round(30 + 70 * min(total, matched + askable) / total)


def split_missing(report) -> tuple[list[str], list[str]]:
    """(askable, unaskable): missing keywords you could confirm vs. ones already in the profile or declined."""
    ev = _evidence()
    askable, rest = [], []
    for m in report.missing:
        (rest if known(m, ev) or declined(m) else askable).append(m)
    return askable, rest


def _pending() -> dict[str, ReviewItem]:
    with db.session() as s:
        items = s.exec(select(ReviewItem).where(ReviewItem.status == "pending", ReviewItem.kind == "question",
                                                ReviewItem.context.like(f"{PREFIX}%"))).all()
    return {i.context[len(PREFIX):]: i for i in items}


def ask(job: Job, terms: list[str]) -> list[int]:
    """Create one pending question per new term (silently — the daily digest announces them). Returns item ids."""
    pending = _pending()
    counts = db.kv_get("profile_gap_counts", {}) or {}
    ids = []
    for term in terms:
        key = norm(term)
        entry = counts.setdefault(key, {"term": term, "jobs": []})
        if job.id not in entry["jobs"]:
            entry["jobs"].append(job.id)
        if key in pending:
            ids.append(pending[key].id)
            continue
        item = db.save(ReviewItem(job_id=job.id, kind="question", context=f"{PREFIX}{key}",
                                  question=f"Profile gap — have you done “{term}”? Reply No, or begin with Studied, Assisted, Owned or Yes and give where and when."))
        pending[key] = item
        ids.append(item.id)
    db.kv_set("profile_gap_counts", counts)
    return ids


def record_answer(item: ReviewItem, answer: str) -> str:
    """A Yes goes into the master profile with his one-liner; a No is never asked again."""
    key = item.context[len(PREFIX):]
    counts = db.kv_get("profile_gap_counts", {}) or {}
    term = (counts.get(key) or {}).get("term") or key
    if re.match(r"\s*no\b", answer, re.I):
        nos = list(db.kv_get(KV_NO, []) or [])
        if key not in nos:
            nos.append(key)
        db.kv_set(KV_NO, nos)
        return f"Noted: no “{term}” — I won't ask again."
    response = re.match(r"^\s*(yes|studied|assisted|owned)\b[\s,.:;-]*(.*)$", answer, re.I | re.S)
    level, detail = (response[1].lower(), response[2].strip()) if response else ("", "")
    if not detail or (level == "yes" and re.search(
            r"\b(only studied|studied only|coursework only|only in training|not sure|no hands.on|never used|only observed)\b",
            detail, re.I)):
        raise ValueError(f"Kept the question open. Reply No, or begin with Studied, Assisted, Owned or Yes "
                         f"and give one line on where, when and how you used {term}.")
    label = {"studied": "study only", "assisted": "assisted", "owned": "owned"}.get(level)
    skill = f"{term} ({label})" if label else term
    with db.session() as s:
        item_row = s.exec(select(ProfileItem).where(ProfileItem.kind == "skill", ProfileItem.title == CONFIRMED_TITLE)).first()
        if not item_row:
            item_row = ProfileItem(kind="skill", title=CONFIRMED_TITLE, organization="", location="", start="", end="", url="",
                                   bullets=[], skills=[], sources=["gap questions"], fingerprint=f"gap:{CONFIRMED_TITLE}", hidden=False)
        skills = list(item_row.skills or []); bullets = list(item_row.bullets or [])
        if skill not in skills:
            skills.append(skill)
        if detail and not any(detail in b for b in bullets):
            bullets.append(f"{skill}: {detail}")
        item_row.skills, item_row.bullets, item_row.updated_at = skills, bullets, utcnow()
        s.add(item_row); s.commit()
    return f"Added “{skill}” to your profile" + (f" ({detail[:60]})" if detail else "") + "; held resumes that need it are released."


def hold(job: Job, terms: list[str], score: int, potential: int) -> bool:
    """Hold a sub-target draft for answers (once, up to ats.hold_hours). Returns True while the hold is active."""
    hours = int(getattr(settings().ats, "hold_hours", 48) or 0)
    if not hours:
        return False
    meta = db.kv_get(f"hold:{job.id}") or {}
    until = datetime.fromisoformat(meta["until"]) if meta.get("until") else utcnow() + timedelta(hours=hours)
    if utcnow() >= until:
        return False
    db.kv_set(f"hold:{job.id}", {"until": until.isoformat(), "terms": [norm(t) for t in terms], "score": score, "potential": potential})
    return True


def is_held(job: Job) -> bool:
    """True while the hold hasn't expired and at least one of its gap questions is still unanswered."""
    meta = db.kv_get(f"hold:{job.id}") or {}
    if not meta.get("until"):
        return False
    if utcnow() >= datetime.fromisoformat(meta["until"]):
        return False
    pending = _pending()
    return any(t in pending for t in meta.get("terms", []))


async def consider(job: Job, tr) -> str:
    """After tailoring: 'ok' (go ahead), 'held' (waiting for answers), or 'weak' (flagged as a weaker fit)."""
    from . import review
    cfg = settings().ats
    target = int(getattr(cfg, "target_score", 90) or 0)
    report = tr.report
    if not target or report.score >= target:
        return "ok"
    askable, _ = split_missing(report)
    potential = potential_score(len(report.matched), len(report.missing), len(askable))
    if askable:
        ask(job, askable)
    floor = int(getattr(cfg, "min_potential_score", 80) or 0)
    if floor and potential < floor:
        job.status, job.status_reason = JobStatus.REVIEW, f"weaker fit: ATS {report.score}, at most {potential} even if every gap is confirmed"
        job.updated_at = utcnow(); db.save(job)
        await review.job_review(job, job.status_reason)
        db.log(f"Weaker fit: {job.title} @ {job.company} — ATS {report.score}, ceiling {potential}; sent to review",
               level="warning", source=job.source, kind="tailor", job_id=job.id)
        return "weak"
    if askable and hold(job, askable, report.score, potential):
        until = datetime.fromisoformat(db.kv_get(f"hold:{job.id}")["until"])
        job.status, job.status_reason = JobStatus.QUEUED, f"holding for your answers on {len(askable)} gap(s) until {until:%b %d %H:%M} UTC (ATS {report.score} → up to {potential})"
        job.updated_at = utcnow(); db.save(job)
        db.log(f"Holding {job.title} @ {job.company}: ATS {report.score}, could reach {potential} — asked about "
               + ", ".join(askable[:6]), source=job.source, kind="tailor", job_id=job.id)
        return "held"
    return "ok"


def digest_text(limit: int = 15) -> str:
    pending = _pending()
    if not pending:
        return ""
    counts = db.kv_get("profile_gap_counts", {}) or {}
    with db.session() as s:
        live = set(s.exec(select(Job.id).where(Job.status.in_([JobStatus.QUEUED, JobStatus.MANUAL, JobStatus.REVIEW]))).all())
    rows = []
    for key, item in pending.items():
        entry = counts.get(key) or {}
        n = len([j for j in entry.get("jobs", []) if j in live]) or 1
        rows.append((n, entry.get("term") or key, item.id))
    rows.sort(key=lambda r: (-r[0], r[1]))
    lines = [f"#{iid} · {term} — {n} posting{'s' if n != 1 else ''}" for n, term, iid in rows[:limit]]
    return ("🧩 <b>Profile gaps</b> — the top missing items across your queued postings. Reply per item with\n"
            "<code>answer ID studied/assisted/owned/yes, where and when</code> or <code>answer ID no</code>.\n\n" + "\n".join(lines))


async def send_digest() -> None:
    from ..notify import telegram
    text = digest_text()
    if text:
        await telegram.send(text)
