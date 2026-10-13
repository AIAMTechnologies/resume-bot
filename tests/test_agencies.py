"""Staffing-agency feeds (contract track): record mapping and rate text for each adapter."""
import json

from resumebot.sources.agencies import (GTT, LOCATION_LINE_RE, RATE_LINE_RE, Hays, Procom, Raise, Randstad, RobertHalf,
                                        rate_text)


def test_rate_text_formats():
    assert rate_text(90, 108) == "CAD 90–108/hr"
    assert rate_text(77.87, 77.87) == "CAD 77.87/hr"
    assert rate_text(None, 23.5, "Hour", "USD") == "USD 23.50/hr"
    assert rate_text("99.79", "106.67") == "CAD 99.79–106.67/hr"
    assert rate_text(135000, 175000, "Year") == "CAD 135,000–175,000/year"
    assert rate_text(None, None) == ""
    assert rate_text("0", "0", "per hour") == "" and rate_text(0, None) == ""   # hidden rates
    assert rate_text("85", "95", "") == "CAD 85–95/hr" and rate_text(90000, 95000, "") == "CAD 90,000–95,000/year"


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


def test_raise_rate_and_location_lines():
    flat = ("Quality Specialist Location: Kincardine, ON Duration: 1 year to start Work Arrangement: Fully on-site "
            "Pay Rate: $75 to $98/hr IC / $75 to $84/hr CE, depending on relevant skills and experience. Security Clearance: x")
    assert RATE_LINE_RE.search(flat).group(1) == "$75 to $98/hr IC / $75 to $84/hr CE"
    assert LOCATION_LINE_RE.search(flat).group(1) == "Kincardine, ON"
    assert LOCATION_LINE_RE.search("Title • Location: Remote, Canada • Hours: 37.5").group(1) == "Remote, Canada"
    assert LOCATION_LINE_RE.search("Location: Toronto, ON (Onsite) Duration: 6 months").group(1) == "Toronto, ON"
    assert RATE_LINE_RE.search("Pay Rate: $67.41/hr – $77.92/hr Contract Length: 6 months").group(1) == "$67.41/hr – $77.92/hr"
    assert RATE_LINE_RE.search("Pay Rate: $90.43/hour, depending on experience").group(1) == "$90.43/hour"
    assert RATE_LINE_RE.search("Pay Rate: is based on the rate for an incorporated contractor. Description") is None


def test_raise_record():
    j = Raise()._job({"id": 115034, "date": "2026-10-13T09:37:00", "link": "https://raise.jobs/careers/261883-cybersecurity-advisor/",
                      "title": {"rendered": "Cybersecurity Advisor &#8211; Senior"},
                      "content": {"rendered": "<p>Location: Toronto, ON</p><p>Work Arrangement: Remote</p><p>Pay Rate: $90.43/hour, "
                                              "depending on experience</p><p>Contract Length: 12 months</p><p>Our client needs...</p>"}})
    assert j.external_id == "115034" and j.title == "Cybersecurity Advisor – Senior" and j.company.startswith("Raise")
    assert j.location == "Toronto, ON" and j.remote and j.salary == "$90.43/hour" and j.employment_type == "Contract"
    assert j.apply_url == "https://raise.jobs/careers/261883-cybersecurity-advisor/apply/"


def _randstad_html(hits, key="searchResults"):
    data = {key: {"hits": {"total": len(hits), "hits": hits}}}
    return "<html><script>window.__ROUTE_DATA__ = " + json.dumps(data) + ";\n window.__S = 1;</script></html>"


def test_randstad_parse_search_and_detail():
    hit = {"_id": "47309943", "_source": {
        "JobInformation": {"Title": "Senior Security Engineer", "JobType": "Contract", "Description": "<p>Short text</p>", "Duration": "12 months"},
        "JobLocation": {"City": "Brampton", "Region": "Ontario"},
        "Salary": {"SalaryMin": "99.79", "SalaryMax": "106.67", "CompensationType": "per hour", "HideSalaryMin": "false", "HideSalaryMax": "false"},
        "JobDates": {"DateCreated": "2026-08-20"}, "JobId": "FB38OBJPROEN",
        "BlueXSanitized": {"Title": "senior-security-engineer", "City": "brampton"},
        "dataLayerApplyClick": 'x "url":"/jobs/senior-security-engineer_brampton_47309943/" y'}}
    jobs = Randstad().parse(_randstad_html([hit]))
    assert len(jobs) == 1
    j = jobs[0]
    assert j.external_id == "47309943" and j.url == "https://www.randstad.ca/jobs/senior-security-engineer_brampton_47309943/"
    assert j.salary == "CAD 99.79–106.67/hr" and j.location == "Brampton, Ontario" and j.employment_type == "Contract"
    assert j.description.startswith("Job type: Contract\nDuration: 12 months\nPay rate: CAD 99.79–106.67/hr\n\nShort text")
    assert j.posted_at and j.posted_at.month == 8
    hit["_source"]["JobInformation"]["Description"] = "<p>" + "Long text. " * 50 + "</p>"
    full = Randstad().parse(_randstad_html([hit], key="jobData"), key="jobData")
    assert len(full[0].description) > 400
    hidden = dict(hit); hidden["_source"] = {**hit["_source"], "Salary": {"SalaryMin": "1", "SalaryMax": "1", "HideSalaryMin": "true", "HideSalaryMax": "true"}}
    assert Randstad().parse(_randstad_html([hidden]))[0].salary == ""


