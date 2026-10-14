"""Watch the dedicated application Gmail (IMAP + app password) and classify replies."""
from __future__ import annotations

import asyncio
import email
import imaplib
import re
from email.header import decode_header, make_header
from email.utils import parseaddr

from sqlmodel import select

from .. import db
from ..config import env
from ..llm import complete_json
from ..models import Application, AppStatus, utcnow
from ..notify import telegram
from ..notify.telegram import esc
from ..profile.master import norm

RANK = {AppStatus.SUBMITTED: 0, AppStatus.FAILED: 0, AppStatus.CONFIRMED: 1, AppStatus.GHOSTED: 1,
        AppStatus.REJECTED: 2, AppStatus.ASSESSMENT: 3, AppStatus.INTERVIEW: 4, AppStatus.OFFER: 5}

RULES = [
    (AppStatus.OFFER, re.compile(r"pleased to (extend|offer)|offer letter|job offer", re.I)),
    (AppStatus.REJECTED, re.compile(
        r"unfortunately|not (be )?(moving|move) forward|won.t be (progressing|moving forward|proceeding)|"
        r"not be progressing|(decided|chosen|elected) to (move|proceed|pursue|go) (forward |ahead )?with (other|another|"
        r"candidates|applicants)|(other|another) candidates?|more closely align|not (a |the right )?(match|fit) (for|at)|"
        r"no longer (under )?consider|not selected|position has been filled|regret to inform|will not be (moving|"
        r"proceeding|advancing)|unable to (offer|move forward)|decided not to (move|proceed)|pursue other (candidates|"
        r"applicants)|not to proceed with your", re.I)),
    (AppStatus.ASSESSMENT, re.compile(r"assessment|coding (challenge|exercise)|take-?home|hackerrank|codesignal|"
                                      r"codility|testgorilla", re.I)),
    # An invitation, not the word: receipts often describe the process ("Interview selection: we'll be in touch if…").
    (AppStatus.INTERVIEW, re.compile(r"schedule (a|an|your) (call|interview|chat)|calendly\.com|availability for|"
                                     r"next steps? .{0,40}(call|chat)|(invite|like) you to (an? )?(\w+ )?interview|"
                                     r"interview (invitation|request|with)|book (a|an|your) (time|slot|interview)", re.I)),
    (AppStatus.CONFIRMED, re.compile(r"thank(s| you) for (applying|your application|your interest|taking the time to apply)|"
                                     r"received your application|application (was |has been )?received|"
                                     r"got your application|your application is in\b", re.I)),
]

# Receipt emails often explain what would happen *if* a candidate is not selected.
# That boilerplate is not a decision about the candidate.
HYPOTHETICAL_REJECTION = re.compile(
    r"\bif (?:you|the candidate) (?:are|were|are not) selected\b|"
    r"\bif you are not selected\b|"
    # "if you haven't heard from us within 4 weeks, we've likely moved forward with other candidates" (SoFi receipt)
    r"\bif you (?:haven.t|have not|don.t|do not) hear\b|\blikely moved forward\b|\bif we (?:do not|don.t) (?:reach out|contact)", re.I)


DECISION_SUBJECT = re.compile(r"\bupdate\b|\bstatus\b|\bdecision\b|regarding your (application|candidacy)|next steps", re.I)


def _decode(s: str | None) -> str:
    return str(make_header(decode_header(s))) if s else ""


def _body(msg: email.message.Message) -> str:
    parts = msg.walk() if msg.is_multipart() else [msg]
    text, html_text = "", ""
    for p in parts:
        ctype = p.get_content_type()
        if p.get_content_disposition() == "attachment":
            continue
        try:
            payload = p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8", errors="ignore")
        except Exception:
            continue
        if ctype == "text/plain":
            text += payload
        elif ctype == "text/html":
            html_text += payload
    if not text and html_text:
        from bs4 import BeautifulSoup
        text = BeautifulSoup(html_text, "html.parser").get_text(" ")
    return re.sub(r"\s+", " ", text)[:6000]


def fetch_new(last_uid: int) -> list[tuple[int, str, str, str]]:
    """Returns [(uid, from, subject, body)] for messages after last_uid."""
    m = imaplib.IMAP4_SSL("imap.gmail.com")
    m.login(env().gmail_address, env().gmail_app_password)
    m.select("INBOX", readonly=True)
    typ, data = m.uid("search", None, f"UID {last_uid + 1}:*")
    out = []
    for uid in (data[0].split() if data and data[0] else []):
        uid_i = int(uid)
        if uid_i <= last_uid:
            continue
        typ, msg_data = m.uid("fetch", uid, "(RFC822)")
        if not msg_data or not msg_data[0]:
            continue
        msg = email.message_from_bytes(msg_data[0][1])
        out.append((uid_i, _decode(msg.get("From")), _decode(msg.get("Subject")), _body(msg)))
    m.logout()
    return out


