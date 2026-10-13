"""Filter and score jobs against targets and the master profile."""
from __future__ import annotations

import re
from datetime import timedelta

from sqlmodel import select

from .. import db
from ..config import env, settings
from ..llm import complete_json
from ..models import Job, JobStatus, utcnow
from ..profile import master
from ..profile.ingest import target_titles
from ..profile.master import norm
from .geography import is_canada_location, is_us_location

ACTIVE_STATUSES = [JobStatus.QUEUED, JobStatus.APPLYING, JobStatus.APPLIED, JobStatus.REVIEW, JobStatus.MANUAL]
REMOTE_RE = re.compile(r"\bremote\b|anywhere|work from home|distributed", re.I)
# Contract postings: the title says so, the ATS type says so, or the text names a term / an hourly rate.
CONTRACT_TITLE_RE = re.compile(r"\bcontract(?:or|ual)?\b|\binterim\b|\bfixed[- ]term\b|\btemporary\b|\bfreelance\b|\b(?:\d{1,2}|six|twelve|eighteen)[- ]month\b", re.I)
CONTRACT_TEXT_RE = re.compile(
    r"\b(?:\d{1,2}|six|twelve|eighteen)[- ](?:month|mo|week)s?\b[^.\n]{0,24}\bcontract|"
    r"\bcontract\b[^.\n]{0,24}\b(?:role|position|opportunity|term|assignment|basis|engagement|duration|to[- ](?:hire|perm))\b|"
    r"\b(?:fixed[- ]term|temporary (?:role|position|assignment)|interim|freelance|c2c|corp[- ]to[- ]corp|incorporated (?:contractors?|only)|t4 or inc)\b|"
    r"(?:/|per)\s*(?:hour|hr)\b|\bhourly rate\b", re.I)


def dedupe_key(company: str, title: str) -> str:
    title = re.sub(r"\(.*?\)|\[.*?\]| - .*$", "", title)
    return f"{norm(company)}|{norm(title)}"


def _us_wanted(loc) -> bool:
    return "united states" in [c.lower() for c in loc.countries]


def _place_allowed(place: str, loc) -> bool:
    low = place.lower()
    if any(city.split(",")[0].lower() in low for city in loc.cities):
        return True
    if _us_wanted(loc) and is_us_location(place):
        return True
    return any(c.lower() in low for c in loc.countries) or is_canada_location(place) or bool(
        re.search(r"\bnorth america\b|\bon\b", low))


def location_ok(job: Job) -> tuple[bool, str]:
    loc = settings().targets.locations
    text = f"{job.location} {job.title}"
    # US automation / controls engineering (TN "Engineer" track, Ammar 2026-10-13): US-located roles are fine when
    # the title says so, on-site included. Everything else US-only follows the normal rules (outreach / skip).
    us_track = getattr(settings().targets, "us_track_title_regex", "")
    if us_track and is_us_location(job.location or "") and not is_canada_location(job.location or "") \
            and re.search(us_track, job.title or "", re.I):
        return True, "US automation/controls track"
    if job.remote or REMOTE_RE.search(text):
        if not loc.remote:
            return False, "remote not wanted"
        regions = [r.lower() for r in loc.remote_regions]
        restricted = re.search(r"remote\s*[-–(,]\s*([A-Za-z .]+)", job.location or "", re.I)
        # "Remote (United States | Canada)" names several places: any one you can work from is enough.
        # US-only remote roles count only while the United States is one of your countries.
        where = (job.location or "").lower()
        if restricted and regions and not (
                is_canada_location(job.location or "")
                or any(re.search(rf"\b{re.escape(r)}\b", where)
                       for r in regions + (["us", "usa", "ca"] if _us_wanted(loc) else []))):
            return False, f"remote restricted to {restricted.group(1).strip()}"
        # "Remote" attached to a specific place (e.g. "London, UK" + remote flag) is usually
        # remote within that country — only accept places you can work from.
        place = re.sub(r"\b(remote|hybrid|anywhere|worldwide|work from home|distributed)\b|[-–(),|·/]", " ",
                       job.location or "", flags=re.I).strip()
        if place and not (_place_allowed(place, loc) or any(re.search(rf"\b{re.escape(r)}\b", place, re.I)
                                                           for r in loc.remote_regions)):
            return False, f"remote but based in {job.location}"
        return True, "remote"
    low = (job.location or "").lower()
    if not low:
        return True, "no location given"
    for city in loc.cities:
        if city.split(",")[0].lower() in low:
            return True, f"city {city}"
    if _us_wanted(loc) and is_us_location(job.location or ""):
        return True, "United States relocation accepted"
    if any(c.lower() in low for c in loc.countries) or is_canada_location(job.location or ""):
        return True, "country match"
    return False, f"location {job.location}"


