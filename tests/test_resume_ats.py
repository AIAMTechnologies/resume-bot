from resumebot.models import ProfileItem
from resumebot.profile import master
from resumebot.resume import ats, render, tailor

CONTACT = {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.com", "phone": "+1 416 555 0100",
           "city": "Toronto", "province_state": "ON"}

RESUME = {
    "headline": "Backend Engineer",
    "summary": "Backend engineer building Python APIs and data pipelines on AWS.",
    "skills": [{"category": "Languages", "items": ["Python", "TypeScript", "SQL"]},
               {"category": "Cloud", "items": ["AWS Lambda", "PostgreSQL", "Docker"]}],
    "experience": [{"title": "Software Engineer", "organization": "Acme", "location": "Toronto, ON",
                    "start": "2022-01", "end": "Present",
                    "bullets": ["Built REST APIs in FastAPI serving 2M requests/day",
                                "Cut pipeline runtime 40% by moving batch jobs to AWS Lambda"]}],
    "projects": [{"title": "Resume Bot", "stack": ["Python", "Playwright"], "bullets": ["Automated job applications"]}],
    "education": [{"title": "BSc Computer Science", "organization": "University of Toronto", "end": "2021"}],
}


def test_coverage_uses_aliases():
    cov, hit, miss = ats.coverage("Experience with Postgres, k8s and JS", ["PostgreSQL", "Kubernetes", "JavaScript", "Rust"])
    assert set(hit) == {"PostgreSQL", "Kubernetes", "JavaScript"} and miss == ["Rust"]
    assert round(cov, 2) == 0.75


def test_render_roundtrip_is_ats_parseable(tmp_path):
    pdf, docx = tmp_path / "r.pdf", tmp_path / "r.docx"
    render.render_pdf(RESUME, CONTACT, pdf)
    render.render_docx(RESUME, CONTACT, docx)
    report = ats.check(pdf, docx, ["Python", "FastAPI", "AWS Lambda", "PostgreSQL", "Kafka"], CONTACT)
    assert report.ok, report.issues
    assert "Kafka" in report.missing and "FastAPI" in report.matched
    assert report.keyword_coverage == 0.8
    text = ats.parse_back(pdf).lower()
    for heading in ("experience", "education", "skills"):
        assert heading in text
    assert "ada@example.com" in text


def test_verify_strips_invented_claims():
    master.merge_items([{"kind": "experience", "title": "Software Engineer", "organization": "Acme",
                         "start": "2022-01", "end": "Present", "bullets": ["Built REST APIs serving 2M requests/day"],
                         "skills": ["Python", "FastAPI"]}], "test")
    src = next(i for i in master.all_items() if i.organization == "Acme")
    content = {
        "skills": [{"category": "Languages", "items": ["Python", "Rust"]}],
        "experience": [{"source_ids": [src.id], "title": "Staff Engineer", "organization": "Acme", "start": "2019",
                        "bullets": [{"text": "Built REST APIs serving 2M requests/day", "source_ids": [src.id]},
                                    {"text": "Led a team of 12 engineers", "source_ids": [src.id]}]}],
        "projects": [{"source_ids": [99999], "title": "Invented project", "bullets": []}],
    }
    dropped = tailor._verify(content, {i.id: i for i in master.all_items()})
    exp = content["experience"][0]
    assert exp["title"] == "Software Engineer" and exp["start"] == "2022-01"  # master record wins
    assert exp["bullets"] == ["Built REST APIs serving 2M requests/day"]     # invented "12" dropped
    assert content["skills"][0]["items"] == ["Python"]                        # Rust not in master
    assert content["projects"] == []
    assert any("Rust" in d for d in dropped)


def test_master_merge_dedupes():
    before = len(master.all_items())
    master.merge_items([{"kind": "project", "title": "Resume Bot", "bullets": ["Automates applications"],
                         "skills": ["Python"]}], "a")
    master.merge_items([{"kind": "project", "title": "Resume-Bot", "bullets": ["Automates applications.",
                                                                              "Has a dashboard"],
                         "skills": ["Python", "FastAPI"]}], "b")
    items = [i for i in master.all_items() if i.kind == "project" and "resume" in i.title.lower()]
    assert len(master.all_items()) == before + 1 and len(items) == 1
    assert items[0].bullets == ["Automates applications", "Has a dashboard"]
    assert set(items[0].sources) == {"a", "b"}


