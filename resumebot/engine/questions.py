"""Answer application form questions — from config, learned answers, or grounded LLM output.

If none of those produce a confident, factual answer, raise NeedsHuman so the question goes to
the review queue. The bot never guesses facts about you.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any

from sqlmodel import select

from .. import db
from ..config import answers
from ..llm import complete_json
from ..models import LearnedAnswer
from ..profile import master


class NeedsHuman(Exception):
    def __init__(self, question: str, proposed: str = "", options: list[str] | None = None):
        super().__init__(question)
        self.question = question
        self.proposed = proposed
        self.options = options or []


@dataclass
class Field:
    label: str
    kind: str = "text"       # text | email | tel | url | number | textarea | select | radio | checkbox | file | date
    options: list[str] | None = None
    required: bool = False
    selector: str = ""       # stable CSS selector of the input, when the form gives one


def norm_q(q: str) -> str:
    q = re.sub(r"\*|\(required\)|\(optional\)", "", q.lower())
    return re.sub(r"[^a-z0-9]+", " ", q).strip()


def _a(path: str) -> str:
    cur: Any = answers()
    for part in path.split("."):
        cur = (cur or {}).get(part, "")
    return str(cur or "")


# (pattern, answers.yaml path) — first match wins. Order matters.
# "Decline to answer" in all the wordings forms use (also the Workday EEO guard's allow-list).
DECLINE_RE = r"decline|prefer not|do(n.t| not) wish|not (to )?(say|answer|disclose|self.identify)|rather not|choose not"

RULES: list[tuple[str, str]] = [
    (r"(location|city).{0,4}(province|state)|city and (province|state)", "__city_region"),
    (r"^(legal )?first name|given name", "contact.first_name"),
    (r"^(legal )?last name|surname|family name", "contact.last_name"),
    (r"preferred (first )?name", "contact.preferred_name"),
    (r"^full name$|^name$|^your name|employee name|applicant name|candidate name|printed name|your name", "__full_name"),
    (r"e ?mail", "contact.email"),
    # Workday "Languages" section: one row for English, fluent in everything.
    # Availability grids (TD and other banks): full-time permanent or temporary = yes, part-time / casual = no.
    (r"^full[- ]?time\b.*(permanent|temporary|contract|term)|^full[- ]?time$|available for full[- ]?time", "__yes"),
    (r"^part[- ]?time\b|^casual\b|^seasonal\b|^campus\b|intern/co-op", "__no"),
    (r"^temporary$|^contract$|^term( position)?$|^fixed[- ]term$", "__yes"),
    (r"weekly hours|hours per week|hours a week", "__hours"),
    (r"insurance licen[cs]e|securities licen[cs]e|mutual funds? licen[cs]e", "__no"),
    (r"previously worked for|been on assignment with|provided services to|previously (been )?employed (by|with|at)|worked (for|with) us before", "__not_applicable"),
    (r"^as an? (employee|contractor|contingent worker|intern|co-op|consultant|temporary worker)\b|^as a student|^in a capacity not listed", "__no"),
    (r"^not applicable$|^none of the above$|^none of these$", "__yes"),  # the "none applies" box in a required checkbox group
    (r"today.s date|date signed|signature date|^date$|date of (signature|submission)", "__today"),
    (r"fluent in this language", "__yes"),
    (r"(overall|reading|speaking|writing|spoken|written|oral|comprehension)\s*(proficiency)?$|proficiency", "__fluent"),
    (r"^language$|^languages?\b|which language", "__language"),
    (r"country (phone|dialing|calling) code|phone (country|dialing) code|country code", "__phone_country"),
    (r"phone (device )?type|device type", "__phone_type"),
    (r"\bextension\b|\bext\.?\b|^middle (name|initial)$|middle name|\bgpa\b|overall result|grade point", "__blank"),
    (r"phone|mobile", "contact.phone"),
    (r"linkedin", "contact.linkedin"),
    (r"github", "contact.github"),
    (r"portfolio|personal (web)?site|website", "__website"),
    (r"(receive|subscribe|sign up for|opt.?in).{0,40}(marketing|newsletter|promotional|updates about careers)|marketing communications|(receive|consent to).{0,40}(text messages?|sms)|opt.?in .{0,40}whatsapp", "__no_marketing"),
    (r"countr(y|ies) you (anticipate|expect|plan to|will be) work", "__work_country"),
    (r"address line 2|apartment|suite|unit number", "__address_line2"),
    (r"address line 1|street address|^address$|mailing address|home address", "contact.address"),
    (r"languages? .{0,20}(speak|fluent)|fluent.{0,20}languages?|what languages", "__languages"),
    (r"(i )?(have read|agree|consent|acknowledge|understand).{0,120}(privacy|policy|guidelines|terms|notice|processing)", "__consent"),
    (r"postal|zip", "contact.postal_code"),
    (r"^location( city)?$", "__location"),  # bare "Location": US job → where you'd move; else where you live
    (r"^city|current city|^current location( city)?$|what city|city of residence|where do you (currently )?(live|reside)", "contact.city"),
    (r"where are you (currently )?(located|based)|(current )?location of residence|location where you (permanently )?reside|where (are you|do you) (currently )?(located|based|live)|^current (city|location)", "__city_region"),
    # Where you'd work (not where you live): you'll move to your preferred city for a US job.
    (r"where (do|will|would) you plan (on|to) (work|working) from|^work location$|from which (city|country) will you work|"
     r"preferred (work )?(location|city|office)|where would you (like|prefer) to (work|be based)", "__work_location"),
    (r"province|\bstate\b", "contact.province_state"),
    (r"^country", "contact.country"),
    # "Must be authorized to work … without requiring sponsorship. Yes – I meet this / No – I do not": one
    # statement to confirm, not the "will you need sponsorship?" question (where your answer is No).
    (r"authori[sz].{0,160}without .{0,40}sponsor|without .{0,40}sponsor.{0,160}authori[sz]", "__authorized_without_sponsorship"),
    # "Are you legally eligible to work … and if so, do you require visa sponsorship?" — one question, two facts.
    (r"(eligible|authori[sz]ed|right to work).{0,200}sponsor", "__eligibility_and_sponsorship"),
    (r"sponsor", "__sponsorship"),
    (r"(legally )?(authori[sz]ed|eligible|entitled|permit).{0,40}work", "__authorization"),
    (r"relocat", "work_authorization.willing_to_relocate"),
    (r"notice period", "logistics.notice_period"),
    (r"(earliest|when can you|available to) start|start date|availability", "logistics.earliest_start"),
    # Agency / contract forms (2026-10-13): rate questions come in many spellings; engagement type is in answers.yaml.
    (r"hourly rate|(expected|desired|target|bill|pay|contract|all.?in|all.?inclusive) rate|rate (expectation|per hour|/ ?hr)|\brate\b.{0,30}\b(inc|incorporated|t4)\b", "logistics.desired_hourly_contract_cad"),
    (r"are you (currently )?incorporated|do you have (a|an) (corporation|incorporated|business number|hst)|incorporated\?$", "__yes"),
    (r"incorporated|\binc\b.{0,20}\bt4\b|\bt4\b.{0,20}\binc\b|sole proprietor|engagement type|contractor type|employment (type )?preference|(contract|work) as an? (independent|incorporated)|business number|\bhst\b", "logistics.contract_engagement"),
    (r"salary|compensation|pay expectation", "__salary"),
    (r"years of (professional |total )?experience$|total years", "logistics.years_experience_total"),
    (r"highest (level of )?education|degree", "logistics.highest_education"),
    (r"\bgender\b|\bsex\b", "eeo.gender"),
    (r"\brace\b|ethnic|hispanic|latin[oa]x?|visible minority|indigenous|aboriginal|first nations|m[ée]tis|racialized", "eeo.race_ethnicity"),
    (r"sexual orientation|gender identity", "eeo.gender_identity"),
    (r"veteran|military (experience|service)|armed forces|(regular|reserve) forces", "eeo.veteran_status"),
    (r"disabilit", "eeo.disability"),
    (r"pronoun", "eeo.pronouns"),
    # Work-arrangement questions only — not "experience with remote access / hybrid cloud / Office".
    (r"(open|willing|comfortable|able) to .{0,20}\bremote|\bremote(ly)? (work|role|position|job)|work(ing)? remotely",
     "logistics.open_to_remote"),
    (r"(open|willing|comfortable|able) to .{0,20}\bhybrid|\bhybrid (work|role|position|job|schedule|model|arrangement)",
     "logistics.open_to_hybrid"),
    (r"(open|willing|comfortable|able) to .{0,30}(\bon ?site|in (the )?office)|"
     r"\bon ?site (work|role|position|job)|(work|commute|come) (in|into|to) (the |our )?office",
     "logistics.open_to_onsite"),
]


# "…in the country you reside", "…to remain in your current location": about where you live now, not the job.
RESIDENCE_RE = re.compile(r"countr(y|ies) (in which |where )?you (currently )?(reside|live|are located|are based)|"
                          r"your current (location|country)|country of residence|where you (currently )?(reside|live)", re.I)


def _answer_as_us(question: str, job_location: str) -> bool:
    """Answer with your US facts (not authorized yet / TN) only when the job can't be done from Canada and the
    question isn't about where you live. A posting open in "United States | Canada" is a Canadian application."""
    from .geography import is_canada_location, is_us_location
    if re.search(r"\bcanada\b", question, re.I) or RESIDENCE_RE.search(question):
        return False
    if is_us_location(question):
        return True
    return is_us_location(job_location) and not is_canada_location(job_location)