GENERIC_TITLE_WORDS = {"senior", "junior", "sr", "jr", "lead", "staff", "principal", "i", "ii", "iii", "iv",
                       "engineer", "analyst", "manager", "specialist", "consultant", "associate", "director",
                       "head", "officer", "architect", "administrator", "developer", "of", "and", "the"}


def title_ok(title: str, targets: list[str], keywords: list[str] | None = None) -> bool:
    if not targets:
        return True
    t_norm = norm(title)
    words = set(t_norm.split())
    # Whole-word keyword match ("soc" must not match "aSSOCiate").
    if keywords and any(re.search(rf"\b{re.escape(norm(k))}\b", t_norm) for k in keywords if norm(k)):
        return True
    for t in targets:
        tw = set(norm(t).split()) - {"senior", "junior", "sr", "jr", "lead", "i", "ii", "iii"}
        shared = tw & words
        # Sharing only generic words ("Engineer") isn't a match: "Sales Engineer" ≠ "Security Engineer".
        if tw and len(shared) / len(tw) >= 0.5 and shared - GENERIC_TITLE_WORDS:
            return True
    return False


def us_only(job: Job) -> bool:
    """The role can only be done in the United States (no Canadian or location-free option)."""
    location = job.location or ""
    return is_us_location(location) and not is_canada_location(location)


def outreach_candidate(job: Job, why: str = "") -> bool:
    """A remote role limited to US residents: not applied to (the work-authorization question knocks it out), but
    worth an outreach note offering to work from Canada when it scores high (matching.outreach_score)."""
    if not getattr(settings().matching, "outreach_score", None):
        return False
    text = f"{job.location} {job.title}"
    remote = bool(job.remote or REMOTE_RE.search(text))
    return remote and us_only(job) and (not why or why.startswith(("remote restricted", "location", "remote")))


def is_contract(job: Job) -> bool:
    """An hourly / fixed-term contract rather than a permanent role (Ammar's contract track, 2026-10-13)."""
    et = (job.employment_type or "").lower()
    if any(k in et for k in ("contract", "temp", "freelance", "fixed")):
        return True
    if CONTRACT_TITLE_RE.search(job.title or ""):
        return True
    return bool(CONTRACT_TEXT_RE.search(f"{job.salary or ''}\n{(job.description or '')[:2500]}"))


def auto_apply_bar(job: Job) -> int:
    cfg = settings().matching
    if cfg.us_only_auto_apply_score and us_only(job):
        return cfg.us_only_auto_apply_score
    if getattr(cfg, "contract_auto_apply_score", None) and is_contract(job):
        return cfg.contract_auto_apply_score
    return cfg.auto_apply_score


def level_ok(title: str, contract: bool = False) -> bool:
    """targets.require_title_keywords (e.g. manager, head of): the title must contain one, as whole words —
    unless it belongs to an exempt track (targets.level_exempt_keywords, e.g. automation/controls engineering), or it
    is a contract and targets.contract_level_exempt is on (the hourly rate is the bar there, not the title)."""
    t = settings().targets
    required = t.require_title_keywords
    if not required:
        return True
    if contract and getattr(t, "contract_level_exempt", False):
        return True
    title_n = norm(title)
    if any(re.search(rf"\b{re.escape(norm(k))}\b", title_n) for k in getattr(t, "level_exempt_keywords", []) if norm(k)):
        return True
    return any(re.search(rf"\b{re.escape(norm(k))}\b", title_n) for k in required if norm(k))


def salary_floor(job: Job) -> int | None:
    """The pay floor for this posting: the hourly contract floor (annualised) for contracts, else a category override
    (targets.salary_floors) or the general min_salary."""
    from .salary import HOURS_PER_YEAR
    t = settings().targets
    if getattr(t, "contract_min_hourly", None) and is_contract(job):
        return int(t.contract_min_hourly * HOURS_PER_YEAR)
    for entry in getattr(t, "salary_floors", []):
        if re.search(str(entry.get("title_regex", "")), job.title or "", re.I):
            return int(entry.get("min_salary") or 0) or None
    return t.min_salary or t.min_salary_cad


def salary_ok(job: Job) -> tuple[bool, str]:
    from .salary import below_floor
    floor = salary_floor(job)
    low, top = below_floor(job.salary, job.description, floor)
    if not low:
        return True, ""
    from .salary import HOURS_PER_YEAR
    if getattr(settings().targets, "contract_min_hourly", None) and is_contract(job):
        return False, f"rate below ${floor / HOURS_PER_YEAR:,.0f}/hr (posted up to ${top / HOURS_PER_YEAR:,.0f}/hr)"
    return False, f"pay below ${floor:,} (posted up to ${top:,.0f})"


