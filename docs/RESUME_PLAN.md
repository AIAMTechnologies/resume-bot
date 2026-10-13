# Plan: stronger resumes, fewer rejections (2026-10-13)

Ammar's brief: "we need stronger resumes so we get less rejections … open up the US to jobs that accept my automation
engineering experience … I have all the experience the job applications are asking for, same with cyber."

## 1. What the data says (59 applications, 19 rejections, 0 interviews as of Oct 12)
- 13 rejections were the US work-authorization knockout, all sent before the Oct 7 targeting change.
- 3 were administrative (our wrong answer at Lightspeed, PwC requisition cancelled, Zscaler role filled).
- 3 were fit: Canada-eligible roles scored 62–66, individual-contributor or off-track (sales engineering, product
  security, staff engineer). Keyword scores did not predict any of it: rejected ATS avg 74 vs 72.
- The management-track Canada applications are silent, not rejected; most are under two weeks old.
Conclusion: rejections come from eligibility and role fit first, resume wording second. Both levers are pulled below.

## 2. Targeting (done 2026-10-13)
- Canada roles at any employer; remote roles open to Canada; remote US-only cyber roles → outreach card only.
- **US automation / controls engineering reopened** (`targets.us_track_title_regex`): titles matching
  automation / controls engineer / control systems / PLC / SCADA / instrumentation / mechatronics / commissioning may
  be US-located, on-site included (TN "Engineer" track), level filter exempt, pay floor USD 120k. Forms answer
  sponsorship "No" with the TN explanation; "authorized to work in the US today" stays "No".
- US clearance / citizenship postings skipped. Company cap 3 per 90 days. Canada auto-apply bar 60, review 55.

## 3. Resume engine (done, except where marked)
- **Open mode** (`verify_claims: false`): every draft is written to the posting's must-haves in the posting's own
  words. Ammar's standing instruction: he has the experience the postings ask for, in cyber and automation; the
  tailor may state it without asking. Still anchored to the profile and never invented: employers, titles, dates,
  degrees, certifications, languages, and specific figures.
- **Target ATS 90** (`min_keyword_coverage 0.86`), **three rewrite attempts**, and the rewrite instruction in open
  mode now says: use every missing keyword, exact wording, in Skills and a bullet under the fitting role.
- **Hiring-manager review pass** (`min_review_score 80`): a second model reads the rendered PDF as the hiring
  manager and the draft is rewritten once to close the gaps it names.
- **Positioning tracks A–E** (profile item "Positioning tracks"): headline mirrors the posting's title; the summary's
  last sentence is adjusted to the job.
- **Gap loop** (no holds): keywords the model still reports as unsupported become questions in the 9 am Telegram
  digest; each Yes lands in the profile and lifts every later resume. Expect these to be certifications, languages
  and niche vendor tools (UiPath, Vertex AI) — answer only what is true.
- TODO this week: two-page cap is deterministic; add a one-page variant for roles that ask for it. Add the
  metrics-bank figures to the summary sentence when the posting asks for scale.

## 4. Profile (ongoing)
- Source of truth: dashboard → Master profile (`profileitem`). `docs/RESUME_SOURCE.md` has the corrections
  (Convenience Group Inc., not CGI Inc.), the metrics bank and the "still needed" list.
- Answer the daily digest; it is the fastest way to raise scores without touching code.
- Attach the confirmed tools (ServiceNow, Terraform, Azure DevOps, Confluence, Tenable, Okta) to the employer where
  each was used, so they can appear in bullets, not only in Skills.

## 5. Beyond the resume (what actually moves interview rate)
- **Send the prepared cards**: the Canadian manager roles the bot can't submit (LinkedIn Easy Apply, Workday cards)
  are the best-matched roles found; they are worth more than any wording change.
- **Outreach note per application** (built for LinkedIn and US-only remote; extend to every submission): a 280-char
  note to the hiring manager or recruiter after applying. Cold applications convert at 1–3 %, with a note several
  times that.
- **Cover letter** when the form has a field (`include_cover_letter: when_optional`).
- **Speed**: apply within 48 h of posting (discovery every 6–12 h; Workday every 12 h).

## 6. Measurement (weekly, from the database)
- Applications by track (Canada mgmt / remote-CA / US automation), ATS and fit scores, outcome
  (silent / rejected / interview), days to response. Rejection reasons bucketed: eligibility, fit, administrative.
- Success metric: interviews per 20 applications in the management track; stop tuning words when ATS ≥ 90 and
  fit ≥ 80 hold across tracks and the misses are fit, not wording.

## 7. Open engineering items (Workday)
- BMO / CPP Investments "Phone Device Type" listbox; Equifax sign-in-first account page (controls now logged);
  BDC awaiting Ammar's verification click; TD submitted end to end on Oct 12.
