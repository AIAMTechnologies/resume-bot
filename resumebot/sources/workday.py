"""Workday: the ATS behind most Canadian banks, insurers, pension funds and large employers.

Discovery uses the public JSON API every Workday career site exposes (no login):
  POST https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs   — search + facets
  GET  …/wday/cxs/{tenant}/{site}/job/<path>                                      — one posting
Sites are configured in config/companies.yaml under `workday:` as "tenant.host/site" (e.g. "td.wd3/TD_Bank_Careers").
Applying still needs a per-company Workday account; phase 1 prepares the tailored resume and hands the job to you
(manual card). The applier is phase 2.
"""
from __future__ import annotations

import asyncio
import random
import re
from datetime import datetime, timezone

import httpx

from .. import db
from ..browser import guards
from ..config import answers, companies, env, settings
from .ats_boards import HANDOFF_MINUTES, _BoardSource, dismiss_cookies
from .base import ApplyContext, ApplyResult, JobData, ManualRequired, NeedsInput, PostingClosed, Source, strip_html
from .forms import click_button, fill_form, page_has_text

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36",
      "Accept": "application/json", "Content-Type": "application/json"}
# Workday's country ids are the same on every tenant; the facet *name* is not ("locationCountry", "Country", …).
COUNTRY_IDS = {"Canada": "a30a87ed25634629aa6c3958aa2b91ea", "United States": "bc33aa3152ec42d4995f4791a106ed09"}
# Full-text searches per site; Workday has no title filter, so we search our domains and title-filter the results.
SEARCH_TERMS = ["security manager", "cyber security", "information security", "security operations", "incident response",
                "governance risk compliance", "technology risk", "security engineering", "automation engineer",
                "controls engineer", "PLC SCADA"]
PAGE = 20
MAX_PER_TERM = 100
SITE_RE = re.compile(r"^\s*([a-z0-9-]+)\.(wd\d+)/([^\s#]+)", re.I)


def parse_site(entry: str) -> tuple[str, str, str] | None:
    """'td.wd3/TD_Bank_Careers  # TD' → ('td', 'wd3', 'TD_Bank_Careers')."""
    m = SITE_RE.match(str(entry).split("#")[0])
    return (m.group(1).lower(), m.group(2).lower(), m.group(3)) if m else None


def country_facet(facets: list[dict]) -> str | None:
    """The facetParameter whose values carry Workday's universal country ids."""
    for f in facets or []:
        if any(v.get("id") in COUNTRY_IDS.values() for v in f.get("values", []) or []):
            return f.get("facetParameter")
    return None


def _posted(detail: dict, listing: dict) -> datetime | None:
    for key in ("startDate",):
        if detail.get(key):
            try:
                return datetime.fromisoformat(detail[key]).replace(tzinfo=timezone.utc)
            except ValueError:
                pass
    m = re.search(r"posted (\d+)\+? days? ago", (listing.get("postedOn") or "").lower())
    if m:
        from datetime import timedelta
        return datetime.now(timezone.utc) - timedelta(days=int(m.group(1)))
    if re.search(r"posted (today|yesterday)", (listing.get("postedOn") or "").lower()):
        return datetime.now(timezone.utc)
    return None


def parse_posting(tenant: str, host: str, site: str, company: str, listing: dict, detail: dict) -> JobData:
    info = detail.get("jobPostingInfo") or {}
    org = (detail.get("hiringOrganization") or {}).get("name") or company
    locations = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
    country = ((info.get("country") or {}).get("descriptor") or "").strip()
    loc_parts = [x for x in locations if x]
    if country and country not in " ".join(loc_parts):
        loc_parts = [f"{p}, {country}" if i == 0 else p for i, p in enumerate(loc_parts)] or [country]
    location = "; ".join(loc_parts)
    external_url = info.get("externalUrl") or f"https://{tenant}.{host}.myworkdayjobs.com/{site}{listing.get('externalPath', '')}"
    remote = "remote" in (info.get("remoteType") or "").lower() or "remote" in location.lower()
    return JobData(
        source="workday", external_id=f"{tenant}:{info.get('jobReqId') or info.get('jobPostingId') or listing.get('externalPath', '')[-80:]}",
        company=company or org, title=(info.get("title") or listing.get("title") or "").strip(),
        url=external_url, apply_url=external_url.rstrip("/") + "/apply", location=location, remote=remote,
        employment_type=info.get("timeType") or "", description=strip_html(info.get("jobDescription") or ""),
        posted_at=_posted(info, listing),
    )