def test_hays_record_contract_with_hourly_rate():
    j = Hays()._job({"title": "Senior IT Project Manager - Cybersecurity", "description": "<div>PM</div>", "location": "Calgary",
                     "locations": ["calgary, Canada"], "jobRequisitionId": "https://www.hays.ca/job-detail/JOB_5410866",
                     "compensationAmountMin": {"units": 91}, "compensationAmountMax": {"units": 105},
                     "publishDate": {"day": 20, "month": 8, "year": 2026}, "allowTelecommute": None,
                     "nonFilterableCustomFields": {"JobId": {"values": ["JOB_5410866"]}, "xjobType": {"values": ["C"]},
                                                   "CompensationType": {"values": ["hourly"]}, "SalaryCurrency": {"values": ["CAD"]},
                                                   "JobOwnerName": {"values": ["A Recruiter"]}, "ConsultantEmail": {"values": ["a@hays.com"]}}})
    assert j.external_id == "JOB_5410866" and j.salary == "CAD 91–105/hr" and j.employment_type == "Contract"
    assert j.location == "Calgary, Canada" and "Recruiter: A Recruiter a@hays.com" in j.description and j.posted_at.day == 20
    assert Hays()._job({"title": "x", "nonFilterableCustomFields": {}}) is None


def test_robert_half_record():
    j = RobertHalf()._job({"unique_job_number": "05090-0013511046-caen", "jobtitle": "Senior IT Recruiter", "city": "Toronto",
                           "stateprovince": "ON", "emptype": "Temp", "payrate_min": "45.00", "payrate_max": "50.00",
                           "payrate_period": "Hourly", "salary_currency": "CAD", "remote": "No", "date_posted": "2026-10-08T20:08:44Z",
                           "description": "<p>Desc</p>", "skills": "<ul><li>Skill</li></ul>",
                           "job_detail_url": "https://www.roberthalf.com/ca/en/job/toronto-on/senior-it-recruiter/05090-0013511046-caen"})
    assert j.salary == "CAD 45–50/hr" and j.location == "Toronto, ON" and j.employment_type == "Temp" and not j.remote
    assert j.description.startswith("Job type: Temp\nPay rate: CAD 45–50/hr") and "• Skill" in j.description


PROCOM_CARD = ('<style>.x{}</style><article data-job-id="29b4d04b-b78e"><div><span>Remote</span><a href="/jobs/compensation-lead-surrey-29b4d04b">'
               'Compensation Lead - Workday Program</a><p>Procom</p><p>Surrey, BC</p><time dateTime="2026-10-09T23:22:47.567Z">4d ago</time>'
               '<p>$83–$110/hr CAD</p><span>ATS ID</span><span>:</span><span>332190</span></div></article>'
               '<article data-job-id="us-1"><div><span>Hybrid</span><a href="/jobs/dev-southlake-79770e1d">Sr Specialist</a><p>Procom</p>'
               '<p>Southlake, TX</p><time dateTime="2026-10-12T14:09:15.027Z">1d</time><p>$67/hr USD</p></div></article>')


def test_procom_cards_skip_us_and_enrich_from_json_ld():
    cards = Procom().parse_cards(PROCOM_CARD)
    assert [c.external_id for c in cards] == ["29b4d04b-b78e"]
    c = cards[0]
    assert c.title == "Compensation Lead - Workday Program" and c.salary == "CAD 83–110/hr" and c.remote
    assert c.url == "https://myprocom-portal.procomservices.com/jobs/compensation-lead-surrey-29b4d04b"
    ld = {"@type": "JobPosting", "title": c.title, "description": "<p>On behalf of our client</p>", "datePosted": "2026-10-09T19:41:08.35Z",
          "employmentType": "CONTRACTOR", "jobLocation": {"address": {"addressCountry": "CA", "addressLocality": "Surrey", "addressRegion": "British Columbia"}},
          "baseSalary": {"currency": "CAD", "value": {"minValue": 82.5, "maxValue": 110, "unitText": "HOUR"}}}
    Procom().enrich(c, '<script type="application/ld+json">' + json.dumps(ld) + "</script>")
    assert c.salary == "CAD 82.50–110/hr" and c.location == "Surrey, British Columbia" and c.employment_type == "Contract"
    assert c.description == "Pay rate: CAD 82.50–110/hr\n\nOn behalf of our client"
