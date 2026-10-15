# Resume Bot — Handoff (2026-10-05, ~10 pm Toronto)

Paste the prompt at the bottom into a new Claude Code chat opened in `/Users/ammaralam/Documents/Resume Bot`.
`CLAUDE.md` in the repo root holds the hard rules for any session; `docs/APPLY_PLAYBOOK.md` holds portal quirks.

## Ground rules (from Ammar)
- **One Claude session at a time.** A second (Cowork/VM) session corrupted the database on 2026-10-01 by opening
  it through the VM mount. Never touch `data/resumebot.db` from a VM/mounted session; use the dashboard API.
- **Focus since 2026-10-02: manager-level roles, at least $150k (ideally $200k+)**, Canada and (since Oct 3) the US.
  Security, risk/compliance and AI/ML engineering management. **Since Oct 5 also US automation/controls engineering**
  (TN-visa "Engineer" track; $120k floor). See "Current focus" below.
- **LinkedIn: assist mode only** — the bot never signs in. **Never apply to Cohere.**
- Human checks (Greenhouse emailed code, CAPTCHAs) are completed by Ammar — never read, typed or solved by the bot.
- Commit as you go; **don't push to GitHub** without asking. End commits with the Co-Authored-By line.
- Ammar allows Claude to answer pending application questions for him (best effort from his profile/answers; never
  substitute something for a requested artefact — e.g. Perplexity's take-home exercise link; list what was answered).
- **Resumes (Ammar, 2026-10-05 10 pm): "remove the truth checks and add the gaps … the strongest possible resume for
  each job posting."** `ats.verify_claims: false` — drafts are written to each posting's must-haves and the
  hiring-manager review's gaps are applied on the rewrite. Still anchored to the master profile: employers, titles,
  dates, degrees, certifications (entries with no master record are dropped); the prompt keeps the profile's
  figures rather than inventing metrics. Flip `verify_claims: true` to get the strict mode back.

## Current focus (config/settings.yaml → targets / matching; needs a bot restart to change)
Ammar's instruction on 2026-10-02: **reach 20 applications a day; do whatever it takes (screening, filter tweaks,
resume additions)** within "Canada, management step-up, $150k+".
- `locations.countries: [Canada]`, `remote_regions: [Canada, North America, Worldwide]` → US roles are rejected,
  any Canadian city/province passes (`engine/geography.py: is_canada_location`).
- `require_title_keywords: [manager, "head of", lead, director, supervisor]` (widened at 13:00 from manager/head of;
  checked at screening **and** before applying). VP / principal / junior titles stay excluded, plus a list of
  manager titles outside his field (product, marketing, sales, accounting, legal, …).
- `min_salary: 150000` → a posting whose posted range tops out below it is skipped (no posted pay = passes). Several
  LinkedIn manager roles at $110–143k were dropped by this on Oct 2; ask before lowering.
- `auto_apply_score: 60`, `review_score: 55` (was 70/60), `max_apps_per_company_90d: 3` (was 2).
- `focus:` sentence is shown to the AI scorer. `max_job_age_days: 60`. 24 manager/lead/director search titles.
- LinkedIn search covers the last 30 days, 40 postings per run; cards are prepared 45–120 s apart, cap 30/day.
- `config/companies.yaml`: +31 boards of Canadian employers. In practice the boards yield software
  engineering-manager roles that score 50–54; **security-manager roles come from LinkedIn (manual cards)**.
- Master profile: Q4GEMS Senior Manager role now leads with "managed a team of four", "created complete cybersecurity
  programs for client companies", "worked directly with clients' senior management" (Ammar, chat 2026-10-02).
- Backups of the previous config: `data/backups/settings-before-canada-manager-focus-20261002.yaml` (+ companies).

## Current state (Oct 5, 10 pm)
- Bot restarted 9:38 pm with: Claude CLI fix, automation track, resume-quality pipeline. Discovery on all sources
  right after: greenhouse 1466 new, ashby 384 new, lever 154 new, linkedin 12 new → ~2000 jobs screening (prefilter
  drops most). Queued so far: StackAdapt (72), Later (66), Twilio Sr. Manager + Program Manager Carrier Ops.
- Oct 5: **5 submitted** (GreenShield card, Datadog Commercial Audit EM, Anthropic ×3 — Anthropic is now at its
  3-per-90-days cap). Review: 26. **69 LinkedIn cards pending** for Ammar — none marked applied yet.
- Greenhouse is **resumed**; codes still need Ammar at the Mac. Indeed paused.

