"""Workday: the ATS behind most Canadian banks, insurers, pension funds and large employers.

Discovery uses the public JSON API every Workday career site exposes (no login):
  POST https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs   — search + facets
  GET  …/wday/cxs/{tenant}/{site}/job/<path>                                      — one posting
Sites are configured in config/companies.yaml under `workday:` as "tenant.host/site" (e.g. "td.wd3/TD_Bank_Careers").
Applying still needs a per-company Workday account; phase 1 prepares the tailored resume and hands the job to you
(manual card). The applier is phase 2.
"""
from __future__ import annotations

import asyncio
import difflib
import random
import re
from datetime import datetime, timezone

import httpx

from .. import db
from ..browser import guards
from ..config import answers, companies, env, settings
from .ats_boards import HANDOFF_MINUTES, _BoardSource, dismiss_cookies
from .base import ApplyContext, ApplyResult, JobData, ManualRequired, NeedsInput, PostingClosed, Source, strip_html
from .forms import click_button, fill_form, page_has_text
from ..engine.questions import Field, closest_option

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36",
      "Accept": "application/json", "Content-Type": "application/json"}
# Workday's country ids are the same on every tenant; the facet *name* is not ("locationCountry", "Country", …).
COUNTRY_IDS = {"Canada": "a30a87ed25634629aa6c3958aa2b91ea", "United States": "bc33aa3152ec42d4995f4791a106ed09"}
# Full-text searches per site; Workday has no title filter, so we search our domains and title-filter the results.
SEARCH_TERMS = ["security manager", "cyber security", "information security", "security operations", "incident response",
                "governance risk compliance", "technology risk", "security engineering", "automation engineer",
                "controls engineer", "PLC SCADA"]
PAGE = 20
MAX_PER_TERM = 100
SITE_RE = re.compile(r"^\s*([a-z0-9-]+)\.(wd\d+)/([^\s#]+)", re.I)


def parse_site(entry: str) -> tuple[str, str, str] | None:
    """'td.wd3/TD_Bank_Careers  # TD' → ('td', 'wd3', 'TD_Bank_Careers')."""
    m = SITE_RE.match(str(entry).split("#")[0])
    return (m.group(1).lower(), m.group(2).lower(), m.group(3)) if m else None


def country_facet(facets: list[dict]) -> str | None:
    """The facetParameter whose values carry Workday's universal country ids."""
    for f in facets or []:
        if any(v.get("id") in COUNTRY_IDS.values() for v in f.get("values", []) or []):
            return f.get("facetParameter")
    return None


def _posted(detail: dict, listing: dict) -> datetime | None:
    for key in ("startDate",):
        if detail.get(key):
            try:
                return datetime.fromisoformat(detail[key]).replace(tzinfo=timezone.utc)
            except ValueError:
                pass
    m = re.search(r"posted (\d+)\+? days? ago", (listing.get("postedOn") or "").lower())
    if m:
        from datetime import timedelta
        return datetime.now(timezone.utc) - timedelta(days=int(m.group(1)))
    if re.search(r"posted (today|yesterday)", (listing.get("postedOn") or "").lower()):
        return datetime.now(timezone.utc)
    return None


def parse_posting(tenant: str, host: str, site: str, company: str, listing: dict, detail: dict) -> JobData:
    info = detail.get("jobPostingInfo") or {}
    org = (detail.get("hiringOrganization") or {}).get("name") or company
    locations = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
    country = ((info.get("country") or {}).get("descriptor") or "").strip()
    loc_parts = [x for x in locations if x]
    if country and country not in " ".join(loc_parts):
        loc_parts = [f"{p}, {country}" if i == 0 else p for i, p in enumerate(loc_parts)] or [country]
    location = "; ".join(loc_parts)
    external_url = info.get("externalUrl") or f"https://{tenant}.{host}.myworkdayjobs.com/{site}{listing.get('externalPath', '')}"
    remote = "remote" in (info.get("remoteType") or "").lower() or "remote" in location.lower()
    return JobData(
        source="workday", external_id=f"{tenant}:{info.get('jobReqId') or info.get('jobPostingId') or listing.get('externalPath', '')[-80:]}",
        company=company or org, title=(info.get("title") or listing.get("title") or "").strip(),
        url=external_url, apply_url=external_url.rstrip("/") + "/apply", location=location, remote=remote,
        employment_type=info.get("timeType") or "", description=strip_html(info.get("jobDescription") or ""),
        posted_at=_posted(info, listing),
    )


# Workday's apply flow (data-automation-id attributes are stable across tenants):
#   Start → "Autofill with Resume" → Create Account / Sign In → resume upload → My Information → My Experience →
#   Application Questions → (Voluntary Disclosures, Self Identify) → Review → Submit
A = {
    "email": '[data-automation-id="email"]', "password": '[data-automation-id="password"]',
    "verify": '[data-automation-id="verifyPassword"]', "terms": '[data-automation-id="createAccountCheckbox"]',
    "create": '[data-automation-id="createAccountSubmitButton"]', "signin_link": '[data-automation-id="signInLink"]',
    "signin": '[data-automation-id="signInSubmitButton"]', "next": '[data-automation-id="bottom-navigation-next-button"]',
    "back": '[data-automation-id="bottom-navigation-back-button"]', "file": 'input[data-automation-id="file-upload-input-ref"]',
    "error": '[data-automation-id="errorMessage"], [data-automation-id="inputAlert"]', "progress": '[data-automation-id="progressBar"]',
}
SUCCESS_RE = (r"congratulations|application (has been|was) (successfully )?submitted|successfully submitted|"
              r"thank you for (applying|your application|submitting)|you.ve applied|application submitted")
EXISTS_RE = r"already (have|has) an account|already exists|already (in use|registered|taken)"
VERIFY_RE = r"verify your (email|account)|verification (code|link|email)|check your (inbox|email)|confirm your email|activate your account"
CLOSED_RE = (r"no longer accepting applications|this job is no longer available|job (posting )?(has )?(closed|expired)|position has been filled"
             r"|the page you are looking for (doesn.t|does not) exist")  # taken-down posting (TD 2026-10-13)
MAX_PAGES = 9


KEYCHAIN_SERVICE = "resumebot-workday-{tenant}"


def _security(*args: str) -> tuple[int, str]:
    import subprocess
    try:
        r = subprocess.run(["/usr/bin/security", *args], capture_output=True, text=True, timeout=15)
        return r.returncode, r.stdout.strip()
    except Exception:  # noqa: BLE001 — no keychain (Linux, sandbox): caller falls back to .env
        return 1, ""


def tenant_password(tenant: str, email: str) -> str:
    """One strong password per Workday tenant, kept in the login keychain; .env WORKDAY_PASSWORD is the fallback
    (and the legacy password for accounts created before per-tenant passwords existed)."""
    import secrets as _secrets
    import string
    service = KEYCHAIN_SERVICE.format(tenant=tenant)
    code, pw = _security("find-generic-password", "-a", email, "-s", service, "-w")
    if code == 0 and pw:
        return pw
    alphabet = string.ascii_letters + string.digits
    pw = "".join(_secrets.choice(alphabet) for _ in range(16)) + "!" + _secrets.choice(string.ascii_uppercase) + _secrets.choice(string.digits) + "a"
    code, _ = _security("add-generic-password", "-a", email, "-s", service, "-w", pw, "-U",
                        "-l", f"Resume Bot — Workday ({tenant})")
    if code == 0:
        return pw
    return env().workday_password or pw


def remember_password(tenant: str, email: str, pw: str) -> None:
    _security("add-generic-password", "-a", email, "-s", KEYCHAIN_SERVICE.format(tenant=tenant), "-w", pw, "-U",
              "-l", f"Resume Bot — Workday ({tenant})")


APP_ID_RE = re.compile(r"(?:application|confirmation|reference)\s*(?:id|number|#|no\.?)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,})", re.I)


def application_id(text: str) -> str:
    m = APP_ID_RE.search(text or "")
    return m.group(1) if m else ""


