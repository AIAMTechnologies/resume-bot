import pytest

from resumebot.engine import questions
from resumebot.engine.questions import Answerer, Field, NeedsHuman, closest_option, from_memory, from_rules


@pytest.fixture(autouse=True)
def patch_answers(monkeypatch):
    from resumebot import config
    monkeypatch.setattr(questions, "answers", config.answers)


@pytest.mark.parametrize("label,expected", [
    ("First Name *", "Ada"),
    ("Last name", "Lovelace"),
    ("Email address", "ada@example.com"),
    ("Mobile phone number", "+1 416 555 0100"),
    ("LinkedIn Profile", "linkedin.com/in/ada"),
    ("Will you now or in the future require sponsorship?", "No"),
    ("Are you legally authorized to work in Canada?", "Yes"),
    ("Are you legally authorized to work in the United States?", "No"),
    ("Desired salary", "120000"),
])
def test_rules(label, expected):
    assert from_rules(Field(label)) == expected


def test_us_job_location_switches_answers():
    assert from_rules(Field("Will you require visa sponsorship?"), job_location="New York, NY, United States") == "Yes"
    assert from_rules(Field("Expected salary"), job_location="Remote - USA") == "95000"


def test_options_are_matched():
    f = Field("Do you require sponsorship?", "radio", ["Yes", "No"])
    assert from_rules(f) == "No"
    assert closest_option("Decline to answer", ["Male", "Female", "I don't wish to answer"]) == "I don't wish to answer"


def test_custom_answers_fuzzy():
    assert from_memory(Field("How did you hear about us")) == "Job board"


def test_learned_answers_roundtrip():
    questions.remember("Do you have a valid G driver's licence?", "Yes")
    assert from_memory(Field("Do you have a valid G drivers licence?")) == "Yes"


async def test_unknown_required_question_goes_to_human(monkeypatch):
    async def fake_llm(f, *a):
        return "Yes", False, 0.3  # model isn't grounded → must not guess
    monkeypatch.setattr(questions, "from_llm", fake_llm)
    ans = Answerer("Engineer", "Acme", "desc")
    with pytest.raises(NeedsHuman):
        await ans(Field("Do you hold an active Secret clearance?", "radio", ["Yes", "No"], required=True))
    assert await ans(Field("Anything else to add?", "textarea", None, required=False)) == ""


async def test_custom_answer_beats_generic_rule(monkeypatch):
    from resumebot import config
    base = config.answers()
    monkeypatch.setattr(questions, "answers", lambda: {**base, "custom": {
        "What type of visa sponsorship will you require?": "TN status under USMCA"}})
    ans = Answerer("Engineer", "Acme", "desc", "Remote - USA")
    assert await ans(Field("What type of visa sponsorship will you require?", "textarea")) == "TN status under USMCA"
    assert await ans(Field("Will you require visa sponsorship?", "radio", ["Yes", "No"])) == "Yes"


def test_ashby_location_and_sponsorship_rules():
    assert from_rules(Field('Location')) == questions._a('contact.city')
    assert from_rules(Field('Will you require sponsorship?'), 'San Francisco, California') == 'Yes'
    assert from_rules(Field('Are you legally authorized to work in Canada?'), 'San Francisco, California') == 'Yes'


def test_work_arrangement_and_eeo_rules_need_the_real_question(monkeypatch):
    from resumebot import config
    base = config.answers()
    monkeypatch.setattr(questions, "answers", lambda: {
        **base, "logistics": {**base["logistics"], "open_to_remote": "Yes", "open_to_hybrid": "Yes",
                              "open_to_onsite": "Yes"},
        "eeo": {**base["eeo"], "race_ethnicity": "Decline to answer"}})
    assert from_rules(Field("Are you open to remote work?")) == "Yes"
    assert from_rules(Field("Are you willing to work on-site in Toronto?")) == "Yes"
    assert from_rules(Field("Race / Ethnicity")) == "Decline to answer"
    for label in ("Experience with remote access tools?", "Describe your experience with packet tracing",
                  "Have you worked with hybrid cloud environments?", "Years of experience in Office 365"):
        assert from_rules(Field(label)) is None, label


@pytest.mark.parametrize("label,expected", [
    ("Location (City)*", "Toronto"), ("Current location", "Toronto"), ("What city do you live in?", "Toronto"),
    ("Location (city, province)", "Toronto, ON"), ("City and state", "Toronto, ON"), ("Province", "ON"),
])
def test_location_question_variants(label, expected):
    assert from_rules(Field(label)) == expected