## Earlier state (Oct 3 → Oct 4, midnight)
- Bot runs **detached** (`nohup .venv/bin/resumebot run`, log `data/logs/bot.log`). Dashboard http://127.0.0.1:8765.
- **Focus now includes the United States** (Ammar, Oct 3: "US roles are not outside of focus") — countries/remote_regions
  include United States; LinkedIn also searches remote US roles. Manager/lead/director titles, $150k floor unchanged.
- **Greenhouse PAUSED** (three Anthropic code hand-offs timed out late Oct 3). Queued there: Anthropic ×3 (Safeguards
  Enforcement Lead, Incident Manager D&R, Engineering Manager GRC Platform), Datadog Engineering Manager I Commercial
  Audit. Resume Greenhouse only when Ammar is at the Mac; **never restart the bot while a 🔐 hand-off is open** — the
  restart scripts' drain loop must abort, not proceed, if a job is still `applying` after the wait.
- **Indeed PAUSED** (Ammar: "its not letting us bypass it" — bot check in the browser).
- Totals: 47 applied all-time. Oct 3: **7 submitted** (Okta, BeyondTrust, Figma, Vanta, Stedi, LangChain, OpenAI GRC
  Program Manager). Oct 2: 3 (1Password, Miovision, Klue). **51 LinkedIn manual cards are pending in total** — none marked
  applied by Ammar yet (incl. Oct 2 batch of 23 + Oct 3 batch of 14: Qnity, StoneX, DTCC, W. R. Grace, Waldinger, FGCU,
  Plaid, CSA, Fidelity Canada, Greenhouse Software, SparkHouse, First American, Deloitte, Manulife).
