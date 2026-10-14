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
    nums = []
    for x in (lo, hi):
        try:
            v = float(str(x).replace(",", ""))
        except (TypeError, ValueError):
            continue
        if v > 0:
            nums.append(v)
    if not nums:
        return ""  # hidden rate ("0") or none
    per_l = (per or "").lower()
    if "hour" in per_l or per_l in ("hr", "h"):
        unit = "/hr"
    elif "year" in per_l or "annual" in per_l or not per_l:
        unit = "/year" if max(nums) >= 1000 else "/hr"  # unlabelled: a four-figure number is a salary
    else:
        unit = f"/{per_l.replace('per ', '').strip()}"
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


# ── Agencies whose feeds are public but whose forms need an account or a CAPTCHA ─────────────────────────────
# Discovery runs from the feed; the application is a prepared card (tailored resume + the actual posting link +
# the quoted rate) that Ammar submits on the agency's site. Raise is the exception: its form is account-less.

AGENCY_QUERIES = ["security", "cyber", "identity", "grc", "risk", "automation", "controls"]


def _canada_place(city: str, region: str, country: str = "") -> str:
    parts = [p for p in (city, region) if p]
    return ", ".join(parts) + (f", {country}" if country and country not in ("CA", "Canada") else "")


class _AgencyFeed(Source):
    """Shared plumbing: a set of search terms, de-duplication by id, one card per posting."""
    company = ""
    manual_note = "apply on the agency's site (account or CAPTCHA required) — the card has the actual posting and the rate"

    async def _search(self, client: httpx.AsyncClient, term: str) -> list[JobData]:
        raise NotImplementedError

    async def discover(self, titles: list[str]) -> list[JobData]:
        out: dict[str, JobData] = {}
        async with httpx.AsyncClient(headers=UA, timeout=40, follow_redirects=True) as client:
            for term in self._terms():
                try:
                    for jd in await self._search(client, term):
                        if jd.external_id not in out and _wanted(jd.title):
                            out[jd.external_id] = jd
                except Exception as e:  # noqa: BLE001 — one term failing shouldn't sink the run
                    db.log(f"{self.company} search '{term}' failed: {e}", level="warning", source=self.name, kind="discover")
                await asyncio.sleep(random.uniform(0.8, 2.0))
        return list(out.values())

    def _terms(self) -> list[str]:
        extra = [t for t in (getattr(settings().targets, "contract_titles", []) or []) if len(t.split()) <= 3]
        terms = AGENCY_QUERIES + random.sample(extra, k=min(3, len(extra))) if extra else AGENCY_QUERIES
        return list(dict.fromkeys(terms))

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        from .base import ManualRequired
        raise ManualRequired(self.manual_note)


# ── Raise (formerly Ian Martin) — raise.jobs, WordPress + Matador (Bullhorn/Salesforce sync) ────────────────

# "Pay Rate: $90.43/hour, depending on experience", "C$28 – C$30/Hour", "$75 to $98/hr IC / $75 to $84/hr CE". Only the
# money part is kept; a "Pay Rate: is based on ..." sentence (no figure) yields "".
RATE_LINE_RE = re.compile(r"pay rate:?\s*((?:CA|C|US)?\$\s?\d[\d,]*(?:\.\d+)?[^\n]{0,70}?)(?=\s*(?:,|\.(?!\d)|;|depending|based on|contract length|duration|location|work arrangement|security clearance|position overview|$))", re.I)
# "Location: Toronto, ON Duration: ..." or "• Location: Remote, Canada • Hours: ..." — stop at a bullet, a bracket, or the
# next "Label:" field.
LOCATION_LINE_RE = re.compile(r"(?i:location):?\s*([^•\n(]{3,60}?)(?=\s*(?:•|\(|$)|\s+[A-Z][a-z]+(?: [A-Z][a-z]+)?:)")