def _special(key: str, question: str, job_location: str) -> str:
    us = _answer_as_us(question, job_location)
    if key == "__no_marketing":  # never opt in to marketing
        return "No"
    if key == "__blank":  # optional detail we never have (phone extension)
        return ""
    if key == "__yes":
        return "Yes"
    if key == "__no":
        return "No"
    if key == "__hours":
        return "37"
    if key == "__not_applicable":  # never worked for / contracted with the employer: lists say "Not Applicable", yes/no says No
        return "Not Applicable, No"  # whole hours: Workday's numeric field drops the decimal point ("37.5" became 375)
    if key == "__today":
        from datetime import date
        return date.today().strftime("%m/%d/%Y")
    if key == "__fluent":
        return "Fluent"
    if key == "__language":
        return "English"
    if key == "__phone_country":  # Workday "Country Phone Code": the option reads "Canada (+1)"
        return "Canada (+1)"
    if key == "__phone_type":
        return "Mobile"
    if key == "__address_line2":  # always optional; leave blank when there's none
        return _a("contact.address_line2")
    if key == "__website":  # no portfolio → GitHub is the next best public site
        return _a("contact.portfolio") or _a("contact.github")
    if key == "__languages":
        langs = answers().get("contact", {}).get("languages") or ["English"]
        return ", ".join(langs) if isinstance(langs, list) else str(langs)
    if key == "__consent":  # same permission as consent checkboxes (answers.yaml: application_consent)
        return "Yes" if answers().get("application_consent") else ""
    if key == "__work_country":  # where the job is; offered in the US too → the US (you'll move there)
        return "United States" if us else _a("contact.country")
    if key == "__location":
        return (us and _a("logistics.preferred_work_location")) or _a("contact.city")
    if key == "__work_location":  # US job → your preferred US city; otherwise where you live
        if us and _a("logistics.preferred_work_location"):
            return _a("logistics.preferred_work_location")
        return ", ".join(x for x in [_a("contact.city"), _a("contact.province_state")] if x)
    if key == "__city_region":
        return ", ".join(x for x in [_a("contact.city"), _a("contact.province_state")] if x)
    if key == "__full_name":
        return " ".join(x for x in [_a("contact.first_name"), _a("contact.last_name")] if x)
    if key == "__authorized_without_sponsorship":
        authorized = _a("work_authorization.united_states" if us else "work_authorization.canada")
        needs = _a("work_authorization.requires_sponsorship_us" if us else "work_authorization.requires_sponsorship_canada")
        if not authorized or not needs:
            return ""
        return "Yes" if authorized.lower().startswith("y") and needs.lower().startswith("n") else "No"
    if key == "__sponsorship":
        return _a("work_authorization.requires_sponsorship_us" if us else "work_authorization.requires_sponsorship_canada")
    if key == "__authorization":
        return _a("work_authorization.united_states" if us else "work_authorization.canada")
    if key == "__salary":
        return _a("logistics.desired_salary_usd" if us else "logistics.desired_salary_cad")
    return _a(key)



