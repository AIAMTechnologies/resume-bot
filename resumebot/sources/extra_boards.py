"""SmartRecruiters, JazzHR, Workable, and Recruitee: public job boards.

Discovery is public JSON or HTML (no login); application is browser-based
through the company's own career-page forms — exactly like Greenhouse, Lever,
and Ashby in ats_boards.py.  All four extend _BoardSource so they plug into
the same pipeline: multi-lane parallel tabs, pacing, review, etc.
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone

import httpx

from .ats_boards import _BoardSource, dismiss_cookies
from .base import ApplyContext, ApplyResult, JobData, strip_html
from .forms import click_button, fill_form, page_has_text


# ── helpers ──────────────────────────────────────────────────────────────

def _iso_ts(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _loc_str(loc: dict) -> str:
    parts = [loc.get("city", ""), loc.get("region", ""), loc.get("country", "")]
    return ", ".join(p for p in parts if p)


def _wanted(title: str) -> bool:
    """Would this title survive the title filter? (Only those are worth a per-job detail request.)"""
    from ..config import settings
    from ..engine.matcher import title_ok
    from ..profile.ingest import target_titles
    return title_ok(title, target_titles(), settings().targets.title_keywords)


# ── SmartRecruiters ──────────────────────────────────────────────────────

class SmartRecruiters(_BoardSource):
    """Public Posting API for discovery, browser career-page forms for applying.

    Discovery:  GET https://api.smartrecruiters.com/v1/companies/{slug}/postings
                No auth required.  Returns paginated JSON of active postings.
    Apply:      The ``applyUrl`` from the API goes to the company's SmartRecruiters
                career page.  The form is clean HTML — no CAPTCHA, no account needed.
    """
    name = "smartrecruiters"

    async def _fetch_board(self, client: httpx.AsyncClient, slug: str) -> list[JobData]:
        out: list[JobData] = []
        offset = 0
        limit = 100
        while True:
            r = await client.get(
                f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
                params={"limit": limit, "offset": offset},
            )
            r.raise_for_status()
            data = r.json()
            for j in data.get("content", []):
                loc = j.get("location") or {}
                company_name = (j.get("company") or {}).get("name", slug.replace("-", " ").title())
                posting_id = j.get("id", "")
                toe = j.get("typeOfEmployment") or {}
                # The list has no posting text and its "ref" is an API address, not a page. The public page
                # is jobs.smartrecruiters.com/{slug}/{id}; the text comes from the posting's own endpoint,
                # fetched only for titles that can pass the title filter (boards run to thousands of jobs).
                page = f"https://jobs.smartrecruiters.com/{slug}/{posting_id}"
                description = ""
                if posting_id and _wanted(j.get("name", "")):
                    description, page = await self._details(client, slug, posting_id, page)
                out.append(JobData(
                    source=self.name,
                    external_id=f"{slug}:{j.get('uuid') or posting_id}",
                    company=company_name,
                    title=j.get("name", ""),
                    url=page,
                    apply_url=page,
                    location=loc.get("fullLocation") or _loc_str(loc),
                    remote=bool(loc.get("remote")),
                    employment_type=toe.get("label", ""),
                    description=description,
                    posted_at=_iso_ts(j.get("releasedDate")),
                ))
            total = data.get("totalFound", 0)
            offset += limit
            if offset >= total or not data.get("content"):
                break
        return out

    async def _details(self, client: httpx.AsyncClient, slug: str, posting_id: str, page: str) -> tuple[str, str]:
        try:
            r = await client.get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{posting_id}")
            r.raise_for_status()
            d = r.json()
        except Exception:  # noqa: BLE001 — a job without text is skipped by screening; the rest still load
            return "", page
        sections = (d.get("jobAd") or {}).get("sections") or {}
        text = "\n\n".join(strip_html((sections.get(k) or {}).get("text", ""))
                           for k in ("jobDescription", "qualifications", "additionalInformation"))
        return text.strip(), d.get("postingUrl") or page

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        url = ctx.job.apply_url or ctx.job.url
        await self._open_and_read(ctx, url)
        # The posting page shows the description; its "I'm interested" button opens the form.
        if not await page_has_text(ctx, r"resume|first name|full name", timeout=3):
            await click_button(ctx, "i.m interested", "apply now", "^apply$")
            await ctx.human.pause(1.5, 3)
        # SmartRecruiters forms live inside a container with role "main" or a form tag.
        answers = await fill_form(ctx, "form, [role=main]")
        res = await self._submit_and_confirm(
            ctx,
            ["submit application", "submit your application", "^submit$", "apply", "apply now"],
            r"thanks? (you |so much )?for (applying|your application|your interest)|"
            r"application (has )?(successfully )?(been )?(received|submitted)|"
            r"we.ve received your application|thank you for your interest",
        )
        res.extra["answers"] = answers
        return res


# ── JazzHR ───────────────────────────────────────────────────────────────

_JAZZHR_JOB_RE = re.compile(
    r'<a[^>]+href="(https?://[^"]+\.applytojob\.com/apply/([^"/]+)[^"]*)"[^>]*>\s*'
    r'<span[^>]*class="[^"]*job-title[^"]*"[^>]*>([^<]+)</span>',
    re.I | re.S,
)
# Fallback pattern — some career pages use a simpler structure.
_JAZZHR_JOB_ALT_RE = re.compile(
    r'<a[^>]+href="(https?://[^"]+\.applytojob\.com/apply/([^"/]+)[^"]*)"[^>]*>([^<]+)</a>',
    re.I | re.S,
)
_JAZZHR_LOC_RE = re.compile(
    r'<span[^>]*class="[^"]*job-location[^"]*"[^>]*>([^<]+)</span>', re.I | re.S,
)


class JazzHR(_BoardSource):
    """JazzHR (applytojob.com): HTML career-page scrape for discovery, browser for applying.

    Discovery:  Fetch ``https://{slug}.applytojob.com`` and parse job links from the
                server-rendered HTML.  No JSON API is publicly available, and the list carries no job
                text — so a board polled from companies.yaml is skipped as "no description". JazzHR jobs
                work when they come from a LinkedIn posting (ats_locator keeps LinkedIn's description).
    Apply:      Individual job pages at ``/apply/{shortcode}`` have clean HTML forms.
                No CAPTCHA.
    """
    name = "jazzhr"

    async def _fetch_board(self, client: httpx.AsyncClient, slug: str) -> list[JobData]:
        r = await client.get(f"https://{slug}.applytojob.com")
        r.raise_for_status()
        html_text = r.text
        company = slug.replace("-", " ").title()

        # Extract job links from the career page HTML.
        matches = _JAZZHR_JOB_RE.findall(html_text) or _JAZZHR_JOB_ALT_RE.findall(html_text)
        seen: set[str] = set()
        out: list[JobData] = []
        for job_url, shortcode, title in matches:
            if shortcode in seen:
                continue
            seen.add(shortcode)
            # Try to find a location span near this job entry.
            loc_match = _JAZZHR_LOC_RE.search(html_text, html_text.find(job_url))
            location = loc_match.group(1).strip() if loc_match else ""
            out.append(JobData(
                source=self.name,
                external_id=f"{slug}:{shortcode}",
                company=company,
                title=html.unescape(title).strip(),
                url=job_url,
                apply_url=job_url,
                location=location,
                remote="remote" in location.lower(),
            ))
        return out

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        await self._open_and_read(ctx, ctx.job.apply_url or ctx.job.url)
        # JazzHR apply pages have the form directly on the page.
        answers = await fill_form(ctx, "form, #apply-form, .application-form")
        res = await self._submit_and_confirm(
            ctx,
            ["submit application", "^submit$", "apply", "apply now", "send application"],
            r"thanks? (you |so much )?for (applying|your application|your interest)|"
            r"application (has )?(successfully )?(been )?(received|submitted)|"
            r"we.ve received your application|your application has been sent",
        )
        res.extra["answers"] = answers
        return res


# ── Workable ─────────────────────────────────────────────────────────────

class Workable(_BoardSource):
    """Workable (apply.workable.com): public widget JSON API for discovery, browser for applying.

    Discovery:  GET https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true
                No auth.  Returns JSON with all active job postings.
    Apply:      Job pages at ``https://apply.workable.com/{slug}/j/{shortcode}/``. If the form shows a
                CAPTCHA after Submit, it is handed to you like on the other portals (never solved).
    """
    name = "workable"

    async def _fetch_board(self, client: httpx.AsyncClient, slug: str) -> list[JobData]:
        # details=true adds each job's description; without it every job is skipped as "no description".
        r = await client.get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", params={"details": "true"})
        r.raise_for_status()
        data = r.json()
        company = data.get("name") or slug.replace("-", " ").title()
        out: list[JobData] = []
        for j in data.get("jobs", []):
            shortcode = j.get("shortcode", "")
            job_url = j.get("url") or f"https://apply.workable.com/{slug}/j/{shortcode}/"
            # The feed gives city / state / country and a "telecommuting" flag (no single location field).
            location = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
            out.append(JobData(
                source=self.name,
                external_id=f"{slug}:{shortcode}",
                company=company,
                title=j.get("title", ""),
                url=job_url,
                apply_url=j.get("application_url") or job_url,
                location=location,
                remote=bool(j.get("telecommuting")),
                employment_type=j.get("employment_type", ""),
                description=strip_html(j.get("description", "")),
                posted_at=_iso_ts(j.get("published_on") or j.get("created_at")),
            ))
        return out

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        await self._open_and_read(ctx, ctx.job.apply_url or ctx.job.url)
        # Workable job pages may have an "Apply" button to reveal the form.
        if not await page_has_text(ctx, r"resume|cover letter|first name|full name", timeout=3):
            await click_button(ctx, "apply for this job", "apply now", "^apply$")
            await ctx.human.pause(1.5, 3)
        answers = await fill_form(ctx, "form, .application-form, [data-ui=application]")
        res = await self._submit_and_confirm(
            ctx,
            ["submit application", "submit your application", "^submit$", "apply"],
            r"thanks? (you |so much )?for (applying|your application|your interest)|"
            r"application (has )?(successfully )?(been )?(received|submitted)|"
            r"we.ve received your application|successfully submitted|you.re all set",
        )
        res.extra["answers"] = answers
        return res


# ── Recruitee ────────────────────────────────────────────────────────────

class Recruitee(_BoardSource):
    """Recruitee ({slug}.recruitee.com): public offers API for discovery, browser for applying.

    Discovery:  GET https://{slug}.recruitee.com/api/offers/
                No auth.  Returns JSON with all active offers and full descriptions.
    Apply:      Offer pages have clean HTML forms — no CAPTCHA.
    """
    name = "recruitee"

    async def _fetch_board(self, client: httpx.AsyncClient, slug: str) -> list[JobData]:
        r = await client.get(f"https://{slug}.recruitee.com/api/offers/")
        r.raise_for_status()
        data = r.json()
        company = slug.replace("-", " ").title()
        out: list[JobData] = []
        for j in data.get("offers", []):
            offer_id = str(j.get("id", ""))
            slug_path = j.get("slug", "")
            loc = j.get("location", "")
            career_url = j.get("careers_url") or j.get("url", f"https://{slug}.recruitee.com/o/{slug_path}")
            sal = j.get("salary") or {}
            salary_str = ""
            if sal.get("min") or sal.get("max"):
                currency = sal.get("currency", "")
                salary_str = f"{sal.get('min', '')}-{sal.get('max', '')} {currency}".strip()
            out.append(JobData(
                source=self.name,
                external_id=f"{slug}:{offer_id}",
                company=j.get("company_name", company),
                title=j.get("title", ""),
                url=career_url,
                apply_url=career_url,
                location=loc,
                remote=j.get("remote", False) or "remote" in loc.lower(),
                employment_type=j.get("employment_type_code", ""),
                description=strip_html(j.get("description", "")),
                salary=salary_str,
                posted_at=_iso_ts(j.get("published_at") or j.get("created_at")),
            ))
        return out

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        await self._open_and_read(ctx, ctx.job.apply_url or ctx.job.url)
        # Recruitee career pages may require clicking an Apply button first.
        if not await page_has_text(ctx, r"resume|cover letter|first name|full name", timeout=3):
            await click_button(ctx, "apply for this (job|position)", "apply now", "^apply$")
            await ctx.human.pause(1.5, 3)
        await dismiss_cookies(ctx)
        answers = await fill_form(ctx, "form, .application-form, [class*=application]")
        res = await self._submit_and_confirm(
            ctx,
            ["submit application", "submit your application", "^submit$", "apply",
             "send application", "send my application"],
            r"thanks? (you |so much )?for (applying|your application|your interest)|"
            r"application (has )?(successfully )?(been )?(received|submitted)|"
            r"we.ve received your application|successfully applied|you.re all set",
        )
        res.extra["answers"] = answers
        return res
