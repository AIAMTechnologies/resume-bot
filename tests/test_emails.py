"""Emails tab: every inbox email is stored and linked to its application; KPI tiles open lists."""
from uuid import uuid4

import httpx

from resumebot import db
from resumebot.engine import stats
from resumebot.inbox import gmail
from resumebot.models import Application, AppStatus, Email, Job, utcnow
from resumebot.web.app import app


async def test_inbox_emails_are_stored_and_linked(monkeypatch):
    company = f"Zeta{uuid4().hex[:6]}"
    job = db.save(Job(source="greenhouse", external_id=uuid4().hex, company=company, title="Security Analyst", url="u"))
    a = db.save(Application(job_id=job.id, source="greenhouse", company=company, title="Security Analyst",
                            submitted_at=utcnow(), status=AppStatus.SUBMITTED))
    body = f"Thank you for your interest in {company}. Unfortunately we will not be moving forward."
    await gmail._process(f"Talent <jobs@{company.lower()}.com>", "Your application", body, key=f"k-{company}")
    await gmail._process(f"Talent <jobs@{company.lower()}.com>", "Your application", body, key=f"k-{company}")  # repeat
    await gmail._process("News <news@example.com>", "Weekly digest", "nothing", key=f"n-{company}")
    rows = [e for e in stats.emails(q=company)]
    assert len(rows) == 1 and rows[0].application_id == a.id and rows[0].classification == AppStatus.REJECTED
    with db.session() as s:
        assert s.get(Application, a.id).status == AppStatus.REJECTED
        assert s.exec(db.select(Email).where(Email.message_key == f"n-{company}")).one().application_id is None
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    async with client:
        page = (await client.get("/emails")).text
        assert company in page and "❌ rejected" in page
        assert "Emails about this application" in (await client.get(f"/applications/{a.id}")).text
        today = (await client.get("/applications?when=today")).text
        assert "Applied today" in today and "Security Analyst" in today
        assert 'href="/applications?when=today"' in (await client.get("/partials/kpis")).text


async def test_application_receipt_with_future_rejection_boilerplate_is_confirmed():
    subject = "Thank you for applying to SentinelOne!"
    body = ("We received your application and look forward to reviewing it. "
            "If you are not selected for this position, we will keep your profile in our talent community.")
    status, _ = await gmail.classify(subject, body)
    assert status == AppStatus.CONFIRMED
    assert gmail._rule_class(subject, body) == AppStatus.CONFIRMED


async def test_receipt_that_describes_the_interview_process_is_a_confirmation_not_an_interview():
    from resumebot.inbox import gmail
    from resumebot.models import AppStatus
    body = ("Ammar your application is in! Thanks for taking the time to apply for the Director, Enterprise Security & IT "
            "position at Klue. Review Process: all of our applications are reviewed by humans. Interview Selection: our "
            "team will review your application and be in touch soon if we think your skills could be a match.")
    status, _ = await gmail.classify("Klue | We've got your application! Here's what to expect", body)
    assert status == AppStatus.CONFIRMED
    status, _ = await gmail.classify("Interview invitation - Security Manager", "We'd like to invite you to an interview. "
                                     "Please book a time: https://calendly.com/acme/30min")
    assert status == AppStatus.INTERVIEW


async def test_polite_rejection_that_thanks_you_for_applying_is_a_rejection():
    from resumebot.inbox import gmail
    from resumebot.models import AppStatus
    body = ("Hi Ammar, Thank you for taking the time to apply for the Senior Security Engineer position at Ripple. "
            "After careful review, we've decided to move forward with candidates whose experience more closely aligns "
            "with the needs of this role at this time. While we won't be progressing with your application for this "
            "position, we truly value your interest in Ripple.")
    status, _ = await gmail.classify("Ripple | Update on Your Application", body)
    assert status == AppStatus.REJECTED
    assert gmail._rule_class("Update on your application", body) == AppStatus.REJECTED
    for phrase in ["we have chosen to proceed with other applicants", "we will not be advancing your candidacy",
                   "you were not selected for this role", "we are unable to move forward at this time"]:
        assert gmail._rule_class("Your application", f"Thanks for applying. {phrase}.") == AppStatus.REJECTED


async def test_receipt_warning_that_silence_means_rejection_stays_a_confirmation():
    from resumebot.inbox import gmail
    from resumebot.models import AppStatus
    body = ("Thanks for applying to our Vulnerability Management Engineer position at SoFi! We've received your "
            "application and will review it as soon as possible. If you haven't heard an update on your application "
            "within 4 weeks, we've likely moved forward with other candidates.")
    status, _ = await gmail.classify("Ammar, thank you for applying to SoFi!", body)
    assert status == AppStatus.CONFIRMED


async def test_update_email_that_only_matches_thank_you_wording_is_read_by_the_model(monkeypatch):
    from resumebot.inbox import gmail
    from resumebot.models import AppStatus
    asked = []

    async def fake(prompt, **k):
        asked.append(prompt)
        return {"status": "rejected", "summary": "Role closed without hiring"}
    monkeypatch.setattr(gmail, "complete_json", fake)
    status, summary = await gmail.classify("An update on your application",
                                           "Thank you for applying. We have closed this requisition for now.")
    assert asked and status == AppStatus.REJECTED and "closed" in summary
    # an ordinary receipt is still decided by the rules alone (no AI call)
    asked.clear()
    status, _ = await gmail.classify("Thank you for applying to Acme", "We received your application.")
    assert status == AppStatus.CONFIRMED and not asked
