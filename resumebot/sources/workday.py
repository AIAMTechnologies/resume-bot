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
from ..config import companies, settings
from .base import ApplyContext, ApplyResult, JobData, ManualRequired, Source, strip_html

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


class Workday(Source):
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

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        raise ManualRequired("Workday requires a per-company account")


class External(Workday):
    name = "external"

    def sites(self):
        return []

    async def discover(self, titles: list[str]) -> list[JobData]:
        return []  # company career sites arrive via rerouting from LinkedIn/Indeed
