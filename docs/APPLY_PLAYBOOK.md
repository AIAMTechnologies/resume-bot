# Apply Playbook — how to get applications through fast

Living notes from real runs. Read this before debugging a stuck or slow application.
Update it whenever a run teaches something new (date each entry).

## Fast path (what a clean run looks like)
1. Job queued (score ≥ auto_apply_score, or approved by you) → prefetch has already tailored the resume.
2. Open the posting with `Human(brisk=True)` (portal sources: greenhouse / lever / ashby) — reading capped at 12 s.
3. `fill_form` pass 1: upload files (resume first; cover letter only if the form asks — `cover_factory`).
4. Pass 2: answer fields — memory (learned answers) → rules (`questions.RULES`) → LLM → NeedsHuman.
5. Re-scan up to 3 rounds for follow-up questions that appear after answers.
6. Submit, confirm the success page/email.

Biggest time sinks, in order: AI tailoring (~1–3 min) > unknown questions going to review > page load/timeouts.

## Before a big run (pre-flight, saves the most time)
- `automatic_mode` = true, `global_pause` = false (dashboard top bar).
- Queue has ≥ 2× the target count (approve review items or lower `auto_apply_score`).
- Answer every open review **question** first — one unanswered question parks a job.
- AI plan has allowance (`ai_wait_until` null). Claude ↔ Codex fail over automatically.
- Laptop awake and online (DNS errors in Telegram polling = network dropped / Mac slept).

## Per-portal notes

