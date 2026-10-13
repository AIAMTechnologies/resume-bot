"""Tailor the master list to one job, verify truthfulness, render, and ATS-check."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import settings
from ..llm import complete_json
from ..models import Job
from ..profile import master
from . import ats, render

_TAILOR_HEAD = """You are an expert resume writer who optimizes for Applicant Tracking Systems
AND for human recruiters. You tailor a candidate's master profile to one job posting.
"""

_STRICT_RULES = """Absolute rules (violations make the resume unusable):
1. Use ONLY facts from the master profile. Never invent employers, titles, dates, degrees,
   certifications, metrics, team sizes, or technologies. Never change dates or titles.
2. You MAY rephrase bullets to mirror the job's terminology when the underlying fact supports
   it (e.g. master says "built REST endpoints in FastAPI" → "Designed RESTful APIs in Python/FastAPI").
3. Skills listed must appear in the master profile. If the job wants a skill the candidate
   lacks, leave it out and report it in "unsupported_keywords".
4. Every rewritten bullet cites the master item id(s) it came from.
5. Include ALL experience roles (no employment gaps) but give the most bullets to relevant ones.
   A role unrelated to the target (e.g. a delivery-dispatch job for a security role) gets ONE short
   bullet or none. Pick the 2–4 most relevant projects.
6. Length: the resume MUST fit on two pages. Caps: current role 6 bullets, other roles 4,
   roles older than 5 years 2, each project 2 bullets, 5 skill categories of at most 10 items.
   Prefer fewer, stronger, job-relevant bullets over completeness.
7. ATS wording: for every job keyword the master profile supports, use the job's EXACT wording at
   least once (in Skills, or in a bullet whose source supports it). Mirror the job's terms for
   titles of skill categories where natural. Use the standard headings only.
8. Items listed under "SKILLS-SECTION-ONLY" in the prompt are real skills the candidate has, but
   with no recorded employer. List them in Skills using the job's exact wording; NEVER attribute
   them to an employer or project in a bullet, and never cite their ids as a bullet source."""

_OPEN_RULES = """Rules:
1. Employers, job titles, employment dates, degrees and certifications come from the master profile
   exactly as recorded — never add, rename or re-date any of them.
2. Everything else is written to win THIS posting. Wherever the posting asks for a responsibility, skill,
   tool, scope or domain that the candidate's background covers in substance, state it plainly in the
   posting's own words — in the summary, in a bullet under the most fitting role, and in Skills. Every
   must-have you list must be visibly covered on the page.
3. Keep the profile's figures (team sizes, percentages, counts). Do not invent new metrics; when a result
   needs scale, use the figures the profile already has.
4. Every bullet cites the master item id(s) of the role it sits under.
5. Include every role that builds the case and keep the timeline continuous (no unexplained gaps).
   A concurrent side role or an unrelated job (e.g. a delivery-dispatch job for a security role) that
   leaves no gap is omitted entirely; one that would leave a gap gets ONE short bullet. Pick the 2–4 most
   relevant projects. State the total years of relevant experience in the summary when the posting asks
   for a minimum.
6. Length: the resume MUST fit on two pages. Caps: current role 6 bullets, other roles 4,
   roles older than 5 years 2, each project 2 bullets, 5 skill categories of at most 10 items.
   Prefer fewer, stronger, job-relevant bullets over completeness.
7. ATS wording: use every job keyword with the job's EXACT wording at least once (in Skills, or in a
   bullet). Mirror the job's terms for skill-category titles where natural. Use the standard headings only.
8. Items listed under "SKILLS-SECTION-ONLY" are real skills with no recorded employer: list them in Skills;
   do not cite their ids as a bullet source.
9. "unsupported_keywords" lists only what the page still cannot show: a degree, certification or employer
   the candidate does not have."""

_TAILOR_HOW = """How to tailor (this is what makes the resume land for THIS job):
- First read the posting and write down its must-haves: the 5–8 requirements a recruiter will screen
  for (level, years, domain, tools, certifications, leadership scope). Return them in "must_haves".
