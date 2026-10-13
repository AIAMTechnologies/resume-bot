"""Staffing-agency feeds (contract track): GTT record mapping and rate text."""
from resumebot.sources.agencies import GTT, rate_text


def test_rate_text_formats():
    assert rate_text(90, 108) == "CAD 90–108/hr"
    assert rate_text(77.87, 77.87) == "CAD 77.87/hr"
    assert rate_text(None, 23.5, "Hour", "USD") == "USD 23.50/hr"
    assert rate_text(None, None) == ""


def test_gtt_job_record_carries_rate_term_and_hybrid():
    j = GTT()._job({
        "jobId": "33161840", "title": " Security Specialist ", "url": "https://careers.gttit.com/careers/job/33161840",
        "applyUrl": "https://careers.gttit.com/careers/job/33161840#apply", "location": "Toronto, ON", "city": "Toronto",
        "state": "ON", "country": "CA", "employmentType": "Contract", "workType": "Hybrid",
        "postedDate": "2026-09-28T11:52:59", "startDate": "2026-11-02T00:00:00.000Z", "endDate": "2027-11-01T00:00:00.000Z",
        "payRateMin": 90, "payRateMax": 108, "payRatePer": "Hour", "payRateCurrency": "CAD",
        "descriptionFormatted": "<h3>Security Specialist</h3><p>TD Global Security &amp; Defence.</p>",
    })
    assert j.source == "gtt" and j.external_id == "33161840" and j.title == "Security Specialist"
    assert j.company.startswith("GTT") and j.employment_type == "Contract" and not j.remote
    assert j.location == "Toronto, ON (Hybrid)" and j.salary == "CAD 90–108/hr"
    assert j.description.startswith("Term: 2026-11-02 to 2027-11-01\nPay rate: CAD 90–108/hr")
    assert "TD Global Security & Defence." in j.description
    assert j.posted_at and j.posted_at.year == 2026


def test_gtt_remote_and_missing_rate():
    j = GTT()._job({"jobId": "1", "title": "IAM Consultant", "location": "Regina, SK", "workType": "Remote",
                    "payRateMin": None, "payRateMax": None, "payRange": "", "type": "Contract", "description": "x"})
    assert j.remote and j.salary == "" and j.location == "Regina, SK (Remote)" and j.employment_type == "Contract"
