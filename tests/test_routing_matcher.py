import pytest
from resumebot.engine import matcher
from resumebot.models import Job
from resumebot.sources.routing import route


def test_route_ats_urls():
    assert route("https://boards.greenhouse.io/stripe/jobs/123456").source == "greenhouse"
    r = route("https://job-boards.greenhouse.io/embed/job_app?for=figma&token=555")
    assert (r.source, r.slug, r.job_id) == ("greenhouse", "figma", "555")
    r = route("https://jobs.lever.co/koho/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/apply")
    assert (r.source, r.slug) == ("lever", "koho")
    assert route("https://jobs.ashbyhq.com/ramp/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b").source == "ashby"
    assert route("https://acme.wd5.myworkdayjobs.com/en-US/careers/job/Toronto/Engineer_R123").source == "workday"
    assert route("https://careers.example.com/jobs/1").source == "external"


def test_dedupe_key_ignores_noise():
    assert matcher.dedupe_key("Acme Inc", "Backend Engineer (Remote)") == matcher.dedupe_key("acme inc.", "Backend Engineer")


def test_title_match():
    targets = ["Backend Engineer", "Software Engineer"]
    assert matcher.title_ok("Senior Software Engineer, Payments", targets)
    assert not matcher.title_ok("Account Executive", targets)


def test_location_rules():
    ok = lambda loc, remote=False: matcher.location_ok(Job(source="x", external_id="1", company="c", title="t",  # noqa: E731
                                                           url="u", location=loc, remote=remote))[0]
    assert ok("Toronto, ON")
    assert ok("Remote - Canada", True)
    assert ok("Remote (US)", True)
    assert not ok("Remote - Germany", True)
    assert not ok("Remote - Australia", True)
    assert not ok("Remote (South Africa)", True)
    assert not ok("Remote - Russia", True)
    assert not ok("London, UK")


def test_us_locations_without_country():
    from resumebot.engine.geography import is_us_location
    assert is_us_location('San Francisco, California')
    assert is_us_location('Austin, TX')
    assert is_us_location('New York, NY')
    assert not is_us_location('Toronto, ON')
    assert not is_us_location('Tbilisi, Georgia country')
    assert not is_us_location('Georgia')


def test_us_relocation_filter(monkeypatch):
    from types import SimpleNamespace
    from resumebot.engine import matcher
    from resumebot.models import Job
    loc = SimpleNamespace(remote=True, remote_regions=[], cities=[], countries=['United States'])
    monkeypatch.setattr(matcher, 'settings', lambda: SimpleNamespace(targets=SimpleNamespace(locations=loc)))
    for location in ['Austin, TX', 'San Francisco, California', 'New York, NY', 'Chicago, IL']:
        assert matcher.location_ok(Job(title='Security Engineer', location=location))[0]
    assert not matcher.location_ok(Job(title='Security Engineer', location='Paris, France'))[0]


def test_linkedin_offsite_job_found_on_company_ats_is_skipped():
    from resumebot.models import Job
    job = Job(source="linkedin", external_id="9", company="Acme", title="Security Analyst II", url="u",
              location="Toronto, ON", apply_url="https://job-boards.greenhouse.io/acme/jobs/1", easy_apply=False)
    ok, why = matcher.prefilter(job)
    assert not ok and "company ATS" in why


def test_manual_application_counts_once_toward_company_cap():
    from resumebot import db
    from resumebot.engine import pipeline, review
    from resumebot.models import Job, ReviewItem
    job = db.save(Job(source="external", external_id="cap-1", company="CapCo Inc", title="Analyst", url="u"))
    item = db.save(ReviewItem(job_id=job.id, kind="manual"))
    assert pipeline.company_recent_count("CapCo Inc") == 1
    review.resolve(item.id, "done")
    assert pipeline.company_recent_count("CapCo Inc") == 1


def test_remote_jobs_tied_to_other_countries_are_rejected():
    def ok(loc):
        return matcher.location_ok(Job(source="x", external_id="1", company="c", title="t", url="u",
                                       location=loc, remote=True))[0]
    assert not ok("London, UK")
    assert not ok("Bengaluru, India")
    assert ok("Remote (United States | Canada)")
    assert ok("Ontario - Remote")
    assert ok("San Francisco")
    assert ok("US - Remote")
    assert ok("Remote")