def match_application(sender: str, subject: str, body: str) -> Application | None:
    name, addr = parseaddr(sender)
    domain = addr.split("@")[-1].split(".")[-2] if "@" in addr else ""
    hay = norm(f"{name} {domain} {subject} {body[:1500]}")
    with db.session() as s:
        apps = list(s.exec(select(Application).where(Application.submitted_at.is_not(None))
                           .order_by(Application.submitted_at.desc()).limit(500)))
    best = None
    for a in apps:
        company = norm(a.company)
        if company and (f" {company} " in f" {hay} " or (domain and norm(domain) == company.replace(" ", ""))):
            if best is None:
                best = a
            if norm(a.title) and norm(a.title) in hay:
                return a
    return best


async def classify(subject: str, body: str) -> tuple[str, str]:
    text = f"{subject}\n{body}"
    hits = [status for status, rx in RULES if rx.search(text)]
    if AppStatus.REJECTED in hits and HYPOTHETICAL_REJECTION.search(text):
        hits.remove(AppStatus.REJECTED)
    if AppStatus.REJECTED in hits and AppStatus.OFFER not in hits:
        return AppStatus.REJECTED, ""  # rejections often thank you for applying, too
    # "Update on your application" that only matched the thank-you wording is usually a decision the phrase list
    # missed (Ripple's rejection was filed as a confirmation): let the model read it instead of trusting one hit.
    if len(hits) == 1 and not (hits[0] == AppStatus.CONFIRMED and DECISION_SUBJECT.search(subject)):
        return hits[0], ""
    # Ambiguous (e.g. "thanks for applying — we'll reach out to schedule an interview if…"): ask the model.
    result = await complete_json(
        f"Classify this recruiting email.\nSUBJECT: {subject}\nBODY: {body[:3000]}\n"
        'Return {"status": "confirmed|rejected|assessment|interview|offer|other", "summary": "one line"}',
        fast=True)
    status = result.get("status", "other")
    return (status if status in RANK else "other"), result.get("summary", "")


def _rule_class(subject: str, body: str) -> str:
    hits = [status for status, rx in RULES if rx.search(f"{subject}\n{body}")]
    if AppStatus.REJECTED in hits and HYPOTHETICAL_REJECTION.search(f"{subject}\n{body}"):
        hits.remove(AppStatus.REJECTED)
    return hits[0] if len(hits) == 1 else (AppStatus.REJECTED if AppStatus.REJECTED in hits else "other")


def _store(key: str, received_at, sender: str, subject: str, body: str, status: str, summary: str,
           app: Application | None) -> bool:
    """Save the email for the Emails tab. Returns False if it was already stored."""
    from ..models import Email
    with db.session() as s:
        if s.exec(select(Email).where(Email.message_key == key)).first():
            return False
        s.add(Email(message_key=key, received_at=received_at or utcnow(), sender=sender[:300], subject=subject[:500],
                    snippet=body[:1500], classification=status, summary=summary[:300],
                    application_id=app.id if app else None, job_id=app.job_id if app else None,
                    company=app.company if app else ""))
        s.commit()
    return True


async def _process(sender: str, subject: str, body: str, key: str = "", received_at=None) -> None:
    app = match_application(sender, subject, body)
    key = key or f"{sender}|{subject}|{body[:200]}"
    if not app:
        _store(key, received_at, sender, subject, body, _rule_class(subject, body), "", None)  # no AI cost
        return
    status, summary = await classify(subject, body)
    if not _store(key, received_at, sender, subject, body, status, summary, app):
        return  # already processed (backfill or repeat poll)
    if status == "other" or RANK.get(status, 0) < RANK.get(app.status, 0):
        return
    app.status = status
    app.last_response_at = utcnow()
    app.response_summary = summary or subject[:200]
    db.save(app)
    db.log(f"📬 {app.company}: {status} — {subject[:80]}", kind="inbox",
           level="success" if status in (AppStatus.INTERVIEW, AppStatus.OFFER, AppStatus.ASSESSMENT) else "info",
           job_id=app.job_id)
    _RUN.append((status, app.company, app.title, subject))
    if status in (AppStatus.INTERVIEW, AppStatus.ASSESSMENT, AppStatus.OFFER):
        # Good news can't wait for the digest.
        await telegram.send(f"🎉 <b>{esc(status.title())}</b> — {esc(app.title)} at {esc(app.company)}\n"
                            f"<i>{esc(subject)}</i>")
    # Rejections and confirmations are reported in the digest at the end of the check (every decision is reported,
    # not only the good ones: he must be able to trust the pipeline's picture).


def _from_ms(ms: int):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


async def backfill(days: int = 30) -> int:
    """Load the last N days of the inbox into the Emails tab (and update statuses)."""
    import time
    from . import gmail_api
    before = _count_emails()
    since = int((time.time() - days * 86400) * 1000)
    for ts, sender, subject, body in await asyncio.to_thread(gmail_api.fetch_since, since, 200):
        await _process(sender, subject, body, key=f"gmail:{ts}:{subject[:80]}", received_at=_from_ms(ts))
    return _count_emails() - before


