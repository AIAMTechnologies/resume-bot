"""Staffing-agency job feeds for the contract track (Ammar, 2026-10-13: "find contracts with hourly rates").

Hourly contracts in Canada are posted almost only by agencies. Each adapter here reads an agency's public feed
(no login) and applies on the agency's own form or API. The posting's company is the agency; the end client,
when the text names it, stays in the description for the scorer.

GTT (Global Technical Talent, careers.gttit.com): documented in https://careers.gttit.com/ai.txt —
  discovery  GET /api/jobs?country=CA&limit=200&page=N   (payRateMin/Max per hour, CAD; refreshed from JobDiva)
             GET /api/jobs/{jobId}                      (full description)
  apply      POST /api/upload-resume (multipart, "resume") -> resumeToken
             POST /api/job-applications (json: jobId, firstName, lastName, email, phone, resumeToken, consentGiven)
  Their guidance: one application per candidate per job, real email, respect 429 Retry-After.
"""
from __future__ import annotations

import asyncio
import random
import re
from datetime import datetime, timezone

import httpx

from .. import db
from ..config import answers, settings
from .base import ApplyContext, ApplyResult, JobData, Source, strip_html

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/128.0 Safari/537.36", "Accept": "application/json"}


def _wanted(title: str) -> bool:
    from .extra_boards import _wanted as wanted
    return wanted(title)


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def rate_text(lo, hi, per: str = "Hour", currency: str = "CAD") -> str:
    """'CAD 90–108/hr' from the feed's numbers; '' when the agency hides the rate."""
    nums = [float(x) for x in (lo, hi) if x not in (None, "", 0)]
    if not nums:
        return ""
    unit = "/hr" if (per or "").lower().startswith("hour") else f"/{(per or 'year').lower()}"
    fmt = lambda v: f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"  # noqa: E731
    span = fmt(nums[0]) if len(nums) == 1 or nums[0] == nums[-1] else f"{fmt(min(nums))}–{fmt(max(nums))}"
    return f"{currency or 'CAD'} {span}{unit}"