# Personal screening questions (answers.yaml → screening). Matched on the normalized label; first match
# wins. A blank answer stops and asks you — these facts are never guessed by the AI.
SCREENING_RULES: list[tuple[str, str]] = [
    (r"arbitration", "agree_to_arbitration"),
    (r"confidential(ity)? (information|agreement)|non disclosure|\bnda\b", "confidentiality_agreement"),
    (r"background (check|screening)s? .{0,80}third.party|third.party .{0,80}background|strider", "third_party_background_screening"),
    (r"close relative of a government official|relative of a (government|public) official", "relative_of_government_official"),
    (r"(current|former) (government|public) official|government official in the last", "government_official"),
    (r"referred .{0,60}senior leader|senior leader .{0,80}referred", "referred_by_client_leader"),
    (r"conflict of interest|financial interest in", "conflict_of_interest"),
    (r"(family|relatives?|related to|personal relationships?|domestic partner).{0,80}(work|employed|at )", "relatives_at_company"),
    (r"criminal (record|conviction|offen)|convicted|pending (criminal )?charges", "criminal_convictions"),
    (r"non.?compete|non.?solicit|post.?employment restrictions?|restrictive covenant", "non_compete"),
    (r"outside business|side business|board roles?|advisory .{0,20}roles?", "outside_business"),
    (r"\bfinra\b|series (7|24|27|63|65|66)", "finra_licenses"),
    (r"(interviewed|applied) (with|at|for) .{0,40}(before|previously)|ever interviewed", "interviewed_here_before"),
    (r"(previously|ever|currently).{0,30}(worked|employed|consult(ed|ant)|contractor).{0,40}(at|by|for|with)\b|"
     r"been employed by|worked for .{0,40} before|been a consultant for", "previously_employed_here"),
    (r"(member|contributor) .{0,30}(our )?communit", "community_contributor"),
    (r"\bai policy\b|policy on (the )?use of ai|use of ai .{0,40}application", "ai_policy_agreement"),
    (r"(monday|mon) .{0,20}(friday|fri) .{0,40}\d|on.?call|weekends?( and|/| or) holidays?|weekend shifts?|"
     r"(shifts?|rotation|schedule|hours) .{0,80}(comfortable|committed|willing|able|available)|"
     r"(comfortable|committed|willing|able|available) .{0,60}(shifts?|rotation|evenings?|nights?|weekends?|overnight)", "fixed_shift_and_on_call"),
    (r"sexual orientation", "sexual_orientation"),
    (r"name pronunciation|pronounce your name", "name_pronunciation"),
    (r"^(education )?school( name)?$|^(university|college|institution)( name)?$|school you attended", "__school"),
    (r"^discipline$|field of study|^major$|area of study", "__discipline"),
    # Ashby's education block (labels are prefixed "Education" by the form scanner).
    (r"^education degree$", "__degree"),
    (r"^education start date$", "__education_start"),
    (r"^education end date$", "__education_end"),
]
AGREEMENT_KEYS = {"agree_to_arbitration", "confidentiality_agreement", "third_party_background_screening", "ai_policy_agreement"}
NONE_OPTION_RE = re.compile(r"^(n/?a|none|not applicable)\b|^no\b|do not hold|don.t hold|"
                            r"^i (have|am|do|did|was) (not|never)\b|^i (haven|don|didn|wasn).t\b|^never\b", re.I)


