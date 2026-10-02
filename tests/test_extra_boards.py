"""SmartRecruiters / Workable / JazzHR / Recruitee: discovery against the feeds' real shapes."""
import httpx
import pytest

from resumebot.sources import ats_locator
from resumebot.sources.base import JobData
from resumebot.sources.extra_boards import SmartRecruiters, Workable
from resumebot.sources.routing import route

SR_LIST = {"totalFound": 2, "content": [
    {"id": "744000153219462", "uuid": "3b292118", "name": "Senior Security Engineer",
     "ref": "https://api.smartrecruiters.com/v1/companies/Acme/postings/744000153219462",
     "company": {"name": "Acme"}, "releasedDate": "2026-09-28T10:00:00.000Z",
     "location": {"city": "toronto", "country": "ca", "remote": False, "fullLocation": "Toronto, ON, Canada"},
     "typeOfEmployment": {"label": "Full-time"}},
    {"id": "744000153219999", "uuid": "aaaa", "name": "Payroll Clerk", "company": {"name": "Acme"},
     "location": {"fullLocation": "Toronto, ON, Canada"}},
]}
SR_DETAIL = {"postingUrl": "https://jobs.smartrecruiters.com/Acme/744000153219462-senior-security-engineer",
             "jobAd": {"sections": {"jobDescription": {"text": "<p>Run detection &amp; response.</p>"},
                                    "qualifications": {"text": "<ul><li>SIEM</li></ul>"}}}}
WORKABLE = {"name": "Acme AI", "jobs": [
    {"title": "ML Engineer", "shortcode": "F4C096B22E", "url": "https://apply.workable.com/j/F4C096B22E",
     "application_url": "https://apply.workable.com/j/F4C096B22E/apply", "city": "Toronto", "state": "Ontario",
     "country": "Canada", "telecommuting": True, "employment_type": "Full-time",
     "description": "<p>Build models.</p>", "published_on": "2026-09-30"}]}


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_smartrecruiters_uses_the_public_page_and_fetches_text_only_for_target_titles(monkeypatch):
    monkeypatch.setattr("resumebot.sources.extra_boards._wanted", lambda title: "Security" in title)
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json=SR_DETAIL if request.url.path.endswith("/744000153219462") else SR_LIST)
    async with _client(handler) as client:
        jobs = await SmartRecruiters()._fetch_board(client, "Acme")
    security, payroll = jobs
    assert security.url == SR_DETAIL["postingUrl"] and "api.smartrecruiters.com" not in security.apply_url
    assert "detection & response" in security.description and "SIEM" in security.description
    assert security.location == "Toronto, ON, Canada"
    assert payroll.description == "" and payroll.url == "https://jobs.smartrecruiters.com/Acme/744000153219999"
    assert sum(p.endswith("219999") for p in asked) == 0  # no detail request for an off-target title


async def test_workable_asks_for_details_and_reads_city_and_remote_flags():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("details") == "true"
        return httpx.Response(200, json=WORKABLE)
    async with _client(handler) as client:
        (job,) = await Workable()._fetch_board(client, "acme-ai")
    assert job.company == "Acme AI" and job.description == "Build models."
    assert job.location == "Toronto, Ontario, Canada" and job.remote
    assert job.apply_url.endswith("/apply") and job.employment_type == "Full-time"


async def test_board_copy_without_text_keeps_the_linkedin_description(monkeypatch):
    """JazzHR lists jobs without their text; the LinkedIn job it replaces must not be lost as 'no description'."""
    async def board(client, source, slug):
        return [JobData(source="jazzhr", external_id="limelight:j5", company="Limelight", url="u",
                        title="Cloud Operations & Security Engineer", location="Toronto, ON")] if source == "jazzhr" else []
    monkeypatch.setattr(ats_locator, "_board", board)
    linkedin = JobData(source="linkedin", external_id="1", company="Limelight Software ZZ Test", url="l",
                       title="Cloud Operations & Security Engineer", location="Toronto, ON",
                       description="Secure and operate our cloud.")
    found = await ats_locator.locate(None, linkedin)
    assert found and found.source == "jazzhr" and found.description == "Secure and operate our cloud."


@pytest.mark.parametrize("url,source,slug,job_id", [
    ("https://jobs.smartrecruiters.com/BoschGroup/744000153219462-senior-data-scientist", "smartrecruiters",
     "BoschGroup", "744000153219462-senior-data-scientist"),
    ("https://limelightsoftware.applytojob.com/apply/j5fJbft4VD/Cloud-Engineer", "jazzhr", "limelightsoftware", "j5fJbft4VD"),
    ("https://apply.workable.com/huggingface/j/F4C096B22E/", "workable", "huggingface", "F4C096B22E"),
    ("https://acme.recruitee.com/o/security-engineer", "recruitee", "acme", "security-engineer"),
])
def test_routes_for_the_new_boards(url, source, slug, job_id):
    r = route(url)
    assert (r.source, r.slug, r.job_id) == (source, slug, job_id)