class GTT(Source):
    name = "gtt"
    company = "GTT (Global Technical Talent)"
    base = "https://careers.gttit.com"
    countries = ("CA",)  # contracts are Canada-only; the US automation track isn't served by agency feeds yet
    max_details_per_run = 40

    async def discover(self, titles: list[str]) -> list[JobData]:
        out: list[JobData] = []
        async with httpx.AsyncClient(headers=UA, timeout=30, follow_redirects=True) as client:
            with db.session() as s:
                from sqlmodel import select
                from ..models import Job
                known = set(s.exec(select(Job.external_id).where(Job.source == self.name)))
            details = 0
            for country in self.countries:
                page = 1
                while True:
                    r = await client.get(f"{self.base}/api/jobs", params={"country": country, "limit": 200, "page": page})
                    r.raise_for_status()
                    data = r.json()
                    for j in data.get("jobs", []):
                        jid = str(j.get("jobId") or "")
                        if not jid or not _wanted(j.get("title", "")):
                            continue
                        jd = self._job(j)
                        if jid not in known and details < self.max_details_per_run:
                            try:
                                d = await client.get(f"{self.base}/api/jobs/{jid}")
                                d.raise_for_status()
                                jd = self._job({**j, **d.json()})
                            except Exception as e:  # noqa: BLE001 — the list record is enough to score on
                                db.log(f"GTT job {jid} detail failed: {e}", level="warning", source=self.name, kind="discover")
                            details += 1
                            await asyncio.sleep(random.uniform(0.4, 1.2))
                        out.append(jd)
                    if not (data.get("pagination") or {}).get("hasNext"):
                        break
                    page += 1
        return out

    def _job(self, j: dict) -> JobData:
        desc = strip_html(j.get("descriptionFormatted") or j.get("description") or "")
        work = (j.get("workType") or "").strip()
        location = j.get("location") or ", ".join(x for x in (j.get("city"), j.get("state")) if x)
        if work and work.lower() not in location.lower():
            location = f"{location} ({work})" if location else work
        salary = rate_text(j.get("payRateMin"), j.get("payRateMax"), j.get("payRatePer") or "Hour",
                           j.get("payRateCurrency") or "CAD") or (j.get("payRange") or j.get("salary") or "")
        extras = []
        if j.get("startDate") or j.get("endDate"):
            extras.append("Term: " + " to ".join(str(x)[:10] for x in (j.get("startDate"), j.get("endDate")) if x))
        if j.get("duration"):
            extras.append(f"Duration: {j['duration']}")
        if salary:
            extras.append(f"Pay rate: {salary}")
        head = "\n".join(extras)
        return JobData(
            source=self.name, external_id=str(j["jobId"]), company=self.company, title=j.get("title", "").strip(),
            url=j.get("url") or f"{self.base}/careers/job/{j['jobId']}",
            apply_url=j.get("applyUrl") or f"{self.base}/careers/job/{j['jobId']}#apply",
            location=location, remote=work.lower() == "remote", employment_type=j.get("employmentType") or j.get("type") or "Contract",
            description=f"{head}\n\n{desc}".strip(), salary=salary, posted_at=_ts(j.get("postedDate")),
        )

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        """GTT's documented direct-submission path (upload the tailored resume, then post the application); when
        that API fails (a 502 "try again in a few minutes" on 2026-10-13), the same data goes through their apply
        form in the bot's tab: named fields, a file input, one consent box, no CAPTCHA."""
        job = ctx.job
        try:  # the job page in the bot's tab, for the screenshot and the closed check
            await ctx.page.goto(job.url, wait_until="domcontentloaded", timeout=45_000)
            await ctx.human.pause(1.0, 2.5)
        except Exception:  # noqa: BLE001 — the API path doesn't need the page
            pass
        c = answers().get("contact", {})
        payload = {"jobId": job.external_id, "firstName": c.get("first_name", ""), "lastName": c.get("last_name", ""),
                   "email": c.get("email", ""), "phone": c.get("phone", ""), "consentGiven": True}
        if not all(payload[k] for k in ("firstName", "lastName", "email")):
            return ApplyResult(False, "contact first_name / last_name / email missing in answers.yaml")
        if ctx.dry_run:
            return ApplyResult(False, "dry run: would upload the resume and post the application (GTT API)")
        async with httpx.AsyncClient(headers={"User-Agent": UA["User-Agent"]}, timeout=60) as client:
            pdf = ctx.materials.resume_pdf
            with open(pdf, "rb") as fh:
                up = await client.post(f"{self.base}/api/upload-resume", files={"resume": (pdf.name, fh, "application/pdf")})
            if up.status_code == 429:
                return ApplyResult(False, f"GTT rate limit (retry after {up.headers.get('Retry-After', '?')} s)")
            token = (up.json() if "json" in up.headers.get("content-type", "") else {}).get("resumeToken") \
                if up.status_code < 400 else None
            if token:
                await asyncio.sleep(random.uniform(1.5, 3.5))
                r = await client.post(f"{self.base}/api/job-applications", json={**payload, "resumeToken": token})
                if r.status_code == 429:
                    return ApplyResult(False, f"GTT rate limit (retry after {r.headers.get('Retry-After', '?')} s)")
                if r.status_code < 400:
                    body = r.json() if "json" in r.headers.get("content-type", "") else {"raw": r.text[:300]}
                    receipt = body.get("applicationId") or body.get("id") or body.get("receipt") or body
                    return ApplyResult(True, f"GTT API receipt: {str(receipt)[:120]}", extra=self._extra())
                if r.status_code < 500:
                    return ApplyResult(False, f"application rejected: HTTP {r.status_code} {r.text[:300]}")
                why = f"API HTTP {r.status_code}"
            else:
                why = f"resume upload HTTP {up.status_code}" if up.status_code >= 400 else "resume upload returned no token"
        db.log(f"GTT {why} for {job.title} — using the apply form instead", source=self.name, kind="apply", job_id=job.id)
        return await self._apply_form(ctx, payload)

    def _extra(self) -> dict:
        return {"answers": {"Expected rate": answers().get("logistics", {}).get("desired_hourly_contract_cad", "")}}

    async def _apply_form(self, ctx: ApplyContext, payload: dict) -> ApplyResult:
        """The job page with the form open (#apply): firstName/lastName/email/phone/address1/city/state/zipcode,
        a file input named resume, a required consent checkbox, 'Submit Application'."""
        page, job, c = ctx.page, ctx.job, answers().get("contact", {})
        await page.goto(job.apply_url or f"{job.url}#apply", wait_until="domcontentloaded", timeout=45_000)
        await ctx.human.pause(1.5, 3.0)
        try:
            reject = page.get_by_role("button", name="Reject All")
            if await reject.count():
                await reject.first.click(timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        form = page.locator("form:has(input[name=firstName])").first
        try:
            await form.wait_for(state="visible", timeout=15_000)
        except Exception:  # noqa: BLE001 — the form opens from the Apply button when #apply didn't expand it
            try:
                await page.get_by_role("button", name="Apply Now").first.click(timeout=5000)
                await form.wait_for(state="visible", timeout=15_000)
            except Exception:
                return ApplyResult(False, "GTT apply form not found on the job page")
        values = {"firstName": payload["firstName"], "lastName": payload["lastName"], "email": payload["email"],
                  "phone": payload["phone"], "address1": c.get("address", ""), "city": c.get("city", ""),
                  "state": c.get("province_state", ""), "zipcode": c.get("postal_code", "")}
        for name, value in values.items():
            if value:
                await form.locator(f"input[name={name}]").fill(str(value))
                await ctx.human.pause(0.2, 0.6)
        await form.locator("input[type=file][name=resume], input#file-upload-input").set_input_files(str(ctx.materials.resume_pdf))
        await ctx.human.pause(1.0, 2.0)
        consent = form.locator("input[name=consent]")
        if await consent.count() and not await consent.is_checked():
            await consent.check(force=True)
        if ctx.dry_run:
            return ApplyResult(False, "dry run: GTT form filled, not submitted")
        await ctx.human.pause(1.0, 2.5)
        await form.locator("button[type=submit]").first.click()
        success = r"application (has been |was )?(submitted|received)|thank you for (applying|your application)|we('ve| have) received your application"
        for _ in range(15):
            await asyncio.sleep(2)
            text = await page.evaluate("document.body.innerText")
            if re.search(success, text, re.I):
                return ApplyResult(True, "GTT form: confirmation seen", extra=self._extra())
            if not await form.count() or not await form.is_visible():
                return ApplyResult(True, "GTT form: submitted (form closed)", extra=self._extra())
        errors = [t.strip() for t in await page.locator("[role=alert]:visible, [class*=error i]:visible").all_inner_texts() if t.strip()]
        return ApplyResult(False, "GTT form: no confirmation; " + ("; ".join(errors[:4]) if errors else "unknown state"))