def _employers() -> list[str]:
    from ..models import ProfileItem
    with db.session() as s:
        rows = s.exec(select(ProfileItem.organization).where(ProfileItem.kind == "experience")).all()
    names = set()
    for org in rows:
        for part in re.split(r"[(/]|\bvia\b", org or ""):
            if norm_q(part):
                names.add(norm_q(part))
    return sorted(names)


def _education_date(value: str, options: list[str]) -> str:
    """answers.yaml education.start_date / end_date ("2014-09") → the month name or the year, whichever the
    menu lists. Blank in answers.yaml → blank here (the dates are optional; never guessed)."""
    year, _, month = value.strip().partition("-")
    if not year.isdigit():
        return ""
    if any(o in MONTHS for o in options):
        return MONTHS[int(month) - 1] if month.isdigit() and 1 <= int(month) <= 12 else ""
    return year


def screening_answer(f: "Field", company: str) -> tuple[bool, str]:
    """(matched, answer). matched with "" answer → you must answer it (it's a fact about you)."""
    q = norm_q(f.label)
    for pattern, key in SCREENING_RULES:
        if not re.search(pattern, q):
            continue
        if key == "__school":
            val = _a("education.school")
        elif key == "__discipline":
            val = _a("education.discipline")
        elif key == "__degree":
            val = _a("education.degree") or _a("logistics.highest_education")
        elif key in ("__education_start", "__education_end"):
            val = _education_date(_a("education.start_date" if key == "__education_start" else "education.end_date"),
                                  f.options or [])
        else:
            val = _a(f"screening.{key}").strip()
        if key == "previously_employed_here" and val.lower() == "auto":
            targets = [norm_q(company)] + [n for n in _employers() if f" {n} " in f" {q} "]
            val = "Yes" if any(t and t in _employers() for t in targets) else "No"
        if not val:
            return True, ""
        options = f.options or []
        if key in AGREEMENT_KEYS and val.lower().startswith("n"):
            return True, ""  # declined: the caller turns this job into a manual card
        if key in AGREEMENT_KEYS and options:
            if val.lower().startswith("y"):
                agree = [o for o in options if re.search(r"\b(agree|acknowledge|consent|yes|accept)", o, re.I)
                         and not re.search(r"\b(do not|don.t|disagree|decline)\b", o, re.I)]
                return True, (agree[0] if agree else closest_option(val, options) or "")
        if options and val.lower() in ("no", "none", "n/a"):
            pick = closest_option(val, options)
            if not pick:
                pick = next((o for o in options if NONE_OPTION_RE.search(o.strip())), None)
            return True, pick or ""
        return True, (closest_option(val, options) if options else val) or ""
    return False, ""