### Greenhouse (`job-boards.greenhouse.io`, `boards.greenhouse.io`)
- Hidden `requiredInput` mirrors exist next to real inputs — skip `aria-hidden` fields or you time out.
- Resume field may be labelled just "Attach" — detect it by `#resume` / name.
- The upload box is replaced after upload; mark it done tolerantly (don't re-find the old node).
- "Location (City)" is an autocomplete — type "Toronto", pick the option containing "Toronto, Ontario" (never Ohio).
- EEO block (gender, race, hispanic/latino, veteran, disability) — all answered by rules.
- Common custom questions already ruled: work authorization (CA yes / US no + TN), sponsorship,
  relocation, how did you hear, website (GitHub fallback), languages, consent, marketing opt-out.

### Ashby (`jobs.ashbyhq.com`)
- Two forms on the page: the "Autofill from resume" box and the real form — skip the autofill box.
- Yes/No questions are **button groups**, not radios — generic detection via `data-rb-group` (reset each scan).
- Follow-up questions appear after answering — the re-scan handles them.

- Checkbox groups: the required marker (`_required_*` class) is on the **question title label**, a sibling of
  the option checkbox inside the `fieldset` — `isReq` now checks `fieldset > label[class*=required]`.
  (Missed before → "Missing entry for required field: I hereby certify…" on every OpenAI form.)
- OpenAI (and Roblox on Greenhouse) require agreeing to an **Applicant Arbitration Agreement**. Legal waivers
  (arbitration / class action / jury / waive / non-compete / "bound by the terms") are never auto-checked —
  `LEGAL_WAIVER_RE` raises NeedsHuman until you answer once (then remembered).

- Clicking "Apply for this Job" can be swallowed by a **cookie banner** → bot stayed on the description page
  ("submit button not found", Plaid). Now: verify URL has `/application`, else go there directly.

- **Confirmation wording is the company's own** (Writer: "Success — Thanks, got it!") → was logged "no confirmation;
  unknown state" though submitted. The bot now also accepts Ashby's success banner
  (`.ashby-application-form-success-container`), whatever it says.
- **A typed answer can be wiped** by the resume parser finishing late (OpenAI: "Missing entry for required field:
  Phone Number"). `_restore_wiped` re-scans before submit and types cleared required answers back.
- **"Page not found" on a job that is still in the feed** = the company turned off its hosted Ashby pages (Cursor
  applies on cursor.com). Becomes a manual card, not a failure.
- **Education block** (School search + Degree + Field of Study + Start/End month-year menus, all inside one field
  entry): school options span three lines (name / country / website) → clicked by position; each box has its own
  selector (`>> nth=k`); labels are prefixed "Education". Study dates come from `education.start_date` /
  `end_date` in answers.yaml ("2014-09") and stay blank if those are blank — before, "Start Date" was answered with
  the job-availability answer and each menu cost a 30 s timeout.
- **"Select all that apply" with separately named checkboxes** (Plaid "Why are you interested…") arrives as one
  Yes/No question per option; each new option parks the job once.

### All portals
- **Human checks are handed to you, never solved:** Greenhouse's emailed code *and* a CAPTCHA puzzle that pops up
  after Submit (hCaptcha on Lever — Sysdig). The tab comes to the front, Telegram pings "🔐", the bot waits
  `HANDOFF_MINUTES` and records the submission when the confirmation appears.
- **Closed postings** (link lands on "Current openings at …", `?error=true`, "job not found") → status `closed`,
  not `failed` (Stripe Abuse Research Engineer).
- **Radios/checkboxes without ids** (Lever: one shared `name`) are now targeted by `name` + `value`; before, the
  first option was clicked whatever the answer was.
- **A group made only of consent boxes** (Gemini: privacy statement + Strider background checks) is decided box by
  box from `application_consent` / `screening:` answers, not by the AI.
- **Cookie banners:** `dismiss_cookies()` clicks "Necessary only / Reject all / Decline" (never Accept All).
- **Confirmation wording varies** — Tailscale said "Thanks so much for applying… successfully been received" and was
  marked failed though submitted. Success regex widened. If a job shows "no confirmation; unknown state",
  open its screenshot (`application.screenshot`) before retrying — it may already be submitted.

### Lever (`jobs.lever.co`)
- Single-page form; "Additional information" textarea is optional — leave blank unless asked.

### LinkedIn
- **Assist mode only.** Never signs in (BLOCKED_HOSTS). Produces cards for you to apply manually.

### GTT — staffing agency (`careers.gttit.com`, contract track)
- No browser form needed: `sources/agencies.py` uploads the tailored PDF to `/api/upload-resume`, then posts
  `/api/job-applications` (jobId, first/last name, email, phone, consent). No questions, no CAPTCHA, no account.
  One application per candidate per job (their rule); 429 carries Retry-After → the job fails and is retried later.
- The posting text starts with "Term:" and "Pay rate:" lines so the scorer and the resume see the contract terms.

### Raise (`raise.jobs/careers/<id-slug>/apply/`, contract track)
- Matador form: name, email, phone, resume file, privacy checkbox, hidden honeypot `job-seeker` (left empty), Turnstile.
  The bot fills and submits; if Turnstile wants a human the tab is handed to you (🔐, 20 min) — never solved by the bot.

### Randstad / Hays / Robert Half / Procom (cards)
- Feeds are public, applications are not (portal account or reCAPTCHA). Each posting arrives as a prepared card with the
  tailored resume, the quoted rate and the agency's actual posting link; submit it there. Hays cards carry the
  recruiter's email — a direct note with the resume attached works as well as the portal.

### Workday
- Applied by the bot since 2026-10-12 (sources/workday.py; account per tenant, Keychain passwords, 🔐 hand-offs).
  Taleo / iCIMS / SuccessFactors: need an account → ManualRequired (you apply). Not automated.
- Listbox picks (Element Fleet, 2026-10-13): widget markers (`data-rb-widget`) are cleared before every scan, since
  stale ones shadowed the real dropdown. Option pick order is the first VISIBLE exact-text match, then the
  accessibility role `option`, then the keyboard (ArrowDown to the option's index, Enter) with a check of the
  button's new value. Hidden copies of option labels made `.first` wait 30 s.
- "Are you legally entitled to work in Canada?" is answered by the authorization rule ("entitled" added).
- **Self-identification (Autodesk, 2026-10-14):** typing 'Decline' + Enter into the Ethnicity multiselect made Workday
  tick 5–16 ethnicities on its own. Now: demographic multiselects are opened with the list button (never typed into),
  any search that ticks options by itself is unticked, a decline answer maps only to a decline-style option
  ("Prefer not to respond (Canada)"), and the **EEO guard** checks every page before Save and Continue — any field
  holding more than one pick or a pick that isn't decline / the configured value is cleared and the job stops for you.
- A step that doesn't advance with nothing flagged gets one more Save and Continue after closing open lists.
- **Education rows (CPP Investments, 2026-10-14):** Workday's resume parser filled 'Architectural Engineering',
  'Advanced Diploma in Finance' and no school. `_fix_education_rows` now sets school / degree / field of study from the
  profile's education items: same-level degree option that names no other subject ('Bachelors', 'Advanced Diploma'),
  field option sharing the core subject words, else a generic true entry ('Engineering Technology' → 'Engineering' →
  'Other'), never another discipline. No honest option → the job stops with the tenant's list. **Workday applications
  submitted before 2026-10-14 12:00 used the parser's education values unchecked** — Ammar can review them in each
  tenant's candidate home.
- **Thomson Reuters (thomsonreuters.wd5):** the apply link redirects to a separate /login page with Apple/Google and a
  'Sign in with email' button (`SignInWithEmailButton`, now clicked by id after the cookie banner). After the email
  sign-in the page returned to the social-login screen and the bot read that as signed in — unresolved, parked as a
  card on 2026-10-14. Next time: watch the account step with WORKDAY_TRACE=1 before retrying (account lock risk).
- **LinkedIn → Workday:** `scripts/linkedin_to_workday.py` finds LinkedIn postings that live on a Workday site
  (known tenants, else a probe of the common hosts + robots.txt) and moves them to the applier. 2026-10-14: 86 in-target
  postings checked, 11 on Workday (Autodesk added to companies.yaml); LinkedIn reroutes to Workday are now queued,
  not carded.

## Questions that park jobs (answer once → saved forever)
**Personal screening questions now live in `config/answers.yaml → screening:`** (reloaded on save, no restart).
Rules in `questions.SCREENING_RULES` map every wording to one line; a blank line = the bot asks you (never the AI).
Legal agreements (`agree_to_arbitration`, `third_party_background_screening`, `ai_policy_agreement`):
"Yes" = agree, "No" = job becomes a manual card. "previously_employed_here: auto" = No unless it's a past employer.
Jobs page: a "❓ Answer N questions" notice opens the answer form inline.

| Question pattern | Answer source |
|---|---|
| Street address / postal code | `answers.yaml: address` (still blank) |
| FINRA licenses | learned answer |
| Non-compete / post-employment restrictions | learned answer |
| Relatives at company | learned answer |
| Weekend / fixed shift availability | ask per job |
| Criminal record | ask you |
| Arbitration agreement (OpenAI, Roblox) | ask you |
| "What brought you to this posting" | HEARD_RE (fixed 2026-10-01) |
| "Current Location…" | `__city_region` rule (fixed 2026-10-01) |
| Gender options "Man/Woman" | closest_option maps male→Man (fixed 2026-10-01) |
| SMS / text-message updates consent | `__no_marketing` → No |
| "Where do you plan on working from (payroll tax)" | `__city_region` |
| Outside business activity (Okta) | Yes — Q4GEMS runs alongside Gore Mutual |
| Location preference list without Toronto | Remote |
| Ashby "right to work basis" (BeyondTrust) | location-dependent: Canada → permanent; don't save as memory |
| "Have you previously been employed at X?" with sentence options (Affirm) | `previously_employed_here` → the "I have not…" option (fixed 2026-10-01) |
| "From which country will you work? select CITY and COUNTRY" (Kraken) | `__work_location` (fixed 2026-10-01) |
| "Have you used a Kraken product in the last six months?" | ask you |

## Greenhouse email security code
**Update 2026-10-01 evening:** even one apply per ~10 min got a code every time — Greenhouse now flags this
browser on every application, so slowing down is not enough. **Hand-off:** when the code screen appears the bot
brings the filled tab to the front, sends a Telegram ping, and waits 20 min (`HANDOFF_MINUTES`) for YOU to type
the emailed code and click Submit; it records the submission when the confirmation page appears.
Earlier: fast back-to-back Greenhouse applies trigger "A verification code was sent to … enter the 8-character code to
confirm you're a human". That is bot detection — the bot does NOT read/enter it. Mitigation: Greenhouse runs ONE
lane with 3–7 min gaps (SINGLE_LANE_SOURCES, settings greenhouse gaps). Jobs that hit it end "no confirmation;
unknown state" and the screenshot shows the Security code boxes.

## Speed levers
- **Parallel tabs (2026-10-01):** company portals (greenhouse/lever/ashby) get their own tab per application
  (`OWN_TAB_SOURCES` in browser/session.py) and run `PORTAL_LANES = 3` lanes each (scheduler.py).
  Before this, ONE shared tab + lock meant only one application at a time across all sources.
  LinkedIn/Indeed still share the single locked tab (account safety).
- In-flight (`applying`) jobs count toward the per-company 90-day cap, so lanes don't pile onto one company.
- Restarting the bot interrupts in-flight jobs → they land in Review "interrupted"; re-queue them
  (`update job set status='queued' where id in (...)`). Tailored drafts are cached, so a re-run is form time only.
- `prefetch_loop` tailors the next 2 queued portal jobs while the current one fills — keep it on.
- Two-stage scoring: fast model first, main model only if fast ≥ 55.
- `tailor_with_retry` does one AI call unless `ats.retailor_attempts` is set.
- Portal gaps 20–60 s; session breaks 2–5 min (settings.yaml `sources.*`).

## Run log
- 2026-09-30 night: 5 submitted (Huntress ×2, Datadog, Klaviyo, Perseus). Stalled because the queue
  emptied (most jobs scored 60–69 → review) and automation was switched off at 00:03.
- 2026-10-01: Added ML/AI targeting (21 target titles, 243 ML jobs re-screened); automation back on.
- 2026-10-01 10:36–11:20: Automation on; BeyondTrust (198s) + SentinelOne (144s) submitted. Fixed: parallel tabs,
  Ashby required checkboxes, legal-waiver guard, heard/location/gender rules. Avg form ≈ 2.5–3.5 min.
- 2026-10-01 11:20: +Tailscale (verified from screenshot), +Zscaler MDR Manager (301s). Fixed cookie banners,
  Ashby /application navigation, confirmation wording, SMS/payroll-location rules.
- 2026-10-01 17:40: Push for 50 in 3h. Added 3 Lever + 24 Ashby boards (security/AI; no defense/crypto exchanges, no Cohere)
  → 2,392 new jobs; screening ranks target titles first (~10 s per AI score). global_daily_cap 60→80 (needs bot restart:
  settings/companies are lru_cached). Greenhouse stays single-lane with the code hand-off — not tuned to evade the check.
- 2026-10-01 ~18:00: Greenhouse switched to 3 parallel lanes (SINGLE_LANE_SOURCES empty), gaps 30–60 s, cap 45 —
  you enter each emailed code in its tab. Pause Greenhouse when away or each tab stalls 20 min then fails.
- 2026-10-01 ~18:00–18:10: one session only. +Upstart, 1Password ×2, OpenAI (Toronto weekend), SoFi, Zscaler TRE; Writer
  was already submitted (screenshot). Fixed: Ashby success banner, CAPTCHA hand-off, closed postings, wiped phone
  number, id-less radios, consent groups, Affirm/Kraken question wording. To restart without killing forms: turn on
  global pause, wait until no job is `applying`, then kill by PID and start again (startup clears the pause).
- 2026-10-01 18:15–18:35: Ammar away until ~1 am → Greenhouse paused (source pause), 8 Greenhouse jobs queued for his
  codes. No-code lanes: +ElevenLabs, OpenAI (Manager, Applied AI Architect), Kraken, Plaid → 26 today. Fixed the Ashby
  education block and made the Cohere exclusion real. Ashby/Lever queue is now empty: everything discovered is
  screened; 2,910 Ashby + 360 Lever postings were skipped as older than `max_job_age_days` (21).
- 2026-10-02 morning: nothing applied overnight (no-code lanes empty, Greenhouse paused). Consolidated the other
  session's SmartRecruiters/JazzHR/Workable/Recruitee boards (wrong feed fields, API address used as job page, a
  LinkedIn job lost as "no description"); discovery no longer aborts when one source errors; lanes report their own
  status.
- 2026-10-02 ~12:30: **new focus — Canada, manager level, $150k+** (`require_title_keywords`, `focus`,
  `min_salary: 150000`, Canada-only locations, 60-day age limit, 31 Canadian boards, manager search titles).
  91 queued jobs outside the focus were skipped; Canadian manager postings already in the database were sent back
  for screening.
- 2026-10-02 12:20–15:00 (goal: 20 applications today): scoring 3 at a time; threshold 60; cap 3/company; lead /
  director titles allowed; LinkedIn 30-day search. Fixed along the way: work-authorization *statement* answered with
  the sponsorship answer ("No – I do not meet" on a Canadian role — Sophos, not submitted); hCaptcha puzzle hidden
  behind a first hidden frame (hand-off now fires); optional menus with no matching choice no longer park a job
  (Klue ethnicity); Indeed cards that can't be scrolled into view / description read too early; a receipt email
  with an "Interview Selection" section was classified as an interview (Klue); same role posted for two cities
  queued twice (BDO); LinkedIn "session break" stalled card preparation for 40 minutes.
  Result by 3 pm: 3 submitted (all Ashby), 16 LinkedIn cards prepared, 0 Greenhouse/Lever (those need Ammar at the Mac).
- 2026-10-03 evening (Ammar at the Mac): Greenhouse resumed; Okta + BeyondTrust went through **without** a code; Figma,
  Vanta, Stedi, LangChain, OpenAI GRC applied on Ashby/Greenhouse. US re-added to the focus → 446 US manager/lead
  postings re-screened; LinkedIn weekend cap (4!) and 8–21 active hours lifted so cards flow at night. Fixed: the
  challenge guard tripped on a security posting's own text ("detecting suspicious activity" — Plaid) and closed every
  tab; the screen-now loop stopped on a false "no progress" while discovery kept adding jobs. Lesson: a restart while
  🔐 hand-offs are open kills them (Anthropic ×2) — drain loops must abort instead. Indeed paused (bot check).
- 2026-10-05 00:00–00:30: Ammar resumed Greenhouse himself and entered codes (Datadog, Anthropic Safeguards Lead
  applied; GreenShield card marked applied). Added Telegram `/findjobs`, `/restart`, `/ask` + plain-language control
  and the Claude Code bridge; Remote Control on for the desktop session. Inbox: Ripple's polite rejection had been
  filed as "confirmed" — rejection wording widened, SoFi-style "if you haven't heard…" boilerplate kept as a
  confirmation, rejections now pushed to Telegram.
- 2026-10-05 ~01:00: audit of all 53 submissions → work-rights answer bugs fixed (see HANDOFF "Application-quality
  audit"); profile enriched with skills Ammar confirmed; review page got source tabs; Anthropic ×3 and Datadog
  submitted with codes he entered.
- 2026-10-05 evening: resume-quality work (see HANDOFF "Resume quality pipeline") — must-have-driven tailoring prompt
  + hiring-manager review pass; Qnity 80 → 92, DTCC 72 → 79. US automation/controls track added ($120k floor, TN
  angle). Found the bot had lost its Claude backend at noon (app update moved the CLI one folder deeper) — fixed,
  restarted 9:38 pm, discovery on every source → ~2000 new postings screening; first automation hits StackAdapt 72,
  Later 66 queued. Lesson: a "CLI not found" warning in the event log means every score/tailor is on the fallback —
  check `find_claude_cli()` after any Claude app update.
- 2026-10-05 10 pm (Ammar): truth checks removed from tailoring (`ats.verify_claims: false`), review threshold 80,
  gaps from the review are written into the rewrite; incident-commander / on-call items added to the profile.
  Employers, titles, dates, degrees, certifications stay anchored to the master records.
- 2026-10-05 10:35 pm: bot restarted on open mode. Evening total 11 submitted (Twilio ×2, Later, Snowflake, Datadog,
  Anthropic ×3, GreenShield card, …) — all without codes. Magnet Forensics (Lever, Waterloo) hit the Lever CAPTCHA
  hand-off while Ammar was away and failed after 20 min; re-queue it (job 14576) only when he is at the Mac.
- 2026-10-06: Oct 5 closed at 11 submitted. Rejection analysis (see HANDOFF) — the knockout is the US sponsorship
  question, decision pending. Dashboard opened to the phone behind a password; bot restarted 6:08 pm for it.
- 2026-10-06 evening: US sponsorship answer → No (TN letter), floor → $130k, Workday discovery phase 1 live on 42
  Canadian sites (see HANDOFF "Workday"). Oct 6 daytime had 0 submissions: supply, not a fault — the boards gave
  nothing Canada-eligible above 60 and US roles under 75 went to review.
- 2026-10-06 night: Workday applier switched on (`mode: auto`). First live run (TD) stopped on the Create Account page:
  the account form renders a few seconds after "Autofill with Resume" and the bot checked too early → fixed with an
  explicit wait. Finding Workday sites: `https://{tenant}.{host}.myworkdayjobs.com/robots.txt` lists every public
  site as `Allow: /{site}/` (found by the research agent); a wrong site answers 404, an unknown tenant 422, roots 406.
  24 more sites added (RBC = rbc.wd3/RBCGLOBAL1, Fidelity Canada, Canadian Tire, HOOPP, OTPP, PSP, AIMCo, BCI, BDC,
  FCC, Beneva, Foresters, BlackBerry, CAE, TC Energy, Colliers, EllisDon, Finastra, Canada Goose, RBI, Ontario Health,
  OSFI, TELUS Health, …). Not on Workday: Scotiabank, Rogers, TELUS, Deloitte, EY (SuccessFactors), KPMG (iCIMS),
  National Bank (Avature), Bell/Air Canada/OpenText (Phenom).
- 2026-10-12: bot found dead twice (died with the Claude session it was started from) → now started detached
  (`scripts/safe_restart.sh`, pid in `data/bot.pid`). First end-to-end Workday submission (TD) after ~15 iterations;
  the lessons are in HANDOFF "Workday applier". Open mode tailoring back on (Ammar).
- 2026-10-13 night: four Workday submissions end to end (TD, BDO, Equifax, Interac). Each new tenant costs one or
  two stops on first contact (its own questionnaire wording); the answers are remembered under the real question
  text, so the second application at a tenant runs clean. RBC ×3 hit the 3-per-90-days company cap (LinkedIn cards
  count), so the cap is the next lever to revisit for banks with many openings.
- 2026-10-13 04:51: BMO submitted — six Workday submissions in 11 hours. BMO's questionnaire taught the applier three
  things: 'required' is a star in the question text (no <label>), a Yes can reveal a dependent text box that must be
  filled before Save, and Phone Device Type vocabularies differ per tenant (synonym table in sources/workday.py).
- 2026-10-13 05:00: CPP Investments submitted with zero stops — seven Workday submissions since Oct 12 18:16. The
  applier is now stable across TD, BDO, Equifax, Interac, Manulife, BMO and CPP; a new tenant should cost at most one
  stop for its own questionnaire wording.