class Raise(_AgencyFeed):
    name = "raise"
    company = "Raise (Ian Martin)"
    base = "https://raise.jobs"
    manual_note = "Raise form needs the Turnstile check completed"
    COUNTRY_CANADA = 2606  # matador-countries term id

    async def _search(self, client: httpx.AsyncClient, term: str) -> list[JobData]:
        out: list[JobData] = []
        for page in (1, 2):
            r = await client.get(f"{self.base}/wp-json/wp/v2/matador-job-listings",
                                 params={"search": term, "per_page": 50, "page": page, "matador-countries": self.COUNTRY_CANADA,
                                         "_fields": "id,date,link,title,excerpt,content"})
            if r.status_code == 400:  # past the last page
                break
            r.raise_for_status()
            rows = r.json()
            for j in rows:
                out.append(self._job(j))
            if page >= int(r.headers.get("X-WP-TotalPages", "1") or 1):
                break
        return out

    def _job(self, j: dict) -> JobData:
        import html as _html
        title = _html.unescape(re.sub(r"<[^>]+>", "", (j.get("title") or {}).get("rendered", ""))).strip()
        body = strip_html((j.get("content") or {}).get("rendered", ""))
        flat = re.sub(r"\s+", " ", body)
        rate = ""
        m = RATE_LINE_RE.search(flat)
        if m:
            rate = m.group(1).strip(" .,;")
        loc = LOCATION_LINE_RE.search(flat)
        location = loc.group(1).strip(" .,;") if loc else "Canada"
        if len(location) > 50 or not re.search(r"[A-Za-z]{3}", location):
            location = "Canada"
        work = re.search(r"work arrangement:?\s*([^\n]{3,40}?)(?:\s(?:pay rate|duration|contract length|security)\b|$)", flat, re.I)
        remote = bool(re.search(r"\bremote\b", (work.group(1) if work else "") + " " + location, re.I))
        link = j.get("link") or ""
        return JobData(source=self.name, external_id=str(j["id"]), company=self.company, title=title, url=link,
                       apply_url=link.rstrip("/") + "/apply/", location=location, remote=remote,
                       # Raise is a contract shop: anything not described as a permanent position counts as a contract.
                       employment_type="Permanent" if re.search(r"permanent|full[- ]time position", flat, re.I)
                       and not re.search(r"contract length|duration:", flat, re.I) else "Contract",
                       description=body, salary=rate, posted_at=_ts(j.get("date")))

    # 2026-10-13 11:11: the first automated submission came back "You encountered a problem. Contact the site
    # administrator" (the POST is rejected without a Turnstile token). Until that is understood, Raise postings become
    # prepared cards like the other agencies; set RAISE_FORM = True to try the form again.
    RAISE_FORM = False

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        """Account-less Matador form (name, email, phone, resume, privacy box, honeypot 'job-seeker') behind a
        Cloudflare Turnstile widget. The bot fills everything and submits; if Turnstile wants a human, the tab is
        handed to Ammar (🔐) like a Greenhouse code — never solved by the bot."""
        if not self.RAISE_FORM:
            from .base import ManualRequired
            raise ManualRequired("Raise's form rejects automated submissions — apply from the card (account-less, 1 minute)")
        from .ats_boards import HANDOFF_MINUTES
        from ..notify import telegram
        page, job, c = ctx.page, ctx.job, answers().get("contact", {})
        await page.goto(job.apply_url or job.url.rstrip("/") + "/apply/", wait_until="domcontentloaded", timeout=45_000)
        await ctx.human.pause(1.5, 3.0)
        try:
            btn = page.locator("button.wcc-btn-reject, button[aria-label='Reject All']")
            if await btn.count():
                await btn.first.click(timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        form = page.locator("form#matador-application-form")
        if not await form.count():
            from .base import PostingClosed
            if re.search(r"no longer available|position (has been )?filled|not found", await page.evaluate("document.body.innerText"), re.I):
                raise PostingClosed(page.url)
            return ApplyResult(False, "Raise application form not found")
        name = " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x)
        await form.locator("input[name=name]").fill(name)
        await form.locator("input[name=email]").fill(c.get("email", ""))
        if c.get("phone"):
            await form.locator("input[name=phone]").fill(c["phone"])
        await form.locator("input[name=resume]").set_input_files(str(ctx.materials.resume_pdf))
        box = form.locator("input[type=checkbox][name='privacy_policy_opt_in[]']")  # a hidden input shares the name
        if await box.count() and not await box.first.is_checked():
            await box.first.check(force=True)
        if ctx.dry_run:
            return ApplyResult(False, "dry run: Raise form filled, not submitted")
        await ctx.human.pause(2.0, 4.0)  # Turnstile usually clears itself while the form is being filled
        await form.locator("input#matador-submit, input[name=matador-submit]").click()
        success = r"thank you for (applying|your application)|application (has been |was )?(submitted|received)|we('ve| have) received"
        for _ in range(10):
            await asyncio.sleep(2)
            if re.search(success, await page.evaluate("document.body.innerText"), re.I):
                return ApplyResult(True, "Raise: confirmation seen", extra=self._extra())
        text = await page.evaluate("document.body.innerText")
        if re.search(r"turnstile|captcha|verify you are human|complete the (security )?check", text, re.I) or await form.count():
            try:
                await page.bring_to_front()
            except Exception:  # noqa: BLE001
                pass
            db.log(f"🔐 Waiting for you: Raise wants the Turnstile check for {job.title} — in the open Chrome tab, "
                   f"complete it and click Submit Application ({HANDOFF_MINUTES} min)", level="warning",
                   source=self.name, kind="apply", job_id=job.id)
            await telegram.send(f"🔐 <b>Raise</b> — {job.title}\nThe form is filled in Chrome on your Mac; the Turnstile "
                                f"check needs you. Complete it and click <b>Submit Application</b>. I'll wait {HANDOFF_MINUTES} minutes.")
            for _ in range(HANDOFF_MINUTES * 30):
                await asyncio.sleep(2)
                if re.search(success, await page.evaluate("document.body.innerText"), re.I):
                    return ApplyResult(True, "Raise: submitted after you completed the check", extra=self._extra())
            return ApplyResult(False, f"Turnstile check not completed within {HANDOFF_MINUTES} min")
        return ApplyResult(False, "Raise: no confirmation after submit")

    def _extra(self) -> dict:
        return {"answers": {"Expected rate": answers().get("logistics", {}).get("desired_hourly_contract_cad", "")}}


# ── Randstad Canada — randstad.ca, server-rendered search with the Elasticsearch hits embedded ──────────────

class Randstad(_AgencyFeed):
    name = "randstad"
    company = "Randstad Canada"
    base = "https://www.randstad.ca"
    manual_note = "Randstad's apply form needs an account/CAPTCHA — submit from the card"

    max_details_per_run = 40

    async def discover(self, titles: list[str]) -> list[JobData]:
        jobs = await super().discover(titles)
        # Search hits carry a ~500-character description; the detail page embeds the full one (jobData).
        with db.session() as s:
            from sqlmodel import select
            from ..models import Job
            known = set(s.exec(select(Job.external_id).where(Job.source == self.name)))
        fresh = [j for j in jobs if j.external_id not in known][: self.max_details_per_run]
        async with httpx.AsyncClient(headers=UA, timeout=40, follow_redirects=True) as client:
            for jd in fresh:
                try:
                    r = await client.get(jd.url)
                    r.raise_for_status()
                    full = self.parse(r.text, key="jobData")
                    if full and len(full[0].description) > len(jd.description):
                        jd.description = full[0].description
                except Exception as e:  # noqa: BLE001 — the short text still scores
                    db.log(f"Randstad detail failed for {jd.title}: {e}", level="warning", source=self.name, kind="discover")
                await asyncio.sleep(random.uniform(0.6, 1.5))
        return jobs

    async def _search(self, client: httpx.AsyncClient, term: str) -> list[JobData]:
        out: list[JobData] = []
        slug = re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")
        for page in (1, 2):
            url = f"{self.base}/jobs/contract/q-{slug}/" + (f"page-{page}/" if page > 1 else "")
            r = await client.get(url)
            if r.status_code == 404:
                break
            r.raise_for_status()
            hits = self.parse(r.text)
            out += hits
            if len(hits) < 30:
                break
        return out

    def parse(self, html_text: str, key: str = "searchResults") -> list[JobData]:
        import json
        i = html_text.find("__ROUTE_DATA__")
        if i < 0:
            return []
        data, _ = json.JSONDecoder().raw_decode(html_text[html_text.find("{", i):])
        hits = ((data.get(key) or {}).get("hits") or {}).get("hits") or []
        out = []
        for h in hits:
            s = h.get("_source") or {}
            ji, jl, sal, jd = s.get("JobInformation") or {}, s.get("JobLocation") or {}, s.get("Salary") or {}, s.get("JobDates") or {}
            bx = s.get("BlueXSanitized") or {}
            jid = str(h.get("_id") or "")
            if not jid or not ji.get("Title"):
                continue
            path = f"/jobs/{bx.get('Title', '')}_{bx.get('City', '')}_{jid}/"
            m = re.search(r'"url":"(/jobs/[^"]+)"', s.get("dataLayerApplyClick") or "")
            if m:
                path = m.group(1)
            per = (sal.get("CompensationType") or "").lower()
            unit = "Hour" if "hour" in per else ("Year" if "year" in per or "annual" in per else per.replace("per ", "").title() or "Year")
            rate = "" if sal.get("HideSalaryMin") == "true" and sal.get("HideSalaryMax") == "true" else \
                rate_text(sal.get("SalaryMin"), sal.get("SalaryMax"), unit, "CAD")
            desc = strip_html(ji.get("Description") or "")
            head = [f"Job type: {ji['JobType']}" if ji.get("JobType") else "", f"Duration: {ji['Duration']}" if ji.get("Duration") else "",
                    f"Pay rate: {rate}" if rate else ""]
            out.append(JobData(
                source=self.name, external_id=jid, company=self.company, title=str(ji["Title"]).strip(),
                url=self.base + path, apply_url=self.base + path,
                location=_canada_place(jl.get("City") or "", jl.get("Region") or ""), remote=bool(re.search(r"\bremote\b", desc[:600], re.I)),
                employment_type=ji.get("JobType") or "", description="\n".join(x for x in head if x) + "\n\n" + desc,
                salary=rate, posted_at=_ts(jd.get("DateCreated"))))
        return out


# ── Hays Canada — mapi.hays.com (anonymous token, then search) ────────────────────────────────────────────

class Hays(_AgencyFeed):
    name = "hays"
    company = "Hays Canada"
    api = "https://mapi.hays.com/jobportalapi"
    manual_note = "Hays applications go through their portal account — submit from the card (recruiter email is in the posting text)"

    async def _token(self, client: httpx.AsyncClient) -> tuple[str, str]:
        r = await client.post(f"{self.api}/ext/ns/ca/en/jobportal/usermanagement/create/v1/token", json={},
                              headers={"Content-Type": "application/json"})
        r.raise_for_status()
        d = r.json().get("data") or {}
        return d.get("token", ""), d.get("userSession", "")

    async def discover(self, titles: list[str]) -> list[JobData]:
        out: dict[str, JobData] = {}
        async with httpx.AsyncClient(headers=UA, timeout=40) as client:
            try:
                token, session = await self._token(client)
            except Exception as e:  # noqa: BLE001
                db.log(f"Hays token failed: {e}", level="warning", source=self.name, kind="discover")
                return []
            hdr = {"Authorization": f"Bearer {token}", "x-session": session, "x-auth": "3445567779875544",
                   "activityurl": "/job-search", "Content-Type": "application/json", "Origin": "https://www.hays.ca"}
            for term in self._terms():
                for job_type in ("C", "P"):  # contracts first, permanent too (manager roles with posted salaries)
                    body = {"facetLocation": "", "flexibleWorking": "false", "fullTime": "false", "industry": [], "isSponsored": False,
                            "jobType": [job_type], "partTime": "false", "query": term, "locations": "", "salMax": "", "salMin": "",
                            "sortType": "", "specialismId": "", "subSpecialismId": "", "typeOnlyFilter": "", "userAgent": "-Desktop",
                            "radius": 100, "isCrossCountry": True, "isResponseCountry": False, "responseSiteLocale": "",
                            "pageToken": "0", "jobId": "", "jobRefrence": "", "crossCountryUrl": "", "payType": "", "type": "search",
                            "cookieDomain": ".hays.ca"}
                    try:
                        r = await client.post(f"{self.api}/int/s/ca/en/jobportal/job/browse/v1/jobsweb", json=body, headers=hdr)
                        r.raise_for_status()
                        for j in ((r.json().get("data") or {}).get("result") or {}).get("jobs") or []:
                            jd = self._job(j)
                            if jd and jd.external_id not in out and _wanted(jd.title):
                                out[jd.external_id] = jd
                    except Exception as e:  # noqa: BLE001
                        db.log(f"Hays search '{term}' ({job_type}) failed: {e}", level="warning", source=self.name, kind="discover")
                    await asyncio.sleep(random.uniform(0.8, 1.8))
        return list(out.values())

    def _job(self, j: dict) -> JobData | None:
        nf = {k: (v.get("values") or [""])[0] for k, v in (j.get("nonFilterableCustomFields") or {}).items() if isinstance(v, dict)}
        jid = nf.get("JobId") or ""
        if not jid:
            return None
        per = (nf.get("CompensationType") or "").lower()
        unit = "Hour" if per.startswith("hour") else "Year"
        rate = rate_text((j.get("compensationAmountMin") or {}).get("units"), (j.get("compensationAmountMax") or {}).get("units"), unit,
                         nf.get("SalaryCurrency") or "CAD")
        contract = nf.get("xjobType") == "C"
        desc = strip_html(j.get("description") or j.get("responsibilities") or "")
        head = [f"Job type: {'Contract' if contract else 'Permanent'}", f"Pay rate: {rate}" if rate else "",
                f"Recruiter: {nf.get('JobOwnerName', '')} {nf.get('ConsultantEmail', '')}".strip()]
        pub = j.get("publishDate") or {}
        posted = None
        if pub.get("year"):
            posted = datetime(int(pub["year"]), int(pub["month"]), int(pub["day"]), tzinfo=timezone.utc)
        url = j.get("jobRequisitionId") or f"https://www.hays.ca/job-detail/{jid}"
        location = j.get("location") or ", ".join(j.get("locations") or [])
        return JobData(source=self.name, external_id=jid, company=self.company, title=(j.get("title") or "").strip(), url=url,
                       apply_url=url, location=f"{location}, Canada" if "canada" not in location.lower() else location,
                       remote=bool(j.get("allowTelecommute")) or bool(re.search(r"\bremote\b", location, re.I)),
                       employment_type="Contract" if contract else "Permanent",
                       description="\n".join(x for x in head if x) + "\n\n" + desc, salary=rate, posted_at=posted)


# ── Robert Half Canada — jobSearchServlet (structured hourly rates for Temp roles) ───────────────────────────

class RobertHalf(_AgencyFeed):
    name = "roberthalf"
    company = "Robert Half"
    manual_note = "Robert Half's apply flow is behind reCAPTCHA — submit from the card"

    async def _search(self, client: httpx.AsyncClient, term: str) -> list[JobData]:
        body = {"country": "CA", "keywords": term, "location": "", "distance": "50", "remote": "No", "remoteText": "",
                "languagecodes": [], "source": ["Salesforce"], "city": [], "emptype": ["Temp", "Temp to Perm"], "lobid": [],
                "jobtype": "", "postedwithin": "", "timetype": "", "pagesize": 50, "pagenumber": 1, "sortby": "RELEVANCE_DESC",
                "mode": "", "payratemin": 0, "includedoe": ""}
        r = await client.post("https://www.roberthalf.com/bin/jobSearchServlet", json=body,
                              headers={"Content-Type": "application/json", "Origin": "https://www.roberthalf.com",
                                       "Referer": "https://www.roberthalf.com/ca/en/jobs"})
        r.raise_for_status()
        return [self._job(j) for j in r.json().get("jobs") or [] if j.get("unique_job_number")]

    def _job(self, j: dict) -> JobData:
        per = (j.get("payrate_period") or "").lower()
        rate = rate_text(j.get("payrate_min") or None, j.get("payrate_max") or None, "Hour" if per.startswith("hour") else "Year",
                         j.get("salary_currency") or "CAD")
        desc = strip_html((j.get("description") or "") + "\n" + (j.get("skills") or ""))
        head = [f"Job type: {j.get('emptype', '')}", f"Pay rate: {rate}" if rate else "",
                f"Term: {str(j.get('date_start', ''))[:10]} to {str(j.get('date_end', ''))[:10]}" if j.get("date_start") else ""]
        return JobData(source=self.name, external_id=str(j["unique_job_number"]), company=self.company,
                       title=(j.get("jobtitle") or "").strip(), url=j.get("job_detail_url") or "", apply_url=j.get("job_detail_url") or "",
                       location=_canada_place(j.get("city") or "", j.get("stateprovince") or ""),
                       remote=(j.get("remote") or "").lower() in ("yes", "true"), employment_type=j.get("emptype") or "",
                       description="\n".join(x for x in head if x) + "\n\n" + desc, salary=rate, posted_at=_ts(j.get("date_posted")))


# ── Procom — myprocom-portal.procomservices.com (server-rendered cards; JSON-LD on the detail page) ─────────

class Procom(_AgencyFeed):
    name = "procom"
    company = "Procom"
    base = "https://myprocom-portal.procomservices.com"
    manual_note = "Procom applications need a portal account — submit from the card"
    max_details_per_run = 80

    async def discover(self, titles: list[str]) -> list[JobData]:
        out: dict[str, JobData] = {}
        details = 0
        async with httpx.AsyncClient(headers={**UA, "Accept": "text/html"}, timeout=40, follow_redirects=True) as client:
            with db.session() as s:
                from sqlmodel import select
                from ..models import Job
                known = set(s.exec(select(Job.external_id).where(Job.source == self.name)))
            for term in self._terms():
                for page in (1, 2):
                    try:
                        r = await client.get(f"{self.base}/jobs", params={"keyword": term, "page": page})
                        r.raise_for_status()
                        cards = self.parse_cards(r.text)
                    except Exception as e:  # noqa: BLE001
                        db.log(f"Procom search '{term}' failed: {e}", level="warning", source=self.name, kind="discover")
                        break
                    for jd in cards:
                        if jd.external_id in out or not _wanted(jd.title):
                            continue
                        if jd.external_id not in known and details < self.max_details_per_run:
                            try:
                                d = await client.get(jd.url)
                                d.raise_for_status()
                                self.enrich(jd, d.text)
                            except Exception as e:  # noqa: BLE001
                                db.log(f"Procom detail failed for {jd.title}: {e}", level="warning", source=self.name, kind="discover")
                            details += 1
                            await asyncio.sleep(random.uniform(0.6, 1.5))
                        out[jd.external_id] = jd
                    if len(cards) < 20:
                        break
                    await asyncio.sleep(random.uniform(0.8, 2.0))
        return list(out.values())

    def parse_cards(self, html_text: str) -> list[JobData]:
        import html as _html
        text = re.sub(r"<style[^>]*>.*?</style>", "", html_text, flags=re.S)
        out = []
        for jid, body in re.findall(r'<article[^>]*data-job-id="([^"]+)"[^>]*>(.*?)</article>', text, re.S):
            bits = [_html.unescape(x).strip() for x in re.sub(r"<[^>]+>", "|", body).split("|") if x.strip()]
            href = re.search(r'href="(/jobs/[^"]+)"', body)
            when = re.search(r'dateTime="([^"]+)"', body)
            if not href or len(bits) < 4:
                continue
            work = bits[0] if bits[0] in ("Remote", "Hybrid", "On-site", "Onsite", "On-Site") else ""
            title = bits[1] if work else bits[0]
            rate = next((b for b in bits if re.search(r"\$\s?\d", b)), "")
            place = next((b for b in bits if re.search(r", [A-Z]{2}$", b)), "")
            client = bits[2] if work else bits[1]
            if rate and "USD" in rate or re.search(r", (AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY)$", place) and "CAD" not in rate:
                continue  # US postings (USD rates / US states): not the contract track
            rate = re.sub(r"\s*CAD\s*", " ", rate.replace("$", "")).strip()
            rate = f"CAD {rate}" if rate else ""
            out.append(JobData(source=self.name, external_id=jid, company=self.company if client in ("Procom", "") else f"Procom ({client})",
                               title=title, url=self.base + href.group(1), apply_url=self.base + href.group(1),
                               location=f"{place} ({work})" if work and place else place or work, remote=work == "Remote",
                               employment_type="Contract", salary=rate, posted_at=_ts(when.group(1) if when else None),
                               description=f"Pay rate: {rate}" if rate else ""))
        return out

    def enrich(self, jd: JobData, html_text: str) -> None:
        import json
        for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', html_text, re.S):
            try:
                d = json.loads(m.group(1))
            except ValueError:
                continue
            if d.get("@type") != "JobPosting":
                continue
            desc = strip_html(d.get("description") or "")
            bs = (d.get("baseSalary") or {}).get("value") or {}
            if bs.get("minValue") or bs.get("maxValue"):
                jd.salary = rate_text(bs.get("minValue"), bs.get("maxValue"), "Hour" if (bs.get("unitText") or "").upper() == "HOUR" else "Year",
                                      (d.get("baseSalary") or {}).get("currency") or "CAD")
            addr = (d.get("jobLocation") or {}).get("address") or {}
            if addr.get("addressLocality"):
                jd.location = _canada_place(addr.get("addressLocality", ""), addr.get("addressRegion", ""), addr.get("addressCountry", ""))
            jd.employment_type = "Contract" if (d.get("employmentType") or "").upper() in ("CONTRACTOR", "TEMPORARY") else (d.get("employmentType") or jd.employment_type)
            jd.description = (f"Pay rate: {jd.salary}\n\n" if jd.salary else "") + desc
            jd.posted_at = _ts(d.get("datePosted")) or jd.posted_at
            return


# ── S.i. Systems — webapi.sisystems.com (Canada's largest IT contract agency; rates are "Negotiable") ─────────

def _short_title(title: str) -> str:
    """'Senior GRC Analyst (10+ years) to support CCSPA compliance …' -> 'Senior GRC Analyst'."""
    t = re.split(r"\s*\((?=[^)]*\d)|\s+to\s+(?=[a-z])|\s+-\s+ID:", title.strip(), maxsplit=1)[0]
    return t.strip(" -,") or title.strip()


class SISystems(_AgencyFeed):
    name = "sisystems"
    company = "S.i. Systems"
    api = "https://webapi.sisystems.com/publicportalservice.svc"
    OE = "F6CD0F3539C93A9A"
    # Constants from S.i. Systems' own public portal bundle, sent by every browser that opens their job board.
    GATEWAY = {"gatewayId": "rxH4mJUatb6xYYpXsJsaAw==", "gatewayPwd": "D1MajGi5bVtuY5GVSx6nyQ=="}
    manual_note = "S.i. Systems applications need a portal account — submit from the card"
    max_details_per_run = 40

    async def discover(self, titles: list[str]) -> list[JobData]:
        out: dict[str, JobData] = {}
        details = 0
        with db.session() as s:
            from sqlmodel import select
            from ..models import Job
            known = set(s.exec(select(Job.external_id).where(Job.source == self.name)))
        async with httpx.AsyncClient(headers={**UA, **self.GATEWAY}, timeout=40) as client:
            for term in self._terms():
                body = {"LocationId": "0", "OpportunityTypeId": "657", "specializationId": "0", "EmployerId": "0",
                        "OrderByColumn": "date", "Sorting": "desc", "KeyWords": term, "currentPageNo": "1",
                        "recordsPerPage": "50", "CandidateID": "0", "OE": self.OE}
                try:
                    r = await client.post(f"{self.api}/jobs/jobsearch", json=body)
                    r.raise_for_status()
                    rows = r.json() or []
                except Exception as e:  # noqa: BLE001
                    db.log(f"S.i. Systems search '{term}' failed: {e}", level="warning", source=self.name, kind="discover")
                    continue
                for j in rows:
                    jd = self._job(j)
                    if jd.external_id in out or not _wanted(jd.title):
                        continue
                    if jd.external_id not in known and details < self.max_details_per_run and j.get("EncryptedJobId"):
                        try:
                            d = await client.get(f"{self.api}/jobs/jobdetails/{self.OE}/en/{j['EncryptedJobId']}/0")
                            d.raise_for_status()
                            info = d.json()
                            info = info[0] if isinstance(info, list) and info else info
                            self._enrich(jd, info or {})
                        except Exception as e:  # noqa: BLE001
                            db.log(f"S.i. Systems detail failed for {jd.title}: {e}", level="warning", source=self.name, kind="discover")
                        details += 1
                        await asyncio.sleep(random.uniform(0.4, 1.0))
                    out[jd.external_id] = jd
                await asyncio.sleep(random.uniform(0.8, 1.6))
        return list(out.values())

    def _job(self, j: dict) -> JobData:
        client = (j.get("CompanyName") or "").strip()
        full = (j.get("JobTitle") or "").strip()
        rate = re.sub(r"\s+", " ", j.get("PayRate") or "").strip()
        rate = "" if "negotiable" in rate.lower() else rate
        when = None
        try:
            when = datetime.strptime((j.get("JobCreatedDate") or "").strip(), "%Y-%m-%d %I:%M:%S %p").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        url = f"https://www.sisystems.com/search-it-jobs/?jobid={j.get('JobId')}"
        head = [f"End client: {client}" if client else "", f"Full title: {full}" if full != _short_title(full) else "",
                f"Job type: {j.get('JobType', '')}", f"Expertise: {j.get('Expertise', '')}"]
        return JobData(source=self.name, external_id=str(j.get("JobId")), company=f"S.i. Systems ({client})" if client else self.company,
                       title=_short_title(full), url=url, apply_url=url,
                       # S.i. Systems posts Canadian roles only; "Multiple Locations" means several Canadian cities.
                       location=f"{j.get('Location') or 'Canada'}, Canada" if "canada" not in (j.get("Location") or "").lower() else j.get("Location"),
                       remote="remote" in (j.get("Location") or "").lower(),
                       employment_type=j.get("JobType") or "Contract", salary=rate, posted_at=when,
                       description="\n".join(x for x in head if x) + "\n\n" + strip_html(j.get("Description") or ""))

    def _enrich(self, jd: JobData, info: dict) -> None:
        extra = [f"Work environment: {info['WorkEnvironment']}" if info.get("WorkEnvironment") else "",
                 f"Term: {info.get('JobStartDate', '')} to {info.get('JobEndDate', '')}" if info.get("JobStartDate") else "",
                 f"Must have: {strip_html(info['NiceHave'])}" if info.get("NiceHave") else ""]
        desc = strip_html(info.get("JobDescription") or "")
        head, _, _ = jd.description.partition("\n\n")
        jd.description = "\n".join(x for x in [head, *extra] if x) + "\n\n" + (desc or jd.description.partition("\n\n")[2])
        if re.search(r"\bremote\b", info.get("WorkEnvironment") or "", re.I):
            jd.remote = True
            jd.location = f"{jd.location} (Remote)" if jd.location else "Remote, Canada"


# ── Bevertec — Crelate candidate portal (Toronto IT contracts; rate in the posting text) ──────────────────────

class Bevertec(_AgencyFeed):
    name = "bevertec"
    company = "Bevertec"
    ORG = "2583dd00-edc4-41d7-22ba-49a5f2acdd08"
    manual_note = "Bevertec applications go through their Crelate portal — submit from the card"

    async def discover(self, titles: list[str]) -> list[JobData]:
        import json as _json
        async with httpx.AsyncClient(headers=UA, timeout=40) as client:
            try:
                r = await client.get("https://jobs.crelate.com/api/candidateportal/GetAllJobs",
                                     params={"requestEnvelope": _json.dumps({"OrganizationId": self.ORG, "SearchText": "", "Tags": []})})
                r.raise_for_status()
                rows = (r.json() or {}).get("Jobs") or []
            except Exception as e:  # noqa: BLE001
                db.log(f"Bevertec feed failed: {e}", level="warning", source=self.name, kind="discover")
                return []
            wanted = [self._job(j) for j in rows]
            wanted = [jd for jd in wanted if _wanted(jd.title)]
            for jd in wanted:  # the list carries ~500 characters; the job itself has the full posting
                try:
                    d = await client.get("https://jobs.crelate.com/api/candidateportal/GetJob",
                                         params={"requestEnvelope": _json.dumps({"JobCode": jd.external_id})})
                    d.raise_for_status()
                    full = (d.json() or {}).get("Job") or d.json() or {}
                    desc = (full.get("Description") or "").strip() if isinstance(full, dict) else ""
                    if len(desc) > len(jd.description):
                        jd.description = (f"Pay rate: {jd.salary}\n\n" if jd.salary else "") + desc
                except Exception:  # noqa: BLE001 — the short text still scores
                    pass
                await asyncio.sleep(random.uniform(0.3, 0.8))
        return wanted

    def _job(self, j: dict) -> JobData:
        desc = (j.get("Description") or "").strip()
        m = re.search(r"rate:?\s*((?:CAD|USD|\$)\s?[\d.,]+\s*(?:-|–|to)\s*[\d.,]+\s*/\s*h(?:ou)?r|(?:CAD|USD|\$)\s?[\d.,]+\s*/\s*h(?:ou)?r)", desc, re.I)
        rate = m.group(1).replace("Hr", "hr") if m else ""
        url = f"https://jobs.crelate.com/portal/bevertec/job/{j.get('JobCode')}"
        return JobData(source=self.name, external_id=str(j.get("JobCode") or j.get("Id")), company=self.company,
                       title=(j.get("Title") or "").strip(), url=url, apply_url=url,
                       location=_canada_place(j.get("City") or "", j.get("State") or ""), remote=bool(re.search(r"\bremote\b", desc[:400], re.I)),
                       employment_type="Contract", salary=rate, posted_at=_ts(j.get("LastPostedOnDate")),
                       description=(f"Pay rate: {rate}\n\n" if rate else "") + desc)