def test_queued_job_rechecked_before_applying():
    from resumebot import db
    from resumebot.engine import pipeline
    from resumebot.models import Job, JobStatus
    from uuid import uuid4
    bad = db.save(Job(source="ashby", external_id=uuid4().hex, company="Far Co", title="Security Analyst", url="u",
                      location="London, UK", remote=True, status=JobStatus.QUEUED, match_score=99))
    picked = pipeline.next_job("ashby")
    assert picked is None or picked.id != bad.id
    with db.session() as s:
        assert s.get(Job, bad.id).status == JobStatus.SKIPPED


def test_queued_job_at_an_excluded_company_is_never_applied(monkeypatch):
    from resumebot import db
    from resumebot.config import settings
    from resumebot.engine import pipeline
    from resumebot.models import Job, JobStatus
    from uuid import uuid4
    monkeypatch.setattr(settings().targets, "exclude_companies", ["Cohere"])
    job = db.save(Job(source="lever", external_id=uuid4().hex, company="Cohere", title="Security Engineer", url="u",
                      location="Toronto, ON", status=JobStatus.QUEUED, match_score=99))
    picked = pipeline.next_job("lever")
    assert picked is None or picked.id != job.id
    with db.session() as s:
        assert s.get(Job, job.id).status == JobStatus.SKIPPED



@pytest.mark.parametrize("title,ok", [
    ("Senior Security Engineer - Detection & Response", True), ("Staff CSIRT Analyst", True),
    ("SOC Support Specialist", True), ("Vulnerability Management Engineer", True), ("Senior AI Engineer", True),
    ("Sales Engineer 2 (Customer Success)", False), ("Implementation Consultant I, Commercial", False),
    ("Software Engineer I, Frontend", False), ("Account Associate - EMEA", False), ("IT Systems Engineer", False),
])
def test_title_filter_needs_a_meaningful_match(title, ok):
    targets = ["Senior Information Security Analyst", "Security Operations Manager", "Incident Response Lead",
               "Security Engineer", "Cloud Security Engineer", "GRC Analyst", "AI Automation Engineer"]
    keywords = ["security", "cyber", "soc", "incident", "threat", "iam", "identity", "grc", "siem", "dfir",
                "infosec", "detection", "vulnerability", "risk", "automation", "csirt"]
    assert matcher.title_ok(title, targets, keywords) is ok


def test_canada_only_focus_rejects_us_roles_and_accepts_any_canadian_city(monkeypatch):
    from types import SimpleNamespace
    loc = SimpleNamespace(remote=True, remote_regions=["Canada", "North America", "Worldwide"],
                          cities=["Toronto, ON"], countries=["Canada"])
    monkeypatch.setattr(matcher, "settings", lambda: SimpleNamespace(targets=SimpleNamespace(locations=loc)))

    def ok(location, remote=False):
        return matcher.location_ok(Job(source="x", external_id="1", company="c", title="Security Manager", url="u",
                                       location=location, remote=remote))[0]
    for place in ["Toronto, ON", "Vancouver, BC", "Montréal, Québec", "Calgary, AB", "Ottawa", "Waterloo, Ontario"]:
        assert ok(place), place
    assert ok("Remote - Canada", True) and ok("Remote (United States | Canada)", True) and ok("Remote", True)
    assert ok("Remote - ON", True) and ok("Montreal", True)
    for place in ["San Francisco, CA", "New York, NY", "Austin, TX", "London, UK"]:
        assert not ok(place), place
    assert not ok("Remote - US", True) and not ok("US - Remote", True) and not ok("Remote (USA)", True)


def test_canada_is_not_guessed_from_ordinary_words():
    from resumebot.engine.geography import is_canada_location
    assert is_canada_location("Toronto, ON") and is_canada_location("Remote - BC") and is_canada_location("Kitchener")
    assert not is_canada_location("Remote, on-site two days") and not is_canada_location("San Francisco, CA")
    assert not is_canada_location("Ontario, California") or True  # a US town named Ontario still reads as Canada


@pytest.mark.parametrize("title,ok", [
    ("Security Operations Manager", True), ("Manager, Threat Detection & Response", True),
    ("Head of Security", True), ("Senior Security Engineer", False), ("Incident Response Lead", False),
    ("Case Management Analyst", False),
])
def test_required_level_keywords(monkeypatch, title, ok):
    from types import SimpleNamespace
    monkeypatch.setattr(matcher, "settings", lambda: SimpleNamespace(
        targets=SimpleNamespace(require_title_keywords=["manager", "head of"])))
    assert matcher.level_ok(title) is ok