def test_answer_matches_the_right_city_option():
    opts = ["Toronto, Ohio, United States", "Toronto, Ontario, Canada", "Vancouver, British Columbia, Canada"]
    assert closest_option("Toronto", opts) == "Toronto, Ontario, Canada"
    assert from_rules(Field("Location (City)*", "select", opts)) == "Toronto, Ontario, Canada"
    assert closest_option("No", ["Yes", "No"]) == "No"
    assert closest_option("Paris", opts) is None


@pytest.mark.parametrize("label", ["Where are you currently located?", "Where are you based?",
                                   "Where are you located?"])
def test_where_located_questions(label):
    assert from_rules(Field(label)) == "Toronto, ON"


def test_hispanic_question_and_clean_linkedin(monkeypatch):
    from resumebot import config
    base = config.answers()
    monkeypatch.setattr(questions, "answers", lambda: {**base, "contact": {**base["contact"],
                        "linkedin": "https://www.linkedin.com/in/ada/?isSelfProfile=true"},
                        "eeo": {**base["eeo"], "race_ethnicity": "Decline to answer"}})
    assert from_rules(Field("LinkedIn Profile")) == "https://www.linkedin.com/in/ada/"
    assert from_rules(Field("Are you Hispanic/Latino?", "select", ["Yes", "No", "Decline To Self Identify"])) \
        == "Decline To Self Identify"



def test_website_consent_and_languages(monkeypatch):
    from resumebot import config
    base = config.answers()
    monkeypatch.setattr(questions, "answers", lambda: {**base, "application_consent": True,
                        "contact": {**base["contact"], "portfolio": "", "languages": ["English", "Urdu"]}})
    assert from_rules(Field("Website")) == "github.com/ada"
    assert from_rules(Field("I have read and understand Tailscale's Candidate Privacy Policy and AI Guidelines",
                            "radio", ["Yes"])) == "Yes"
    assert from_rules(Field("Please select all the languages you speak fluently.")) == "English, Urdu"



def test_multi_answers_map_to_each_option(monkeypatch):
    from resumebot import config
    base = config.answers()
    monkeypatch.setattr(questions, "answers", lambda: {**base, "contact": {**base["contact"], "languages": ["English", "Urdu"]}})
    opts = ["Arabic", "English", "French", "Urdu"]
    assert from_rules(Field("Please select all the languages you speak fluently.", "radio", opts)) == "English, Urdu"



async def test_marketing_optin_and_optional_address_line2():
    assert from_rules(Field("Would you like to receive marketing communications about careers at SoFi?*", "radio",
                            ["Yes", "No"])) == "No"
    ans = Answerer("Engineer", "Acme", "desc")
    assert await ans(Field("Home Address Line 2", "text", None, required=True)) == ""



def test_how_did_you_hear_matches_where_the_job_was_found():
    from resumebot.engine.questions import heard_about
    opts = ["Blind App", "Datadog Employee", "Datadog's Careers Page", "Github", "LinkedIn (Datadog Page)",
            "LinkedIn (Job Posting)", "School job board", "Other"]
    q = Field("How did you hear about this opportunity?*", "select", opts)
    assert heard_about(q, "greenhouse") == "Datadog's Careers Page"
    assert heard_about(q, "linkedin") == "LinkedIn (Job Posting)"
    assert heard_about(Field("How did you hear about us?", "select", ["Referral", "Other"]), "ashby") == "Other"
    assert heard_about(Field("Why do you want to work here?"), "ashby") == ""


def test_previously_employed_no_picks_the_have_not_option(monkeypatch):
    from resumebot.engine import questions
    monkeypatch.setattr(questions, "answers", lambda: {"screening": {"previously_employed_here": "auto"}})
    options = ["I have not previously been employed at Affirm", "I have been employed at Affirm as a full-time employee",
               "I have been employed at Affirm as a contractor"]
    f = Field("Have you previously been employed at Affirm for any length of time?*", "select", options, True)
    assert questions.screening_answer(f, "Affirm") == (True, options[0])


def test_which_country_will_you_work_from_is_a_work_location_question():
    label = "From which country will you work?Please select CITY and COUNTRY from the options"
    assert from_rules(Field(label)) == "Toronto, ON"