# Workday's apply flow (data-automation-id attributes are stable across tenants):
#   Start → "Autofill with Resume" → Create Account / Sign In → resume upload → My Information → My Experience →
#   Application Questions → (Voluntary Disclosures, Self Identify) → Review → Submit
A = {
    "email": '[data-automation-id="email"]', "password": '[data-automation-id="password"]',
    "verify": '[data-automation-id="verifyPassword"]', "terms": '[data-automation-id="createAccountCheckbox"]',
    "create": '[data-automation-id="createAccountSubmitButton"]', "signin_link": '[data-automation-id="signInLink"]',
    "signin": '[data-automation-id="signInSubmitButton"]', "next": '[data-automation-id="bottom-navigation-next-button"]',
    "back": '[data-automation-id="bottom-navigation-back-button"]', "file": 'input[data-automation-id="file-upload-input-ref"]',
    "error": '[data-automation-id="errorMessage"], [role="alert"]', "progress": '[data-automation-id="progressBar"]',
}
SUCCESS_RE = (r"congratulations|application (has been|was) (successfully )?submitted|successfully submitted|"
              r"thank you for (applying|your application|submitting)|you.ve applied|application submitted")
EXISTS_RE = r"already (have|has) an account|already exists|already (in use|registered|taken)"
VERIFY_RE = r"verify your (email|account)|verification (code|link|email)|check your (inbox|email)|confirm your email|activate your account"
CLOSED_RE = r"no longer accepting applications|this job is no longer available|job (posting )?(has )?(closed|expired)|position has been filled"
MAX_PAGES = 9


def account_state(text: str) -> str:
    """Classify the page after the account step: 'exists' (sign in instead), 'verify' (email check for you), 'ok'."""
    low = (text or "").lower()
    if re.search(EXISTS_RE, low):
        return "exists"
    if re.search(VERIFY_RE, low):
        return "verify"
    return "ok"