def key_is_legal(label: str) -> bool:
    q = norm_q(label)
    return any(re.search(p, q) for p, k in SCREENING_RULES if k in AGREEMENT_KEYS)


def _declined_agreement(label: str) -> bool:
    q = norm_q(label)
    for p, k in SCREENING_RULES:
        if k in AGREEMENT_KEYS and re.search(p, q):
            return _a(f"screening.{k}").strip().lower().startswith("n")
    return False


def closest_option(answer: str, options: list[str]) -> str | None:
    if not options:
        return answer
    low = {o.lower().strip(): o for o in options}
    if answer.lower().strip() in low:
        return low[answer.lower().strip()]
    # yes/no style: fine when one option starts that way; several ("Yes, H-1B" / "Yes, Netherlands Highly Skilled
    # Migrant Visa") means the options carry more meaning than yes/no — don't guess between them.
    m = re.match(r"(yes|no)\b", answer.strip(), re.I)
    if m:
        same = [o for o in options if re.match(rf"{m.group(1)}\b", o.strip(), re.I)]
        if len(same) == 1:
            return same[0]
        if len(same) > 1:
            return None
    synonyms = {"male": ["man", "cisgender man"], "female": ["woman", "cisgender woman"],
                "united states": ["us", "usa", "united states of america", "u s"]}
    for alt in synonyms.get(answer.lower().strip(), []):
        if alt in low:
            return low[alt]
    if "decline" in answer.lower():
        for o in options:
            if re.search(r"decline|prefer not|do(n.t| not) wish|not (to )?(say|answer|disclose|self.identify)|rather not", o, re.I):
                return o
    contained = _containing_option(answer, options)
    if contained:
        return contained
    m = difflib.get_close_matches(answer, options, n=1, cutoff=0.6)
    return m[0] if m else None


PROVINCES = {"ON": "Ontario", "BC": "British Columbia", "AB": "Alberta", "QC": "Quebec", "MB": "Manitoba",
             "SK": "Saskatchewan", "NS": "Nova Scotia", "NB": "New Brunswick", "NL": "Newfoundland",
             "PE": "Prince Edward Island"}


