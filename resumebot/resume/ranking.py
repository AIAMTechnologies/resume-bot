"""Offline selection of profile facts for a posting. The posting supplies relevance only."""
from __future__ import annotations

import math
import re
from collections import Counter

from . import ats
from .evidence import Fact, Plan, Requirement, Selection, concise

_STOP = set("""a an and are as at be by can company could do for from has have how in into is it its job
of on or our role team that the their this through to we what which will with work you your year years
experience including candidates position related support including ability minimum required requirements""".split())


def _terms(text: str) -> list[str]:
    return [s for s in re.findall(r"[a-z0-9][a-z0-9+#/-]*", text.lower()) if s not in _STOP and len(s) > 1]


def _choice(f: Fact) -> Selection:
    wording = "original"
    if f.approved:
        wording = "approved"
    elif concise(f.original) != f.original:
        wording = "concise"
    return Selection(fact=f.id, wording=wording)


def local_plan(title: str, posting: str, facts: dict[str, Fact]) -> Plan:
    """Rank by term specificity and adjacent word pairs. All published strings still come from the catalog."""
    query = Counter(_terms(posting))
    title_words = set(_terms(title))
    query.update(_terms(title) * 3)
    posting_words = _terms(posting)
    pairs = set(zip(posting_words, posting_words[1:]))
    vocabulary = {f.id: _terms(f.approved or f.original) for f in facts.values()}
    frequency = Counter(term for words in vocabulary.values() for term in set(words))

    def score(f: Fact) -> float:
        words = vocabulary[f.id]
        weight = sum(math.log1p(len(facts) / frequency[t]) * math.log1p(query[t])
                     for t in set(words) if t in query)
        adjacent = sum(1 for pair in set(zip(words, words[1:])) if pair in pairs)
        value = (weight + 4 * adjacent) / (1 + len(words) / 24)
        if f.field == "bullet":
            # Favor observable work over a broad statement of collaboration.
            if re.match(r"^(Partnered closely|Worked closely|Collaborated with|Responsible for)\b", f.original, re.I):
                value *= 0.5
            if re.search(r"\b(built|created|identified|investigat\w*|designed|implemented|developed|resolved|mentored)\b", f.original, re.I):
                value *= 1.15
            if title_words & {"manager", "director", "supervisor", "head"} and re.search(
                    r"\b(mentored|coached|supervised|managed a team|direct reports)\b", f.original, re.I):
                value *= 1.28
        return value

    weights = {f.id: score(f) for f in facts.values()}
    ranked = sorted(facts.values(), key=lambda f: weights[f.id], reverse=True)
    roles = [f for f in facts.values() if f.owner.kind == "experience" and f.field == "title"]
    plan = Plan(bullets=[], headline=roles[0].id if roles else "")
    body = [f for f in ranked if f.field == "bullet" and f.owner.kind in ("experience", "project")]
    # Put one concrete proof in the summary. Keep the role's next-best facts for the body.
    lead = next((f for f in body if f.owner.kind == "experience" and weights[f.id] > 0), None)
    if lead and len(body) > 1:
        plan.summary.append(_choice(lead))
    used = Counter()
    for f in body:
        if plan.summary and f.id == plan.summary[0].fact:
            continue
        limit = 4 if f.owner.kind == "experience" else 2
        if used[f.owner.id] < limit and (weights[f.id] > 0 or not used[f.owner.id]):
            plan.bullets.append(_choice(f))
            used[f.owner.id] += 1
    if not plan.bullets and lead:
        plan.summary.clear()
        plan.bullets.append(_choice(lead))
    seen = set()
    for f in ranked:
        if f.field == "skill" and weights[f.id] > 0 and f.original.casefold() not in seen:
            plan.skills.append(f.id)
            seen.add(f.original.casefold())
            if len(plan.skills) == 15:
                break

    # Independent of candidate vocabulary so an unsupported posting term remains visible.
    text = ats.normalize(posting)
    names = [key for key in ats.ALIASES if ats.has_keyword(text, key)]
    acronyms = re.findall(r"\b[A-Z][A-Z0-9]{1,8}(?:[-/][A-Z0-9]+)*\b", posting)
    plan.keywords = list(dict.fromkeys(names))
    for term in acronyms:
        if term == "IT" or any(ats.has_keyword(ats.normalize(term), other)
                               or term.lower() in other.lower().split() for other in plan.keywords):
            continue
        plan.keywords.append(term)
    plan.keywords = plan.keywords[:35]
    selected = [c.fact for c in [*plan.summary, *plan.bullets]] + plan.skills
    for term in plan.keywords:
        refs = [key for key in selected if ats.has_keyword(ats.normalize(facts[key].render(
            "approved" if facts[key].approved else "original")), term)]
        # A mention helps the reader locate evidence. Only a human can confirm full proficiency.
        plan.requirements.append(Requirement(requirement=term, support="partial" if refs else "missing", facts=refs[:2]))
    missing = next((r.requirement for r in plan.requirements if not r.facts), "")
    if missing:
        plan.question = f"Where, if anywhere, have you used {missing}, and what did you personally do?"
    return plan