def prefilter(job: Job) -> tuple[bool, str]:
    t = settings().targets
    low = job.title.lower()
    for kw in t.exclude_title_keywords:
        if kw.lower() in low:
            return False, f"excluded keyword '{kw.strip()}'"
    if norm(job.company) in {norm(c) for c in t.exclude_companies}:
        return False, "excluded company"
    if not level_ok(job.title, contract=is_contract(job)):
        return False, f"not the level you want ({' / '.join(t.require_title_keywords)})"
    for pattern in getattr(t, "exclude_description_patterns", []) or []:
        if re.search(pattern, job.description or "", re.I):
            return False, f"posting requires '{re.sub(r'[\\\\()?|]', '', pattern)[:40]}'"
    if job.posted_at and job.posted_at < utcnow() - timedelta(days=settings().matching.max_job_age_days):
        return False, "too old"
    if not title_ok(job.title, target_titles(), t.title_keywords):
        return False, "title not in targets"
    if job.source == "linkedin" and job.apply_url and not job.easy_apply:
        return False, "applies on company ATS (tracked there)"
    ok, why = salary_ok(job)
    if not ok:
        return False, why
    ok, why = location_ok(job)
    if not ok:
        return False, why
    with db.session() as s:
        dup = s.exec(select(Job).where(Job.dedupe_key == job.dedupe_key, Job.id != job.id,
                                       Job.status.in_(ACTIVE_STATUSES))).first()
    if dup:
        return False, f"duplicate of #{dup.id} ({dup.source})"
    return True, ""


SCORE_SYSTEM = """You are a precise technical recruiter screening a candidate for a job.
Score 0-100 for how likely the candidate passes a recruiter screen, given ONLY the evidence
in their profile. 85+: meets nearly all requirements. 70-84: meets most must-haves.
50-69: partial. <50: poor fit or wrong seniority. Be calibrated, not generous.
Use the CANDIDATE LOGISTICS block for location and work authorization. Do not treat a US or
other listed location as a blocker when the logistics say the candidate can work there or will
relocate. Only flag authorization as a hard blocker when the job itself requires something the
logistics rule out (e.g. US citizenship, security clearance, export-control/ITAR eligibility)."""


def candidate_logistics(job: Job | None = None) -> str:
    """Work authorization and relocation facts from answers.yaml, for the scorer."""
    from ..config import answers
    a = answers()
    t = settings().targets
    focus = t.focus
    if job is not None and getattr(t, "contract_focus", "") and is_contract(job):
        focus = f"{focus}\nTHIS POSTING IS A CONTRACT. Contract track: {t.contract_focus}"
    wa, lg, c = a.get("work_authorization", {}), a.get("logistics", {}), a.get("contact", {})
    custom = a.get("custom", {})
    lines = [
        f"Based in: {', '.join(x for x in [c.get('city'), c.get('province_state'), c.get('country')] if x)}",
        f"Authorized to work in Canada: {wa.get('canada', '')}; needs sponsorship in Canada: {wa.get('requires_sponsorship_canada', '')}",
        f"Authorized to work in the US today: {wa.get('united_states', '')}; needs US sponsorship: {wa.get('requires_sponsorship_us', '')}",
        f"Citizenship: {custom.get('What is your citizenship?', '')}",
        f"US visa route: {custom.get('Please describe your visa or work authorization status', '')}",
        f"Relocation: {wa.get('relocation_details') or wa.get('willing_to_relocate', '')}",
        f"Open to remote/hybrid/on-site: {lg.get('open_to_remote', '')}/{lg.get('open_to_hybrid', '')}/{lg.get('open_to_onsite', '')}",
        f"What the candidate is looking for (score roles that are not this lower): {focus}",
    ]
    return "CANDIDATE LOGISTICS:\n" + "\n".join(line for line in lines if not line.endswith(": "))


SECOND_OPINION_FROM = 55  # fast-model score at/above which the main model re-scores


async def score(job: Job) -> tuple[int, list[str], list[str]]:
    """Two-stage: the cheap fast model screens everything; the accurate main model re-scores only
    jobs the fast model rates 55+ (the fast model runs generous, so low scores stay low)."""
    if env().score_with_fast_model:
        return await _score(job, fast=True)
    quick = await _score(job, fast=True)
    if quick[0] < SECOND_OPINION_FROM:
        return quick
    return await _score(job, fast=False)


async def _score(job: Job, fast: bool) -> tuple[int, list[str], list[str]]:
    result = await complete_json(f"""{candidate_logistics(job)}

JOB: {job.title} at {job.company} — {job.location} {job.salary}
{job.description[:10000]}

Return {{"score": 0-100, "reasons": ["up to 4 short reasons"], "missing": ["must-have requirements the candidate lacks"],
 "hard_blocker": "empty or e.g. 'requires US citizenship / security clearance / 10+ yrs'"}}""",
        system=SCORE_SYSTEM, max_tokens=800, context=master.prompt_context(), fast=fast)
    s = int(result.get("score", 0))
    reasons = list(result.get("reasons", []))
    if result.get("hard_blocker"):
        reasons.insert(0, f"Blocker: {result['hard_blocker']}")
        s = min(s, 40)
    return s, reasons, list(result.get("missing", []))