def _containing_option(answer: str, options: list[str]) -> str | None:
    """'Toronto' -> 'Toronto, Ontario, Canada' (not 'Toronto, Ohio, United States').

    Picks options containing the answer as whole words; ties go to the option that also
    mentions your province/state or country from answers.yaml.
    """
    from .geography import US_STATES
    key = norm_q(answer)
    if len(key) < 3 or key in ("yes", "no"):
        return None
    hits = [o for o in options if re.search(rf"\b{re.escape(key)}\b", norm_q(o))]
    city, _, state = (x.strip() for x in answer.partition(","))
    if not hits and state.upper() in US_STATES:  # "New York, NY" → a US "New York" option, not the UK one
        hits = [o for o in options if re.search(rf"\b{re.escape(norm_q(city))}\b", norm_q(o))]
        context = [norm_q(x) for x in (state, US_STATES[state.upper()], "united states", "usa", "us")]
    else:
        region = _a("contact.province_state")
        context = [norm_q(x) for x in (region, PROVINCES.get(region.upper(), ""), _a("contact.country")) if x]
    if not hits:
        return None
    return max(hits, key=lambda o: (sum(f" {c} " in f" {norm_q(o)} " for c in context), -len(o)))


def _clean_url(value: str) -> str:
    """Drop tracking/query strings from profile URLs (e.g. LinkedIn's ?isSelfProfile=true)."""
    return value.split("?")[0] if value.startswith(("http://", "https://")) and "linkedin.com" in value else value


NOT_ELIGIBLE_RE = re.compile(r"\b(not|no longer|n.t) (legally |currently )?(eligible|authori[sz]ed|permitted|allowed)|"
                             r"do(es)? not have (the )?(right|authori)|^no\b", re.I)
NO_SPONSOR_RE = re.compile(r"(\bnot\b|n.t\b|\bwithout\b|\bno\b|\bnever\b).{0,40}(require|need|sponsor)", re.I)
NEEDS_SPONSOR_RE = re.compile(r"(will|would|do|may|i) (require|need)|requires? (visa )?sponsorship|need(s)? sponsorship|"
                              r"sponsorship (is |will be )?(required|needed)", re.I)


def eligibility_option(options: list[str], authorized: bool, needs_sponsorship: bool) -> str | None:
    """Pick the option whose *meaning* matches both facts. Prefix matching on "Yes"/"No" got these wrong:
    "No" (no sponsorship needed) selected "No, I am not legally eligible to work…" on a Toronto role."""
    def fits(o: str) -> bool:
        not_eligible = bool(NOT_ELIGIBLE_RE.search(o))
        no_sponsor = bool(NO_SPONSOR_RE.search(o))
        needs = bool(NEEDS_SPONSOR_RE.search(o)) and not no_sponsor
        if authorized and not_eligible:
            return False
        if not authorized and not not_eligible:
            return False
        if needs_sponsorship:
            return needs or not no_sponsor and not_eligible
        return not needs
    hits = [o for o in options if fits(o)]
    return hits[0] if len(hits) == 1 else None


def from_rules(f: Field, job_location: str = "") -> str | None:
    q = norm_q(f.label)
    for pattern, key in RULES:
        if re.search(pattern, q):
            if key == "__eligibility_and_sponsorship":
                us = _answer_as_us(f.label, job_location)
                authorized = _a("work_authorization.united_states" if us else "work_authorization.canada")
                needs = _a("work_authorization.requires_sponsorship_us" if us else "work_authorization.requires_sponsorship_canada")
                if not authorized or not needs or not f.options:
                    return None
                return eligibility_option(f.options, authorized.lower().startswith("y"), needs.lower().startswith("y"))
            if key == "__blank":
                return ""  # a deliberate blank (phone extension): answered, not unanswered
            val = _special(key, f.label, job_location) if key.startswith("__") else _a(key)
            val = _clean_url(val)
            if val and f.options and ", " in val:  # several answers (e.g. languages): match each to an option
                parts = [closest_option(p, f.options) for p in val.split(", ")]
                return ", ".join(p for p in parts if p) or None
            if val:
                return closest_option(val, f.options or [])
            return None
    return None


