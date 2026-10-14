"""Find LinkedIn postings that are really Workday postings, and move them to the Workday applier.

Ammar 2026-10-14: "look at all linked in posts find the workday postings and apply".

For every LinkedIn job the bot kept (card, review, queued, or skipped as "applies on company ATS") that is inside the
targets (matcher.location_ok), find the company's Workday site — config/companies.yaml first, then a probe of the
common Workday hosts — search that site for the same title, and when the posting is there:
  * save it as a Workday job (queued when the LinkedIn copy was already scored at or above the review bar, else new
    so the normal screening scores it),
  * retire the LinkedIn copy ("moved to Workday #id"),
  * add newly found sites to config/companies.yaml so regular Workday discovery covers the company from now on.

Run on the Mac (never from a VM mount): .venv/bin/python scripts/linkedin_to_workday.py [--dry-run]
"""
from __future__ import annotations

import asyncio
import difflib
import re
import sys
from pathlib import Path

import httpx
from sqlmodel import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from resumebot import db  # noqa: E402
from resumebot.config import companies, settings  # noqa: E402
from resumebot.engine import matcher  # noqa: E402
from resumebot.models import Job, JobStatus, utcnow  # noqa: E402
from resumebot.profile.master import norm  # noqa: E402
from resumebot.sources.workday import UA, parse_posting, parse_site  # noqa: E402

HOSTS = ["wd3", "wd1", "wd5", "wd10", "wd12", "wd103", "wd101", "wd105", "wd108", "wd2", "wd501"]
SUFFIX = r"\b(inc|incorporated|ltd|limited|llc|corp|corporation|co|company|group|canada|technologies|technology|the)\b"
DRY = "--dry-run" in sys.argv


def slugs(company: str) -> list[str]:
    base = re.sub(r"[^a-z0-9 ]+", " ", company.lower().split("|")[0].split("~")[0])
    short = re.sub(r"\s+", " ", re.sub(SUFFIX, " ", base)).strip()
    out = []
    for name in dict.fromkeys([short, base.strip()]):
        if not name:
            continue
        out += [name.replace(" ", ""), name.split()[0]]
    return [s for s in dict.fromkeys(out) if len(s) >= 3][:3]


def known_sites() -> dict[str, list[tuple[str, str, str]]]:
    out: dict[str, list[tuple[str, str, str]]] = {}
    for entry in companies().get("workday", []) or []:
        p = parse_site(entry)
        if p and "#" in str(entry):
            out.setdefault(norm(str(entry).split("#", 1)[1].strip()), []).append(p)
    return out