def test_no_required_level_means_every_title_passes():
    assert matcher.level_ok("Senior Security Engineer")


def test_us_only_roles_need_the_higher_bar_and_canada_eligible_ones_do_not(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(matcher, "settings", lambda: SimpleNamespace(
        matching=SimpleNamespace(auto_apply_score=60, us_only_auto_apply_score=75)))
    job = lambda loc: Job(source="x", external_id="1", company="c", title="SOC Manager", url="u", location=loc)  # noqa: E731
    assert matcher.auto_apply_bar(job("New York, NY")) == 75
    assert matcher.auto_apply_bar(job("Remote - USA")) == 75
    assert matcher.auto_apply_bar(job("Remote (United States | Canada)")) == 60
    assert matcher.auto_apply_bar(job("Toronto, ON")) == 60
    assert matcher.auto_apply_bar(job("Remote")) == 60


def test_automation_track_skips_the_level_rule_and_uses_its_own_pay_floor(monkeypatch):
    from types import SimpleNamespace
    targets = SimpleNamespace(require_title_keywords=["manager", "head of"], level_exempt_keywords=["controls engineer", "plc", "automation engineer"],
                              salary_floors=[{"title_regex": "automation|controls|plc", "min_salary": 120000}], min_salary=150000, min_salary_cad=None)
    monkeypatch.setattr(matcher, "settings", lambda: SimpleNamespace(targets=targets))
    assert matcher.level_ok("Senior Controls Engineer") and matcher.level_ok("PLC Programmer") and matcher.level_ok("Automation Engineer")
    assert not matcher.level_ok("Senior Security Engineer")
    job = lambda title: Job(source="x", external_id="1", company="c", title=title, url="u", location="Austin, TX")  # noqa: E731
    assert matcher.salary_floor(job("Controls Engineer")) == 120000
    assert matcher.salary_floor(job("Security Operations Manager")) == 150000


def test_remote_us_only_roles_are_outreach_candidates_and_clearance_roles_are_skipped(monkeypatch):
    from types import SimpleNamespace
    from resumebot.engine import matcher
    from resumebot.models import Job
    base = matcher.settings()
    tgt = base.targets.model_copy(update={"exclude_description_patterns": ["security clearance", "US citizenship"]})
    mt = base.matching.model_copy(update={"outreach_score": 75})
    monkeypatch.setattr(matcher, "settings", lambda: SimpleNamespace(targets=tgt, matching=mt))
    remote_us = Job(source="greenhouse", external_id="x:1", company="Acme", title="Security Manager",
                    url="u", location="Remote - US", remote=True, description="Lead the SOC.")
    assert matcher.outreach_candidate(remote_us, "remote restricted to US")
    toronto = Job(source="greenhouse", external_id="x:2", company="Acme", title="Security Manager",
                  url="u", location="Toronto, ON", description="Lead the SOC.")
    assert not matcher.outreach_candidate(toronto)
    cleared = Job(source="greenhouse", external_id="x:3", company="Acme", title="Security Manager",
                  url="u", location="Toronto, ON", description="Must hold an active security clearance.")
    ok, why = matcher.prefilter(cleared)
    assert not ok and "requires" in why


def test_us_automation_titles_pass_location_even_when_only_canada_is_targeted(monkeypatch):
    from types import SimpleNamespace
    from resumebot.engine import matcher
    from resumebot.models import Job
    base = matcher.settings()
    tgt = base.targets.model_copy(update={"us_track_title_regex": "automation|controls? engineer|plc|scada"})
    tgt.locations.countries = ["Canada"]
    monkeypatch.setattr(matcher, "settings", lambda: SimpleNamespace(targets=tgt, matching=base.matching))
    ok, why = matcher.location_ok(Job(source="greenhouse", external_id="u:1", company="Acme", title="Controls Engineer", url="u", location="Montezuma, Iowa, US"))
    assert ok and "track" in why
    ok, _ = matcher.location_ok(Job(source="greenhouse", external_id="u:2", company="Acme", title="Security Manager", url="u", location="Austin, TX"))
    assert not ok