def start_date(notice: str, today=None) -> str:
    """'2 weeks from offer' / '10 days' / 'immediately' -> MM/DD/YYYY counted from today (default two weeks)."""
    from datetime import date, timedelta
    today = today or date.today()
    t = (notice or "").lower()
    m = re.search(r"(\d+)\s*(week|day|month)", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        days = n * {"week": 7, "day": 1, "month": 30}[unit]
    elif re.search(r"immediate|asap|now", t):
        days = 7
    else:
        days = 14
    d = today + timedelta(days=days)
    return f"{d.month:02d}/{d.day:02d}/{d.year}"


def same_title_ok(a: str | None, b: str | None) -> bool:
    """Two names for the same school/organisation ('McMaster University' / 'McMaster University - Hamilton')."""
    norm = lambda t: re.sub(r"[^a-z0-9 ]", " ", (t or "").lower()).split()  # noqa: E731
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    core = [w for w in y if w not in ("university", "college", "of", "the", "school", "institute")]
    return all(w in x for w in core) if core else " ".join(x) == " ".join(y)


def pick_option(answer: str, options: list[str]) -> str | None:
    """Exact match first, then the option that starts with the answer's leading word ("Canada (+1)" → "Canada (+1)",
    never "American Samoa (+1)"), then the generic fuzzy chooser."""
    low = answer.strip().lower()
    for o in options:
        if o.strip().lower() == low:
            return o
    head = re.split(r"[\s(]+", answer.strip())[0].lower() if answer.strip() else ""
    starts = [o for o in options if head and o.strip().lower().startswith(head)]
    if len(starts) == 1 or (starts and len(head) > 3):
        return starts[0]
    fuzzy = closest_option(answer, options)
    if fuzzy:
        return fuzzy
    # Shared significant words ("Company careers page" → "TD Careers Website").
    stop = {"the", "a", "an", "of", "and", "or", "page", "site", "website", "other"}
    words = {x for x in re.split(r"[^a-z0-9]+", low) if len(x) > 2 and x not in stop}
    scored = sorted(((len(words & {x for x in re.split(r"[^a-z0-9]+", o.lower()) if x}), o) for o in options), reverse=True)
    return scored[0][1] if scored and scored[0][0] else None


from ..engine.questions import DECLINE_RE  # noqa: E402

SYNONYMS = {
    "mobile": ["Personal Primary", "Personal", "Cell", "Mobile Phone", "Cellular", "Home"],
    "canada (+1)": ["Canada", "+1 Canada", "CA (+1)"],
    "decline to answer": ["I do not wish to disclose", "Prefer not to say", "I don't wish to answer", "Decline"],
}


def account_state(text: str) -> str:
    """Classify the page after the account step: 'exists' (sign in instead), 'verify' (email check for you), 'ok'."""
    low = (text or "").lower()
    if re.search(EXISTS_RE, low):
        return "exists"
    if re.search(VERIFY_RE, low):
        return "verify"
    return "ok"


class Workday(_BoardSource):
    name = "workday"

    def sites(self) -> list[tuple[str, str, str, str]]:
        out = []
        for entry in companies().get(self.name, []) or []:
            parsed = parse_site(entry)
            if parsed:
                company = str(entry).split("#", 1)[1].strip() if "#" in str(entry) else parsed[0].upper()
                out.append((*parsed, company))
        return out

    async def _search(self, client: httpx.AsyncClient, tenant: str, host: str, site: str) -> list[dict]:
        base = f"https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
        first = await client.post(base, json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
        first.raise_for_status()
        facet = country_facet(first.json().get("facets", []))
        wanted = settings().targets.locations.countries or ["Canada"]
        ids = [COUNTRY_IDS[c] for c in COUNTRY_IDS if any(c.lower() in w.lower() for w in wanted)]
        applied = {facet: ids} if facet and ids else {}
        seen: dict[str, dict] = {}
        for term in SEARCH_TERMS:
            for offset in range(0, MAX_PER_TERM, PAGE):
                r = await client.post(base, json={"appliedFacets": applied, "limit": PAGE, "offset": offset, "searchText": term})
                if r.status_code != 200:
                    break
                postings = r.json().get("jobPostings") or []
                for p in postings:
                    if p.get("externalPath"):
                        seen.setdefault(p["externalPath"], p)
                if len(postings) < PAGE:
                    break
                await asyncio.sleep(random.uniform(0.2, 0.6))
        return list(seen.values())

    async def discover(self, titles: list[str]) -> list[JobData]:
        from ..engine import matcher
        t = settings().targets
        out: list[JobData] = []
        async with httpx.AsyncClient(headers=UA, timeout=30) as client:
            for tenant, host, site, company in self.sites():
                try:
                    listings = await self._search(client, tenant, host, site)
                except httpx.HTTPStatusError as e:
                    db.log(f"Workday site '{tenant}.{host}/{site}' returned {e.response.status_code} — check config/companies.yaml",
                           level="warning", source=self.name, kind="discover")
                    continue
                except Exception as e:  # noqa: BLE001
                    db.log(f"Workday site '{tenant}.{host}/{site}' failed: {e}", level="warning", source=self.name, kind="discover")
                    continue
                # Only fetch details for titles we would consider; Workday search is full-text and returns a lot.
                keep = [p for p in listings if matcher.title_ok(p.get("title", ""), titles, t.title_keywords)
                        and matcher.level_ok(p.get("title", ""))]
                sem = asyncio.Semaphore(4)

                async def detail(p: dict) -> JobData | None:
                    async with sem:
                        try:
                            r = await client.get(f"https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{p['externalPath']}")
                            r.raise_for_status()
                            return parse_posting(tenant, host, site, company, p, r.json())
                        except Exception as e:  # noqa: BLE001
                            db.log(f"Workday posting {p.get('externalPath')} failed: {e}"[:200], level="warning",
                                   source=self.name, kind="discover")
                            return None
                out.extend(j for j in await asyncio.gather(*(detail(p) for p in keep)) if j)
                db.log(f"{company}: {len(listings)} search hits, {len(keep)} title matches", source=self.name, kind="discover")
                await asyncio.sleep(random.uniform(0.5, 1.5))
        return out

    # ---------------- applying ----------------

    def _tenant(self, ctx: ApplyContext) -> str:
        m = re.search(r"https?://([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com", (ctx.job.apply_url or ctx.job.url or ""), re.I)
        return m.group(1).lower() if m else (ctx.job.external_id.split(":")[0] if ":" in (ctx.job.external_id or "") else "workday")

    def _credentials(self, ctx: ApplyContext) -> tuple[str, str]:
        email = (answers().get("contact", {}) or {}).get("email", "")
        return email, tenant_password(self._tenant(ctx), email)

    async def _page_text(self, ctx: ApplyContext) -> str:
        try:
            return await ctx.page.evaluate("() => document.body ? document.body.innerText : ''")
        except Exception:  # noqa: BLE001
            return ""

    async def _errors(self, ctx: ApplyContext) -> list[str]:
        try:
            texts = await ctx.page.locator(A["error"]).all_inner_texts()
        except Exception:  # noqa: BLE001
            texts = []
        found = [t.strip() for t in texts if t.strip()]
        text = await self._page_text(ctx)
        if re.search(r"\bErrors? Found\b", text, re.I):
            found += [m.strip() for m in re.findall(r"^\s*(?:\d+\.\s*)?Error\s*[-:–]\s*(.+)$", text, re.M | re.I)]
        return list(dict.fromkeys(found))

    async def _error_fields(self, ctx: ApplyContext) -> list[str]:
        """Labels of the form fields Workday flagged after Save and Continue."""
        labels: list[str] = []
        try:
            labels = await ctx.page.evaluate("""() => [...document.querySelectorAll('[data-automation-id^="formField-"]')]
                .filter(f => f.querySelector('[data-automation-id="errorMessage"], [data-automation-id="inputAlert"], [aria-invalid="true"]'))
                .map(f => (f.querySelector('label') || {}).innerText || (f.querySelector('legend, [data-automation-id="richText"]') || {}).innerText
                          || f.getAttribute('data-automation-id')).map(t => t.replace(/\\*/g,'').replace(/\\s+/g,' ').trim())""")
        except Exception:  # noqa: BLE001
            pass
        text = await self._page_text(ctx)
        labels += [m.strip() for m in re.findall(r"^\s*(?:\d+\.\s*)?Error\s*-\s*(.+)$", text, re.M | re.I)]
        return list(dict.fromkeys(l for l in labels if l))

    async def _fix_widgets(self, ctx: ApplyContext, only_errors: bool) -> list[str]:
        """Workday's own widgets, which the generic filler can't drive: searchable prompts (type → pick from the list)
        and listbox buttons (click → pick). Fills empty required ones (or only the flagged ones). Returns labels fixed."""
        # Markers are positional; clear the previous pass's first, or a stale "0" earlier in the DOM shadows the real
        # widget (Element Fleet 2026-10-13: the work-authorization dropdown timed out twice).
        js = """(onlyErrors) => { document.querySelectorAll('[data-rb-widget]').forEach(e => e.removeAttribute('data-rb-widget'));
            return [...document.querySelectorAll('[data-automation-id^="formField-"]')].map((f, i) => {
            const clean = t => (t || '').replace(/\\*/g, ' ').replace(/\\bSelect One\\b/g, ' ').replace(/Error:.*$/s, ' ').replace(/\\s+/g, ' ').trim();
            let label = clean((f.querySelector('label') || {}).innerText);
            if (!label) {  // questionnaire items: the question text sits in the container, above the control
                const ctl = f.querySelector('button[aria-haspopup="listbox"], input, textarea');
                let t = f.innerText || '';
                if (ctl && ctl.innerText) t = t.replace(ctl.innerText, ' ');
                label = clean(t).slice(0, 220);
            }
            const required = !!f.querySelector('[aria-required="true"], [required]') || /\\*/.test((f.querySelector('label')||{}).innerText||'')
                             || (!f.querySelector('label') && /\\*/.test(f.innerText || ''));
            const err = !!f.querySelector('[data-automation-id="errorMessage"], [data-automation-id="inputAlert"], [aria-invalid="true"]');
            const prompt = f.querySelector('input[data-uxi-widget-type="selectinput"], input[placeholder="Search"], [data-automation-id="multiselectInputContainer"] input, input[aria-haspopup]');
            const listbox = f.querySelector('button[aria-haspopup="listbox"]');
            const dateY = f.querySelector('[data-automation-id="dateSectionYear-input"]');
            if (dateY && !prompt && !listbox) {
                const parts = ['Month','Day','Year'].map(p => (f.querySelector('[data-automation-id="dateSection' + p + '-input"]')||{}).value || '');
                const hasMonth = !!f.querySelector('[data-automation-id="dateSectionMonth-input"]');
                const emptyDate = !parts[2] || (hasMonth && !parts[0]);
                const fkit = f.getAttribute('data-fkit-id') || '';
                const row = fkit.includes('--') ? fkit.split('--')[0] : '';
                const sib = n => { const el = row ? document.querySelector('[data-fkit-id="' + row + '--' + n + '"] input, [data-fkit-id="' + row + '--' + n + '"] button') : null; return el ? (el.value || el.innerText || '').trim() : ''; };
                if (onlyErrors ? err : (required && emptyDate)) {
                    f.setAttribute('data-rb-widget', String(i));
                    return {i, label, kind: 'date', hasDay: !!f.querySelector('[data-automation-id="dateSectionDay-input"]'), hasMonth,
                            row, field: fkit.split('--').pop(), company: sib('companyName') || sib('company'), title: sib('jobTitle') || sib('title'),
                            school: sib('schoolName') || sib('school'), current: !!(row && document.querySelector('[data-fkit-id="' + row + '--currentlyWorkHere"] input:checked'))};
                }
                return null;
            }
            const checks = [...f.querySelectorAll('input[type="checkbox"]')];
            if (checks.length === 1 && !checks[0].checked && (onlyErrors ? err : required)) {
                // A single consent/attestation box ("I have read and consent to the terms…")
                f.setAttribute('data-rb-widget', String(i));
                return {i, label, kind: 'checkbox'};
            }
            if (onlyErrors && err && checks.length > 1 && !checks.some(c => c.checked)) {
                const opts = checks.map(c => ({id: c.id, label: ((f.querySelector('label[for="' + c.id + '"]')||{}).innerText||'').trim()}));
                const none = opts.find(o => /^(not applicable|none( of the above| of these)?|n\\/a)$/i.test(o.label));
                if (none) { f.setAttribute('data-rb-widget', String(i)); return {i, label, kind: 'checkgroup', tick: none.label}; }
            }
            const radios = [...f.querySelectorAll('input[type="radio"]')];
            const plain = (!prompt && !listbox && !radios.length) ? f.querySelector('input[type="text"], input:not([type]), textarea') : null;
            // Questionnaire free-text boxes (no <label>, question in the container): fill them proactively when
            // required and empty, not only after Workday flags them.
            const plainEmpty = !!plain && !(plain.value || '').trim() && !f.querySelector('label') && !plain.hasAttribute('data-rb-done');
            if (onlyErrors ? (err && (radios.length || plain)) : (plain && required && plainEmpty)) {
                f.setAttribute('data-rb-widget', String(i));
                return {i, label, kind: radios.length ? 'radio' : 'text',
                        options: radios.map(r => ((f.querySelector('label[for="' + r.id + '"]')||{}).innerText||'').trim()).filter(Boolean)};
            }
            const selected = !!f.querySelector('[data-automation-id="selectedItem"], [data-automation-id="selectedItemList"] *');
            const value = listbox ? (listbox.innerText || '').trim() : (prompt ? prompt.value : '');
            const empty = !selected && (!value || /^select one$/i.test(value));
            if (!prompt && !listbox) return null;
            if (onlyErrors ? !err : !(required && empty)) return null;
            f.setAttribute('data-rb-widget', String(i));
            return {i, label, kind: prompt ? 'prompt' : 'listbox'};
        }).filter(Boolean); }"""
        try:
            widgets = await ctx.page.evaluate(js, only_errors)
        except Exception as error:  # noqa: BLE001
            self._trace(ctx, f"widget scan failed: {error}"[:200], always=True)
            return []
        self._trace(ctx, f"widgets({'errors' if only_errors else 'all'}): " + ", ".join(f"{w.get('kind')}:{(w.get('label') or '')[:25]}" for w in widgets), always=True)
        fixed: list[str] = []
        for wdg in widgets:
            box = ctx.page.locator(f'[data-rb-widget="{wdg["i"]}"]').first
            label = wdg["label"] or "Select"
            try:
                if wdg["kind"] == "date":
                    value = self._row_date(wdg)
                    if value == "present":
                        # Current role: tick "I currently work here" instead of an end date.
                        cb = ctx.page.locator(f'[data-fkit-id="{wdg.get("row")}--currentlyWorkHere"] input[type="checkbox"]')
                        if await cb.count() and not await cb.first.is_checked():
                            await cb.first.check(force=True)
                            await ctx.human.pause(0.5, 1)
                            fixed.append(label)
                        continue
                    value = value or await ctx.answer(Field(label, "date", None, True))  # "MM/DD/YYYY"
                    if not re.match(r"\d{1,2}/\d{1,2}/\d{4}", value or "") and re.search(r"start|available|availability|join", label, re.I):
                        value = start_date(value or "")  # "2 weeks from offer" -> a real date (RBC 2026-10-14)
                    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", value or "")
                    if not m:
                        continue
                    for part, val in (("Month", m.group(1)), ("Day", m.group(2)), ("Year", m.group(3))):
                        if part == "Day" and not wdg.get("hasDay"):
                            continue
                        if part == "Month" and not wdg.get("hasMonth"):
                            continue
                        inp = box.locator(f'[data-automation-id="dateSection{part}-input"]')
                        if await inp.count():
                            # The spinbutton sits under a display div; focus it directly and type.
                            await inp.first.scroll_into_view_if_needed()
                            await inp.first.focus()
                            await inp.first.press("Control+a")
                            await ctx.page.keyboard.type(val.zfill(2) if part != "Year" else val, delay=60)
                    await ctx.page.keyboard.press("Tab")
                    await ctx.human.pause(0.5, 1)
                    fixed.append(label)
                    continue
                if wdg["kind"] == "checkbox":
                    answer = await self._answer_for(ctx, label, ["Yes", "No"])
                    self._trace(ctx, f"checkbox '{label[:40]}': answer={answer!r}", always=True)
                    if answer and answer.strip().lower().startswith("y"):
                        cb = box.locator('input[type="checkbox"]').first
                        await cb.scroll_into_view_if_needed()
                        await cb.check(force=True)
                        await ctx.human.pause(0.5, 1)
                        fixed.append(label)
                    continue
                if wdg["kind"] == "checkgroup":
                    target = box.locator("label").filter(has_text=re.compile("^" + re.escape(wdg["tick"]) + "$")).first
                    await target.scroll_into_view_if_needed()
                    await target.click()
                    await ctx.human.pause(0.5, 1)
                    fixed.append(label)
                    continue
                if wdg["kind"] == "radio":
                    answer = await self._answer_for(ctx, label, wdg.get("options") or [])
                    pick = pick_option(answer, wdg.get("options") or []) if answer else None
                    if pick:
                        await ctx.human.click(box.locator("label").filter(has_text=re.compile("^" + re.escape(pick) + "$")).first)
                        await ctx.human.pause(0.6, 1.2)
                        fixed.append(label)
                    continue
                if wdg["kind"] == "text":
                    inp = await self._visible(box.locator('input, textarea'))
                    if inp is None:
                        continue
                    if re.search(r"phone", label, re.I):
                        raw = re.sub(r"\D", "", (answers().get("contact", {}) or {}).get("phone", ""))
                        value = raw[-10:] if len(raw) >= 10 else raw
                    else:
                        try:
                            value = await ctx.answer(Field(label, "text", None, True))
                        except Exception as error:  # noqa: BLE001 — NeedsHuman etc.: leave it for the question
                            value = ""
                            self._trace(ctx, f"text '{label[:40]}': no answer ({type(error).__name__})", always=True)
                    self._trace(ctx, f"text '{label[:40]}': value={value[:40]!r}", always=True)
                    if value:
                        await inp.scroll_into_view_if_needed()
                        await inp.fill(value)
                        await inp.press("Tab")
                        await ctx.human.pause(0.6, 1.2)
                        fixed.append(label)
                    continue
                opts_loc = ctx.page.locator('[data-automation-id="promptOption"], [data-automation-id="promptLeafNode"], [role="option"]')
                guess = ""
                if wdg["kind"] == "listbox":
                    btn = box.locator('button[aria-haspopup="listbox"]').first
                    await ctx.page.keyboard.press("Escape")  # a dropdown left open by the previous widget covers this one
                    await btn.scroll_into_view_if_needed(timeout=10_000)
                    await btn.click(timeout=10_000)
                    await ctx.human.pause(1.5, 2.5)
                    controls = await btn.get_attribute("aria-controls")
                    opts_loc = ctx.page.locator(
                        (f'#{controls} [role="option"], #{controls} li, ' if controls else '')
                        + '[role="listbox"] [role="option"], [data-automation-id="selectOption"], [data-automation-id="promptOption"], [data-automation-label]')
                else:
                    # Workday multiselect: typing filters nothing until Enter runs the search; search by the answer's
                    # most specific word first ("careers"), then the whole answer, then open the full prompt tree.
                    inp = box.locator('input').first
                    pills = box.locator('[data-automation-id="selectedItem"]')
                    guess = await ctx.answer(Field(label, "select", None, True)) or ""
                    words = [x for x in re.split(r"[^A-Za-z0-9]+", guess) if len(x) > 3 and x.lower() not in ("company", "page", "site", "website", "other")]
                    found = False
                    # Self-identification lists are never typed into: Enter on a search that matches nothing makes some
                    # tenants tick the listed options themselves (Autodesk 2026-10-14: 'Decline' + Enter ticked 5–16
                    # ethnicities). Open the full list instead.
                    terms = [] if re.search(self.EEO_RE, label, re.I) else ([words[0]] if words else []) + ([guess] if guess else [])
                    for term in terms:
                        before = await pills.count()
                        await ctx.human.click(inp)
                        await ctx.human.type(inp, term, typos=False)
                        await ctx.page.keyboard.press("Enter")
                        await ctx.human.pause(1.8, 2.8)
                        added = await pills.count() - before
                        self._trace(ctx, f"prompt '{label[:30]}' searched {term!r}: {added} ticked by the search, "
                                         f"{await opts_loc.filter(visible=True).count()} visible options", always=True)
                        if added > 0:
                            await self._remove_pills(ctx, box, keep=before)
                        if await opts_loc.filter(visible=True).count():
                            found = True
                            break
                    if not found:
                        icon = box.locator('[data-automation-id="promptIcon"], [data-automation-id="promptSearchButton"]')
                        if await icon.count():
                            await ctx.human.click(icon.first)
                            await ctx.human.pause(1.5, 2.5)
                # Only what is on screen: [data-automation-label] also matches selected-skill pills elsewhere on the
                # page (Manulife 2026-10-13: the language 'Written' list read as 'Disaster Recovery (DR)', 'Audit', ...).
                opts_loc = opts_loc.filter(visible=True)
                options = list(dict.fromkeys(o.strip() for o in await opts_loc.all_inner_texts() if o.strip()))
                if not options:
                    # Diagnose once: what popup did the click open? (listbox options live in a portal)
                    try:
                        probe = await ctx.page.evaluate("""() => {
                            const lb = document.querySelector('[role="listbox"], [data-automation-id="selectOptions"], [data-automation-id="promptOptions"], ul[role="menu"]');
                            const counts = {listbox: document.querySelectorAll('[role="listbox"]').length, option: document.querySelectorAll('[role="option"]').length,
                                            li: document.querySelectorAll('li').length, active: (document.activeElement||{}).tagName};
                            return JSON.stringify(counts) + ' | ' + (lb ? lb.outerHTML.replace(/ class="[^"]*"/g,'').slice(0, 900) : 'no listbox element');
                        }""")
                    except Exception as error:  # noqa: BLE001
                        probe = f"probe failed: {error}"
                    self._trace(ctx, f"no options for '{label}': {probe}", always=True)
                    await ctx.page.keyboard.press("Escape")
                    continue
                answer = await self._answer_for(ctx, label, options)
                pick = pick_option(answer, options) if answer else None
                if answer and re.search(DECLINE_RE, answer, re.I):
                    # A decline answer only ever becomes a decline-style option, never a fuzzy neighbour.
                    pick = next((o for o in options if re.search(DECLINE_RE, o, re.I)), None)
                if pick is None and len(options) == 1:
                    pick = options[0]
                self._trace(ctx, f"list '{label[:40]}' ({wdg['kind']}): answer={answer!r} pick={pick!r} "
                                 f"options={options[:5] if pick else options[:40]}", always=True)
                if pick is None:
                    self._unanswered[label] = options[:12]
                    await ctx.page.keyboard.press("Escape")
                    continue
                if not await self._click_option(ctx, opts_loc, pick):
                    if wdg["kind"] != "listbox" or pick not in options:
                        raise RuntimeError(f"option {pick!r} not visible")
                    # Keyboard: the open listbox has focus on the current value ('Select One', first in the list);
                    # step down to the option's position and press Enter.
                    for _ in range(options.index(pick)):
                        await ctx.page.keyboard.press("ArrowDown")
                        await asyncio.sleep(0.15)
                    await ctx.page.keyboard.press("Enter")
                    await ctx.human.pause(0.8, 1.5)
                    now = (await box.locator('button[aria-haspopup="listbox"]').first.inner_text()).strip()
                    self._trace(ctx, f"keyboard pick for '{label[:40]}': now {now!r}", always=True)
                    if now != pick:
                        raise RuntimeError(f"option {pick!r} not visible; keyboard pick left {now!r}")
                await ctx.human.pause(0.8, 1.5)
                if wdg["kind"] == "prompt":
                    selected = box.locator('[data-automation-id="selectedItem"], [data-automation-id^="selectedItem"]')
                    for _ in range(2):
                        if await selected.count():
                            break
                        # the click opened a sub-level: pick the best leaf there
                        sub = [o.strip() for o in await opts_loc.all_inner_texts() if o.strip()]
                        leaf = (pick_option(guess or answer or pick, sub) if sub else None) or (sub[0] if len(sub) == 1 else None)
                        if not leaf:
                            break
                        if not await self._click_option(ctx, opts_loc, leaf):
                            break
                        await ctx.human.pause(0.8, 1.5)
                    if not await selected.count():
                        await ctx.page.keyboard.press("Escape")
                        continue
                    await ctx.page.keyboard.press("Escape")  # close the prompt, keep the selection
                fixed.append(label)
            except Exception as error:  # noqa: BLE001
                db.log(f"Workday widget '{label}' not filled: {error}"[:200], level="warning", source=self.name, kind="apply", job_id=ctx.job.id)
        return fixed

    EEO_RE = r"ethnic|\brace\b|racial|visible minorit|indigenous|aboriginal|gender|\bsex\b|disab|veteran|military|sexual orientation|pronoun"

    async def _eeo_guard(self, ctx: ApplyContext) -> None:
        """Self-identification fields carry exactly what answers.yaml says (decline, or the configured value) — never
        an inferred or accidental pick. Autodesk 2026-10-14: the Ethnicity multiselect ended up with 16 items ticked
        although the widget pass had backed out. Anything else is cleared and the application stops for Ammar."""
        from ..engine.questions import DECLINE_RE
        allowed = [str(v) for v in (answers().get("eeo", {}) or {}).values() if v]
        try:
            fields = await ctx.page.evaluate("""(rx) => [...document.querySelectorAll('[data-automation-id^="formField-"]')].map(f => {
                const label = ((f.querySelector('label') || f.querySelector('legend') || {}).innerText || '').replace(/\\*/g, '').trim();
                if (!new RegExp(rx, 'i').test(label)) return null;
                const pills = [...f.querySelectorAll('[data-automation-id="selectedItem"], [data-automation-id="selectedItemList"] [data-automation-label]')]
                    .map(e => (e.getAttribute('data-automation-label') || e.innerText || '').trim()).filter(Boolean);
                const btn = f.querySelector('button[aria-haspopup="listbox"]');
                const value = btn ? (btn.innerText || '').trim() : '';
                const checked = [...f.querySelectorAll('input[type="checkbox"]:checked, input[type="radio"]:checked')]
                    .map(c => ((f.querySelector('label[for="' + c.id + '"]') || {}).innerText || '').trim()).filter(Boolean);
                const count = (f.innerText.match(/(\\d+) items? selected/) || [])[1];
                return {label, pills: [...new Set(pills)], value, checked, count: count ? parseInt(count) : 0,
                        fkit: f.getAttribute('data-fkit-id') || ''};
            }).filter(Boolean)""", self.EEO_RE)
        except Exception as error:  # noqa: BLE001
            self._trace(ctx, f"eeo guard scan failed: {error}"[:200], always=True)
            return
        def ok(v: str) -> bool:
            v = (v or "").strip()
            return (not v or re.fullmatch(r"select one", v, re.I) or re.search(DECLINE_RE, v, re.I)
                    or any(a.lower() in v.lower() or v.lower() in a.lower() for a in allowed if len(a) > 2)
                    or v.lower() in ("man", "male", "he/him", "no", "i am not a veteran", "i am not a protected veteran"))
        bad = []
        for f in fields:
            picks = f["pills"] + ([f["value"]] if f["value"] else []) + f["checked"]
            if (f["count"] or len(f["pills"])) > 1 or not all(ok(v) for v in picks):
                bad.append(f)
        if not bad:
            return
        for f in bad:
            self._trace(ctx, f"EEO guard: '{f['label'][:40]}' carries {f['count'] or len(f['pills'])} pick(s) {f['pills'][:4] or f['value'] or f['checked']} — clearing", always=True)
            box = ctx.page.locator(f'[data-fkit-id="{f["fkit"]}"]') if f["fkit"] else None
            if box is not None:
                for _ in range(30):  # remove every pill (Workday's delete charm on each selected item)
                    charm = box.locator('[data-automation-id="DELETE_charm"], [data-automation-id="selectedItem"] [role="button"], [data-automation-id="selectedItem"] button')
                    if not await charm.count():
                        break
                    try:
                        await charm.first.click(timeout=4_000)
                    except Exception:  # noqa: BLE001
                        break
                    await asyncio.sleep(0.3)
        db.log(f"EEO guard stopped {ctx.job.company}: " + "; ".join(f"{f['label'][:40]} had {f['count'] or len(f['pills'])} pick(s)" for f in bad),
               level="warning", source=self.name, kind="apply", job_id=ctx.job.id)
        raise NeedsInput([(f["label"], "Decline to answer", []) for f in bad])

    async def _remove_pills(self, ctx: ApplyContext, box, keep: int = 0) -> None:
        """Untick selections the page made on its own (everything after the first `keep` pills)."""
        for _ in range(40):
            pills = box.locator('[data-automation-id="selectedItem"]')
            if await pills.count() <= keep:
                return
            last = pills.nth(await pills.count() - 1)
            charm = last.locator('[data-automation-id="DELETE_charm"], [role="button"], button')
            try:
                if await charm.count():
                    await charm.first.click(timeout=4_000)
                else:
                    await last.click(timeout=4_000)
                    await ctx.page.keyboard.press("Backspace")
            except Exception:  # noqa: BLE001
                return
            await asyncio.sleep(0.25)

    async def _click_option(self, ctx: ApplyContext, opts_loc, text: str) -> bool:
        """Click the first VISIBLE option whose text is exactly `text`. Workday keeps hidden copies of option labels
        ([data-automation-label]) elsewhere in the page; `.first` picked one and the click waited 30 s for it to scroll
        into view (Element Fleet 2026-10-13)."""
        cands = opts_loc.filter(has_text=re.compile("^" + re.escape(text) + "$"))
        for k in range(min(await cands.count(), 12)):
            el = cands.nth(k)
            try:
                if not await el.is_visible():
                    continue
            except Exception:  # noqa: BLE001
                continue
            try:
                await ctx.human.click(el)
            except Exception:  # noqa: BLE001 — sticky footer / animation: Playwright's own click
                await el.click(timeout=8_000, force=True)
            return True
        # The accessibility tree knows which option is really shown, whatever the markup around it.
        role = ctx.page.get_by_role("option", name=text, exact=True)
        for k in range(min(await role.count(), 6)):
            el = role.nth(k)
            try:
                if await el.is_visible():
                    await el.click(timeout=8_000)
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def _step_signature(self, ctx: ApplyContext, text: str) -> str:
        """What identifies the current step: Workday's active progress-bar label, else the URL's last segment,
        plus the number of form fields (the page header is identical on every step, so it can't be used)."""
        try:
            active = (await ctx.page.locator('[data-automation-id="progressBarActiveStep"]').first.inner_text(timeout=1500)).strip()
        except Exception:  # noqa: BLE001
            active = ""
        try:
            fields = await ctx.page.locator('[data-automation-id^="formField-"]').count()
        except Exception:  # noqa: BLE001
            fields = 0
        return f"{active or ctx.page.url.rstrip('/').rsplit('/', 1)[-1]}|{fields}"

    def _row_item(self, wdg: dict):
        """The master-profile experience/education item behind a Workday row: by job title first (the generic filler
        may have put the target employer into the Company box), then by company/school name."""
        from ..profile import master
        from ..engine.matcher import norm
        items = [it for it in master.all_items() if it.kind in ("experience", "education")]
        title = norm(wdg.get("title") or "")
        if title:
            for it in items:
                if it.kind == "experience" and (norm(it.title) == title or norm(it.title).startswith(title[:30]) or title.startswith(norm(it.title)[:30])):
                    return it
        key = norm(wdg.get("company") or wdg.get("school") or "")
        if key:
            for it in items:
                org = norm(it.organization or "")
                if org and (org == key or key in org or org in key):
                    return it
        return None

    async def _fill_textareas(self, ctx: ApplyContext, answers_log: dict[str, str], force: bool = False) -> None:
        """Questionnaire text areas: the question is the container text (there may be no <label>). Fills required
        empty ones; with force=True (after Workday flagged the page) every empty or flagged one."""
        try:
            boxes = await ctx.page.evaluate("""() => [...document.querySelectorAll('[data-automation-id^="formField-"]')]
                .map((f, i) => ({i, f})).filter(x => x.f.querySelector('textarea'))
                .map(x => { const ta = x.f.querySelector('textarea'); x.f.setAttribute('data-rb-ta', String(x.i));
                            const lab = x.f.querySelector('label');
                            return {i: x.i, label: ((lab && lab.innerText) || x.f.innerText || '').replace(/\\*/g, ' ').replace(/Error:.*$/s, ' ').replace(/\\s+/g, ' ').trim().slice(0, 220),
                                    required: /\\*/.test(x.f.innerText || '') || ta.getAttribute('aria-required') === 'true', empty: !(ta.value || '').trim(),
                                    err: !!x.f.querySelector('[data-automation-id="inputAlert"], [data-automation-id="errorMessage"], [aria-invalid="true"]')}; })""")
        except Exception as error:  # noqa: BLE001
            self._trace(ctx, f"textarea scan failed: {error}"[:200], always=True)
            return
        self._trace(ctx, f"textareas({'force' if force else 'all'}): " + ", ".join(f"{b['label'][:25]}|req={b['required']}|empty={b['empty']}|err={b['err']}" for b in boxes or []), always=True)
        for bx in boxes or []:
            wanted = (bx.get("empty") and (bx.get("required") or bx.get("err"))) if force else (bx.get("required") and bx.get("empty"))
            if not (wanted and bx.get("label")):
                continue
            try:
                value = await ctx.answer(Field(bx["label"], "textarea", None, True))
            except Exception as error:  # noqa: BLE001
                self._trace(ctx, f"textarea '{bx['label'][:40]}': no answer ({type(error).__name__})", always=True)
                continue
            self._trace(ctx, f"textarea '{bx['label'][:40]}': value={value[:40]!r}", always=True)
            if value:
                ta = ctx.page.locator(f'[data-rb-ta="{bx["i"]}"] textarea').first
                await ta.scroll_into_view_if_needed()
                await ta.fill(value)
                await ta.press("Tab")
                answers_log[bx["label"][:80]] = value[:120]

    async def _fix_experience_rows(self, ctx: ApplyContext, answers_log: dict[str, str]) -> None:
        """Work-history rows: the Company box must hold the employer from the profile, never the target company."""
        try:
            rows = await ctx.page.evaluate("""() => [...document.querySelectorAll('[data-fkit-id$="--jobTitle"]')].map(f => {
                const row = f.getAttribute('data-fkit-id').split('--')[0];
                const val = n => { const el = document.querySelector('[data-fkit-id="' + row + '--' + n + '"] input'); return el ? el.value : ''; };
                return {row, title: val('jobTitle'), company: val('companyName') || val('company')}; })""")
        except Exception:  # noqa: BLE001
            return
        from ..engine.matcher import norm
        for r in rows or []:
            item = self._row_item({"title": r.get("title"), "company": r.get("company")})
            if item is None or not item.organization:
                continue
            if norm(r.get("company") or "") != norm(item.organization) and (norm(r.get("company") or "") == norm(ctx.job.company) or not r.get("company")):
                inp = ctx.page.locator(f'[data-fkit-id="{r["row"]}--companyName"] input, [data-fkit-id="{r["row"]}--company"] input')
                if await inp.count():
                    await inp.first.scroll_into_view_if_needed()
                    await inp.first.fill(item.organization)
                    await inp.first.press("Tab")
                    answers_log[f"{r['row']} company"] = item.organization

    # ---- empty My Experience: a resumed draft skips Workday's resume parse, so the work-history and education
    # sections stay empty (7 of 16 submissions to 2026-10-15). Add the rows from the master profile.

    async def _click_add(self, ctx: ApplyContext, section: str) -> bool:
        named = ctx.page.get_by_role("button", name=re.compile(rf"^add( another)?\s+{section}$", re.I)).filter(visible=True)
        if await named.count():
            await named.first.scroll_into_view_if_needed(timeout=8_000)
            await named.first.click(timeout=8_000)
            return True
        near = ctx.page.locator(f"xpath=//*[normalize-space()='{section}']/following::button"
                                f"[normalize-space()='Add' or normalize-space()='Add Another'][1]").filter(visible=True)
        if await near.count():
            await near.first.scroll_into_view_if_needed(timeout=8_000)
            await near.first.click(timeout=8_000)
            return True
        return False

    async def _last_row(self, ctx: ApplyContext, field: str) -> str:
        ids = await ctx.page.locator(f'[data-fkit-id*="--{field}"]').evaluate_all("els => els.map(e => e.getAttribute('data-fkit-id'))")
        return ids[-1].split("--")[0] if ids else ""

    async def _type_date(self, ctx: ApplyContext, row: str, field: str, raw: str) -> None:
        m = re.match(r"(\d{4})(?:-(\d{2}))?", str(raw or ""))
        if not m:
            return
        box = ctx.page.locator(f'[data-fkit-id="{row}--{field}"]').first
        for part, val in (("Month", m.group(2) or "01"), ("Year", m.group(1))):
            inp = box.locator(f'[data-automation-id="dateSection{part}-input"]')
            if await inp.count():
                await inp.first.scroll_into_view_if_needed(timeout=8_000)
                await inp.first.focus()
                await inp.first.press("Control+a")
                await ctx.page.keyboard.type(val, delay=60)
        await ctx.page.keyboard.press("Tab")

    async def _fill_text(self, ctx: ApplyContext, row: str, field: str, value: str) -> None:
        if not value:
            return
        inp = ctx.page.locator(f'[data-fkit-id="{row}--{field}"] input[type="text"], [data-fkit-id="{row}--{field}"] textarea').first
        if await inp.count():
            await inp.scroll_into_view_if_needed(timeout=8_000)
            await inp.fill(value)
            await inp.press("Tab")

    async def _ensure_rows(self, ctx: ApplyContext, answers_log: dict[str, str]) -> None:
        from ..profile import master
        if not await ctx.page.get_by_text(re.compile(r"^\s*work experience\s*$", re.I)).count():
            return  # not the My Experience step
        items = master.all_items()
        jobs = [i for i in items if i.kind == "experience"][:6]
        schools = [i for i in items if i.kind == "education" and i.organization]
        added_jobs = added_schools = 0
        if not await ctx.page.locator('[data-fkit-id*="--jobTitle"]').count():
            for it in jobs:
                if not await self._click_add(ctx, "Work Experience"):
                    break
                await ctx.human.pause(1.2, 2.0)
                row = await self._last_row(ctx, "jobTitle")
                if not row:
                    break
                await self._fill_text(ctx, row, "jobTitle", it.title)
                await self._fill_text(ctx, row, "companyName", it.organization)
                await self._fill_text(ctx, row, "location", it.location)
                await self._type_date(ctx, row, "startDate", it.start)
                if not it.end or str(it.end).lower() in ("present", "current"):
                    cb = ctx.page.locator(f'[data-fkit-id="{row}--currentlyWorkHere"] input[type="checkbox"]')
                    if await cb.count() and not await cb.first.is_checked():
                        await cb.first.check(force=True)
                else:
                    await self._type_date(ctx, row, "endDate", it.end)
                await self._fill_text(ctx, row, "roleDescription", "\n".join(f"• {b}" for b in (it.bullets or [])[:8])[:1900])
                added_jobs += 1
        if not await ctx.page.locator('[data-fkit-id*="--schoolName"], [data-fkit-id*="--school"]').count():
            for it in schools:
                if not await self._click_add(ctx, "Education"):
                    break
                await ctx.human.pause(1.2, 2.0)
                row = await self._last_row(ctx, "schoolName") or await self._last_row(ctx, "degree")
                if not row:
                    break
                await self._type_date(ctx, row, "firstYearAttended", it.start)
                if it.end:
                    await self._type_date(ctx, row, "lastYearAttended", it.end)
                added_schools += 1
        if added_jobs or added_schools:
            self._trace(ctx, f"My Experience was empty: added {added_jobs} job(s) and {added_schools} school(s) from the profile", always=True)
            answers_log["Work experience rows added"] = str(added_jobs)
            answers_log["Education rows added"] = str(added_schools)

    # ---- education rows: school, degree and field of study come from the master profile, never from Workday's
    # resume parser (CPP Investments 2026-10-14: "Architectural Engineering", "Advanced Diploma in Finance", no school).

    @staticmethod
    def degree_parts(title: str) -> tuple[str, str]:
        """'Bachelor of Technology (B.Tech), Automation Engineering Technology' -> ('Bachelor of Technology', 'Automation
        Engineering Technology'); 'Advanced Diploma, Chemical Engineering Technology (Process Automation)' -> (...)."""
        degree, _, field = title.partition(",")
        degree = re.sub(r"\(.*?\)", "", degree).strip()
        field = re.sub(r"\(.*?\)", "", field).strip()
        return degree, field

    @staticmethod
    def degree_level(text: str) -> str:
        t = text.lower()
        for level, rx in (("doctor", r"doctor|ph\.?d"), ("master", r"master|mba|m\.sc"), ("bachelor", r"bachelor|b\.tech|b\.sc|b\.a\b|undergrad|baccalaur"),
                          ("diploma", r"diploma|college|certificate"), ("associate", r"associate")):
            if re.search(rx, t):
                return level
        return ""

    @classmethod
    def choose_degree(cls, want: str, field: str, options: list[str]) -> str | None:
        """Same level only, and never an option naming a different subject ('Advanced Diploma in Finance' for a chemical
        engineering diploma). Generic wording ('Bachelors', 'Diploma') is preferred to a subject-specific one."""
        level = cls.degree_level(want)
        if not level:
            return None
        field_words = {w for w in re.split(r"[^a-z]+", field.lower()) if len(w) > 3}
        best, score = None, -1.0
        for o in options:
            if cls.degree_level(o) != level:
                continue
            subject = re.search(r"\b(?:in|of)\s+(.+)$", o, re.I)
            subj_words = {w for w in re.split(r"[^a-z]+", subject.group(1).lower()) if len(w) > 3} if subject else set()
            if subj_words and not (subj_words & (field_words | {"technology", "engineering", "applied", "science", "sciences"})):
                continue  # names another subject
            sc = difflib.SequenceMatcher(None, want.lower(), o.lower()).ratio() + (0.3 if not subj_words else 0)
            if want.lower().startswith("advanced") == o.lower().startswith("advanced"):
                sc += 0.2
            if sc > score:
                best, score = o, sc
        return best

    @staticmethod
    def choose_field(field: str, options: list[str]) -> str | None:
        """The closest field of study, only when it shares the core subject words (no 'Architectural' for 'Automation')."""
        words = [w for w in re.split(r"[^a-z]+", field.lower()) if len(w) > 3]
        core = [w for w in words if w not in ("technology", "engineering", "studies", "science", "applied")] or words
        best, score = None, 0.0
        for o in options:
            ol = o.lower()
            if not any(w in ol for w in core):
                continue
            sc = difflib.SequenceMatcher(None, field.lower(), ol).ratio() + 0.1 * sum(w in ol for w in words)
            if sc > score:
                best, score = o, sc
        return best

    GENERIC_FIELDS = ["engineering technology", "engineering technologies", "engineering", "applied science",
                      "applied sciences", "other"]

    GENERIC_RX = [  # most specific first; each is still true for any engineering degree
        r"^engineering technolog(y|ies)(\s*[/,]\s*technicians?)?$",
        r"^(general engineering|engineering,? general|engineering \(general\)|engineering - general)$",
        r"^engineering$",
        r"^applied sciences?$",
        r"^other$",
    ]

    @classmethod
    def choose_generic_field(cls, field: str, options: list[str]) -> str | None:
        """When a tenant's list has no entry for the actual subject: a generic entry that is still true
        ('Engineering Technology', 'General Engineering', 'Engineering', 'Other') — never another discipline."""
        engineering = "engineer" in field.lower()
        clean = {re.sub(r"\s*\(suggested\)\s*$", "", o.strip(), flags=re.I).lower(): o for o in options}
        for rx in cls.GENERIC_RX:
            if "engineering" in rx and not engineering:
                continue
            for low, orig in clean.items():
                if re.match(rx, low):
                    return orig
        return None

    async def _prompt_options(self, ctx: ApplyContext, box, query: str) -> list[str]:
        """Type a search into a Workday prompt, untick anything the search ticked by itself, return the visible options."""
        inp = box.locator("input").first
        pills = box.locator('[data-automation-id="selectedItem"]')
        before = await pills.count()
        await inp.fill("")
        await ctx.human.type(inp, query, typos=False)
        await ctx.page.keyboard.press("Enter")
        await ctx.human.pause(1.6, 2.4)
        if await pills.count() > before:
            await self._remove_pills(ctx, box, keep=before)
        opts = ctx.page.locator('[data-automation-id="promptOption"], [data-automation-id="promptLeafNode"], [role="option"]').filter(visible=True)
        return list(dict.fromkeys(t.strip() for t in await opts.all_inner_texts() if t.strip()))

    async def _set_prompt(self, ctx: ApplyContext, box, queries: list[str], choose) -> str | None:
        await self._remove_pills(ctx, box, keep=0)
        opts_loc = ctx.page.locator('[data-automation-id="promptOption"], [data-automation-id="promptLeafNode"], [role="option"]')
        seen: list[str] = []
        for q in [x for x in dict.fromkeys(queries) if x]:
            options = await self._prompt_options(ctx, box, q)
            seen += [o for o in options if o not in seen]
            pick = choose(options)
            if pick and await self._click_option(ctx, opts_loc.filter(visible=True), pick):
                await ctx.human.pause(0.8, 1.4)
                await ctx.page.keyboard.press("Escape")
                return pick
            await ctx.page.keyboard.press("Escape")
        self._unanswered_options = seen[:30]
        return None

    async def _set_listbox(self, ctx: ApplyContext, box, choose) -> str | None:
        btn = box.locator('button[aria-haspopup="listbox"]').first
        await ctx.page.keyboard.press("Escape")
        await btn.scroll_into_view_if_needed(timeout=10_000)
        await btn.click(timeout=10_000)
        await ctx.human.pause(1.2, 2.0)
        # Only the list this button opened: skill suggestions elsewhere on the page are options too (RBC 2026-10-14).
        controls = await btn.get_attribute("aria-controls")
        sel = f'#{controls} [role="option"]' if controls else '[role="listbox"]:not([data-automation-id="selectedItemList"]) [role="option"]'
        opts_loc = ctx.page.locator(sel).filter(visible=True)
        options = list(dict.fromkeys(t.strip() for t in await opts_loc.all_inner_texts() if t.strip()))
        pick = choose(options)
        if pick and await self._click_option(ctx, opts_loc, pick):
            await ctx.human.pause(0.6, 1.2)
            return pick
        await ctx.page.keyboard.press("Escape")
        self._unanswered_options = options[:30]
        return None

    async def _fix_education_rows(self, ctx: ApplyContext, answers_log: dict[str, str]) -> None:
        from ..profile import master
        try:
            rows = await ctx.page.evaluate("""() => {
                const ids = [...document.querySelectorAll('[data-fkit-id*="--schoolName"], [data-fkit-id*="--school"], [data-fkit-id*="--degree"], [data-fkit-id*="--fieldOfStudy"]')]
                    .map(f => f.getAttribute('data-fkit-id').split('--')[0]);
                return [...new Set(ids)].map(row => {
                    const box = n => document.querySelector('[data-fkit-id="' + row + '--' + n + '"]');
                    const txt = n => { const b = box(n); if (!b) return null;
                        const pills = [...b.querySelectorAll('[data-automation-id="selectedItem"]')].map(p => (p.innerText || '').trim());
                        const btn = b.querySelector('button[aria-haspopup="listbox"]'); const inp = b.querySelector('input[type="text"]:not([data-uxi-widget-type="selectinput"])');
                        return pills.length ? pills.join(' | ') : (btn ? (btn.innerText || '').trim() : (inp ? inp.value : '')); };
                    const year = n => { const y = document.querySelector('[data-fkit-id="' + row + '--' + n + '"] [data-automation-id="dateSectionYear-input"]'); return y ? y.value : ''; };
                    return {row, school: txt('schoolName') ?? txt('school'), degree: txt('degree'), field: txt('fieldOfStudy'),
                            from: year('firstYearAttended'), to: year('lastYearAttended')};
                });
            }""")
        except Exception as error:  # noqa: BLE001
            self._trace(ctx, f"education scan failed: {error}"[:200], always=True)
            return
        if not rows:
            return
        self._unanswered_options: list[str] = []
        items = [it for it in master.all_items() if it.kind == "education"]
        problems: list[tuple[str, str, list[str]]] = []
        # Pair rows with profile items: by the school already on the row, then start year, then order (RBC 2026-10-14:
        # pairing by position put the Mohawk diploma on the McMaster row).
        unused = list(items)
        pairs: list = []
        for r in rows:
            same_school = [it for it in unused if it.organization and same_title_ok(r.get("school"), it.organization)]
            if len(same_school) > 1:  # two degrees from one school (McMaster): the row's years, then its degree level
                by_year = [it for it in same_school if it.start and r.get("from") and str(it.start)[:4] == r["from"]]
                level = self.degree_level(r.get("degree") or "")
                by_level = [it for it in same_school if level and self.degree_level(self.degree_parts(it.title)[0]) == level]
                same_school = by_year or by_level or same_school
            item = (same_school[0] if same_school else None) \
                or next((it for it in unused if it.start and r.get("from") and str(it.start)[:4] == r["from"]), None)
            if item:
                unused.remove(item)
            pairs.append([r, item])
        for pair in pairs:
            if pair[1] is None and unused:
                pair[1] = unused.pop(0)
        for idx, (r, item) in enumerate(pairs):
            if item is None:
                problems.append((f"Education row {idx + 1} (Workday added a degree that is not in your profile: {r.get('degree')})",
                                 "remove the row", []))
                continue
            degree, field = self.degree_parts(item.title)
            row = r["row"]
            self._trace(ctx, f"education {row}: page school={r.get('school')!r} degree={r.get('degree')!r} field={r.get('field')!r} "
                             f"-> profile {item.organization!r} / {degree!r} / {field!r}", always=True)
            # School
            if r.get("school") is not None and item.organization and not same_title_ok(r.get("school"), item.organization):
                box = ctx.page.locator(f'[data-fkit-id="{row}--schoolName"], [data-fkit-id="{row}--school"]').first
                if await box.locator('input[data-uxi-widget-type="selectinput"]').count():
                    org = item.organization
                    pick = await self._set_prompt(ctx, box, [org, org.split()[0]],
                                                  lambda opts: next((o for o in opts if same_title_ok(o, org)), None))
                else:
                    inp = box.locator("input").first
                    await inp.fill(item.organization)
                    await inp.press("Tab")
                    pick = item.organization
                if pick:
                    answers_log[f"{row} school"] = pick
                else:
                    problems.append((f"School for “{item.title}”", item.organization, self._unanswered_options))
            elif r.get("school") is not None and not item.organization and not r.get("school"):
                problems.append((f"School for “{item.title}” (not in your profile)", "", []))
            # Degree
            if r.get("degree") is not None:
                current = r.get("degree") or ""
                if not current or current.lower() == "select one" or self.choose_degree(degree, field, [current]) is None:
                    box = ctx.page.locator(f'[data-fkit-id="{row}--degree"]').first
                    if await box.locator('button[aria-haspopup="listbox"]').count():
                        pick = await self._set_listbox(ctx, box, lambda opts: self.choose_degree(degree, field, opts))
                    else:
                        pick = await self._set_prompt(ctx, box, [degree, degree.split()[0]], lambda opts: self.choose_degree(degree, field, opts))
                    if pick:
                        answers_log[f"{row} degree"] = pick
                    else:
                        problems.append((f"Degree for “{item.title}”", degree, self._unanswered_options))
            # Field of study
            if r.get("field") is not None and field:
                current = r.get("field") or ""
                if not current or "|" in current or self.choose_field(field, [current]) is None:
                    box = ctx.page.locator(f'[data-fkit-id="{row}--fieldOfStudy"]').first
                    words = [w for w in re.split(r"[^A-Za-z]+", field) if len(w) > 3]
                    if await box.locator('input[data-uxi-widget-type="selectinput"]').count():
                        pick = await self._set_prompt(ctx, box, [field, " ".join(words[:2]), words[0] if words else ""],
                                                      lambda opts: self.choose_field(field, opts))
                        if not pick:  # no entry for the subject itself: a generic, still-true entry
                            pick = await self._set_prompt(ctx, box, ["Engineering Technology", "General Engineering", "Engineering", "Applied Science", "Other"],
                                                          lambda opts: self.choose_generic_field(field, opts))
                    elif await box.locator('button[aria-haspopup="listbox"]').count():
                        pick = await self._set_listbox(ctx, box, lambda opts: self.choose_field(field, opts)
                                                       or self.choose_generic_field(field, opts))
                    else:
                        inp = box.locator("input").first
                        await inp.fill(field)
                        await inp.press("Tab")
                        pick = field
                    if pick:
                        answers_log[f"{row} field of study"] = pick
                    else:
                        problems.append((f"Field of study for “{item.title}”", field, self._unanswered_options))
        if problems:
            db.log(f"Education rows need you ({ctx.job.company}): " + "; ".join(p[0] for p in problems)[:300],
                   level="warning", source=self.name, kind="apply", job_id=ctx.job.id)
            raise NeedsInput(problems)

    def _row_date(self, wdg: dict) -> str:
        """Start/end date for a work-experience or education row, from the master profile (MM/DD/YYYY)."""
        from ..profile import master
        from ..engine.matcher import norm
        field = (wdg.get("field") or "").lower()
        want_start = "start" in field or "first" in field or field in ("from",)
        items = master.all_items()
        cand = self._row_item(wdg)
        if cand is None:
            return ""
        raw = cand.start if want_start else cand.end
        if not want_start and (not raw or str(raw).lower() in ("present", "current")):
            return "present"
        if not raw:
            return ""
        m = re.match(r"(\d{4})(?:-(\d{2}))?", str(raw))
        if not m:
            return ""
        return f"{m.group(2) or '01'}/01/{m.group(1)}"

    async def _answer_for(self, ctx: ApplyContext, label: str, options: list[str]) -> str:
        """An answer for a Workday list: first against the options, then the raw rule answer (so "Mobile" can be
        matched to "Mobile Phone" by pick_option). A question nobody can answer comes back empty, not raised."""
        from ..engine.questions import NeedsHuman
        for opts in (options, None):
            try:
                value = await ctx.answer(Field(label, "select" if opts else "text", opts, True))
            except NeedsHuman:
                value = ""
            if value:
                if options and not pick_option(value, options):
                    # Tenant-specific vocabularies: "Mobile" is "Personal Primary" at BMO/CPP, "Cell" elsewhere.
                    for alt in SYNONYMS.get(value.strip().lower(), []):
                        if pick_option(alt, options):
                            return alt
                return value
        return ""

    async def _reserve_widgets(self, ctx: ApplyContext) -> None:
        """Mark Workday's search prompts, listbox buttons and the phone input as handled, so the generic filler
        doesn't type into a prompt's search box (which clears the selection) or format the phone its own way."""
        try:
            await ctx.page.evaluate("""() => document.querySelectorAll(
                'input[data-uxi-widget-type="selectinput"], [data-automation-id="multiselectInputContainer"] input, '
                + 'input[name="phoneNumber"], input[id^="phoneNumber"]'
            ).forEach(el => el.setAttribute('data-rb-done', '1'))""")
        except Exception:  # noqa: BLE001
            pass

    async def _visible(self, loc):
        """First visible element of a locator (Workday keeps hidden twins of some inputs)."""
        n = await loc.count()
        for i in range(n):
            if await loc.nth(i).is_visible():
                return loc.nth(i)
        return loc.first if n else None

    def _trace(self, ctx: ApplyContext, msg: str, always: bool = False) -> None:
        """Form-state trace: on by default only for stops; set WORKDAY_TRACE=1 in the environment for every step."""
        import os
        if always or os.environ.get("WORKDAY_TRACE"):
            db.log(f"[wd] {msg}"[:300], source=self.name, kind="apply", job_id=ctx.job.id)

    async def _form_state(self, ctx: ApplyContext) -> str:
        """label → current value for every form field on the page (prompt pills, inputs, radios)."""
        js = """() => [...document.querySelectorAll('[data-automation-id^="formField-"]')].map(f => {
            const label = ((f.querySelector('label')||{}).innerText||'').replace(/\\*/g,'').trim().slice(0,40);
            const pills = [...f.querySelectorAll('[data-automation-id="selectedItem"], [data-automation-id^="selectedItem"]')].map(p => p.innerText.trim()).join('/');
            const btn = f.querySelector('button[aria-haspopup="listbox"]');
            const inp = f.querySelector('input:not([type="radio"]):not([type="checkbox"]), textarea');
            const radio = [...f.querySelectorAll('input[type="radio"]')].find(r => r.checked || r.getAttribute('aria-checked') === 'true');
            const v = pills || (btn ? btn.innerText.trim() : '') || (inp ? inp.value : '') || (radio ? (f.querySelector('label[for="'+radio.id+'"]')||{}).innerText : '');
            return label + '=' + String(v||'').slice(0,30);
        }).join(' | ')"""
        try:
            return await ctx.page.evaluate(js)
        except Exception as error:  # noqa: BLE001
            return f"(state failed: {error})"

    async def _dump_fields(self, ctx: ApplyContext, labels: list[str]) -> str:
        """Debug aid: save the flagged form containers' markup (attributes only, no values) to data/debug/."""
        from ..config import DATA_DIR
        import time
        js = """(labels) => [...document.querySelectorAll('[data-automation-id^="formField-"]')]
            .filter(f => { const l = ((f.querySelector('label')||{}).innerText||'').replace(/\\*/g,'').trim();
                           return labels.length === 0 || labels.some(x => l.toLowerCase().includes(x.toLowerCase())); })
            .map(f => f.outerHTML.replace(/value="[^"]*"/g, 'value="…"').slice(0, 6000)).join('\\n\\n<!-- ---- -->\\n\\n')"""
        try:
            html = await ctx.page.evaluate(js, labels)
            out = DATA_DIR / "debug"; out.mkdir(parents=True, exist_ok=True)
            path = out / f"workday_{ctx.job.id}_{int(time.time())}.html"
            path.write_text(html or "(no matching containers)")
            return str(path)
        except Exception as error:  # noqa: BLE001
            return f"dump failed: {error}"

    async def _next(self, ctx: ApplyContext) -> bool:
        """Click the step's Save and Continue / Next / Submit button."""
        btn = ctx.page.locator(A["next"])
        if not await btn.count():
            btn = ctx.page.get_by_role("button", name=re.compile(r"save and continue|^next$|^continue$|^submit$", re.I))
        if await btn.count():
            target = btn.first
            try:
                self._trace(ctx, f"next: clicking '{(await target.inner_text(timeout=1000)).strip()[:30]}'")
            except Exception:  # noqa: BLE001
                pass
            await target.scroll_into_view_if_needed()
            await target.click()  # Playwright's click waits for actionability (the bar is sticky; mouse math misses it)
            await ctx.human.pause(2, 4)
            return True
        return False

    async def _account(self, ctx: ApplyContext) -> ApplyResult | None:
        """Create the candidate-home account on this tenant, or sign in if it exists. Email verification is yours."""
        email, password = self._credentials(ctx)
        if not email or not password:
            raise ManualRequired("set contact.email in answers.yaml (and WORKDAY_PASSWORD in .env as fallback) for Workday applications")
        legacy = env().workday_password

        async def fill_login(create: bool, pw: str = "") -> None:
            nonlocal password
            password = pw or password
            await ctx.human.type(ctx.page.locator(A["email"]).filter(visible=True).first, email, typos=False)
            await ctx.human.type(ctx.page.locator(A["password"]).filter(visible=True).first, password, typos=False)
            if create:
                verify = ctx.page.locator(A["verify"])
                if await verify.count():
                    await ctx.human.type(verify.first, password, typos=False)
                terms = ctx.page.locator(A["terms"])
                if await terms.count() and not await terms.first.is_checked():
                    await ctx.human.check(terms.first)
            await ctx.human.pause(0.8, 1.6)
            btn = ctx.page.locator(A["create"] if create else A["signin"])
            if await btn.count():
                await ctx.human.click(btn.first)
            else:
                await click_button(ctx, "create account" if create else "sign in")
            await ctx.human.pause(3, 5)

        try:  # Workday is a single-page app: the account form appears a few seconds after the click
            await ctx.page.wait_for_selector(f'{A["email"]}, {A["file"]}, [data-automation-id="progressBar"]', timeout=20_000)
        except Exception:  # noqa: BLE001
            pass
        email_box = ctx.page.locator(A["email"]).filter(visible=True)
        for _ in range(5):  # progress bar renders before the form fields
            # Visible only: Thomson Reuters keeps a hidden email field in the page behind 'Sign in with email' (2026-10-14).
            if await email_box.count():
                break
            # Some tenants (CPP Investments, Thomson Reuters) show Apple/Google first and hide the email form behind a
            # button; its automation id is stable, and the cookie banner can sit on top of it.
            for accept in ('[data-automation-id="legalNoticeAcceptButton"]',):
                banner = ctx.page.locator(accept).filter(visible=True)
                if await banner.count():
                    try:
                        await banner.first.click(timeout=4_000)
                    except Exception:  # noqa: BLE001
                        pass
            by_id = ctx.page.locator('[data-automation-id="SignInWithEmailButton"], [data-automation-id="signInWithEmailButton"]').filter(visible=True)
            clicked = False
            if await by_id.count():
                try:
                    await by_id.first.click(timeout=8_000)
                    clicked = True
                except Exception as error:  # noqa: BLE001
                    self._trace(ctx, f"'Sign in with email' click failed: {error}"[:200], always=True)
            if not clicked:
                clicked = await click_button(ctx, r"(sign in|sign up|log in|create (an )?account|continue|register) with email|use (my )?email")
            self._trace(ctx, f"account step: email form hidden, 'with email' button clicked={clicked}", always=True)
            await ctx.human.pause(2, 3.5)
        if not await email_box.count():
            if await ctx.page.locator(A["email"]).count():
                raise ManualRequired("Workday sign-in form is hidden behind a button the bot could not find")
            return None  # already signed in on this tenant (persistent profile)
        creating = bool(await ctx.page.locator(A["create"]).count())

        async def settled() -> str:
            """Wait for Workday to finish the redirect after Create Account / Sign In (it shows a spinner for a
            while): returns 'verify', 'login' (sign-in form showing again), 'form' (the application steps) or 'spinner'."""
            for _ in range(20):  # ≤ ~45 s
                text = await self._page_text(ctx) + " " + " ".join(await self._errors(ctx))
                if re.search(VERIFY_RE, text, re.I):
                    return "verify"
                if await ctx.page.locator(A["email"]).count():
                    return "login"
                if await ctx.page.locator(f'{A["file"]}, {A["next"]}, [data-automation-id="formField-"], [data-automation-id^="formField"]').count():
                    return "form"
                await ctx.human.pause(1.8, 2.6)
            return "spinner"

        await fill_login(create=creating)
        outcome = await settled()
        state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
        if outcome == "login" and creating and state != "exists" and not await self._errors(ctx):
            # Account created, Workday bounced to its sign-in page: sign in with the same password.
            await fill_login(create=False)
            outcome = await settled()
            state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
        if outcome == "login" and not creating and state != "verify":
            # Sign-in form shown first and we have no account here yet: take the "Create Account" link.
            link = ctx.page.locator('[data-automation-id="createAccountLink"]')
            if await link.count():
                await ctx.human.click(link.first)
            else:
                await click_button(ctx, r"^create account$|create an account|sign up|register")
            await ctx.human.pause(2, 3)
            if await ctx.page.locator(A["create"]).count():
                creating = True
                await fill_login(create=True)
                outcome = await settled()
                state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
                if outcome == "login" and state != "exists" and not await self._errors(ctx):
                    await fill_login(create=False)
                    outcome = await settled()
                    state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
        if outcome == "verify":
            state = "verify"
        if state == "exists" and creating:
            link = ctx.page.locator(A["signin_link"])
            if await link.count():
                await ctx.human.click(link.first)
            else:
                await click_button(ctx, "sign in")
            await ctx.human.pause(2, 3)
            await fill_login(create=False)
            await settled()
            state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
            if await ctx.page.locator(A["email"]).count() and legacy and legacy != password:
                # Account predates per-tenant passwords: try the shared .env password, then keep it for this tenant.
                await fill_login(create=False, pw=legacy)
                await settled()
                if not await ctx.page.locator(A["email"]).count():
                    remember_password(self._tenant(ctx), email, legacy)
                state = account_state(await self._page_text(ctx) + " " + " ".join(await self._errors(ctx)))
        if state == "verify":
            # The tenant emailed a verification link/code to your Gmail. You click/type it; the bot waits.
            res = await self._wait_for_you(ctx, r"autofill with resume|my information|upload", "emailed an account verification to your Gmail",
                                           "open that email and verify, then come back to the tab")
            if not res.submitted:
                return res
        if await ctx.page.locator(A["email"]).count():
            errors = await self._errors(ctx)
            # Keep the page's buttons/links for diagnosis (which "create account" control this tenant uses).
            try:
                controls = await ctx.page.evaluate("""() => [...document.querySelectorAll('button, a, [role=button]')]
                    .map(e => (e.getAttribute('data-automation-id') || '') + ':' + (e.innerText || '').trim().slice(0, 40))
                    .filter(t => t.length > 1).slice(0, 40).join(' | ')""")
            except Exception:  # noqa: BLE001
                controls = ""
            self._trace(ctx, f"account step controls: {controls}", always=True)
            return ApplyResult(False, "Workday account step failed: " + ("; ".join(errors[:3]) if errors else "still on the sign-in page"))
        return None

    async def _wait_for_you(self, ctx: ApplyContext, success: str, what: str, todo: str) -> ApplyResult:
        res = await super()._wait_for_you(ctx, success, what, todo)
        key = "workday_handoff_timeouts"
        if res.submitted:
            db.kv_set(key, 0)
            return res
        n = int(db.kv_get(key, 0) or 0) + 1
        db.kv_set(key, n)
        if n >= 2:
            from ..engine.pacing import Gate
            from ..notify import telegram
            Gate.set_paused(self.name, True, "two Workday hand-offs timed out in a row")
            db.kv_set(key, 0)
            db.log("Workday paused: two hand-offs timed out in a row — resume it when you're at the Mac",
                   level="warning", source=self.name, kind="control")
            await telegram.send("⏸ <b>Workday paused</b> — two hand-offs timed out in a row. Send “resume workday” when you're at the Mac.")
        return res

    def _guessed(self, ctx: ApplyContext) -> list[tuple[str, str, list[str]]]:
        """Answers the AI guessed (not from your profile, config or memory) — these never go out on Workday unasked."""
        log = getattr(ctx.answer, "log", {}) or {}
        # My Experience "Role Description" boxes are written from the master profile record for that row (the same
        # source as the resume), not a guess about Ammar — they don't stop the submission (CIBC 2026-10-13).
        return [(q, (v or {}).get("answer", ""), []) for q, v in log.items()
                if str((v or {}).get("origin", "")).startswith("llm") and (v or {}).get("answer")
                and not re.fullmatch(r"\s*(role|job|position) description\s*", q or "", re.I)]

    async def _fill_page(self, ctx: ApplyContext, answers_log: dict[str, str]) -> None:
        """Fill one Workday step: generic fields, then Workday's own widgets, then the phone (national digits)."""
        await self._reserve_widgets(ctx)
        answers_log.update(await fill_form(ctx, "main"))
        self._trace(ctx, "after fill_form: " + await self._form_state(ctx))
        await self._ensure_rows(ctx, answers_log)
        await self._fix_experience_rows(ctx, answers_log)
        await self._fix_education_rows(ctx, answers_log)
        await self._fill_textareas(ctx, answers_log)
        widgets_done = await self._fix_widgets(ctx, only_errors=False)
        for label in widgets_done:
            answers_log[label] = "(selected from Workday list)"
        if widgets_done:
            await self._fill_textareas(ctx, answers_log, force=True)  # boxes revealed by an answer
        if widgets_done:
            # A prompt selection re-renders the form and can clear radios/text filled before it.
            await self._reserve_widgets(ctx)
            answers_log.update(await fill_form(ctx, "main"))
            self._trace(ctx, f"after widgets {widgets_done}: " + await self._form_state(ctx))
        # Answers reveal follow-up questions (RBC 2026-10-14: the sponsorship question appears only after
        # 'Are you legally eligible…' is answered), and a list that didn't open on the first try deserves another:
        # repeat the pass while it still fills something (at most twice more).
        for _ in range(2):
            if not widgets_done:
                break
            widgets_done = await self._fix_widgets(ctx, only_errors=False)
            for label in widgets_done:
                answers_log[label] = "(selected from Workday list)"
            if widgets_done:
                await self._fill_textareas(ctx, answers_log, force=True)
        # Resume autofill sometimes drops resume text into the address block (Interac: "24/7 Operations"): the
        # address always comes from config, so overwrite whatever is there.
        contact = answers().get("contact", {}) or {}
        for name, key in (("addressLine1", "address"), ("addressLine2", "address_line2"), ("city", "city"),
                          ("postalCode", "postal_code")):
            want = str(contact.get(key) or "").strip()
            if not want:
                continue
            inp = await self._visible(ctx.page.locator(f'input[name="{name}"], [data-automation-id="formField-{name}"] input'))
            if inp is not None and (await inp.input_value() or "").strip() != want:
                await inp.scroll_into_view_if_needed()
                await inp.fill(want)
                await inp.press("Tab")
                answers_log[name] = want
        # Only the real phone input: id^="phoneNumber" also matches the country-code search box and the extension.
        phone = await self._visible(ctx.page.locator('input[name="phoneNumber"], [data-automation-id="formField-phoneNumber"] input:not([type="hidden"]), input[data-automation-id="phone-number"]'))
        if phone is not None:
            raw = re.sub(r"\D", "", (answers().get("contact", {}) or {}).get("phone", ""))
            national = raw[-10:] if len(raw) >= 10 else raw
            before = (await phone.input_value() or "").strip()
            if national and before != national:
                await phone.scroll_into_view_if_needed()
                await phone.fill(national)  # Playwright's fill: focuses via the DOM, unaffected by the sticky footer
                await phone.press("Tab")
                await ctx.human.pause(0.5, 1)
                answers_log["Phone Number"] = national

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        job = ctx.job
        await self._open_and_read(ctx, job.apply_url or job.url.rstrip("/") + "/apply")
        if await page_has_text(ctx, CLOSED_RE, timeout=2):
            raise PostingClosed(ctx.page.url)
        # A stopped attempt leaves a draft: Workday either offers to continue it or opens straight into the step
        # form (our answers are saved in it). Either way, skip the "how to apply" choice.
        in_form = bool(await ctx.page.locator(f'{A["next"]}, [data-automation-id="progressBar"], [data-automation-id^="formField"]').count())
        if in_form:
            self._trace(ctx, "resuming the saved draft")
        elif await click_button(ctx, r"^continue( application)?$|resume application|continue where"):
            await ctx.human.pause(2.5, 4.5)
        # Step 0: how to apply → upload the tailored resume so Workday pre-fills experience.
        elif not await click_button(ctx, "autofill with resume"):
            link = ctx.page.locator('a[href*="autofillWithResume"], [data-automation-id="autofillWithResume"]')
            if await link.count():
                await ctx.human.click(link.first)
            elif not await click_button(ctx, "apply manually"):
                return ApplyResult(False, "no Autofill/Apply Manually option on the apply page")
        await ctx.human.pause(2.5, 4.5)
        await dismiss_cookies(ctx)
        early = await self._account(ctx)
        if early is not None:
            return early
        answers_log: dict[str, str] = {}
        self._unanswered: dict[str, list[str]] = {}
        last_heading = ""
        stuck_on = ""  # the step already given one extra Save and Continue
        reloads = 0
        for page_no in range(MAX_PAGES):
            await guards.check_page(ctx.page)
            for _ in range(20):  # spinner between steps: wait for real content (fields / upload / sign-in), not just the progress bar
                if await ctx.page.locator(f'{A["file"]}, [data-automation-id^="formField"], {A["email"]}').count() \
                        or await page_has_text(ctx, SUCCESS_RE + "|" + VERIFY_RE, timeout=0.5):
                    break
                await ctx.human.pause(1.5, 2.5)
            text = await self._page_text(ctx)
            if re.search(r"something went wrong|please refresh the page", text, re.I) and reloads < 2:
                # Workday's own error page; the draft survives a reload.
                reloads += 1
                self._trace(ctx, "Workday error page; reloading", always=True)
                await ctx.page.reload(wait_until="domcontentloaded")
                await ctx.human.pause(4, 7)
                continue
            if re.search(VERIFY_RE, text, re.I):
                res = await self._wait_for_you(ctx, r"autofill with resume|my information|upload|save and continue",
                                               "emailed an account verification to your Gmail", "open that email and verify, then come back to the tab")
                if not res.submitted:
                    return res
                text = await self._page_text(ctx)
            if re.search(SUCCESS_RE, text, re.I):
                return ApplyResult(True, "confirmation page seen", extra={"answers": answers_log})
            upload = ctx.page.locator(A["file"])
            if await upload.count() and "resume" in text.lower() and not answers_log.get("Resume"):
                await ctx.human.upload(upload.first, str(ctx.materials.resume_pdf))
                answers_log["Resume"] = ctx.materials.resume_pdf.name
                await ctx.human.pause(4, 7)  # parsing
            await self._fill_page(ctx, answers_log)
            await self._eeo_guard(ctx)
            heading = await self._step_signature(ctx, text)
            is_review = bool(re.match(r"review", heading, re.I)) or (
                bool(re.search(r"\breview\b", text[:400], re.I)) and await page_has_text(ctx, r"^submit$|submit application", timeout=1))
            if is_review:
                if ctx.dry_run:
                    return ApplyResult(False, "dry run: reached the Review step, not submitted", extra={"answers": answers_log})
                guessed = self._guessed(ctx)
                if guessed:
                    # Ammar's rule for Workday: nothing filled from an assumption is submitted; ask him first.
                    raise NeedsInput(guessed)
                await ctx.human.pause(3, 6)
            if heading == last_heading:
                flagged = await self._error_fields(ctx)
                if not flagged and stuck_on != heading:
                    # Nothing flagged: the click most likely landed on a list left open over the button (Autodesk
                    # 2026-10-14, Ethnicity). Close popups and press Save and Continue once more.
                    stuck_on = heading
                    self._trace(ctx, "did not advance, nothing flagged: closing popups and retrying Save and Continue", always=True)
                    for _ in range(2):
                        await ctx.page.keyboard.press("Escape")
                        await asyncio.sleep(0.3)
                    try:
                        await ctx.page.locator("body").click(position={"x": 5, "y": 5}, timeout=3_000)
                    except Exception:  # noqa: BLE001
                        pass
                    last_heading = ""
                    if await self._next(ctx):
                        await ctx.human.pause(3, 5)
                        continue
                self._trace(ctx, "did not advance; state: " + await self._form_state(ctx), always=True)
                await self._dump_fields(ctx, [])
                flagged = flagged or ["this step did not advance after Save and Continue"]
                raise NeedsInput([(lbl, "", []) for lbl in flagged])
            last_heading = heading
            db.log(f"Workday step {page_no + 1}: {heading}", source=self.name, kind="apply", job_id=ctx.job.id)
            if not await self._next(ctx):
                await ctx.human.pause(8, 12)  # a slow step render: one more look before giving up
                if not await self._next(ctx):
                    return ApplyResult(False, f"stopped at step {page_no + 1}: no Save and Continue / Next button on “{heading[:80]}” ({ctx.page.url[-60:]})",
                                       extra={"answers": answers_log})
            await ctx.human.pause(2, 4)
            for _ in range(8):  # give Workday time to validate or move to the next step
                if await self._errors(ctx) or await self._step_signature(ctx, "") != heading \
                        or await page_has_text(ctx, SUCCESS_RE, timeout=0.5):
                    break
                await ctx.human.pause(1.5, 2.5)
            errors = await self._errors(ctx)
            if errors:
                # Workday flagged fields: fix its own widgets once, press again; still flagged → ask Ammar, don't loop.
                await self._fill_textareas(ctx, answers_log, force=True)
                fixed = await self._fix_widgets(ctx, only_errors=True)
                for label in fixed:
                    answers_log[label] = "(selected from Workday list)"
                if fixed:
                    await self._fill_textareas(ctx, answers_log, force=True)  # boxes revealed by an answer
                if fixed:
                    await self._next(ctx)
                    await ctx.human.pause(2, 4)
                    errors = await self._errors(ctx)
                if errors:
                    flagged = await self._error_fields(ctx) or [e[:80] for e in errors[:4]]
                    self._trace(ctx, "still flagged; state: " + await self._form_state(ctx), always=True)
                    dump = await self._dump_fields(ctx, [])
                    db.log(f"Workday fields still flagged ({'; '.join(flagged)[:120]}); markup saved to {dump}",
                           level="warning", source=self.name, kind="apply", job_id=ctx.job.id)
                    raise NeedsInput([(lbl, "", self._unanswered.get(lbl, [])) for lbl in flagged])
            if is_review and await self._confirmed(ctx, SUCCESS_RE, timeout=25):
                app_id = application_id(await self._page_text(ctx))
                return ApplyResult(True, "confirmation page seen" + (f" (application {app_id})" if app_id else ""),
                                   extra={"answers": answers_log, "application_id": app_id})
            if is_review:
                try:
                    await guards.check_page(ctx.page)
                except guards.ChallengeDetected:
                    return await self._wait_for_you(ctx, SUCCESS_RE, "is showing a CAPTCHA puzzle", "solve the puzzle there")
        if await page_has_text(ctx, SUCCESS_RE, timeout=3):
            return ApplyResult(True, "confirmation page seen", extra={"answers": answers_log})
        return ApplyResult(False, f"no confirmation after {MAX_PAGES} steps", extra={"answers": answers_log})


class External(Workday):
    name = "external"

    def sites(self):
        return []

    async def discover(self, titles: list[str]) -> list[JobData]:
        return []  # company career sites arrive via rerouting from LinkedIn/Indeed

    async def apply(self, ctx: ApplyContext) -> ApplyResult:
        raise ManualRequired("company career site: apply there yourself")