def test_authorized_without_sponsorship_statement_is_confirmed_for_canada_and_not_for_the_us():
    label = ("Applicants must have authorization to work in the jurisdiction where the position is posted, without "
             "requiring employer sponsorship. By submitting this application, you are affirming that you have or "
             "reasonably expect to have such work authorization by the expected start date.")
    options = ["Yes – I confirm I meet the above requirement", "No – I do not meet the above requirement"]
    f = Field(label, "radio", options, True)
    assert from_rules(f, job_location="Canada") == options[0]
    assert from_rules(f, job_location="Toronto, ON") == options[0]
    assert from_rules(f, job_location="New York, NY, United States") == options[1]
    # the plain sponsorship question keeps its meaning
    assert from_rules(Field("Will you require sponsorship?", "radio", ["Yes", "No"]), job_location="Toronto, ON") == "No"


LIGHTSPEED_OPTIONS = [
    "Yes, I am legally eligible to work in the country where this role is advertised and do not require visa sponsorship",
    "Yes, I am legally eligible to work in the country where this role is advertised but will require visa sponsorship in the future",
    "No, I am not legally eligible to work in the country where this role is advertised and will require visa sponsorship from Lightspeed",
]
LIGHTSPEED_Q = ("Are you legally eligible to work in the country where this role is advertised and if so, do you require "
                "— now or in the future — visa sponsorship?")


def test_combined_eligibility_and_sponsorship_question_is_answered_by_meaning():
    f = Field(LIGHTSPEED_Q, "radio", LIGHTSPEED_OPTIONS, True)
    assert from_rules(f, job_location="Toronto") == LIGHTSPEED_OPTIONS[0]              # Canadian role: eligible, no sponsorship
    assert from_rules(f, job_location="Toronto, Ontario, Canada") == LIGHTSPEED_OPTIONS[0]
    assert from_rules(f, job_location="New York, NY, United States") == LIGHTSPEED_OPTIONS[2]  # US-only role


def test_a_posting_open_in_canada_is_answered_as_a_canadian_application():
    spons = Field("Will you now or at any time in the future require visa sponsorship?", "radio", ["Yes", "No"], True)
    assert from_rules(spons, job_location="San Francisco, CA, New York, NY, or Remote within Canada or United States") == "No"
    assert from_rules(spons, job_location="Remote (United States | Canada)") == "No"
    assert from_rules(spons, job_location="San Francisco, CA") == "Yes"
    resides = Field("Are you legally authorized to work in the country you reside?", "radio", ["Yes", "No"], True)
    assert from_rules(resides, job_location="Chicago, Illinois") == "Yes"              # he resides in Canada


def test_yes_no_answer_never_picks_between_several_yes_options():
    options = ["Yes, Netherlands Highly Skilled Migrant Visa", "Yes, UK Skilled Worker Visa", "No"]
    assert closest_option("Yes", options) is None
    assert closest_option("No", options) == "No"
    assert closest_option("Yes", ["Yes, I am authorized", "No, I am not"]) == "Yes, I am authorized"


async def test_unclear_work_rights_question_is_asked_not_guessed(monkeypatch):
    async def no_llm(*a, **k):
        raise AssertionError("work-rights questions must not be answered by the AI")
    monkeypatch.setattr(questions, "from_llm", no_llm)
    f = Field("Will you now or in the future require sponsorship for a visa to remain in your current location?",
              "select", ["Yes, Netherlands Highly Skilled Migrant Visa", "Yes, UK Skilled Worker Visa", "No"], True)
    a = Answerer("AI Transformation Owner", "GitLab", "", "Remote, Canada; Remote, United Kingdom; Remote, United States")
    assert await a(f) == "No"   # about his current location (Canada): no sponsorship
    g = Field("Do you require sponsorship?", "select", ["Yes, H-1B", "Yes, TN", "Not at this time"], True)
    with pytest.raises(NeedsHuman):
        await Answerer("Security Manager", "Acme", "", "Austin, TX")(g)


def test_workday_phone_code_and_extension_rules():
    assert from_rules(Field("Country Phone Code", "select", ["Canada (+1)", "United States of America (+1)"]), job_location="Toronto, ON") == "Canada (+1)"
    assert from_rules(Field("Phone Extension", "text"), job_location="Toronto, ON") in ("", None)
    assert from_rules(Field("Middle Name", "text", None, True), job_location="Toronto, ON") == ""
    assert from_rules(Field("Overall Result (GPA)", "text", None, True), job_location="Toronto, ON") == ""
    assert from_rules(Field("Phone Device Type", "select", ["Mobile", "Landline"]), job_location="Toronto, ON") == "Mobile"