def _count_emails() -> int:
    from sqlmodel import func
    from ..models import Email
    with db.session() as s:
        return s.exec(select(func.count()).select_from(Email)).one()


# Outcomes found during the current check, reported as one Telegram digest at the end (Ammar 2026-10-14:
# "a cron job that checks every 12 hours to see if any rejections or acceptances came in").
_RUN: list[tuple[str, str, str, str]] = []  # (status, company, title, subject)


def _due() -> bool:
    """The inbox is read every inbox.poll_minutes, measured from the last completed check (kept in the database),
    so a bot restart doesn't trigger an extra check or a duplicate digest."""
    from datetime import datetime, timedelta, timezone
    from ..config import settings
    last = db.kv_get("inbox_last_check_at")
    if not last:
        return True
    try:
        then = datetime.fromisoformat(last)
    except ValueError:
        return True
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - then >= timedelta(minutes=settings().inbox.poll_minutes * 0.97)


def digest_text(rows: list[tuple[str, str, str, str]], hours: int) -> str:
    """One message per check: decisions first, then confirmations; says so when nothing came in."""
    if not rows:
        return f"📬 <b>Inbox check</b> (every {hours} h): no new decisions or replies."
    order = [AppStatus.OFFER, AppStatus.INTERVIEW, AppStatus.ASSESSMENT, AppStatus.REJECTED, AppStatus.CONFIRMED]
    icons = {AppStatus.OFFER: "🎉", AppStatus.INTERVIEW: "🎉", AppStatus.ASSESSMENT: "📝", AppStatus.REJECTED: "❌",
             AppStatus.CONFIRMED: "✅"}
    names = {AppStatus.OFFER: "Offers", AppStatus.INTERVIEW: "Interviews", AppStatus.ASSESSMENT: "Assessments",
             AppStatus.REJECTED: "Rejections", AppStatus.CONFIRMED: "Application confirmations"}
    lines = [f"📬 <b>Inbox check</b> (every {hours} h)"]
    for status in order:
        group = [r for r in rows if r[0] == status]
        if not group:
            continue
        lines.append(f"\n{icons[status]} <b>{names[status]} ({len(group)})</b>")
        for _, company, title, subject in group[:15]:
            lines.append(f"• {esc(company)} — {esc(title)}" + ("" if status == AppStatus.CONFIRMED else f"\n  <i>{esc(subject[:90])}</i>"))
    return "\n".join(lines)


async def check_inbox() -> str:
    from datetime import datetime, timezone
    from ..config import settings
    from . import gmail_api
    if not _due():
        return "not due yet"
    hours = max(1, round(settings().inbox.poll_minutes / 60))
    _RUN.clear()
    if gmail_api.configured():
        try:
            await _check_api(gmail_api)
            db.kv_set("gmail_reauth_notified", False)
        except gmail_api.NeedsReauth:
            # Reported on every scheduled check (not once): a silent inbox reader hid a week of rejections in Oct 2026.
            db.log("Gmail connection expired — run: resumebot gmail-auth (or set GMAIL_APP_PASSWORD)", level="warning", kind="inbox")
            await telegram.send("🔑 <b>Inbox check skipped: Gmail needs reconnecting.</b>\n"
                                "On the Mac run:\n<code>cd ~/Documents/Resume\\ Bot && .venv/bin/resumebot gmail-auth</code>\n"
                                "or put a Google app password in .env as GMAIL_APP_PASSWORD (it never expires).")
            db.kv_set("inbox_last_check_at", datetime.now(timezone.utc).isoformat())
            return "Gmail needs reconnecting"
    else:
        await _check_imap()
    db.kv_set("inbox_last_check_at", datetime.now(timezone.utc).isoformat())
    await telegram.send(digest_text(list(_RUN), hours))
    found = len(_RUN)
    _RUN.clear()
    return f"checked: {found} update(s)"


async def _check_api(gmail_api) -> None:
    last_ts = int(db.kv_get("gmail_last_ts", 0))
    if last_ts == 0:
        import time
        db.kv_set("gmail_last_ts", int(time.time() * 1000))  # start from now
        db.log("Inbox tracker connected (Gmail API)", kind="inbox", level="success")
        return
    for ts, sender, subject, body in await asyncio.to_thread(gmail_api.fetch_since, last_ts):
        await _process(sender, subject, body, key=f"gmail:{ts}:{subject[:80]}", received_at=_from_ms(ts))
        db.kv_set("gmail_last_ts", ts)


async def _check_imap() -> None:
    last_uid = int(db.kv_get("gmail_last_uid", 0))
    if last_uid == 0:
        # First run: start from now, don't re-process the whole mailbox.
        msgs = await asyncio.to_thread(fetch_new, 0)
        db.kv_set("gmail_last_uid", max((u for u, *_ in msgs), default=0))
        db.log("Inbox tracker connected", kind="inbox", level="success")
        return
    msgs = await asyncio.to_thread(fetch_new, last_uid)
    for uid, sender, subject, body in msgs:
        await _process(sender, subject, body, key=f"imap:{uid}")
        db.kv_set("gmail_last_uid", uid)
