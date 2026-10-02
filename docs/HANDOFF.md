# Resume Bot — Handoff (2026-10-02, ~5:20 pm Toronto)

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

## Current state
- Bot runs **detached** (`nohup .venv/bin/resumebot run`, parent PID 1, log `data/logs/bot.log`).
  Dashboard: http://127.0.0.1:8765. Automation ON.
- **Greenhouse is PAUSED** (source pause) because every Greenhouse application needs Ammar's emailed code.
  Resume it (`POST /control/resume/greenhouse` or the dashboard) only when he is at the Mac, and tell him each 🔐.
- Totals at 5:20 pm Oct 2: 40 applied; **today 3 submitted** (1Password Manager Security IR, Miovision Product
  Security Lead, Klue Director Enterprise Security & IT) and **23 LinkedIn manager/lead/director cards ready for
  Ammar to submit** (none marked applied yet; LinkedIn card cap 30/day reached). Queued for tomorrow's cards: PwC
  Canada Cyber Generalist Manager, RBC Manager Technology Risk Governance, CSA Manager IT GRC and Security.
  Greenhouse is ON with nothing queued; automatic lanes (Ashby/Lever/Greenhouse) are empty.
- Waiting on Ammar: the LinkedIn cards; Sophos #14701 (Lever, CAPTCHA timed out — re-queue when he is at the Mac);
  BeyondTrust #10601 (question: 5+ years owning a vulnerability-management program? — not answered for him);
  Okta #3482 Manager, Engineering, SecureAI (review, 55, Greenhouse code); Perplexity #13876 (needs a real exercise
  link). Klue was answered "Yes" to "in the hub 3 days a week" (Vancouver) from his relocation/on-site answers.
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