async def probe(client: httpx.AsyncClient, company: str) -> list[tuple[str, str, str]]:
    """Workday answers 422 for an unknown tenant and 404 for a known tenant with a wrong site; robots.txt names sites."""
    for slug in slugs(company):
        for host in HOSTS:
            try:
                r = await client.post(f"https://{slug}.{host}.myworkdayjobs.com/wday/cxs/{slug}/x_probe/jobs",
                                      json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
            except httpx.HTTPError:
                continue
            if r.status_code != 404:
                continue
            try:  # robots.txt answers 406 to an Accept: application/json request
                robots = (await client.get(f"https://{slug}.{host}.myworkdayjobs.com/robots.txt", headers=TEXT)).text
            except httpx.HTTPError:
                robots = ""
            sites = site_names(robots)
            good = []
            for site in sites[:6]:
                t = await client.post(f"https://{slug}.{host}.myworkdayjobs.com/wday/cxs/{slug}/{site}/jobs",
                                      json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
                if t.status_code == 200:
                    good.append((slug, host, site))
            if good:
                return good
    return []


TEXT = {"Accept": "text/plain,*/*"}
NOT_SITES = {"refreshFacet", "wday", "ExternalPrivatePosting", "ExternalPrivatePostings", "x_probe"}


def site_names(robots: str) -> list[str]:
    """Career-site names from robots.txt: sitemap lines and Allow/Disallow paths (RBC disallows its main site)."""
    names = re.findall(r"myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_\-]+)/siteMap", robots)
    names += re.findall(r"^(?:Allow|Disallow):\s*/([A-Za-z0-9_\-]+)/", robots, re.M)
    return [n for n in dict.fromkeys(names) if n not in NOT_SITES and not n.startswith("ExternalPrivate")]


def queries(title: str) -> list[str]:
    """Workday's search is picky (RBC finds nothing for 'Endpoint Security'): try the title, the title without its
    bracketed part, its first words, and its two longest words."""
    base = re.sub(r"\(.*?\)|\[.*?\]", " ", title)
    words = [w for w in re.split(r"[^A-Za-z0-9&+]+", base) if w]
    longest = sorted({w for w in words if len(w) > 3}, key=len, reverse=True)[:2]
    out = [title, " ".join(words), " ".join(words[:3]), " ".join(longest)] + longest[:1]
    return [q for q in dict.fromkeys(q.strip() for q in out) if q]


def same_title(a: str, b: str) -> float:
    clean = lambda t: re.sub(r"\s+", " ", re.sub(r"\(.*?\)|\[.*?\]|[^a-z0-9 ]", " ", t.lower())).strip()  # noqa: E731
    return difflib.SequenceMatcher(None, clean(a), clean(b)).ratio()


async def find_posting(client, site, company: str, job: Job):
    tenant, host, name = site
    base = f"https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{name}"
    best, score = None, 0.0
    for q in queries(job.title):
        r = await client.post(f"{base}/jobs", json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": q})
        if r.status_code != 200:
            continue
        for p in r.json().get("jobPostings") or []:
            s = same_title(job.title, p.get("title", ""))
            if s > score:
                best, score = p, s
        if score >= 0.95:
            break
        await asyncio.sleep(0.3)
    if not best or score < 0.9:
        return None, score
    d = await client.get(f"{base}{best['externalPath']}")
    if d.status_code != 200:
        return None, score
    return parse_posting(tenant, host, name, company, best, d.json()), score


async def main() -> None:
    bar = settings().matching.review_score
    with db.session() as s:
        jobs = list(s.exec(select(Job).where(Job.source == "linkedin", (
            Job.status.in_([JobStatus.MANUAL, JobStatus.REVIEW, JobStatus.QUEUED])
            | Job.status_reason.like("applies on company ATS%")))))
    jobs = [j for j in jobs if matcher.location_ok(j)[0]
            and norm(j.company) not in {norm(c) for c in settings().targets.exclude_companies}]
    print(f"{len(jobs)} LinkedIn postings inside the targets")
    sites = known_sites()
    new_sites: dict[str, list[tuple[str, str, str]]] = {}
    moved, missing = [], []
    matched_new: set[str] = set()
    async with httpx.AsyncClient(headers=UA, timeout=25, follow_redirects=True) as client:
        cache: dict[str, list[tuple[str, str, str]]] = {}
        for job in jobs:
            n = norm(job.company.split("|")[0])
            key = next((k for k in sites if k == n or k in n or n in k), None)
            found_sites = sites.get(key, []) if key else None
            if found_sites is None:
                if n not in cache:
                    cache[n] = await probe(client, job.company)
                    if cache[n]:
                        new_sites[job.company] = cache[n]
                found_sites = cache[n]
            if not found_sites:
                missing.append((job.company, job.title, "no Workday site"))
                continue
            hit, best = None, 0.0
            for site in found_sites:
                jd, sc = await find_posting(client, site, job.company.split("|")[0].strip(), job)
                best = max(best, sc)
                if jd:
                    hit = jd
                    break
                await asyncio.sleep(0.4)
            if not hit:
                missing.append((job.company, job.title, f"on Workday, title not found (best match {best:.2f})"))
                continue
            moved.append((job, hit, best))
            if job.company in new_sites:
                matched_new.add(job.company)
    print(f"\nMATCHED on Workday: {len(moved)}")
    for job, jd, sc in moved:
        print(f"  LinkedIn #{job.id} {job.company} | {job.title} [{job.status}, score {job.match_score}, title match {sc:.2f}] -> {jd.title} {jd.url}")
    print(f"\nNot matched: {len(missing)}")
    for c, t, why in missing:
        print(f"  {c} | {t} — {why}")
    # Only sites that produced a real match are kept (a name probe also finds unrelated tenants: 'ttc' is Toro).
    new_sites = {c: v for c, v in new_sites.items() if c in matched_new}
    print(f"\nNew Workday sites kept: {new_sites}")
    if DRY:
        return
    for job, jd, _ in moved:
        scored = job.match_score is not None and job.match_score >= bar and job.status != JobStatus.SKIPPED
        with db.session() as s:
            exists = s.exec(select(Job).where(Job.source == "workday", Job.external_id == jd.external_id)).first()
            if exists:
                wd = exists
            else:
                wd = Job(**jd.__dict__, dedupe_key=matcher.dedupe_key(jd.company, jd.title),
                         match_score=job.match_score if scored else None, match_reasons=job.match_reasons if scored else [],
                         status=JobStatus.QUEUED if scored else JobStatus.NEW,
                         status_reason=f"moved from LinkedIn #{job.id}" + (f" (score {job.match_score})" if scored else ""))
                s.add(wd)
                s.commit()
                s.refresh(wd)
            li = s.get(Job, job.id)
            li.status, li.status_reason, li.updated_at = JobStatus.SKIPPED, f"moved to Workday #{wd.id}", utcnow()
            s.add(li)
            s.commit()
            print(f"  saved Workday #{wd.id} ({wd.status}) for LinkedIn #{job.id}")
    if new_sites:
        path = ROOT / "config" / "companies.yaml"
        text = path.read_text()
        lines = [f'  - "{t}.{h}/{site}"  # {company.split("|")[0].strip()}' for company, found in new_sites.items()
                 for t, h, site in found[:1]]
        lines = [ln for ln in lines if ln.split('"')[1] not in text]
        if lines:
            marker = "workday:\n"
            i = text.index(marker) + len(marker)
            # Keep comment lines directly under the key in place; append the new sites after the existing list.
            rest = text[i:]
            m = re.search(r"^(?!\s*(-|#)|\s*$)", rest, re.M)  # first line that isn't a list item/comment/blank
            cut = i + (m.start() if m else len(rest))
            text = text[:cut].rstrip("\n") + "\n  # added 2026-10-14 from LinkedIn postings (scripts/linkedin_to_workday.py)\n" \
                + "\n".join(lines) + "\n" + text[cut:]
            path.write_text(text)
            print(f"  added {len(lines)} site(s) to config/companies.yaml")


if __name__ == "__main__":
    asyncio.run(main())
