from resumebot.models import ProfileItem
from resumebot.profile import master
import pytest

from resumebot.resume import ats, evidence, render, tailor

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


def test_contact_line_prints_each_link_once():
    from resumebot.resume.render import _contact_line
    line = _contact_line({"city": "Kitchener", "province_state": "ON", "email": "a@b.c",
                          "github": "https://github.com/x", "portfolio": "https://github.com/x"})
    assert line.count("github.com/x") == 1



@pytest.fixture
def bank():
    items = [
        ProfileItem(id=1, kind="experience", title="Analyst", organization="Acme", start="2023",
                    bullets=["Trained 4 analysts.", "Reviewed 12 incidents.", "Planned a reporting migration.",
                             "Reviewed alerts on a weekly basis.", "Mapped T1078/T1218 across 1,200 alerts."]),
        ProfileItem(id=2, kind="experience", title="Intern", organization="Other", bullets=["Assisted with IAM."]),
        ProfileItem(id=3, kind="skill", title="Tools", skills=["KQL", "Interviewing"], bullets=["Studied WAFs."]),
        ProfileItem(id=4, kind="certification", title="CISSP", bullets=["In progress."]),
        ProfileItem(id=5, kind="summary", title="Profile", bullets=["Security analyst working in identity."]),
    ]
    return evidence.catalog(items)


def key(bank, text):
    return next(k for k, f in bank.items() if f.original == text)


def test_only_bound_source_sentences_reach_resume(bank):
    plan = evidence.Plan.model_validate({
        "bullets": [
            {"fact": key(bank, "Trained 4 analysts."), "text": "Trained 12 analysts."},
            {"fact": key(bank, "Planned a reporting migration."), "suggestion": "Deployed a reporting migration."},
            {"fact": key(bank, "Assisted with IAM."), "employer": "Acme"},
            {"fact": key(bank, "Studied WAFs.")}, {"fact": "invalid"},
            {"fact": key(bank, "Mapped T1078/T1218 across 1,200 alerts.")}],
        "headline": "CISO", "summary": [{"fact": "Managed 999 engineers."}],
        "skills": [key(bank, "KQL"), "Rust"], "keywords": ["Hiring"],
    })
    c, rejected = evidence.assemble(plan, bank)
    assert c["headline"] == c["summary"] == ""
    assert c["experience"][0]["bullets"] == ["Trained 4 analysts.", "Planned a reporting migration.",
                                              "Mapped T1078/T1218 across 1,200 alerts."]
    assert c["experience"][1]["bullets"] == ["Assisted with IAM."]
    assert c["skills"] == [{"category": "Tools", "items": ["KQL"]}]
    assert c["certifications"][0]["bullets"] == ["In progress."]
    assert len(rejected) == 4
    assert not ats.has_keyword(ats.normalize("Interviewing"), "Hiring")
    assert not ats.has_keyword(ats.normalize("Interviewing"), "Rust")


def test_approval_belongs_to_one_source_version(bank):
    ref = key(bank, "Planned a reporting migration.")
    items = {f.owner.id: f.owner for f in bank.values()}
    reloaded = evidence.catalog(list(items.values()), {ref: "Planned the move to reporting software."})
    plan = evidence.Plan(bullets=[{"fact": ref, "wording": "approved"}])
    c, _ = evidence.assemble(plan, reloaded)
    row = c["experience"][0]["evidence"][0]
    assert row["original"] == "Planned a reporting migration."
    assert row["text"] == "Planned the move to reporting software."
    items[1].organization = "Another employer"
    assert ref not in evidence.catalog(list(items.values()), {ref: row["text"]})


def test_new_drafts_fail_closed_when_no_employment_evidence(bank):
    with pytest.raises(ValueError, match="No valid experience"):
        evidence.assemble(evidence.Plan(bullets=[{"fact": "uncited"}]), bank)


def test_concise_and_summary_are_bound_to_their_facts(bank):
    ref = key(bank, "Reviewed alerts on a weekly basis.")
    plan = evidence.Plan(bullets=[{"fact": ref, "wording": "concise"}],
                         summary=[{"fact": key(bank,"Assisted with IAM.")}],
                         headline=key(bank,"Analyst"), skills=[key(bank,"KQL")])
    c, _ = evidence.assemble(plan, bank)
    assert c["experience"][0]["bullets"] == ["Reviewed alerts weekly."]
    assert c["summary"] == "Other — Assisted with IAM."
    assert c["headline"] == "Analyst"
    assert [r["fact"] for r in evidence.audit_rows(c)].count(ref) == 1
    c["experience"][0]["bullets"].clear()
    assert ref not in [r["fact"] for r in evidence.audit_rows(c)]