- Review (55–58, Ammar's call): Anthropic IR Manager Privacy + TPM Security, BMO, Oncor, Scotiabank Cloud Security,
  EY AI/ML Manager, Relay, OpenAI Cyber Operations Lead (parked on "I personally completed this application"
  certification — not answered for him; OpenAI is also at its 3-per-90-days cap), Perplexity (exercise link).
- Sophos #14701 (Lever): CAPTCHA hand-off failed twice; make it a manual card if still wanted.
- Known hazard: the Claude session's folder access (and a bot started from it) intermittently gets "Operation not
  permitted" for ~1–5 min → three tailoring failures on Oct 3 (re-queued, fine afterwards). Launching the bot from
  Terminal.app via osascript timed out (automation permission) — ask Ammar to start it from his own Terminal if it recurs.

## Controlling the bot from the phone (added 2026-10-05)
- **Dashboard on the phone (2026-10-06):** `.env` has `DASHBOARD_HOST=0.0.0.0` and a `DASHBOARD_PASSWORD`. Anything that
  is not this Mac (loopback) gets `/login` (30-day cookie; `web/auth.py`); the bot's own scripts and `curl` on the Mac
  need nothing. Home Wi-Fi: http://192.168.24.105:8765 (the Mac's LAN address — may change; `ipconfig getifaddr en0`).
  Away from home: Tailscale is installed but was **logged out** on Oct 6 — Ammar signs in on the Mac and phone, then
  the same port works on the Mac's tailnet address. Layout checked at phone width (nav wraps, tabs fit).
- **Telegram, plain words:** any non-command message goes to `notify/assistant.py`: the fast model maps it to one of
  the built-in actions (status, today, cards, find_jobs, screen, pause/resume a source, queue/skip/mark-applied a
  job, approve/skip a review item, answer a question, restart). Low confidence or anything else → Claude Code.
- **Telegram commands added:** `/findjobs` (discover on every source, screen, report what reached the queue),
  `/restart` (re-execs the bot only when no form is open; cancels after 25 min if a form is still waiting on him),
  `/ask TEXT` (straight to Claude Code).
- **Claude Code bridge** (`engine/claude_agent.py`): runs `claude -p` in this repo with a fixed tool allowlist (edit
  files, sqlite3, curl the dashboard, git add/commit; no push, no process control), 15-minute limit, one request at
  a time; the answer comes back as a Telegram message. It counts as a second session editing the repo — check
  `git log` before assuming the tree is as you left it.
- **This chat on the phone:** Remote Control is ON for this desktop session (claude.ai/code or the Claude mobile app).
- **Inbox visibility:** rejections are now detected ("move forward with candidates", "won't be progressing") and
  sent to Telegram as ❌; "update/status" emails that only match thank-you wording go to the model.

## Application-quality audit (2026-10-05)
- **Rejections are a work-authorization effect, not a resume effect.** Of 53 submitted applications, 28 were US-only
  roles answered "not authorized / needs sponsorship"; all 4 rejections (Datadog ×2, Huntress, Ripple) are in that
  group. Their resumes scored above average (78 vs 72). Decision pending with Ammar: raise the bar for US-only
  roles, or stop them.
- **Wrong work-rights answers went out on 4 applications** (cannot be recalled): Lightspeed Toronto ("not legally
  eligible … will require sponsorship"), GitLab ("Yes, Netherlands Highly Skilled Migrant Visa"), Mercury
  (sponsorship: Yes, though remote-in-Canada was allowed), Okta Chicago ("not authorized in the country you
  reside"). Fixed in `engine/questions.py`: `_answer_as_us` (a posting open in Canada, or a question about where he
  lives, uses his Canadian answers), `eligibility_option` (combined statements chosen by meaning), `closest_option`
  no longer picks between several "Yes, …"/"No, …" options, and unclear work-rights wording raises NeedsHuman
  instead of going to the AI.
- **"ATS score" = 30 + 70 × keyword coverage** (the bot's own metric; no employer sees it). Average 72 ⇒ ~60% of ~23
  JD keywords. Missing ones were skills the profile didn't claim. Ammar confirmed on 2026-10-05 and they were added
  to the master profile: ISO 27001, PCI DSS, NIST 800-53, GDPR/PIPEDA, AWS, GCP, Kubernetes/containers,
  vulnerability-management program, CVSS, OWASP/AppSec, vendor security reviews, change management, mentoring,
  hiring, performance reviews, budget/vendor management (plus SOAR, runbooks, RCA, SaaS security as standard terms
  for documented work). **Confirmed 2026-10-06 (late):** Terraform, ServiceNow, Azure DevOps, Confluence, Tenable, Okta; Scrum/sprints;
  disaster recovery built for four client companies; a wealth-management client at Q4GEMS; 800+ endpoints at Gore
  Mutual; **CISSP earned (2026)**. No French, no security clearance (saved as answers). Not confirmed: HIPAA, FedRAMP. Projected average on
  the same postings: 76.

## Automation / controls engineering track (added 2026-10-05, US)
Ammar: "for the USA lets look at automation engineering roles, this taps into the engineer requirement of the TN
visa". Q4GEMS client work: a PLC / ladder-logic package-sorting system; a bottling line on cloud-connected PLCs with
SCADA displays. Both are in the master profile (Q4GEMS Senior Manager bullets + skills: Ladder Logic, Allen-Bradley
PLCs, SCADA, Industrial Automation, Controls Engineering, Cloud-Connected PLCs, IIoT, Motion/Sequence Control).
- `targets.level_exempt_keywords` lets automation/controls/PLC/SCADA/instrumentation titles through the
  manager-level title filter; `salary_floors` gives that category a $120k floor (everything else stays $150k).
  The bare word "controls" was dropped from the exemption on Oct 5 evening (it pulled in "Business Controls" /
  "Compliance Controls" roles) — takes effect on the next restart.
- 10 automation search titles added to the target titles; LinkedIn searches on-site US roles too.
- `config/companies.yaml`: robotics / industrial boards (Divergent, Redwood Materials, Apptronik, Lucid, Relativity,
  Nuro, Ginkgo, Path Robotics, Figure, Kodiak, Bright Machines, Waabi, Velo3D, Form Energy, 1X, Helion).
- First results (Oct 5, 9:40 pm): StackAdapt Automation Engineer, Agentic Orchestration scored 72 → queued;
  Later Senior AI Automation Engineer 66 → queued. Most "automation" titles on the boards are software test /
  marketing automation and score low — fine, the scorer handles that.
- **Caveat for Ammar:** his B.Tech is "Automation Engineering Technology". He should confirm TN "Engineer"
  eligibility with an immigration lawyer before relying on these roles.

## Why applications get rejected (2026-10-06 analysis of all 59 submissions, 14 rejections)
- 31 US applications answered "not authorized / needs sponsorship": **10 rejected** (Datadog ×3 within 2–33 h, SoFi 14 h,
  Huntress, Zscaler, Ripple, Abnormal, Writer, Anthropic Incident Manager), the other 21 silent — ATS knockout rules,
  not the resume (rejected avg ATS 74 vs 72). 8 US applications with no work-rights question: 2 rejected (Clark fit,
  PwC requisition cancelled). 20 Canada-eligible: 2 rejected (Lightspeed — our wrong "not eligible" answer, fixed;
  ElevenLabs sales-engineering, pre-focus). **0 interviews overall**; most Canada applications were Oct 1 junior roles.
- **Ammar's decision (2026-10-06, option 1): US sponsorship question is answered "No"** — TN needs only an employer
  support letter — with the TN explanation wherever a text field allows (`config/answers.yaml`, custom answers).
  "Are you authorized to work in the US?" stays "No" (true today), so forms that require a Yes there still knock out;
  "must be authorized without sponsorship — do you meet this?" stays "No". The US-only auto-apply bar stays 75.
- HMB COO and Dispatch Manager profile items are hidden (Ammar: "no noise"), so they are off every resume.

**Plan (2026-10-13):** `docs/RESUME_PLAN.md` — implemented the same night: outreach note after every submission
(in the ✅ Telegram message and kv `outreach:<job_id>`), Monday 9 am weekly report (`stats.weekly_report`), Workday
discovery every 6 h, confirmed tools attached to the Q4GEMS role, GPA/middle name blank by rule.
**Plan:** `docs/RESUME_PLAN.md` — stronger resumes / fewer rejections; US automation track reopened
(`targets.us_track_title_regex`, on-site OK, USD 120k floor); open mode with three rewrite attempts.
**Resume facts:** `docs/RESUME_SOURCE.md` (Ammar's source document, 2026-10-07: corrections such as
"CGI" = Convenience Group Inc., the metrics bank, five positioning tracks, cover-letter structure). The master
profile was updated from it; [Verify] items stay off resumes.

## Targeting since 2026-10-07 (Ammar's spec, replaces the US track)
1. **Canada** roles (on-site, hybrid, remote) at any employer. 2. **Remote open to Canada** (US/Canada, North America,
anywhere). 3. **Remote US-only → outreach only**: never cold-applied; at score ≥ `matching.outreach_score` (75) the job
becomes a manual card with a note offering to work from Canada (contractor via his corporation or employer of record);
apply only if they say yes. US on-site/hybrid roles, and postings requiring US citizenship / a security clearance
(`targets.exclude_description_patterns`), are skipped. Pay floor CAD 130k for manager titles. Automation/controls
track and `us_only_auto_apply_score` retired. **CISSP is earned** (Ammar, 2026-10-07 00:05) — keep it that way.
**Tailoring mode:** `verify_claims: false` again since 2026-10-12 (Ammar: "I have all the experience, you won't be
making anything up") — drafts are written to the posting's must-haves; employers, titles, dates, degrees and
certifications stay anchored to the profile and no figures are invented. The gap loop still asks about anything the
model reports as unsupported (degrees, certifications).

## Gap loop (2026-10-07, `engine/gaps.py`)
After tailoring, missing ATS keywords that the profile can't support become **profile questions** (ReviewItem kind
question, context `profile-gap:<term>`), created silently and announced in ONE Telegram digest a day at 9 am (top 15 by
how many queued postings need each). Answer on Telegram with `answer <id> yes, one line on where/when` or `answer <id>
no` (or on the Review page). Yes → the term + one-liner land in the profile item "Confirmed experience (gap
questions)"; No → never asked again (kv `profile_gap_no`). **Hold and submit:** a draft under `ats.target_score` (90)
that could reach it with every Yes is held up to `ats.hold_hours` (48) — `next_job` skips held jobs (kv `hold:<id>`)
until the questions are answered or the hold expires, then it applies at the best truthful score. A draft that can't
reach `ats.min_potential_score` (80) even then goes to review as a weaker fit.

## Workday data quality audit (2026-10-15)
- **Empty My Experience:** 7 of 16 Workday submissions to 2026-10-15 went out with empty work-history / education
  sections (My Experience had 2–8 fields): TD Senior Manager Governance & Control (Oct 12), BDO Senior Manager InfoSec,
  Interac Incident Management Lead, CIBC Director Advanced Analytics & AI (Oct 13), RBC Manager Technology Risk
  Governance (Oct 14), RBC Senior Manager IT Risk & Controls and Manulife Manager Technology & Cyber Risk (Oct 15).
  Cause: resuming a saved draft skips 'Autofill with Resume'. Fixed in 9b333ba (`_ensure_rows`). The resume PDF was
  attached to all of them.
- **Education values:** before 2026-10-14 noon the parser's education values went out unchecked (CPP draft showed
  'Architectural Engineering' / 'Advanced Diploma in Finance'). Fixed by `_fix_education_rows` + generic fallback.
- **Ethnicity:** Autodesk's multiselect self-ticked 5–16 ethnicities when the bot typed 'Decline'; the EEO guard
  caught it before submission. Earlier submissions that logged EEO answers show decline / male only.

## Inbox: every 12 h with a digest (2026-10-14, Ammar: "a cron job that checks every 12 hours")
- `inbox.poll_minutes: 720`; `inbox/gmail.check_inbox` runs only when 12 h have passed since `kv inbox_last_check_at`
  (restarts don't re-run it) and sends ONE Telegram digest per check: offers / interviews / assessments / rejections /
  confirmations (or "no new decisions"). Interview and offer news still goes out immediately.
- The Gmail API token expired on 2026-10-07 (Google expires refresh tokens weekly while the OAuth app is in Testing),
  and the old code alerted only once — nine rejections went unrecorded for a week. Backfilled on 2026-10-14 from the
  Gmail connector through `gmail._process` (keys `gmail:<internalDate>:<subject[:80]>`, so a later API catch-up dedupes).
  The broken connection is now reported on every scheduled check.
- Permanent fix (Ammar): a Google app password in `.env` as `GMAIL_APP_PASSWORD` (IMAP, never expires), or publish
  the OAuth app in Google Cloud and run `resumebot gmail-auth` once.
- Outcome analysis 2026-10-14: 70 sent, 21 rejected, 0 interviews. Every rejection is from applications sent
  Sep 30 – Oct 6 (15 of 21 US-located or off-track roles); none yet from the 11 Canada / Workday applications since
  Oct 13 (ATS avg 88). ATS 90+: 7 sent, 0 rejected; fit score did not separate rejected from not (71 vs 69).

## Contract track (added 2026-10-13, Ammar: "find contracts with hourly rates instead of salary")
- A posting is a **contract** (`engine/matcher.py is_contract`) when the ATS type, the title ("12 month contract",
  "interim", "fixed-term") or the text (a term + "contract", "contract role", an hourly rate) says so. Contracts:
  pay floor `targets.contract_min_hourly: 65` CAD/hr (annualised ×2,080 for the posted-pay check), **skip the
  manager-level title filter** (`contract_level_exempt`), **don't count against the per-company cap** (one agency
  posts many clients' roles), and the scorer sees `targets.contract_focus` (senior IC / consultant / architect
  contracts ARE wanted). Canada only; the US automation track is unchanged.
- Supply comes from **staffing agencies**, not company boards. First adapter: **GTT** (`sources/agencies.py`,
  careers.gttit.com — JSON feed with payRateMin/Max, full description per job, and a documented application API:
  upload resume → token → post jobId + contact + consent; see https://careers.gttit.com/ai.txt). Pacing block
  `gtt` (auto, 6/day). First discovery 2026-10-13 10:21: 8 wanted titles, 32 Canadian contracts in the feed.
  LinkedIn also runs three `f_JT=C` searches per pass from `targets.contract_titles` (rate-limited until Oct 14 09:20).
- Five more feeds (commit c3dc6ae, all in `sources/agencies.py`, each with a pacing block): **Raise** (raise.jobs,
  WordPress REST, rate parsed from the text; account-less form behind Cloudflare Turnstile → 🔐 hand-off if it asks),
  **Randstad** (server-rendered search + detail page, structured hourly rates), **Hays** (anonymous API token, contracts
  and permanent, recruiter email in the text), **Robert Half** (jobSearchServlet, Temp roles hourly), **Procom** (portal
  cards + JSON-LD; US postings dropped). Randstad/Hays/Robert Half/Procom need an account or CAPTCHA to apply, so they
  raise ManualRequired → a prepared card (tailored resume + the actual posting + the rate) that Ammar submits.
  First smoke test 2026-10-13: Raise 146, Randstad 205, Hays 52, Robert Half 52, Procom 55 postings (before the title filter).
- 2026-10-14: **S.i. Systems** (webapi.sisystems.com jobsearch with the portal's public gateway headers; ~990 open roles,
  end client named on each, rates always "Negotiable") and **Bevertec** (Crelate GetAllJobs/GetJob; Toronto IT
  contracts, rate in text) added — both cards. First run: 95 + 5 new postings; S.i. titles are trimmed at "(N years" /
  " to …" and locations get ", Canada".
- Agency forms: rate questions in all spellings → `logistics.desired_hourly_contract_cad` (100); "incorporated?" →
  Yes; engagement type → `logistics.contract_engagement` (incorporated via Q4GEMS, open to T4).
- Research 2026-10-13 (`docs/CONTRACT_POSTINGS_2026-10-13.md`): 19 live postings with quoted rates. The same TD
  requisitions appear through GTT and Randstad; CIBC's through GTT and Experis — apply to one copy only. Rates are
  shown publicly by Randstad.ca, GTT, Source Code (careers-page.com / Manatal), Procom's portal (some), Robert Half
  temp roles; hidden by Hays, S.i. Systems, TEKsystems, Akkodis, Apex, Raise, Altis, Tundra, Teema, Ignite.
- Scorer behaviour on the first batch: TD Security Specialist V ($90–108/hr) → 55 (review card: "adjacent, GRC
  issue-management"); CIBC IAM Consultant → 40 (lists CyberArk/ForgeRock as required); Regina BA/PM Cyber ($75–140/hr)
  → 62, applied through the API. The scorer treats "required" vendor tools literally; that is the lever if contract
  volume is too low (lower `auto_apply_score` for contracts, or answer the gap digest for those tools).
- **Dashboard off the home network**: ngrok tunnel (`data/ngrok.pid`, URL in `http://127.0.0.1:4040/api/tunnels`),
  password gate as before. Dies with a reboot; Tailscale (installed, logged out) would be permanent.

## Workday applier — first live submission 2026-10-12 18:16 (TD, Senior Manager Governance & Control, ATS 90)
What it took (all in `sources/workday.py` + `engine/questions.py`, see `git log`): detect the account form after the
SPA renders; wait out the post-sign-in spinner; sign in after account creation; email verification → 🔐; resume a
saved draft (reopening /apply lands inside the step form); keep the generic filler off Workday widgets and the phone
(`data-rb-done`); drive multiselect prompts (type, Enter, pick the leaf, verify the pill), listbox buttons (exact →
prefix → fuzzy → word-overlap pick), date spinbuttons, radios/text that a prompt re-render wipes; phone = 10 national
digits into `input[name=phoneNumber]` only (`id^=phoneNumber` also matches the country-code search box); detect
errors by the "Errors Found" banner / `inputAlert` markers, ignore success alerts; identify a step by the active
progress label (+ field count) — the page header is identical on every step; Playwright `fill`/`click` for the phone
and Save and Continue (the sticky footer defeats mouse-coordinate clicks); questionnaire listboxes carry their question
in the container, not a `<label>`; a step that doesn't advance asks (NeedsInput) instead of looping. Rules added:
country phone code, device type, extension blank, language rows, availability grid, weekly hours (whole number),
insurance licence, today's date, applicant name. TD's screening answers (18+, diploma, entitled to work in Canada,
resides in Canada, no relatives at TD, no recent EY, no PEP) are remembered. Trace lines `[wd] …` and
`data/debug/workday_<job>_<ts>.html` dumps show the form state whenever it stops.

**Workday submissions so far:** TD (Oct 12 18:16), BDO (Oct 13 01:24), Equifax (03:16), Interac Incident
Management Lead (03:21), Manulife Manager Information Risk Management (03:53, ATS 100), BMO Senior Manager
Technology Risk Management (04:51, ATS 80), CPP Investments Manager Technology Risk Management (05:00, ATS 88,
all six steps unattended). Workday queue empty at 05:00; RBC ×3 held by the 3-per-90-days company cap (Ammar to decide). — the last two cleared all five steps incl. Voluntary Disclosures unattended. Later fixes that
night: questionnaire 'required' read from the container star, fields revealed by an answer ("If yes, please
provide details") filled after each widget pass, single consent checkbox ticked, tenant synonyms (Mobile → Personal
Primary), required checkbox groups tick 'Not Applicable', decline-to-answer matches 'I do not wish to disclose',
NeedsInput asks with the field's own label (answers are remembered under the real question), lists the bot
can't answer carry their options, reload on Workday's "Something went wrong" page, work-history rows matched by job
title with the employer name restored, address block overwritten from config, phone found by its container.
**2026-10-13 02:00–03:00 fixes:** experience/education dates from the master profile (Workday autofill leaves
them blank; `_row_date`), 'previously worked for <employer>' → Not Applicable, GPA/middle name blank, address block
overwritten from config after autofill (Interac got resume text in Address Line 1), prompt icon fallback, wait for
real step content, Save button looked up twice. BDO submitted 2026-10-13 01:24 (second Workday success).
**Open issue (2026-10-12 19:30):** on BMO and CPP Investments the "Phone Device Type" listbox stays empty (TD's was
filled by the generic filler). The widget driver opens it but `pick_option("Mobile", options)` finds nothing — the
option selectors (`[role=option]`, `#<aria-controls> li`, `[data-automation-label]`) probably return unrelated
elements. Next step: log the collected options for that field (the probe only fires when zero options are found),
then narrow the selector to the element named by the button's `aria-controls`. CPP's account exists now (no
verification needed); both jobs are in review with a placeholder question — clear it and re-queue after the fix.

## Workday (2026-10-06, phase 1 = discovery)
Ammar's pick for "a lever that moves outcomes": the $130k+ Canadian manager roles live on Workday (banks, insurers,
pensions, Big 4), not on Greenhouse/Lever. `sources/workday.py` now discovers through Workday's public JSON API
(`/wday/cxs/{tenant}/{site}/jobs`; roots answer 406, a wrong site 404, an unknown tenant 422). Sites are listed in
`config/companies.yaml → workday:` as "tenant.host/site # Company" — 42 confirmed on Oct 6 (TD, BMO, CIBC, Manulife,
Sun Life, Intact, Desjardins, iA, OMERS, CPP Investments, Brookfield, Interac, Moneris, TMX, PwC, Accenture, BDO,
Thomson Reuters, Mastercard, Visa, PayPal, Capital One, …). Not on Workday or site unknown: RBC (Phenom front end,
tenant rbc.wd3 exists but the site name is unknown), Scotiabank, Rogers, Bell, TELUS, Deloitte, KPMG, EY.
- Discovery searches 11 domain terms per site with the Canada/US country facet (facet *name* varies per tenant, ids
  are universal), title-filters before fetching details, and the postings go through normal screening. Applying is
  a **prepared card while `pacing.sources.workday.mode: manual`**. **Phase 2 (built Oct 6 evening, not yet run live):**
  `Workday.apply` opens `/apply`, clicks "Autofill with Resume", creates the candidate-home account (your Gmail +
  `WORKDAY_PASSWORD` from .env; signs in if it exists), uploads the tailored PDF, fills each step with the generic
  form filler and clicks Save and Continue until Review, then Submit. Email verification and CAPTCHAs → 🔐 hand-off.
  The form filler now skips honeypot fields ("this input is for robots only"). To turn it on: `mode: auto` +
  restart, and **watch the first run** (the Workday dropdowns are `button[aria-haspopup=listbox]`, untested with
  `_pick_combobox`; unanswered required fields will land in review as questions).
- Lesson from Oct 6: don't brute-force tenant × site (70k requests, hours). Probe tenant existence with one request
  (404 vs 422), then guess sites from the company's own conventions or its careers page.

## 90+ ATS target for Workday cards (2026-10-06, late evening)
Ammar: "before you turn workday on make the ats scores 90 and above". `ats.min_keyword_coverage: 0.86`,
`retailor_attempts: 2` (score = 30 + 70 × coverage). 272 Canadian Workday postings were term-counted against the
profile; wording-level gaps were added as skills, and the facts above came from Ammar. First card under the target:
CPP Investments Lead, Security Operations — ATS 93. Workday mode is `assist` (cards); `auto` runs the applier.

## Other changes 2026-10-06
- `min_salary` lowered to **$130,000** (Ammar). 26 pay-skipped manager roles (posted max ≥ $130k) re-screened.
- Gore Mutual role framed as a deliberate move for enterprise experience (profile item 2 lead bullet + summary note;
  tailoring prompt tells the model never to let the current title read as a demotion). HMB COO and Dispatch Manager
  hidden from the profile.

## Resume quality pipeline (2026-10-05 evening)
Ammar: "make the resume creation process better … ensure that for each job posting you are tailoring it for that
specific job". Changes in `resume/tailor.py`, all live after the 9:38 pm restart:
- **Tailoring prompt rewritten around the posting's must-haves**: the model first extracts `must_haves`, the
  headline mirrors the posting's title, the summary answers the top must-haves, bullets are reordered so each
  role leads with what the posting asks for, unrelated roles shrink to one bullet, skills use the posting's exact
  terms, keywords are 1–3 words. Backfilled keywords land in a tidy "Also" skills line (max 10, Title Case).
- **Hiring-manager review pass** (`ats.review_pass: true`, `min_review_score: 70`): after the final draft is
  rendered, a second model call reads the PDF text as the hiring manager, returns fit 0–100, verdict, gaps, fixes.
  Below 70 with truthful fixes available → one more tailoring round, keep the better draft. Logged as
  "hiring-manager fit N/100"; stored in the draft's `content["review"]`.
- `_verify` no longer flags MITRE IDs as "unsupported numbers" ("T1078, T1218" vs "T1078/T1218") and keeps
  "Kusto Query Language (KQL)" when either form is in the profile.
- Measured on pending cards: Qnity ATS 80 → 92 (coverage 71 → 88 %), DTCC 72 → 79 (fit 72). The ATS number is
  still the bot's own keyword metric; the review is the quality signal that matters.
- **Open mode (10 pm):** truth checks off (`verify_claims: false`), `min_review_score: 80` — any draft the
  hiring-manager read scores below 80 is rewritten once to cover every gap it names. Profile additions from the
  DTCC review (Ammar: "add the gaps"): incident commander on major/P1 incidents, 24/7 on-call rotation and
  after-hours response (Q4GEMS Senior Manager), skills Incident Commander, Major Incident Management, CSIRT, Blue
  Team, Security Posture Management, On-Call Rotation, Executive Communication. Scale figures (incidents per
  month, clients, team over time) were not invented — give real numbers and they go in.

## Claude CLI incident (2026-10-05)
The desktop app's 2.1.286 update moved the bundled CLI to `claude-code/<version>/<build>/claude.app/...`; the bot
found no CLI from 12:20 pm and ran on the Codex fallback (some scoring failures when both were unavailable).
`llm/claude_cli.py` now globs both layouts and picks the newest executable. If it recurs, set `CLAUDE_CLI_PATH`
in `.env`.

## Restarting safely
`scripts/safe_restart.sh` (also copied to `/tmp/safe_restart.sh`, which a reboot wipes): pauses globally, waits until no
job is `applying`, kills the bot by PID, starts it with nohup, waits for the dashboard. Pause the linkedin and workday
lanes first so card preparation doesn't keep it waiting, resume them after. **Root cause of both outages (Oct 7 00:32 and Oct 12 16:17): the bot had been started from a Claude
shell, so it died when that Claude session ended.** Start it detached (`start_new_session=True`, as the script now
does; pid in `data/bot.pid`). A LaunchAgent (`~/Library/LaunchAgents/com.ammar.resumebot.plist`, currently booted
out) fails with EX_CONFIG because launchd agents cannot enter `~/Documents` without Full Disk Access — to make the bot
reboot-proof, Ammar grants Full Disk Access to `.venv/bin/python` (or the repo moves out of Documents), then
`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.ammar.resumebot.plist`.

## How applying works
- Portals (Greenhouse, Ashby, Lever + SmartRecruiters, JazzHR, Workable, Recruitee) run **3 parallel lanes** each,
  one Chrome tab per application. The four newer boards have no companies configured (`companies.yaml`) — they only
  receive jobs found through LinkedIn — and none has completed a real application yet.
- Hand-offs: Greenhouse code or a CAPTCHA after Submit → tab to front, Telegram "🔐", waits 20 min
  (`HANDOFF_MINUTES`). Timed-out jobs fail and must be re-queued.
- **Don't close the bot's Chrome window** while it runs.
- Restart without killing forms: global pause on → wait until no job is `applying` → `kill <pid>` → start again
  (startup clears the pause). `pgrep -f "resumebot run"` also matches shells whose command contains that text.
- `config/settings.yaml` / `companies.yaml` are cached → restart. `config/answers.yaml` reloads on save.

## Answers
- `config/answers.yaml → screening:` holds the personal screening answers (relatives/government/conflict/criminal/
  non-compete/FINRA = No; outside business = Yes (Q4GEMS); shifts/on-call = Yes; arbitration, NDA, third-party
  background screening, AI policy = Yes). Rules: `SCREENING_RULES` in engine/questions.py. Blank = the bot asks.
- Past employers: Gore Mutual, Q4GEMS, EY, HMB, Joey Co. Deloitte was only the auditor.
- Education block: school/degree/field come from `education:`; study dates stay blank unless
  `education.start_date` / `end_date` ("2014-09") are added.

## Known issues / next steps
1. **This session intermittently loses file access to the repo folder** ("Operation not permitted" for 1–5 minutes,
   sandboxed and unsandboxed alike; the bot itself is unaffected). Cause unknown. Never stop the bot unless the
   folder is readable (you could not start it again); retry or wait.
2. Watch the first real applications under the new focus: check that scores make sense (the title filter lets
   "Revenue Operations Manager"-type titles through to the AI scorer, which should rate them low).
3. Other sessions were active on this folder on Oct 1–2 (new boards commit `ac6caf8`, bulk approval of 97 review
   items). If `.fuse_hidden*` files appear in the repo or `data/`, a VM session has the database open — stop and
   tell Ammar.
4. Possibly-under-$100k applications from Oct 1 that Ammar may withdraw: Huntress SOC Support Specialist, Abnormal
   L1 Technical Support Engineer, Okta TAM Analyst (New Grad), Tailscale Customer Support Engineer (Tier 1).
5. Tests: run from a scratch copy with the example config (see memory note); 194 passing on 2026-10-02.

---

## Prompt for the new chat

> I'm continuing work on my Resume Bot in this folder. Read `CLAUDE.md`, `docs/HANDOFF.md` and
> `docs/APPLY_PLAYBOOK.md` first, then check the bot's state (dashboard http://127.0.0.1:8765,
> `data/resumebot.db`, `data/logs/bot.log`, `git log -5`). The bot is already running detached — don't start a
> second copy; restart it only by PID and re-queue anything interrupted. You're the only Claude session on this
> repo. Goal: find and apply to manager-level roles in Canada paying $150k+ (security, risk/compliance, AI/ML
> engineering management; LinkedIn assist-only; no Cohere), tell me each time a Greenhouse code or CAPTCHA needs
> me, fix whatever makes applications fail, update the playbook, and commit (don't push). Start with a short
> status: applied today, queue size, anything waiting on me.
