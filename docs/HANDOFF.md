# Resume Bot — Handoff (2026-10-02, ~12:45 pm Toronto)

Paste the prompt at the bottom into a new Claude Code chat opened in `/Users/ammaralam/Documents/Resume Bot`.
`CLAUDE.md` in the repo root holds the hard rules for any session; `docs/APPLY_PLAYBOOK.md` holds portal quirks.

## Ground rules (from Ammar)
- **One Claude session at a time.** A second (Cowork/VM) session corrupted the database on 2026-10-01 by opening
  it through the VM mount. Never touch `data/resumebot.db` from a VM/mounted session; use the dashboard API.
- **Focus since 2026-10-02: Canada only, manager-level roles, at least $150k (ideally $200k+).**
  Security, risk/compliance and AI/ML engineering management. See "Current focus" below.
- **LinkedIn: assist mode only** — the bot never signs in. **Never apply to Cohere.**
- Human checks (Greenhouse emailed code, CAPTCHAs) are completed by Ammar — never read, typed or solved by the bot.
- Commit as you go; **don't push to GitHub** without asking. End commits with the Co-Authored-By line.
- Ammar allows Claude to answer pending application questions for him (best effort from his profile/answers; never
  claim experience the profile doesn't show; never substitute something for a requested artefact — e.g. Perplexity's
  take-home exercise link; list what was answered).

## Current focus (config/settings.yaml → targets / matching; needs a bot restart to change)
- `locations.countries: [Canada]`, `remote_regions: [Canada, North America, Worldwide]` → US roles are rejected,
  any Canadian city/province passes (`engine/geography.py: is_canada_location`).
- `require_title_keywords: [manager, "head of"]` → title must contain one (checked at screening **and** before
  applying). `exclude_title_keywords` still drops director / VP / principal / junior titles. "Lead" is not included.
- `min_salary: 150000` → a posting whose posted range tops out below it is skipped (no posted pay = passes).
- `focus:` sentence is shown to the AI scorer (people management, Canada, 150k+/200k ideal), so IC and
  product/program-manager roles score lower.
- `max_job_age_days: 60`. Search titles (dashboard → Profile → target titles) are 18 manager titles.
- `config/companies.yaml`: +31 boards of Canadian employers / Canadian hiring (Jobber, Float, Docebo, Benevity,
  Geotab, StackAdapt, Sophos, Magnet Forensics, Fullscript, PointClickCare, …).
- Backups of the previous config: `data/backups/settings-before-canada-manager-focus-20261002.yaml` (+ companies).
- To widen again: empty `require_title_keywords`, add "United States" back to countries + remote_regions,
  lower `min_salary`, restart.

## Current state
- Bot runs **detached** (`nohup .venv/bin/resumebot run`, parent PID 1, log `data/logs/bot.log`).
  Dashboard: http://127.0.0.1:8765. Automation ON.
- **Greenhouse is PAUSED** (source pause) because every Greenhouse application needs Ammar's emailed code.
  Resume it (`POST /control/resume/greenhouse` or the dashboard) only when he is at the Mac, and tell him each 🔐.
- Totals: 37 applied (30 on Oct 1). 91 previously queued jobs (US / non-manager, mostly the other session's bulk
  approval) were moved to `skipped` with reason "outside your focus…" on Oct 2. Clean DB backup before that:
  `data/backups/resumebot-before-refocus-20261002.db`.
- Waiting on Ammar: LinkedIn manual cards (dashboard → Review), Sysdig (Lever, `failed`: hCaptcha after Submit —
  re-queue when he is at the Mac; the bot now hands the puzzle to him), Perplexity #13876 (needs a real exercise
  link), Betterment #10800 (interrupted before submitting; safe to re-queue if still wanted — it is a US IC role).
- Desired-salary answer in `config/answers.yaml` is 150000 (CAD and USD); ask before changing it.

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