async def test_phone_extension_stays_blank_even_when_required():
    from resumebot.engine.questions import Answerer
    ans = Answerer("Security Manager", "TD", "desc", "Toronto, ON", source="workday")
    assert await ans(Field("Phone Extension", "text", None, True)) == ""
    assert ans.log["Phone Extension"]["origin"] == "left blank (rule)"


async def test_workday_phone_is_national_digits():
    from resumebot.engine.questions import Answerer
    ans = Answerer("Security Manager", "TD", "desc", "Toronto, ON", source="workday")
    v = await ans(Field("Phone Number", "text", None, True))
    assert v.isdigit() and len(v) == 10


def test_workday_language_rows_are_english_and_fluent():
    assert from_rules(Field("I am fluent in this language.", "checkbox", ["Yes", "No"]), job_location="Toronto, ON") == "Yes"
    assert from_rules(Field("Overall Proficiency", "select", ["Basic", "Intermediate", "Fluent", "Native"]), job_location="Toronto, ON") == "Fluent"
    assert from_rules(Field("Language", "select", ["English", "French"]), job_location="Toronto, ON") == "English"


def test_workday_signature_date_and_applicant_name():
    from datetime import date
    assert from_rules(Field("Today's Date", "text", None, True), job_location="Toronto, ON") == date.today().strftime("%m/%d/%Y")
    assert from_rules(Field("Employee Name", "text", None, True), job_location="Toronto, ON")  # the configured full name


def test_availability_grid_answers():
    assert from_rules(Field("Full-Time: Temporary", "radio", ["Yes", "No"], True), job_location="Toronto, ON") == "Yes"
    assert from_rules(Field("Full-Time: Permanent", "radio", ["Yes", "No"], True), job_location="Toronto, ON") == "Yes"
    assert from_rules(Field("Part-Time: Permanent", "radio", ["Yes", "No"], True), job_location="Toronto, ON") == "No"


def test_employment_preference_checkboxes_and_hours():
    assert from_rules(Field("Temporary", "checkbox", ["Yes", "No"]), job_location="Toronto, ON") == "Yes"
    assert from_rules(Field("Campus Program (Intern/Co-op, Analyst/Associate, etc.)", "checkbox", ["Yes", "No"]), job_location="Toronto, ON") == "No"
    assert from_rules(Field("Please indicate your expected number of weekly hours:", "text"), job_location="Toronto, ON") == "37"
    assert from_rules(Field("Do you currently or have you previously held an insurance license?", "select", ["Yes, I have", "No, I have not"]), job_location="Toronto, ON") == "No, I have not"


def test_previously_worked_for_employer_is_not_applicable():
    opts = ["Employee", "Contractor", "Intern", "Not Applicable"]
    assert from_rules(Field("If you have previously worked for Manulife, please indicate in what capacity.", "select", opts, True), job_location="Toronto, ON") == "Not Applicable"
    assert from_rules(Field("Have you worked for us before?", "radio", ["Yes", "No"], True), job_location="Toronto, ON") == "No"


def test_prior_capacity_checkboxes_are_no():
    assert from_rules(Field("As an employee", "checkbox", ["Yes", "No"]), job_location="Toronto, ON") == "No"
    assert from_rules(Field("As a contractor or contingent worker", "checkbox", ["Yes", "No"]), job_location="Toronto, ON") == "No"


def test_not_applicable_box_is_ticked():
    assert from_rules(Field("Not Applicable", "checkbox", ["Yes", "No"]), job_location="Toronto, ON") == "Yes"
    assert from_rules(Field("As a student or intern", "checkbox", ["Yes", "No"]), job_location="Toronto, ON") == "No"


def test_decline_matches_workday_disclosure_wording():
    from resumebot.engine.questions import closest_option
    opts = ["Select One", "I do not belong to one of these groups (Canada)", "I do not wish to disclose (Canada)", "Indigenous Peoples (Canada)"]
    assert closest_option("Decline to answer", opts) == "I do not wish to disclose (Canada)"


def test_canadian_self_identification_questions_decline():
    opts = ["Select One", "Yes", "No", "I do not wish to provide this information"]
    assert from_rules(Field("Do you identify as a visible minority?", "select", opts, True), job_location="Toronto, ON") == "I do not wish to provide this information"
    assert from_rules(Field("Do you identify as an Indigenous/Aboriginal person who is First Nations, Inuit or Métis?", "select", opts, True), job_location="Toronto, ON") == "I do not wish to provide this information"