- The headline mirrors the posting's title where the profile truthfully supports it ("Security
  Operations Manager", "Controls Engineer"), never a title the candidate didn't hold as a claim of
  employment — it is a positioning line, not a job title.
- If the current title reads junior next to the previous one, the summary frames the move the way the
  profile explains it (a deliberate step into enterprise-scale work), and the current role's first bullet
  shows scope and ownership — never let it read as a demotion.
- The summary answers the top 3 must-haves in the posting's own words, with the strongest proof from the
  profile (team size, programs built, audits passed, systems delivered). No filler adjectives.
- Order bullets inside each role by relevance to the must-haves; lead with the ones that prove them.
  Keep the profile's numbers and outcomes — a bullet with a result beats a bullet with a duty.
- Skills: group under category names that echo the posting (e.g. "Incident Response & Detection" for an
  IR role, "Controls & Automation" for a controls role). Items are proper terms (Title Case tools,
  frameworks, methods), never sentence fragments or soft phrases ("executive leadership").
- jd_keywords are short canonical terms (1–3 words: tools, frameworks, certifications, methods, titles)
  as written in the posting — not phrases like "high-signal detections" or "cross-functional partnership"."""

TAILOR_SYSTEM = _TAILOR_HEAD + _STRICT_RULES + "\n\n" + _TAILOR_HOW  # strict mode (ats.verify_claims: true)


def tailor_system(strict: bool) -> str:
    """Strict: only profile facts, deterministic truth checks afterwards. Open (Ammar, 2026-10-05: "add the gaps,
    make the strongest possible resume for each posting"): write to the posting's must-haves; employers, titles,
    dates, degrees and certifications still come from the profile."""
    return _TAILOR_HEAD + (_STRICT_RULES if strict else _OPEN_RULES) + "\n\n" + _TAILOR_HOW


TAILOR_FORMAT = """Return JSON:
{
 "must_haves": ["the 5-8 requirements a recruiter screens this posting for, in the posting's words"],
 "jd_keywords": ["the 15-25 most important hard skills/tools/qualifications from the job, as written in the job (1-3 words each)"],
 "headline": "short professional headline matching the target role (truthful)",
 "summary": "2-3 sentence summary tailored to this job",
 "skills": [{"category": "Languages", "items": ["..."]}, ...],
 "experience": [{"source_ids": [1], "title": "", "organization": "", "location": "", "start": "", "end": "",
                 "bullets": [{"text": "...", "source_ids": [1]}]}],
 "projects": [{"source_ids": [7], "title": "", "organization": "", "start": "", "end": "", "stack": ["..."],
               "bullets": [{"text": "...", "source_ids": [7]}]}],
 "education": [{"source_ids": [3], "title": "", "organization": "", "start": "", "end": "", "bullets": []}],
 "certifications": [{"source_ids": [4], "title": "", "organization": "", "start": "", "end": ""}],
 "unsupported_keywords": ["job keywords the candidate cannot truthfully claim"]
}"""


@dataclass
class TailoredResume:
    content: dict[str, Any]
    docx: Path
    pdf: Path
    report: ats.ATSReport
    jd_keywords: list[str]
    unsupported: list[str]
    dropped: list[str]


_NUM = re.compile(r"\d[\d,.]*\s*%?|\$\s?\d[\d,.]*[kKmM]?")


def _bare(number: str) -> str:
    """'1,078,' → '1078'; '30%' → '30%'; '$5k' → '$5k' — punctuation that is not part of the figure is dropped."""
    return re.sub(r"[,\s]", "", number).rstrip(".")


def _verify(content: dict, items_by_id: dict[int, Any], strict: bool = True) -> list[str]:
    """Deterministic truth checks. Mutates content; returns a list of dropped/replaced things.

    strict=False (ats.verify_claims off) only anchors employers/titles/dates/degrees/certifications to the master
    records and drops entries with no source item; skills and bullet wording are left as the model wrote them."""
    dropped: list[str] = []
    skills_only_ids = {i for i, it in items_by_id.items()
                       if any("skills section only" in src for src in getattr(it, "sources", []) or [])}
    known_skills = {ats.normalize(s).strip() for s in master.all_skills()}
    evidence = ats.normalize(" ".join(
        " ".join([i.title, *i.bullets, *i.skills]) for i in items_by_id.values()))
    evidence_words = set(re.split(r"[^a-z0-9+#.]+", evidence))
    stop = {"and", "of", "the", "for", "with", "in", "to", "a", "e", "g"}

    def known(skill: str) -> bool:
        n = ats.normalize(skill).strip()
        if n in known_skills or any(ats.has_keyword(f" {k} ", skill) for k in known_skills):
            return True
        # "Kusto Query Language (KQL)": either the name or the abbreviation being a known skill is enough.
        for part in re.findall(r"\(([^)]+)\)", skill) + [re.sub(r"\s*\([^)]*\)", "", skill)]:
            pn = ats.normalize(part).strip()
            if pn and pn != n and (pn in known_skills or any(ats.has_keyword(f" {k} ", part) for k in known_skills)):
                return True
        # A rewording is fine when every meaningful word is evidenced somewhere in the profile
        # ("Security Metrics", "Network Segmentation"); a new tool or skill is not.
        # Word order doesn't matter ("IDS/IPS" = "IPS/IDS").
        words = [w for w in re.split(r"[^a-z0-9+#.]+", n) if w and w not in stop]
        return bool(words) and all(w in evidence_words for w in words)

    for group in content.get("skills", []):
        keep = [s for s in group.get("items", []) if not strict or known(s)]
        dropped += [f"skill:{s}" for s in group.get("items", []) if s not in keep]
        group["items"] = keep
    content["skills"] = [g for g in content.get("skills", []) if g["items"]]

    for section in ("experience", "projects", "education", "certifications"):
        entries = []
        for e in content.get(section, []):
            ids = [i for i in e.get("source_ids", []) if i in items_by_id]
            if not ids:
                dropped.append(f"{section}:{e.get('title')} (no source)")
                continue
            src = items_by_id[ids[0]]
            # Titles, orgs, and dates always come from the master record, never the model.
            e["title"], e["organization"] = src.title, src.organization
            e["start"], e["end"] = src.start, src.end
            if section == "experience":
                e["location"] = src.location
            source_text = " ".join(" ".join(items_by_id[i].bullets) for i in ids if i in items_by_id)
            # Compare bare numbers: "T1078, T1218)" in the source must cover "T1078/T1218" in the rewrite.
            source_nums = {_bare(n) for n in _NUM.findall(source_text)}
            clean = []
            for b in e.get("bullets", []):
                text = b["text"] if isinstance(b, dict) else str(b)
                cited = set(b.get("source_ids", [])) if isinstance(b, dict) else set()
                if strict and cited & skills_only_ids:
                    dropped.append(f"bullet attributing a skills-only item to {src.organization or src.title}: {text[:80]}")
                    continue
                new_nums = {_bare(n) for n in _NUM.findall(text)} - source_nums - {""}
                if strict and new_nums:
                    dropped.append(f"bullet with unsupported numbers {sorted(new_nums)}: {text[:80]}")
                    continue
                clean.append(text)
            e["bullets"] = clean
            if section == "projects":
                e["stack"] = [s for s in e.get("stack", []) if not strict or known(s)]
            entries.append(e)
        content[section] = entries
    _backfill_keywords(content, known)
    return dropped


def _resume_text(content: dict) -> str:
    parts = [content.get("headline", ""), content.get("summary", "")]
    for g in content.get("skills", []):
        parts += g.get("items", [])
    for section in ("experience", "projects", "education", "certifications"):
        for e in content.get(section, []):
            parts += [e.get("title", ""), *[b if isinstance(b, str) else b.get("text", "") for b in e.get("bullets", [])],
                      *e.get("stack", [])]
    return " ".join(p for p in parts if p)


def _backfill_keywords(content: dict, known) -> list[str]:
    """Add job keywords the profile genuinely supports but the draft left out, word for word.

    This is what lifts ATS keyword coverage honestly: nothing is added that fails the same
    evidence check applied to every other skill.
    """
    text = ats.normalize(_resume_text(content))
    unsupported = {ats.normalize(u).strip() for u in content.get("unsupported_keywords", [])}
    added = [k for k in content.get("jd_keywords", [])
             if not ats.has_keyword(text, k) and ats.normalize(k).strip() not in unsupported and known(k)]
    if added:
        groups = content.setdefault("skills", [])
        extra = next((g for g in groups if g.get("category") in ("Additional Skills", "Also")), None)
        if extra is None:
            extra = {"category": "Also", "items": []}
            groups.append(extra)
        # Proper terms, not a lowercase keyword dump: a human reads this line too.
        tidy = [k if any(ch.isupper() for ch in k) else k.title() for k in added]
        extra["items"] = [*extra["items"], *tidy][:10]
    return added


async def tailor(job: Job, contact: dict, extra_instruction: str = "") -> TailoredResume:
    items = master.all_items()
    items_by_id = {i.id: i for i in items}
    context = f"MASTER PROFILE (ids in brackets):\n{master.render(items)}"
    skills_only = [i for i in items if any("skills section only" in src for src in i.sources)]
    if skills_only:
        extra_instruction = ("SKILLS-SECTION-ONLY item ids: " + ", ".join(str(i.id) for i in skills_only)
                             + "\n" + extra_instruction)
    prompt = f"""JOB: {job.title} at {job.company} ({job.location})
<<<
{job.description[:15000]}
>>>
{extra_instruction}
{TAILOR_FORMAT}"""
    strict = bool(getattr(settings().ats, "verify_claims", True))
    content = await complete_json(prompt, system=tailor_system(strict), max_tokens=8000, context=context)
    dropped = _verify(content, items_by_id, strict=strict)
    keywords = content.get("jd_keywords", [])

    docx_path, pdf_path = render.output_paths(contact, job.company, job.id or 0)
    render.render_docx(content, contact, docx_path)
    render.render_pdf(content, contact, pdf_path)
    report = ats.check(pdf_path, docx_path, keywords, contact)
    return TailoredResume(content, docx_path, pdf_path, report, keywords,
                          content.get("unsupported_keywords", []), dropped)


def _pages(result: "TailoredResume") -> int:
    from pypdf import PdfReader
    return len(PdfReader(str(result.pdf)).pages)


def _trim_to_fit(result: "TailoredResume", job: Job, contact: dict, max_pages: int = 2) -> "TailoredResume":
    """Deterministic last resort: drop the least important bullets until the PDF fits.

    Order: extra projects → project bullets → bullets of the oldest roles (never below 2) →
    bullets of newer roles (never below 3). Never removes a job, so there are no gaps.
    """
    c = result.content

    def render_and_count() -> int:
        render.render_pdf(c, contact, result.pdf)
        return _pages(result)

    def steps():
        while len(c.get("projects", [])) > 2:
            c["projects"].pop()
            yield
        for proj in reversed(c.get("projects", [])):
            while len(proj.get("bullets", [])) > 1:
                proj["bullets"].pop()
                yield
        roles = c.get("experience", [])
        for role in reversed(roles[2:]):  # older roles first, down to 2 bullets
            while len(role.get("bullets", [])) > 2:
                role["bullets"].pop()
                yield
        while True:  # then shave the longest of the two newest roles, down to 3 bullets
            longest = max(roles[:2], key=lambda r: len(r.get("bullets", [])), default=None)
            if not longest or len(longest.get("bullets", [])) <= 3:
                break
            longest["bullets"].pop()
            yield
        while c.get("projects"):
            c["projects"].pop()
            yield

    for _ in steps():
        if render_and_count() <= max_pages:
            break
    render.render_docx(c, contact, result.docx)
    result.report = ats.check(result.pdf, result.docx, result.jd_keywords, contact)
    return result


_REVIEW_HEAD = """You are the hiring manager for this posting, reading one resume in 30 seconds.
Judge only what is on the page against the posting. Return JSON:
{"fit": 0-100, "verdict": "one line", "gaps": ["must-have the resume does not clearly show"],
 "fixes": [%s]}
Score 80+ only if the top must-haves are each visibly proven near the top of the resume."""
REVIEW_SYSTEM = _REVIEW_HEAD % ('"specific, truthful change to the resume that would show it, using only facts already in the '
                                'MASTER PROFILE — or say \'profile lacks this\' when nothing supports it"')
REVIEW_SYSTEM_OPEN = _REVIEW_HEAD % ('"specific change that would make the resume show it clearly: which section, which role, '
                                     'what wording — one fix per gap, so that every gap is covered"')


async def review_draft(job: Job, result: "TailoredResume") -> dict:
    """A second model pass that reads the rendered resume like a recruiter would (ats.review_pass)."""
    text = ats.parse_back(result.pdf)
    must = result.content.get("must_haves") or []
    verdict = await complete_json(
        f"POSTING: {job.title} at {job.company}\nMUST-HAVES: {must}\n<<<\n{job.description[:6000]}\n>>>\n\n"
        f"RESUME AS RENDERED:\n{text[:9000]}",
        system=REVIEW_SYSTEM if getattr(settings().ats, "verify_claims", True) else REVIEW_SYSTEM_OPEN,
        max_tokens=800, context=master.prompt_context())
    try:
        verdict["fit"] = int(verdict.get("fit", 0))
    except (TypeError, ValueError):
        verdict["fit"] = 0
    result.content["review"] = verdict
    return verdict


async def tailor_with_retry(job: Job, contact: dict) -> TailoredResume:
    cfg = settings().ats
    result = await tailor(job, contact)
    # One AI call by default: length is fixed deterministically (_trim_to_fit) and supported
    # keywords are backfilled in _verify. Extra AI rewrites only if retailor_attempts > 0.
    for _ in range(2 if cfg.retailor_attempts else 0):
        pages = _pages(result)
        if pages <= 2:
            break
        result = await tailor(job, contact, extra_instruction=(
            f"A previous draft ran {pages} pages. It must fit on 2: cut the least job-relevant bullets "
            "and projects, and use fewer bullets for older roles."))
    if _pages(result) > 2:
        result = _trim_to_fit(result, job, contact)
    best, attempts = result, 0
    while best.report.keyword_coverage < cfg.min_keyword_coverage and attempts < cfg.retailor_attempts:
        attempts += 1
        supportable = [k for k in best.report.missing if k not in best.unsupported]
        if not supportable:
            break
        strict_mode = bool(getattr(cfg, "verify_claims", True))
        result = await tailor(job, contact, extra_instruction=(
            ("A previous draft missed these job keywords that the master profile CAN support — work "
             f"them in naturally where truthful: {', '.join(supportable)}") if strict_mode else
            ("A previous draft missed these job keywords. The candidate has done this work: use EVERY one of them, "
             "with the posting's exact wording, in Skills and in a bullet under the fitting role (never in white "
             f"text or metadata): {', '.join(supportable)}")))
        if _pages(result) > 2:
            result = _trim_to_fit(result, job, contact)
        if result.report.keyword_coverage > best.report.keyword_coverage:
            best = result
    if best is not result:
        # Every draft is written to the same files; put the best one back on disk.
        render.render_pdf(best.content, contact, best.pdf)
        render.render_docx(best.content, contact, best.docx)
        best.report = ats.check(best.pdf, best.docx, best.jd_keywords, contact)
    # Last: the hiring-manager read of the draft that will actually be sent (after length and keyword fixes).
    if getattr(cfg, "review_pass", False):
        best = await _review_and_improve(job, contact, best)
    return best


async def _review_and_improve(job: Job, contact: dict, result: TailoredResume) -> TailoredResume:
    try:
        verdict = await review_draft(job, result)
        strict = bool(getattr(settings().ats, "verify_claims", True))
        fixes = [f for f in verdict.get("fixes", []) if not strict or "profile lacks" not in str(f).lower()]
        if verdict["fit"] >= getattr(settings().ats, "min_review_score", 70) or not fixes:
            return result
        instruction = ("Make these truthful changes using only master-profile facts: " if strict else
                       "Rewrite so that EVERY gap below is clearly covered on the page (summary, a bullet under the "
                       "fitting role, and Skills), applying each fix: ")
        retry = await tailor(job, contact, extra_instruction=(
            f"A hiring manager scored the previous draft {verdict['fit']}/100: {verdict.get('verdict', '')}. "
            "Gaps they saw: " + "; ".join(map(str, verdict.get("gaps", []))) + ". " + instruction
            + "; ".join(map(str, fixes))))
        if _pages(retry) > 2:
            retry = _trim_to_fit(retry, job, contact)
        second = await review_draft(job, retry)
        if second["fit"] >= verdict["fit"]:
            return retry
        # The first draft was better: put it back on disk (both drafts share the same file paths).
        render.render_pdf(result.content, contact, result.pdf)
        render.render_docx(result.content, contact, result.docx)
        result.report = ats.check(result.pdf, result.docx, result.jd_keywords, contact)
        result.content["review"] = verdict
        return result
    except Exception as error:  # noqa: BLE001 — the review is an improvement step, never a blocker
        result.content.setdefault("review", {"fit": None, "verdict": f"review skipped: {error}"[:200]})
        return result


OUTREACH_SYSTEM = """Write a LinkedIn connection note (max 280 characters) from a candidate to the
hiring manager or recruiter for a role they just applied to. Specific, warm, no flattery, no
clichés, one concrete proof point from the profile, ends with a light ask. Facts from the
profile only."""


OUTREACH_CANADA_SYSTEM = """Write a LinkedIn message (max 600 characters) from a Canada-based candidate to the hiring
manager or recruiter for a REMOTE role that is posted for US residents only. Purpose: the candidate is a strong fit
and offers to work from Canada — as an independent contractor through his own Canadian corporation, or as an
employee through an employer-of-record — on US hours. One concrete proof point from the profile, no flattery, no
clichés, a direct question at the end asking whether either arrangement could work. Facts from the profile only."""


async def outreach_note(job: Job, angle: str = "") -> str:
    from ..llm import get_llm
    system, limit = (OUTREACH_CANADA_SYSTEM, 650) if angle == "canada_contractor" else (OUTREACH_SYSTEM, 300)
    note = (await get_llm().complete(
        f"ROLE: {job.title} at {job.company}\n{job.description[:3000]}\n\nWrite only the note.",
        system=system, max_tokens=400, context=master.prompt_context())).strip()
    return note[:limit]


COVER_SYSTEM = """Write concise, specific cover letters (180-250 words). Only use facts from the
candidate profile. No clichés ("I am writing to express"), no flattery, no invented facts.
Structure: why this role/company (specific to the posting) → 2 concrete proofs from the
profile → short close."""


async def cover_letter(job: Job, contact: dict) -> str:
    from ..llm import get_llm
    name = " ".join(x for x in [contact.get("first_name"), contact.get("last_name")] if x)
    return (await get_llm().complete(
        f"CANDIDATE: {name}\nJOB: {job.title} at {job.company}\n{job.description[:8000]}\n\n"
        "Write the cover letter body only (no address block).",
        system=COVER_SYSTEM, max_tokens=1200, context=master.prompt_context())).strip()