async def test_keyword_retry_keeps_best_draft_and_fits_two_pages(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from resumebot.resume import tailor as t

    def draft(coverage, pages):
        report = SimpleNamespace(keyword_coverage=coverage, missing=["Splunk"], score=80)
        return SimpleNamespace(content={"coverage": coverage}, pdf=tmp_path / "r.pdf", docx=tmp_path / "r.docx",
                               report=report, unsupported=[], jd_keywords=["Splunk"], pages=pages)

    drafts = iter([draft(0.4, 2), draft(0.3, 3)])  # first draft, then a worse, too-long retry

    async def fake_tailor(job, contact, extra_instruction=""):
        return next(drafts)

    trimmed = []

    def fake_trim(result, job, contact, max_pages=2):
        trimmed.append(result.report.keyword_coverage)
        result.pages = 2
        return result

    rendered = []
    monkeypatch.setattr(t, "tailor", fake_tailor)
    monkeypatch.setattr(t, "_pages", lambda r: r.pages)
    monkeypatch.setattr(t, "_trim_to_fit", fake_trim)
    monkeypatch.setattr(t.render, "render_pdf", lambda c, contact, p: rendered.append(c["coverage"]))
    monkeypatch.setattr(t.render, "render_docx", lambda c, contact, p: None)
    monkeypatch.setattr(t.ats, "check", lambda *a: SimpleNamespace(keyword_coverage=0.4, missing=[], score=80))
    monkeypatch.setattr(t, "settings", lambda: SimpleNamespace(
        ats=SimpleNamespace(min_keyword_coverage=0.7, retailor_attempts=1)))

    result = await t.tailor_with_retry(SimpleNamespace(), {})
    assert trimmed == [0.3]                       # the 3-page retry was trimmed to fit
    assert result.content == {"coverage": 0.4}    # but the better first draft is kept...
    assert rendered == [0.4]                      # ...and written back to disk


def test_skills_only_items_never_become_employer_bullets():
    master.merge_items([{"kind": "experience", "title": "Analyst", "organization": "SkillsOnlyCo",
                         "start": "2020", "end": "2021", "bullets": ["Ran the SOC"], "skills": ["SOC"]}], "t")
    master.merge_items([{"kind": "skill", "title": "Network Security X", "skills": ["Palo Alto Networks Firewalls"]}],
                       "self-reported (skills section only until a role is named)")
    items = {i.id: i for i in master.all_items()}
    exp = next(i for i in items.values() if i.organization == "SkillsOnlyCo")
    only = next(i for i in items.values() if i.title == "Network Security X")
    content = {"skills": [{"category": "Network", "items": ["Palo Alto Networks Firewalls"]}],
               "experience": [{"source_ids": [exp.id], "bullets": [
                   {"text": "Ran the SOC", "source_ids": [exp.id]},
                   {"text": "Deployed Palo Alto firewalls", "source_ids": [only.id]}]}]}
    dropped = tailor._verify(content, items)
    assert content["experience"][0]["bullets"] == ["Ran the SOC"]
    assert content["skills"][0]["items"] == ["Palo Alto Networks Firewalls"]  # still allowed in Skills
    assert any("skills-only" in d for d in dropped)


def test_supported_job_keywords_are_backfilled_word_for_word():
    master.merge_items([{"kind": "skill", "title": "Ops Backfill", "skills": ["IPS/IDS", "24/7 On-Call Incident Management"]}], "t")
    items = {i.id: i for i in master.all_items()}
    content = {"jd_keywords": ["IDS/IPS", "On-call rotation", "Splunk"], "unsupported_keywords": ["Splunk"],
               "skills": [{"category": "Security", "items": ["Incident Response"]}]}
    tailor._verify(content, items)
    extra = next(g for g in content["skills"] if g["category"] in ("Additional Skills", "Also"))
    assert "IDS/IPS" in extra["items"]
    assert "Splunk" not in extra["items"]  # never claimed without evidence



import pytest


@pytest.mark.parametrize("text,keyword", [
    ("Wrote KQL hunting queries", "Kusto Query Language"), ("Enforced MFA and Conditional Access", "multi-factor authentication"),
    ("Least privilege RBAC model", "role-based access control"), ("B.Tech, Automation Engineering", "Bachelor's degree"),
    ("Maintained risk registers", "risk register"), ("Tuned Microsoft 365 Defender", "Microsoft Defender XDR"),
    ("Ran post-incident reviews", "postmortems"),
])
def test_security_synonyms_count_as_matches(text, keyword):
    assert ats.has_keyword(ats.normalize(text), keyword)


def test_unrelated_terms_still_missing():
    assert not ats.has_keyword(ats.normalize("Microsoft Sentinel and Defender"), "Splunk")


async def test_review_pass_retailors_once_and_keeps_the_better_draft(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from resumebot.resume import tailor as t

    def draft(tag):
        return SimpleNamespace(content={"tag": tag, "must_haves": ["5+ years leading IR"]}, pdf=tmp_path / "r.pdf",
                               docx=tmp_path / "r.docx", report=SimpleNamespace(keyword_coverage=0.8, missing=[], score=85),
                               unsupported=[], jd_keywords=[], pages=2)
    instructions = []

    async def fake_tailor(job, contact, extra_instruction=""):
        instructions.append(extra_instruction)
        return draft("second" if extra_instruction else "first")
    verdicts = iter([{"fit": 55, "verdict": "IR leadership not visible", "gaps": ["team leadership"],
                      "fixes": ["Lead with the team-of-four bullet", "profile lacks this: CISSP"]},
                     {"fit": 82, "verdict": "clear", "gaps": [], "fixes": []}])

    async def fake_review(job, result):
        v = next(verdicts); result.content["review"] = v; return v
    monkeypatch.setattr(t, "tailor", fake_tailor)
    monkeypatch.setattr(t, "review_draft", fake_review)
    monkeypatch.setattr(t, "_pages", lambda r: r.pages)
    monkeypatch.setattr(t, "settings", lambda: SimpleNamespace(
        ats=SimpleNamespace(min_keyword_coverage=0.5, retailor_attempts=0, review_pass=True, min_review_score=70)))
    result = await t.tailor_with_retry(SimpleNamespace(title="IR Manager", company="Acme", description=""), {})
    assert result.content["tag"] == "second" and result.content["review"]["fit"] == 82
    assert "Lead with the team-of-four bullet" in instructions[1] and "CISSP" not in instructions[1]


def test_contact_line_prints_each_link_once():
    from resumebot.resume.render import _contact_line
    line = _contact_line({"city": "Kitchener", "province_state": "ON", "email": "a@b.c",
                          "github": "https://github.com/x", "portfolio": "https://github.com/x"})
    assert line.count("github.com/x") == 1


def test_mitre_ids_and_formatted_numbers_are_not_unsupported_numbers():
    from types import SimpleNamespace
    item = SimpleNamespace(id=1, kind="experience", title="Lead", organization="Acme", location="", start="", end="",
                           bullets=["Mapped the attack to MITRE ATT&CK (T1078, T1218); handled 1,200 alerts."], skills=[], sources=[])
    content = {"skills": [], "experience": [{"source_ids": [1], "bullets": [
        {"text": "Mapped activity to MITRE ATT&CK T1078/T1218 across 1200 alerts", "source_ids": [1]},
        {"text": "Cut alerts by 45%", "source_ids": [1]}]}]}
    dropped = tailor._verify(content, {1: item})
    kept = content["experience"][0]["bullets"]
    assert any("T1078/T1218" in b for b in kept), (kept, dropped)
    assert not any("45%" in b for b in kept)   # a new figure is still rejected


def test_skill_with_abbreviation_in_brackets_counts_when_either_form_is_known():
    master.merge_items([{"kind": "skill", "title": "Query", "skills": ["KQL"]}], "t")
    items = {i.id: i for i in master.all_items()}
    content = {"jd_keywords": [], "unsupported_keywords": [], "skills": [{"category": "Detection", "items": ["Kusto Query Language (KQL)"]}]}
    tailor._verify(content, items)
    assert content["skills"][0]["items"] == ["Kusto Query Language (KQL)"]


def test_open_mode_keeps_gap_claims_but_anchors_titles_and_dates():
    master.merge_items([{"kind": "experience", "title": "Security Manager", "organization": "Beta Corp",
                         "start": "2021-01", "end": "Present", "bullets": ["Ran the incident response function"],
                         "skills": ["Incident Response"]}], "test")
    src = next(i for i in master.all_items() if i.organization == "Beta Corp")
    content = {
        "skills": [{"category": "Ops", "items": ["Incident Response", "Incident Commander", "CSIRT"]}],
        "experience": [{"source_ids": [src.id], "title": "Head of Security", "organization": "Beta Corp", "start": "2019",
                        "bullets": [{"text": "Served as incident commander on P1 incidents", "source_ids": [src.id]},
                                    {"text": "Owned the 24/7 on-call rotation", "source_ids": [src.id]}]}],
        "certifications": [{"source_ids": [99999], "title": "CISSP", "organization": "ISC2"}],
    }
    dropped = tailor._verify(content, {i.id: i for i in master.all_items()}, strict=False)
    exp = content["experience"][0]
    assert exp["title"] == "Security Manager" and exp["start"] == "2021-01"   # still the master record
    assert len(exp["bullets"]) == 2                                            # gap claims kept
    assert content["skills"][0]["items"] == ["Incident Response", "Incident Commander", "CSIRT"]
    assert content["certifications"] == []                                     # no invented certifications
    assert dropped == ["certifications:CISSP (no source)"]
    assert "Rules:" in tailor.tailor_system(strict=False) and "Absolute rules" in tailor.tailor_system(strict=True)
