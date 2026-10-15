"""Workday discovery: site entries, country facet detection, posting parsing."""
from resumebot.sources import workday


def test_site_entry_parses_tenant_host_site():
    assert workday.parse_site("td.wd3/TD_Bank_Careers  # TD") == ("td", "wd3", "TD_Bank_Careers")
    assert workday.parse_site("garbage") is None


def test_country_facet_is_found_by_universal_ids():
    facets = [{"facetParameter": "jobFamily", "values": [{"id": "x"}]},
              {"facetParameter": "Country", "values": [{"id": workday.COUNTRY_IDS["Canada"], "descriptor": "Canada"}]}]
    assert workday.country_facet(facets) == "Country"
    assert workday.country_facet([]) is None


def test_posting_parses_location_country_and_apply_url():
    listing = {"title": "Manager, Information Security", "externalPath": "/job/Toronto-Ontario/Manager_R_1", "postedOn": "Posted 4 Days Ago"}
    detail = {"jobPostingInfo": {"title": "Manager, Information Security", "jobDescription": "<p>Lead the <b>SOC</b></p><ul><li>Hire</li></ul>",
                                 "location": "Toronto, Ontario", "additionalLocations": ["Markham, Ontario"],
                                 "country": {"descriptor": "Canada"}, "startDate": "2026-10-02", "timeType": "Full time",
                                 "jobReqId": "R_1", "remoteType": "Onsite",
                                 "externalUrl": "https://td.wd3.myworkdayjobs.com/TD_Bank_Careers/job/Toronto-Ontario/Manager_R_1"},
              "hiringOrganization": {"name": "The Toronto-Dominion Bank (Canada)"}}
    j = workday.parse_posting("td", "wd3", "TD_Bank_Careers", "TD", listing, detail)
    assert j.source == "workday" and j.external_id == "td:R_1" and j.company == "TD"
    assert j.location == "Toronto, Ontario, Canada; Markham, Ontario"
    assert j.apply_url.endswith("/Manager_R_1/apply") and not j.remote
    assert "Lead the SOC" in j.description and "• Hire" in j.description
    assert j.posted_at.isoformat().startswith("2026-10-02")


def test_account_state_detects_existing_account_and_email_verification():
    assert workday.account_state("An account with this email address already exists. Sign in") == "exists"
    assert workday.account_state("We sent a verification code — please check your inbox") == "verify"
    assert workday.account_state("My Information") == "ok"


def test_external_sites_stay_manual_and_workday_has_an_applier():
    import inspect
    assert "ManualRequired" in inspect.getsource(workday.External.apply)
    assert "autofill with resume" in inspect.getsource(workday.Workday.apply)


def test_application_id_is_parsed_from_confirmation_text():
    assert workday.application_id("Congratulations! Your application has been submitted. Application ID: R-2026-00812 ...") == "R-2026-00812"
    assert workday.application_id("Thank you for applying.") == ""


def test_tenant_password_falls_back_to_env_without_a_keychain(monkeypatch):
    monkeypatch.setattr(workday, "_security", lambda *a: (1, ""))
    monkeypatch.setattr(workday, "env", lambda: type("E", (), {"workday_password": "Shared!Pw1a"})())
    assert workday.tenant_password("td", "me@example.com") == "Shared!Pw1a"


def test_pick_option_prefers_exact_then_prefix():
    opts = ["American Samoa (+1)", "Canada (+1)", "United States of America (+1)"]
    assert workday.pick_option("Canada (+1)", opts) == "Canada (+1)"
    assert workday.pick_option("Canada", opts) == "Canada (+1)"
    assert workday.pick_option("TD Careers Website", ["Job Board", "TD Careers Website", "Referral"]) == "TD Careers Website"
    assert workday.pick_option("Company careers page", ["Job Board", "TD Careers Website", "Referral"]) == "TD Careers Website"


def test_phone_type_synonyms_cover_tenant_vocabularies():
    opts = ["Select One", "Business Primary", "Business Secondary", "Personal Primary", "Personal Secondary"]
    assert workday.pick_option("Mobile", opts) is None
    assert any(workday.pick_option(a, opts) == "Personal Primary" for a in workday.SYNONYMS["mobile"])


def test_education_rows_follow_the_profile_not_the_resume_parser():
    """CPP Investments 2026-10-14: Workday's parser proposed 'Architectural Engineering' and 'Advanced Diploma in
    Finance' for a B.Tech in Automation Engineering Technology and a chemical engineering diploma."""
    from resumebot.sources.workday import Workday as W, same_title_ok
    assert W.degree_parts("Bachelor of Technology (B.Tech), Automation Engineering Technology") == \
        ("Bachelor of Technology", "Automation Engineering Technology")
    assert W.choose_degree("Bachelor of Technology", "Automation Engineering Technology",
                           ["Select One", "Bachelors", "Masters", "Advanced Diploma in Finance"]) == "Bachelors"
    assert W.choose_degree("Advanced Diploma", "Chemical Engineering Technology",
                           ["Bachelors", "Advanced Diploma in Finance", "Diploma", "Advanced Diploma"]) == "Advanced Diploma"
    assert W.choose_degree("Advanced Diploma", "Chemical Engineering Technology", ["Advanced Diploma in Finance"]) is None
    assert W.choose_field("Automation Engineering Technology", ["Architectural Engineering", "Automation Engineering"]) == "Automation Engineering"
    assert W.choose_field("Automation Engineering Technology", ["Architectural Engineering", "Electrical Engineering"]) is None
    assert same_title_ok("McMaster University - Hamilton", "McMaster University")
    assert not same_title_ok("York University", "McMaster University")


def test_generic_field_only_when_true():
    from resumebot.sources.workday import Workday as W
    assert W.choose_generic_field("Automation Engineering Technology", ["Electrical Engineering", "Engineering", "Other"]) == "Engineering"
    assert W.choose_generic_field("Automation Engineering Technology", ["Electrical Engineering", "Other"]) == "Other"
    assert W.choose_generic_field("Automation Engineering Technology", ["Electrical Engineering", "Architectural Engineering"]) is None
    assert W.choose_generic_field("Strategic Management", ["Engineering", "Other"]) == "Other"


def test_start_date_from_notice_period():
    from datetime import date
    from resumebot.sources.workday import start_date
    assert start_date("2 weeks from offer", date(2026, 10, 14)) == "10/28/2026"
    assert start_date("10 days", date(2026, 10, 14)) == "10/24/2026"
    assert start_date("", date(2026, 12, 25)) == "01/08/2027"


def test_generic_field_wordings_used_by_bank_tenants():
    from resumebot.sources.workday import Workday as W
    assert W.choose_generic_field("Automation Engineering Technology", ["Chemical", "Computer Engineering", "General Engineering"]) == "General Engineering"
    assert W.choose_generic_field("Automation Engineering Technology", ["Engineering, General", "Other"]) == "Engineering, General"
    assert W.choose_generic_field("Automation Engineering Technology", ["Engineering Technologies/Technicians", "Engineering"]) == "Engineering Technologies/Technicians"
    assert W.choose_field("Automation Engineering Technology", ["Mechatronics, Robotics, and Automation Engineering", "Aerospace Engineering"]) == \
        "Mechatronics, Robotics, and Automation Engineering"