async def test_review_cannot_rewrite_even_on_low_fit(monkeypatch, bank):
    from resumebot.models import Job
    job = Job(id=97, source="test", title="Analyst", company="Acme", external_id="1", url="u",
              description="incident response and KQL")
    async def fake_json(prompt, system, **kwargs):
        if system == tailor.TAILOR_SYSTEM:
            return {"bullets": [{"fact": key(bank, "Trained 4 analysts.")}],
                    "keywords": ["KQL", "Splunk"], "requirements": [
                        {"requirement": "IAM", "support": "matched", "facts": ["bad-id"]}]}
        return {"fit": 15, "fixes": ["Say you managed 50 analysts"]}
    monkeypatch.setattr(evidence, "catalog", lambda *args: bank)
    monkeypatch.setattr(tailor, "complete_json", fake_json)
    result = await tailor.tailor_with_retry(job, CONTACT)
    assert result.content["requirements"][0]["support"] == "missing"
    assert result.content["review"]["fit"] == 15 and result.jd_keywords == ["KQL"]
    assert "Managed 50" not in ats.parse_back(result.pdf)
    assert result.content["experience"][0]["bullets"] == ["Trained 4 analysts."]


def test_editorial_rules_preserve_limits_and_planned_work():
    assert evidence.concise("Planned a migration to improve response consistency across multiple sites.") == (
        "Planned a migration to improve response consistency across multiple sites.")
    original = "Built a detailed set of reports to improve response consistency only when the pilot was active."
    assert evidence.concise(original) == original
    limited = "Supported a simulation by testing controls on 12 virtual devices."
    assert evidence.concise(limited) == limited
    assert evidence.concise("Supported reporting by identifying missing Jira timestamps.") == "Identified missing Jira timestamps."


def test_local_selection_uses_same_verifier_and_no_duplicate_summary(bank):
    from resumebot.resume import ranking
    plan = ranking.local_plan("Manager", "Review weekly alerts and incident response. Implement AWS.", bank)
    c, rejected = evidence.assemble(plan, bank)
    assert not rejected and any("AWS" in k or "amazon" in k for k in plan.keywords)
    assert all("AWS" not in str(s) for s in c["skills"])
    assert set(x.fact for x in plan.summary).isdisjoint(x.fact for x in plan.bullets)


def test_current_role_sorts_before_named_month():
    master_role_name = "SortExample"
    master.merge_items([{"kind":"experience","title":master_role_name+"A","organization":"SortCo", "end":"Current"},
                        {"kind":"experience","title":master_role_name+"B","organization":"EarlierCo","end":"March 2026"}],"sort fixture")
    result = [i for i in master.all_items() if i.title.startswith(master_role_name)]
    assert [i.end for i in result] == ["Current", "March 2026"]


def test_document_ingest_keeps_original_claim_in_its_role():
    from resumebot.profile.ingest import _document_facts
    text = "Analyst — A\n• Trained 4 analysts.\n• Reviewed 12 incidents.\nIntern — B\n• Did not lead the project.\n• Tested the app."
    items = [{"kind":"experience","source_heading":"Analyst — A","skills":["Kubernetes"],"bullets":["Trained 4 analysts.","Trained 12 analysts.","Tested the app."]},
             {"kind":"experience","source_heading":"Intern — B","bullets":["lead the project.","Tested the app."]}]
    output = _document_facts(text, items)
    assert output[0]["bullets"] == ["Trained 4 analysts."]
    assert output[1]["bullets"] == ["Tested the app."]
    assert output[0]["skills"] == []


def test_document_import_preserves_pending_credential_and_rejects_new_title():
    from resumebot.profile.ingest import _document_facts
    text = "Analyst at Acme 2023\n• Prepared reports.\nCISSP - In Progress"
    with pytest.raises(ValueError, match="title"):
        _document_facts(text,[{"kind":"experience","source_heading":"Analyst at Acme 2023","title":"Director"}])
    item = _document_facts(text,[{"kind":"certification","source_heading":"CISSP - In Progress","title":"CISSP"}])[0]
    assert item["title"] == "CISSP - In Progress"