def from_memory(f: Field) -> str | None:
    q = norm_q(f.label)
    custom = {norm_q(k): str(v) for k, v in (answers().get("custom") or {}).items() if v}
    match = difflib.get_close_matches(q, list(custom), n=1, cutoff=0.88)
    if match:
        return closest_option(custom[match[0]], f.options or [])
    with db.session() as s:
        learned = list(s.exec(select(LearnedAnswer)))
    by_q = {la.question_norm: la for la in learned}
    match = difflib.get_close_matches(q, list(by_q), n=1, cutoff=0.9)
    if match:
        la = by_q[match[0]]
        la.uses += 1
        db.save(la)
        return closest_option(la.answer, f.options or [])
    return None


def remember(question: str, answer: str) -> None:
    q = norm_q(question)
    with db.session() as s:
        row = s.exec(select(LearnedAnswer).where(LearnedAnswer.question_norm == q)).first()
        row = row or LearnedAnswer(question_norm=q, question=question, answer=answer)
        row.answer = answer
        s.add(row)
        s.commit()


ANSWER_SYSTEM = """You fill in job application questions for a candidate using ONLY the facts
in their profile and standard answers. You are careful and honest.
- Factual questions (experience with X, years with Y, certifications, clearances, licenses):
  answer only if the profile clearly supports it. If the profile doesn't say, set grounded=false.
- Open-ended questions (why this company, describe a project): write a concise, specific answer
  (60-150 words) drawn from the profile; grounded=true.
- If options are given, the answer MUST be exactly one of the options.
- Never claim anything the profile doesn't support."""


async def from_llm(f: Field, job_title: str, company: str, description: str) -> tuple[str, bool, float]:
    std = {k: v for k, v in answers().items() if k != "eeo"}
    result = await complete_json(f"""STANDARD ANSWERS: {std}

JOB: {job_title} at {company}
{description[:4000]}

QUESTION: {f.label}
FIELD TYPE: {f.kind}
OPTIONS: {f.options or 'free text'}

Return {{"answer": "...", "grounded": true|false, "confidence": 0.0-1.0, "reason": "short"}}""",
        system=ANSWER_SYSTEM, max_tokens=800, context=master.prompt_context(),
        fast=f.kind != "textarea")  # written answers are read by people; use the main model
    return str(result.get("answer", "")), bool(result.get("grounded")), float(result.get("confidence", 0))


HEARD_RE = re.compile(r"how did you (first )?(hear|find|learn|come across)|where did you (hear|find|learn|see)|what (brought|led) you to|source of (your )?application|referral source", re.I)
# What to look for in the options, by where the bot actually found the job (truthful answer first).
HEARD_PREFERENCES = {
    "linkedin": [r"linkedin.*(job|post)", r"linkedin"],
    "indeed": [r"indeed"],
    "": [r"careers? (page|site|website)|company (web)?site|our website|corporate website",
         r"job board|online job|job posting|internet|online"],
}


def heard_about(f: Field, source: str) -> str:
    """'How did you hear about us?' → the option matching where the job was actually found."""
    if not HEARD_RE.search(f.label):
        return ""
    prefs = HEARD_PREFERENCES.get(source, []) + HEARD_PREFERENCES[""] + [r"^other$"]
    if not f.options:
        return {"linkedin": "LinkedIn", "indeed": "Indeed"}.get(source, "Company careers page")
    for pattern in prefs:
        for option in f.options:
            if re.search(pattern, option, re.I):
                return option
    return ""


# Greenhouse's employment block: #company-name-0, #title-0, #start-date-month-0 … #current-role-0_1, one
# index per job. (Its education block uses a double dash — #school--0 — so it never matches here.)
WORK_HISTORY_RE = re.compile(r"^#(company-name|title|start-date-month|start-date-year|end-date-month|end-date-year"
                             r"|current-role)-(\d+)(?:_\d+)?$")
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def work_history(f: Field) -> str:
    """Employment-history fields → the Nth job in your master profile (newest first, like the resume)."""
    m = WORK_HISTORY_RE.match(f.selector or "")
    if not m:
        return ""
    jobs = [i for i in master.all_items() if i.kind == "experience"]
    if int(m.group(2)) >= len(jobs):
        return ""
    job = jobs[int(m.group(2))]
    current = (job.end or "").lower() in ("present", "current")
    if not current and not job.end:
        return ""  # end date unknown: ask rather than invent one
    from datetime import date
    today = date.today()
    start_y, _, start_m = (job.start or "").partition("-")
    # A current job still has required end-date boxes until "Current role" is ticked: this month.
    end_y, _, end_m = (f"{today.year}-{today.month:02d}" if current else job.end).partition("-")
    month = lambda mm: MONTHS[int(mm) - 1] if mm.isdigit() and 1 <= int(mm) <= 12 else ""  # noqa: E731
    value = {"company-name": job.organization, "title": job.title, "start-date-month": month(start_m),
             "start-date-year": start_y, "end-date-month": month(end_m), "end-date-year": end_y,
             "current-role": "Yes" if current else "No"}[m.group(1)]
    if m.group(1) == "current-role" and f.options and len(f.options) == 1:
        return f.options[0] if current else ""  # a lone "Current role" checkbox
    return (closest_option(value, f.options) if f.options and value else value) or ""