class Workday(_BoardSource):
    name = "workday"

    def sites(self) -> list[tuple[str, str, str, str]]:
        out = []
        for entry in companies().get(self.name, []) or []:
            parsed = parse_site(entry)
            if parsed:
                company = str(entry).split("#", 1)[1].strip() if "#" in str(entry) else parsed[0].upper()
                out.append((*parsed, company))
        return out

    async def _search(self, client: httpx.AsyncClient, tenant: str, host: str, site: str) -> list[dict]:
        base = f"https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
        first = await client.post(base, json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
        first.raise_for_status()
        facet = country_facet(first.json().get("facets", []))
        wanted = settings().targets.locations.countries or ["Canada"]
        ids = [COUNTRY_IDS[c] for c in COUNTRY_IDS if any(c.lower() in w.lower() for w in wanted)]
        applied = {facet: ids} if facet and ids else {}
        seen: dict[str, dict] = {}
        for term in SEARCH_TERMS:
            for offset in range(0, MAX_PER_TERM, PAGE):
                r = await client.post(base, json={"appliedFacets": applied, "limit": PAGE, "offset": offset, "searchText": term})
                if r.status_code != 200:
                    break
                postings = r.json().get("jobPostings") or []
                for p in postings:
                    if p.get("externalPath"):
                        seen.setdefault(p["externalPath"], p)
                if len(postings) < PAGE:
                    break
                await asyncio.sleep(random.uniform(0.2, 0.6))
        return list(seen.values())

    async def discover(self, titles: list[str]) -> list[JobData]:
        from ..engine import matcher
        t = settings().targets
        out: list[JobData] = []
        async with httpx.AsyncClient(headers=UA, timeout=30) as client:
            for tenant, host, site, company in self.sites():
                try:
                    listings = await self._search(client, tenant, host, site)
                except httpx.HTTPStatusError as e:
                    db.log(f"Workday site '{tenant}.{host}/{site}' returned {e.response.status_code} — check config/companies.yaml",
                           level="warning", source=self.name, kind="discover")
                    continue
                except Exception as e:  # noqa: BLE001
                    db.log(f"Workday site '{tenant}.{host}/{site}' failed: {e}", level="warning", source=self.name, kind="discover")
                    continue
                # Only fetch details for titles we would consider; Workday search is full-text and returns a lot.
                keep = [p for p in listings if matcher.title_ok(p.get("title", ""), titles, t.title_keywords)
                        and matcher.level_ok(p.get("title", ""))]
                sem = asyncio.Semaphore(4)

                async def detail(p: dict) -> JobData | None:
                    async with sem:
                        try:
                            r = await client.get(f"https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{p['externalPath']}")
                            r.raise_for_status()
                            return parse_posting(tenant, host, site, company, p, r.json())
                        except Exception as e:  # noqa: BLE001
                            db.log(f"Workday posting {p.get('externalPath')} failed: {e}"[:200], level="warning",
                                   source=self.name, kind="discover")
                            return None
                out.extend(j for j in await asyncio.gather(*(detail(p) for p in keep)) if j)
                db.log(f"{company}: {len(listings)} search hits, {len(keep)} title matches", source=self.name, kind="discover")
                await asyncio.sleep(random.uniform(0.5, 1.5))
        return out

    # ---------------- applying ----------------

    def _credentials(self) -> tuple[str, str]:
        email = (answers().get("contact", {}) or {}).get("email", "")
        return email, env().workday_password

    async def _page_text(self, ctx: ApplyContext) -> str:
        try:
            return await ctx.page.locator("main, body").first.inner_text(timeout=3000)
        except Exception:  # noqa: BLE001
            return ""

    async def _errors(self, ctx: ApplyContext) -> list[str]:
        try:
            texts = await ctx.page.locator(A["error"]).all_inner_texts()
        except Exception:  # noqa: BLE001
            return []
        return [t.strip() for t in texts if t.strip()]

    async def _next(self, ctx: ApplyContext) -> bool:
        """Click the step's Save and Continue / Next / Submit button."""
        btn = ctx.page.locator(A["next"])
        if await btn.count():
            await ctx.human.click(btn.first)
            await ctx.human.pause(2, 4)
            return True
        return await click_button(ctx, "save and continue", "^next$", "^continue$", "^submit$")

    async def _account(self, ctx: ApplyContext) -> ApplyResult | None:
        """Create the candidate-home account on this tenant, or sign in if it exists. Email verification is yours."""
        email, password = self._credentials()
        if not email or not password:
            raise ManualRequired("set WORKDAY_PASSWORD in .env (and contact.email in answers.yaml) for Workday applications")

        async def fill_login(create: bool) -> None:
            await ctx.human.type(ctx.page.locator(A["email"]).first, email, typos=False)
            await ctx.human.type(ctx.page.locator(A["password"]).first, password, typos=False)
            if create:
                verify = ctx.page.locator(A["verify"])
                if await verify.count():
                    await ctx.human.type(verify.first, password, typos=False)
                terms = ctx.page.locator(A["terms"])
                if await terms.count() and not await terms.first.is_checked():
                    await ctx.human.check(terms.first)
            await ctx.human.pause(0.8, 1.6)
            btn = ctx.page.locator(A["create"] if create else A["signin"])
            if await btn.count():
                await ctx.human.click(btn.first)
            else:
                await click_button(ctx, "create account" if create else "sign in")
            await ctx.human.pause(3, 5)

        if not await ctx.page.locator(A["email"]).count():
            return None  # already signed in on this tenant (persistent profile)
        creating = bool(await ctx.page.locator(A["create"]).count())
        await fill_login(create=creating)
        state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
        if state == "exists" and creating:
            link = ctx.page.locator(A["signin_link"])
            if await link.count():
                await ctx.human.click(link.first)
            else:
                await click_button(ctx, "sign in")
            await ctx.human.pause(2, 3)
            await fill_login(create=False)
            state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
        if state == "verify":
            # The tenant emailed a verification link/code to your Gmail. You click/type it; the bot waits.
            res = await self._wait_for_you(ctx, r"autofill with resume|my information|upload", "emailed an account verification to your Gmail",
                                           "open that email and verify, then come back to the tab")
            if not res.submitted:
                return res
        if await ctx.page.locator(A["email"]).count():
            errors = await self._errors(ctx)
            return ApplyResult(False, "Workday account step failed: " + ("; ".join(errors[:3]) if errors else "still on the sign-in page"))
        return None

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        job = ctx.job
        await self._open_and_read(ctx, job.apply_url or job.url.rstrip("/") + "/apply")
        if await page_has_text(ctx, CLOSED_RE, timeout=2):
            raise PostingClosed(ctx.page.url)
        # Step 0: how to apply → upload the tailored resume so Workday pre-fills experience.
        if not await click_button(ctx, "autofill with resume"):
            await click_button(ctx, "apply manually")
        await ctx.human.pause(2.5, 4.5)
        await dismiss_cookies(ctx)
        early = await self._account(ctx)
        if early is not None:
            return early
        answers_log: dict[str, str] = {}
        for page_no in range(MAX_PAGES):
            await guards.check_page(ctx.page)
            text = await self._page_text(ctx)
            if re.search(SUCCESS_RE, text, re.I):
                return ApplyResult(True, "confirmation page seen", extra={"answers": answers_log})
            upload = ctx.page.locator(A["file"])
            if await upload.count() and "resume" in text.lower() and not answers_log.get("Resume"):
                await ctx.human.upload(upload.first, str(ctx.materials.resume_pdf))
                answers_log["Resume"] = ctx.materials.resume_pdf.name
                await ctx.human.pause(4, 7)  # parsing
            try:
                answers_log.update(await fill_form(ctx, "main"))
            except NeedsInput:
                raise
            is_review = bool(re.search(r"\breview\b", text[:400], re.I)) and await page_has_text(ctx, r"^submit$|submit application", timeout=1)
            if is_review:
                if ctx.dry_run:
                    return ApplyResult(False, "dry run: reached the Review step, not submitted", extra={"answers": answers_log})
                await ctx.human.pause(3, 6)
            if not await self._next(ctx):
                break
            await ctx.human.pause(2, 4)
            errors = await self._errors(ctx)
            if errors and await self._page_text(ctx) == text:
                return ApplyResult(False, "Workday kept us on the page: " + "; ".join(errors[:4]), extra={"answers": answers_log})
            if is_review and await self._confirmed(ctx, SUCCESS_RE, timeout=25):
                return ApplyResult(True, "confirmation page seen", extra={"answers": answers_log})
            if is_review:
                try:
                    await guards.check_page(ctx.page)
                except guards.ChallengeDetected:
                    return await self._wait_for_you(ctx, SUCCESS_RE, "is showing a CAPTCHA puzzle", "solve the puzzle there")
        if await page_has_text(ctx, SUCCESS_RE, timeout=3):
            return ApplyResult(True, "confirmation page seen", extra={"answers": answers_log})
        return ApplyResult(False, f"no confirmation after {MAX_PAGES} steps", extra={"answers": answers_log})


class External(Workday):
    name = "external"

    def sites(self):
        return []

    async def discover(self, titles: list[str]) -> list[JobData]:
        return []  # company career sites arrive via rerouting from LinkedIn/Indeed

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        raise ManualRequired("company career site: apply there yourself")
