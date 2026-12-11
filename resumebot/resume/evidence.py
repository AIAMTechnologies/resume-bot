"""Build resume text by selecting immutable, role-scoped profile facts."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from ..models import ProfileItem


class Selection(BaseModel):
    fact: str
    wording: Literal["original", "concise", "approved"] = "original"
    suggestion: str = Field(default="", max_length=1200)
    reason: str = Field(default="", max_length=300)


class Requirement(BaseModel):
    requirement: str
    support: Literal["matched", "partial", "missing"]
    facts: list[str] = Field(default_factory=list)


class Plan(BaseModel):
    bullets: list[Selection]
    summary: list[Selection] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    headline: str = ""
    requirements: list[Requirement] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    question: str = ""


PLACEHOLDER = re.compile(r"\[(?:verify|tbd|confirm|insert|number|metric|amount|percent|x+|y%|\$x)[^\]]*\]", re.I)
EDIT_RULES = (
    (r"\bin order to\b", "to"),
    (r"\bon a monthly basis\b", "monthly"),
    (r"\bon a weekly basis\b", "weekly"),
    (r"\bon a daily basis\b", "daily"),
    (r"\bat the present time\b", "currently"),
    (r"\bfor the purpose of\b", "for"),
)
BUZZWORDS = re.compile(r"\b(spearheaded|leveraged|synergies|drove impact|delved)\b", re.I)


def concise(text: str) -> str:
    # Only fixed editorial substitutions. An unrestricted subsequence could drop "planned" or "not".
    # "Supported the review by identifying X" states the candidate identified X.
    # Keep the entire complement, including every qualifier and number.
    lead = re.match(r"^Supported (?:incident response process maturity|process maturity|continuous improvement|"
                    r"reporting|documentation|the review) by (identifying|documenting|building|reviewing|testing) (.+)$", text)
    if lead:
        verbs = {"identifying": "Identified", "documenting": "Documented", "building": "Built",
                 "reviewing": "Reviewed", "testing": "Tested"}
        text = f"{verbs[lead[1]]} {lead[2]}"
    for pattern, replacement in EDIT_RULES:
        text = re.sub(pattern, replacement, text)
    # Omit generic intent after a completed action. Keep qualifiers, named entities,
    # measurements and substantive results intact. This never promotes intent to an outcome.
    purpose = re.fullmatch(r"((?:Built|Created|Developed|Documented|Implemented|Maintained) [^.;!?]+?) "
                           r"to (?:improve|support) ([a-z ,\-]+)[.]?", text)
    generic_intent = {"and", "response", "consistency", "documentation", "quality", "escalation",
                      "decision-making", "reporting", "clarity", "efficiency", "readability"}
    if (purpose and len(text.split()) >= 15
            and set(re.findall(r"[a-z-]+", purpose[2])) <= generic_intent):
        text = purpose[1].rstrip(",") + "."
    return text


@dataclass(frozen=True)
class Fact:
    id: str
    owner: ProfileItem
    field: str
    original: str
    approved: str = ""

    def render(self, wording: str) -> str:
        if wording == "approved" and self.approved:
            return self.approved
        if wording == "concise":
            return concise(self.original)
        return self.original

    def audit(self, section: str, text: str, reason: str) -> dict:
        return {"fact": self.id, "record": self.owner.id, "section": section, "title": self.owner.title,
                "organization": self.owner.organization, "original": self.original, "text": text,
                "reason": reason, "sources": list(self.owner.sources)}


def catalog(items: list[ProfileItem], approved: dict[str, str] | None = None) -> dict[str, Fact]:
    facts = {}
    for item in items:
        if (item.hidden or PLACEHOLDER.search(item.title)
                or (item.kind in ("certification", "education") and any(PLACEHOLDER.search(b) for b in item.bullets))):
            continue
        for field, values in (("title", [item.title]), ("bullet", item.bullets), ("skill", item.skills)):
            for text in values:
                text = text.strip()
                if not text or PLACEHOLDER.search(text):
                    continue
                # An edited source or a change of employer invalidates an earlier approval.
                identity = "\0".join([str(item.id), item.kind, item.organization, item.title,
                                      item.start, item.end, field, text])
                key = f"{item.id}-{hashlib.sha256(identity.encode()).hexdigest()[:16]}"
                facts[key] = Fact(key, item, field, text, (approved or {}).get(key, ""))
    return facts


def prompt_rows(facts: dict[str, Fact]) -> list[dict]:
    result = []
    for f in facts.values():
        row = {"id": f.id, "kind": f.owner.kind, "field": f.field, "role": f.owner.title,
               "employer": f.owner.organization, "text": f.original}
        if f.approved:
            row["approved"] = f.approved
        short = concise(f.original)
        if short != f.original:
            row["concise"] = short
        result.append(row)
    return result


SECTIONS = {"experience": "experience", "project": "projects", "education": "education",
            "certification": "certifications"}


def assemble(plan: Plan, facts: dict[str, Fact]) -> tuple[dict, list[str]]:
    if not facts:
        raise ValueError("Add resume facts to the master profile before tailoring.")
    content = {"summary": "", "headline": "", "skills": [], "experience": [], "projects": [],
               "education": [], "certifications": [], "header_evidence": []}
    rejected = []
    entries = {}
    facts_by_owner = {}
    for f in facts.values():
        facts_by_owner.setdefault(f.owner.id, []).append(f)
        item = f.owner
        if f.field == "title" and item.kind in SECTIONS:
            entries[item.id] = {"record_evidence": f.audit(SECTIONS[item.kind], item.title, "Recorded title"),
                                "source_ids": [item.id], "title": item.title, "organization": item.organization,
                                "location": item.location, "start": item.start, "end": item.end,
                                "bullets": [], "evidence": []}

    def selected(choice, section, allowed_kinds):
        fact = facts.get(choice.fact)
        if not fact or fact.field != "bullet" or fact.owner.kind not in allowed_kinds:
            rejected.append(f"{section}: invalid source {choice.fact}")
            return None
        text = fact.render(choice.wording)
        reason = {"original": "Kept source wording", "approved": "Candidate-approved wording",
                  "concise": "Shortened a stock phrase"}[choice.wording]
        audit = fact.audit(section, text, reason if text != fact.original else "Kept source wording")
        if choice.suggestion and choice.suggestion not in (fact.original, text):
            audit["suggestion"] = choice.suggestion
            audit["suggestion_reason"] = choice.reason
        return fact, text, audit

    for choice in plan.bullets:
        pick = selected(choice, "bullet", SECTIONS)
        if not pick:
            continue
        f, text, audit = pick
        entry = entries.get(f.owner.id)
        if entry is None or text in entry["bullets"]:
            continue
        entry["bullets"].append(text)
        entry["evidence"].append(audit)
    for f in facts.values():
        item = f.owner
        if f.field == "title" and item.id in entries:
            entry = entries[item.id]
            if item.kind in ("education", "certification"):
                # Status can live in a bullet on older profiles. Keep all qualifiers with the title.
                for fact in facts_by_owner.get(item.id, []):
                    if fact.field == "bullet" and fact.original not in entry["bullets"]:
                        entry["bullets"].append(fact.original)
                        entry["evidence"].append(fact.audit("bullet", fact.original, "Credential details"))
            if item.kind != "project" or entry["bullets"]:
                content[SECTIONS[item.kind]].append(entry)
    if any(f.field == "bullet" and f.owner.kind in ("experience", "project") for f in facts.values()):
        if not any(e["bullets"] for key in ("experience", "projects") for e in content[key]):
            raise ValueError("No valid experience or project evidence was selected. Regenerate the preview.")

    headline = facts.get(plan.headline)
    if headline and headline.field == "title" and headline.owner.kind == "experience":
        content["headline"] = headline.original
        content["header_evidence"].append(headline.audit("Headline", headline.original, "Recorded job title"))
    for choice in plan.summary[:2]:
        pick = selected(choice, "Summary", {"summary", "experience", "project", "achievement"})
        if pick:
            f, text, audit = pick
            if f.owner.kind in ("experience", "project"):
                label = f.owner.organization or f.owner.title
                text = f"{label} — {text}"
                audit["text"] = text
            if not any(r["fact"] == f.id for r in content["header_evidence"]):
                content["summary"] = (content["summary"] + " " + text).strip()
                content["header_evidence"].append(audit)

    seen_skills = set()
    groups = {}
    for key in plan.skills:
        f = facts.get(key)
        if not f or f.field != "skill":
            rejected.append(f"Skills: invalid source {key}")
            continue
        if f.owner.kind == "project" and f.owner.id in entries and entries[f.owner.id]["bullets"]:
            stack = entries[f.owner.id].setdefault("stack", [])
            if f.original not in stack:
                stack.append(f.original)
        if f.original.casefold() in seen_skills:
            continue
        seen_skills.add(f.original.casefold())
        label = f.owner.title if f.owner.kind == "skill" and "gap questions" not in f.owner.sources else "Technical skills"
        groups.setdefault(label, []).append(f.original)
        content["header_evidence"].append(f.audit("Skills", f.original, "Selected from the profile"))
    content["skills"] = [{"category": label, "items": values} for label, values in groups.items()]
    return content, rejected


def audit_rows(content: dict) -> list[dict]:
    rows = list(content.get("header_evidence", []))
    for section in SECTIONS.values():
        for entry in content.get(section, []):
            rows.append(entry["record_evidence"])
            kept = set(entry["bullets"])
            rows.extend(row for row in entry["evidence"] if row["text"] in kept)
    return rows


def style_notes(rows: list[dict]) -> list[str]:
    result = []
    for row in rows:
        if row["section"] != "bullet":
            continue
        reasons = []
        if len(row["text"].split()) > 25:
            reasons.append("over 25 words")
        if match := BUZZWORDS.search(row["text"]):
            reasons.append(f"check the verb ‘{match.group()}’")
        if reasons:
            result.append(f"{row['organization'] or row['title']} · {', '.join(reasons)} · {row['text']}")
    return result


def approved_wordings() -> dict[str, str]:
    from sqlmodel import select
    from .. import db
    from ..models import KV
    prefix = "resume-wording:"
    with db.session() as session:
        rows = session.exec(select(KV).where(KV.key.startswith(prefix))).all()
        return {row.key[len(prefix):]: row.value for row in rows if isinstance(row.value, str)}