WORK_RIGHTS_RE = re.compile(r"sponsor|authori[sz]ed to work|legally (eligible|authori[sz]ed|permitted)|right to work|"
                            r"work (permit|visa|authori[sz]ation)|eligible to work", re.I)


class Answerer:
    """Per-application answerer. Records every answer and where it came from."""

    def __init__(self, job_title: str, company: str, description: str, location: str = "",
                 min_confidence: float = 0.8, source: str = ""):
        self.job_title, self.company, self.description, self.location = job_title, company, description, location
        self.source = source
        self.min_confidence = min_confidence
        self.log: dict[str, dict[str, str]] = {}

    async def __call__(self, f: Field) -> str:
        heard = heard_about(f, self.source)
        if heard:
            self.log[f.label] = {"answer": heard, "origin": f"where the job was found ({self.source})"}
            return heard
        val = work_history(f)
        if val:
            self.log[f.label] = {"answer": val, "origin": "work history (master profile)"}
            return val
        if norm_q(f.label).startswith(("address line 2", "home address line 2", "apartment", "suite")) and \
                not _a("contact.address_line2"):
            self.log[f.label] = {"answer": "", "origin": "left blank (optional)"}
            return ""
        # Your own custom/approved answers beat the generic rules.
        val = from_memory(f)
        if val:
            self.log[f.label] = {"answer": val, "origin": "memory"}
            return val
        matched, val = screening_answer(f, self.company)
        if matched:
            if val:
                self.log[f.label] = {"answer": val, "origin": "answers.yaml screening"}
                return val
            if key_is_legal(f.label) and _declined_agreement(f.label):
                from ..sources.base import ManualRequired
                raise ManualRequired(f"you chose not to auto-agree: {f.label[:80]}")
            if not f.required:
                self.log[f.label] = {"answer": "", "origin": "skipped optional (screening blank)"}
                return ""
            raise NeedsHuman(f.label, "", f.options)  # a fact about you: never guessed
        val = from_rules(f, self.location)
        if val and self.source == "workday" and re.search(r"\bphone\b", f.label, re.I) \
                and not re.search(r"code|extension|type|device", f.label, re.I):
            digits = re.sub(r"\D", "", val)
            val = digits[-10:] if len(digits) >= 10 else val  # Workday keeps the country code in its own field
        if val:
            self.log[f.label] = {"answer": val, "origin": "config"}
            return val
        if val == "":  # a rule says this field stays blank even when the form marks it required
            self.log[f.label] = {"answer": "", "origin": "left blank (rule)"}
            return ""
        if f.options and WORK_RIGHTS_RE.search(f.label):
            if not f.required:
                self.log[f.label] = {"answer": "", "origin": "skipped optional (work-rights wording unclear)"}
                return ""
            raise NeedsHuman(f.label, "", f.options)  # a legal statement about you: asked, not guessed
        answer, grounded, conf = await from_llm(f, self.job_title, self.company, self.description)
        if f.options:
            answer = closest_option(answer, f.options) or ""
        if answer and grounded and conf >= self.min_confidence:
            self.log[f.label] = {"answer": answer, "origin": f"llm ({conf:.2f})"}
            return answer
        if not f.required:
            self.log[f.label] = {"answer": "", "origin": "skipped optional"}
            return ""
        raise NeedsHuman(f.label, answer, f.options)
