"""Generic application-form filler shared by every source.

Scans a form container for fields, works out each field's label/type/options in the page,
asks the Answerer, and fills with human-like input. Collects every unanswerable required
question and raises NeedsInput once, so you answer them all in one review.
"""
from __future__ import annotations

import asyncio
import random
import re
from typing import TYPE_CHECKING

from playwright.async_api import TimeoutError as PlaywrightTimeout

from .. import db
from ..config import answers
from ..engine.questions import WORK_HISTORY_RE, Field, NeedsHuman, from_memory
from .base import ApplyContext, ManualRequired, NeedsInput

if TYPE_CHECKING:
    from playwright.async_api import Locator

SCAN_JS = r"""
([selector, start]) => {
  const roots = [...document.querySelectorAll(selector)];
  const root = { querySelectorAll: (q) => { const seen = new Set(), out = [];
    for (const r of (roots.length ? roots : [document.body])) for (const el of r.querySelectorAll(q))
      if (!seen.has(el)) { seen.add(el); out.push(el); }
    return out; } };
  const vis = el => { if (!el) return false; const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const clean = t => (t || '').replace(/\s+/g, ' ').trim().slice(0, 400);
  const textOf = el => { const c = el.cloneNode(true);
    c.querySelectorAll('input,select,textarea,option,button,[role=listbox]').forEach(x => x.remove()); return clean(c.innerText); };
  const labelFor = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = textOf(l); }
    if (!t && el.getAttribute('aria-labelledby'))
      t = el.getAttribute('aria-labelledby').split(/\s+/).map(i => textOf(document.getElementById(i) || document.createElement('i'))).join(' ');
    if (!t) t = el.getAttribute('aria-label') || '';
    if (!t) { const l = el.closest('label'); if (l) t = textOf(l); }
    if (!t) { let p = el.parentElement; for (let i = 0; i < 4 && p && !t; i++) { t = textOf(p); p = p.parentElement; } }
    if (!t) t = el.placeholder || el.name || '';
    // "Start Date" inside the education block is when you studied, not when you can start the job.
    if (el.closest('.ashby-application-form-input-education-entry')) t = 'Education ' + t;
    return clean(t);
  };
  const groupLabel = el => {
    const fs = el.closest('fieldset, [role=radiogroup], [role=group]');
    if (fs) { const lg = fs.querySelector('legend, [id$=label], label:not(:has(input))');
      if (lg) return textOf(lg);
      if (fs.getAttribute('aria-labelledby')) { const x = document.getElementById(fs.getAttribute('aria-labelledby')); if (x) return textOf(x); }
      if (fs.getAttribute('aria-label')) return clean(fs.getAttribute('aria-label')); }
    let p = el.parentElement; for (let i = 0; i < 6 && p; i++) {
      const prev = p.previousElementSibling; if (prev && textOf(prev)) return textOf(prev); p = p.parentElement; }
    return '';
  };
  const isReq = el => {
    if (/\(optional\)/i.test(labelFor(el)) || /\(optional\)/i.test(groupLabel(el))) return false;
    const entry = el.closest('.ashby-application-form-field-entry');
    const label = entry?.querySelector('label');
    return !!(el.required || el.getAttribute('aria-required') === 'true' ||
      /\*\s*$/.test(labelFor(el)) || /\*\s*$/.test(groupLabel(el)) ||
      el.closest('[class*=required i]') || label?.matches('[class*=required i]') ||
      // Ashby checkbox groups: the asterisk class sits on the question title, a sibling of the option.
      el.closest('fieldset')?.querySelector(':scope > label[class*=required i], :scope > legend[class*=required i]'));
  };
  const isPlaceholder = o => !o || !o.value || /^(select|choose|--|please)/i.test(o.text.trim());
  const out = []; const groups = {}; let n = start;
  const stableSelector = el => {
    if (el.id) return `#${CSS.escape(el.id)}`;
    if (el.name) {
      // Radios/checkboxes of one question share a name: the value tells them apart.
      const byName = `${el.tagName.toLowerCase()}[name="${CSS.escape(el.name)}"]`;
      return document.querySelectorAll(byName).length > 1 && el.getAttribute('value')
        ? `${byName}[value="${CSS.escape(el.getAttribute('value'))}"]` : byName;
    }
    const entry = el.closest('[data-field-path]');
    if (entry) {
      // One entry can hold several boxes (Ashby education: school search, month and year menus): say which.
      const tag = el.tagName.toLowerCase(), base = `[data-field-path="${CSS.escape(entry.getAttribute('data-field-path'))}"] ${tag}`;
      const same = [...entry.querySelectorAll(tag)];
      return same.length > 1 ? `${base} >> nth=${same.indexOf(el)}` : base;
    }
    return `[data-rb-id="${el.getAttribute('data-rb-id')}"]`;
  };
  root.querySelectorAll('input, select, textarea').forEach(el => {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) return;
    if (el.hasAttribute('data-rb-done')) return;
    // Hidden companion inputs used only for validation (react-select's "requiredInput" next to each
    // dropdown) are not fields a person fills; typing into them hangs.
    if (!['radio', 'checkbox', 'file'].includes(type) &&
        (el.getAttribute('aria-hidden') === 'true' || /requiredinput/i.test(el.className || ''))) return;
    const shown = vis(el) || (el.labels && [...el.labels].some(vis)) || type === 'file';
    if (!shown || el.disabled) return;
    const id = String(n++); el.setAttribute('data-rb-id', id);
    if (type === 'radio' || (type === 'checkbox' && el.name && document.querySelectorAll(`input[type=checkbox][name="${CSS.escape(el.name)}"]`).length > 1)) {
      const key = type + ':' + (el.name || groupLabel(el));
      groups[key] = groups[key] || { kind: type === 'radio' ? 'radio' : 'checkgroup', label: groupLabel(el) || el.name,
        required: false, options: [], ids: [], selectors: [], checked: [] };
      const g = groups[key]; g.options.push(labelFor(el)); g.ids.push(id); g.selectors.push(stableSelector(el)); if (el.checked) g.checked.push(labelFor(el));
      g.required = g.required || isReq(el);
      return;
    }
    const f = { id, kind: el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : type,
      label: labelFor(el), required: isReq(el),
      value: el.type === 'checkbox' ? String(el.checked)
        : el.tagName === 'SELECT' ? (isPlaceholder(el.options[el.selectedIndex]) ? '' : el.value) : (el.value || ''),
      role: el.getAttribute('role') || '', name: el.name || '', accept: el.getAttribute('accept') || '', selector: stableSelector(el),
      group: type === 'checkbox' ? groupLabel(el) : '' };
    if (el.tagName === 'SELECT') f.options = [...el.options].filter(o => !isPlaceholder(o)).map(o => o.text.trim());
    if (f.role === 'combobox' || el.getAttribute('aria-autocomplete') === 'list') f.kind = 'combobox';
    out.push(f);
  });
  // Ashby yes/no controls are buttons backed by an invisible checkbox.
  root.querySelectorAll('.ashby-application-form-input-yesno').forEach(group => {
    const buttons = [...group.querySelectorAll('button[data-option]')].filter(vis);
    if (!buttons.length) return;
    const entry = group.closest('.ashby-application-form-field-entry');
    const ids = buttons.map(el => { const id = String(n++); el.setAttribute('data-rb-id', id); return id; });
    out.push({kind: 'radio', label: textOf(entry?.querySelector('label') || group),
      required: isReq(buttons[0]), options: buttons.map(el => clean(el.innerText)), ids, selectors: buttons.map(stableSelector),
      checked: buttons.filter(el => el.getAttribute('aria-pressed') === 'true').map(el => clean(el.innerText))});
  });
  // Generic button-style choices (any site): a labelled field whose only controls are 2–4 short
  // buttons like Yes / No / Not sure. Skip groups already captured above.
  const CHOICE = /^(yes|no|not sure|maybe|prefer not to say|n\/a)$/i;
  document.querySelectorAll('[data-rb-group]').forEach(e => e.removeAttribute('data-rb-group'));
  root.querySelectorAll('button[type=button], [role=radio]').forEach(btn => {
    if (btn.closest('.ashby-application-form-input-yesno') || !CHOICE.test(clean(btn.innerText))) return;
    const holder = btn.parentElement;
    if (!holder || holder.hasAttribute('data-rb-group')) return;
    const buttons = [...holder.querySelectorAll(':scope > button, :scope > [role=radio]')].filter(vis);
    if (buttons.length < 2 || buttons.length > 4 || !buttons.every(b => CHOICE.test(clean(b.innerText)))) return;
    holder.setAttribute('data-rb-group', '1');
    let field = holder.parentElement, label = '';
    for (let i = 0; i < 4 && field && !label; i++, field = field.parentElement) {
      const l = field.querySelector('label, legend, [id$=label]');
      if (l && !holder.contains(l)) label = textOf(l);
    }
    const ids = buttons.map(el => { const id = String(n++); el.setAttribute('data-rb-id', id); return id; });
    out.push({kind: 'radio', label: label || 'Yes/No question', required: /\*\s*$/.test(label) || isReq(buttons[0]),
      options: buttons.map(el => clean(el.innerText)), ids, selectors: buttons.map(stableSelector),
      checked: buttons.filter(el => el.getAttribute('aria-pressed') === 'true' || el.getAttribute('aria-checked') === 'true')
        .map(el => clean(el.innerText))});
  });
  Object.values(groups).forEach(g => out.push(g));
  return out;
}
"""

CONSENT_RE = re.compile(r"(i )?(agree|consent|acknowledge|certify|confirm).{0,80}(privacy|terms|policy|accurate|true|processing|data)", re.I)
# Signing away legal rights is never implied by "application consent": you decide each one.
LEGAL_WAIVER_RE = re.compile(r"arbitration|class.action|jury trial|waive|non-?compete|bound by the terms|"
                             r"confidential(ity)? (information|agreement)|non.?disclosure|\bnda\b", re.I)
SKIP_CHECKBOX_RE = re.compile(r"follow|newsletter|marketing|job alerts?|subscribe|updates", re.I)


def _consent_answer(label: str) -> bool | None:
    """Your answer from review for a consent box: True = check, False = leave it, None = not answered yet."""
    answer = from_memory(Field(label, "checkbox"))
    if not answer:
        return None
    return bool(re.match(r"\s*(check|yes|y\b|agree|i agree|ok|true)", answer, re.I))


def _group_consent(option: str, consent_ok: bool, company: str) -> bool | None:
    """One box in a group of consent boxes: True = tick, False = leave, None = not a consent you've decided."""
    from ..engine.questions import key_is_legal, screening_answer
    if LEGAL_WAIVER_RE.search(option) or key_is_legal(option):
        agree = _consent_answer(option)
        if agree is None:
            matched, val = screening_answer(Field(option, "checkbox", ["Yes", "No"]), company)
            agree = True if matched and val.lower().startswith("y") else None
        return agree
    if CONSENT_RE.search(option):
        return True if consent_ok else _consent_answer(option)
    return None


def _file_role(label: str, name: str, selector: str = "") -> str:
    # Greenhouse labels the upload button just "Attach"; its id (#resume, #cover_letter) says what it is.
    s = f"{label} {name} {selector}".lower()
    if re.search(r"cover", s):
        return "cover"
    if re.search(r"resume|cv|curriculum", s):
        return "resume"
    return "other"


async def _clickable(ctx: ApplyContext, loc: "Locator") -> "Locator":
    """Styled radios/checkboxes hide the <input>; click its label instead."""
    if await loc.is_visible():
        return loc
    label = loc.locator("xpath=ancestor::label[1]")
    if await label.count():
        return label
    el_id = await loc.get_attribute("id")
    if el_id:
        return ctx.page.locator(f'label[for="{el_id}"]')
    return loc


OPTION_SEL = "[role=option]:visible, [role=listbox] [class*=option]:visible"


def _flat(text: str) -> str:
    """'University of Toronto\nCanada\nutoronto.ca' → 'University of Toronto, Canada, utoronto.ca'."""
    return ", ".join(line.strip() for line in text.splitlines() if line.strip())


async def _visible_options(ctx: ApplyContext) -> list[str]:
    return [o for o in map(_flat, await ctx.page.locator(OPTION_SEL).all_inner_texts()) if o]


SEARCH_BOX_RE = re.compile(r"locat|city|where .{0,20}(based|live|located)|address|residence|school|university", re.I)


async def _combobox_options(ctx: ApplyContext, loc: "Locator", label: str = "") -> list[str]:
    """The dropdown's choices. Some (Ashby) only list them after you start typing, so probe with a letter."""
    await ctx.human.click(loc)
    await asyncio.sleep(random.uniform(0.4, 0.9))
    opts = await _visible_options(ctx)
    if not opts and not SEARCH_BOX_RE.search(label):  # place/school boxes are searches, not menus
        seen: list[str] = []
        for probe in ("e", "a"):
            await loc.fill(probe)
            await asyncio.sleep(random.uniform(0.8, 1.3))
            seen += [o for o in await _visible_options(ctx) if o not in seen]
        await loc.fill("")
        # A long list of places means it's a search box (location), not a fixed menu: let the answer drive it.
        opts = seen if len(seen) < 40 else []
    await ctx.page.keyboard.press("Escape")
    return opts[:60]


async def _pick_combobox(ctx: ApplyContext, loc: "Locator", answer: str) -> bool:
    """Type, then click the best-matching suggestion. Tries the full answer, then its first part
    ("Toronto, ON, Canada" → "Toronto"), since suggestions are often worded differently."""
    from ..engine.questions import closest_option
    queries = [answer[:40], answer.split(",")[0].strip(), answer.split()[0] if answer.split() else ""]
    for query in dict.fromkeys(q for q in queries if q):
        await ctx.human.type(loc, query, typos=False)
        await asyncio.sleep(random.uniform(0.9, 1.5))
        shown = ctx.page.locator(OPTION_SEL)
        texts = [_flat(t) for t in await shown.all_inner_texts()]
        opts = [t for t in texts if t]
        pick = next((o for o in opts if o.lower() == answer.lower()), None) or (closest_option(answer, opts) if opts else None)
        if pick:
            await ctx.human.click(shown.nth(texts.index(pick)))  # by position: option text can span lines
            return True
    await ctx.page.keyboard.press("Escape")
    return False


AUTOFILL_RE = re.compile(r"autofill|auto-fill|parse your resume|import from", re.I)
BUSY_RE = r"parsing your resume|uploading|autofilling"


HONEYPOT_RE = re.compile(r"robots? only|do not (fill|enter|complete)|honeypot|leave (this )?(field )?(blank|empty)", re.I)


async def _scan(ctx: ApplyContext, root_selector: str, start: int) -> list[dict]:
    """Visible fields under root_selector, minus bot traps (a field whose label tells humans not to fill it)."""
    fields = await ctx.page.evaluate(SCAN_JS, [root_selector, start])
    return [x for x in fields if not HONEYPOT_RE.search(x.get("label", "") or "")]


def _locator(ctx: ApplyContext, field: dict, index: int | None = None) -> "Locator":
    """Find the current DOM node after a framework replaces a scanned form field."""
    selector = (field.get("selectors") or [])[index] if index is not None else field.get("selector")
    fallback = f'[data-rb-id="{field["ids"][index] if index is not None else field["id"]}"]'
    return ctx.page.locator(selector or fallback).first


async def _settle(ctx: ApplyContext, timeout: float = 20) -> None:
    """Wait for upload/parse spinners to finish before touching the form again."""
    rx = re.compile(BUSY_RE, re.I)
    for _ in range(int(timeout * 2)):
        try:
            if not rx.search(await ctx.page.locator("body").inner_text(timeout=2000)):
                break
        except Exception:
            break
        await asyncio.sleep(0.5)
    await ctx.human.pause(0.8, 1.8)


def _field_key(f: dict) -> str:
    """Identity that survives re-scans (temporary data-rb-id markers change every scan)."""
    stable = [x for x in [f.get("selector"), *(f.get("selectors") or [])] if x and "data-rb-id" not in x]
    return f"{f.get('kind')}|{f.get('label')}|{','.join(f.get('options') or [])}|{','.join(stable)}"


async def fill_form(ctx: ApplyContext, root_selector: str = "body") -> dict[str, str]:
    """Fill every visible field in all elements matching root_selector. Returns {label: answer}.

    Pass 1 uploads files (pages often re-render after an upload); pass 2 re-scans and fills the rest.
    """
    consent_ok = bool(answers().get("application_consent"))
    filled: dict[str, str] = {}
    pending: list[tuple[str, str, list[str]]] = []

    files = [f for f in await _scan(ctx, root_selector, 0) if f["kind"] == "file"]
    for f in files:
        label = f.get("label", "")
        if AUTOFILL_RE.search(label):
            continue  # the bot fills every field itself; resume parsers inject wrong values
        role = _file_role(label, f.get("name", ""), f.get("selector", ""))
        loc = _locator(ctx, f)
        if role == "resume":
            await ctx.human.upload(loc, str(ctx.materials.resume_pdf))
            filled[label] = ctx.materials.resume_pdf.name
        elif role == "cover" and (ctx.materials.cover_letter_pdf or getattr(ctx.materials, "cover_factory", None)):
            if not ctx.materials.cover_letter_pdf:
                await ctx.materials.cover_factory()
            await ctx.human.upload(loc, str(ctx.materials.cover_letter_pdf))
            filled[label] = ctx.materials.cover_letter_pdf.name
        try:  # many sites swap the upload box for a filename chip after uploading
            await loc.evaluate("el => el.setAttribute('data-rb-done', '1')", timeout=2000)
        except Exception:  # noqa: BLE001
            pass
    if files:
        await _settle(ctx)

    # Re-scan after filling: answering one question can reveal follow-ups ("Yes" → "Where?").
    seen: set[str] = set()
    for round_ in range(3):
        fields = [f for f in await _scan(ctx, root_selector, 10_000 + 1_000 * round_)
                  if f["kind"] != "file" and _field_key(f) not in seen]
        if round_ and not any(not f.get("value") and not f.get("checked") for f in fields):
            break
        for f in fields:
            seen.add(_field_key(f))
            kind, label = f["kind"], f.get("label", "")
            try:
                if kind == "file":
                    role = _file_role(label, f.get("name", ""), f.get("selector", ""))
                    loc = ctx.page.locator(f'[data-rb-id="{f["id"]}"]')
                    if role == "resume":
                        await ctx.human.upload(loc, str(ctx.materials.resume_pdf))
                        filled[label] = ctx.materials.resume_pdf.name
                    elif role == "cover" and (ctx.materials.cover_letter_pdf or getattr(ctx.materials, "cover_factory", None)):
                        if not ctx.materials.cover_letter_pdf:
                            await ctx.materials.cover_factory()
                        await ctx.human.upload(loc, str(ctx.materials.cover_letter_pdf))
                        filled[label] = ctx.materials.cover_letter_pdf.name
                    continue

                if kind in ("radio", "checkgroup"):
                    if f.get("checked"):
                        continue
                    if kind == "checkgroup":
                        # A group made only of consent boxes ("By clicking this box … you consent to …"):
                        # each box is decided like a single consent checkbox, not picked by the AI.
                        agreed = [_group_consent(o, consent_ok, ctx.job.company if ctx.job else "") for o in f["options"]]
                        if all(a is not None for a in agreed):
                            picks = [o for o, a in zip(f["options"], agreed) if a]
                            for pick in picks:
                                await ctx.human.click(await _clickable(ctx, _locator(ctx, f, f["options"].index(pick))))
                            filled[label] = ", ".join(picks)
                            continue
                    answer = await ctx.answer(Field(label, "radio", f["options"], f["required"],
                                                    (f.get("selectors") or [""])[0]))
                    if not answer:
                        continue
                    # Checkbox groups can take several answers ("English, Urdu").
                    if kind == "checkgroup":
                        # Options can contain commas themselves, so look for whole options in the answer first.
                        picks = [o for o in f["options"] if o and o in answer] or \
                            [p.strip() for p in answer.split(", ") if p.strip() in f["options"]]
                    else:
                        picks = [answer] if answer in f["options"] else []
                    if not picks:
                        raise NeedsHuman(label, answer, f["options"])
                    for pick in picks:
                        await ctx.human.click(await _clickable(ctx, _locator(ctx, f, f["options"].index(pick))))
                    filled[label] = ", ".join(picks)
                    continue

                loc = _locator(ctx, f)
                if kind == "checkbox":
                    checked = f.get("value") == "true"
                    # A bare "I Agree" box: what you'd be agreeing to is in its heading.
                    group = (f.get("group") or "").rstrip("* ").strip()
                    if group and len(label) < 40 and group.lower() not in label.lower():
                        label = f"{group}: {label}"
                    if SKIP_CHECKBOX_RE.search(label):
                        if checked:
                            await ctx.human.click(await _clickable(ctx, loc))  # un-follow / un-subscribe
                        continue
                    if LEGAL_WAIVER_RE.search(label):
                        agree = _consent_answer(label)
                        if agree is None:
                            from ..engine.questions import _declined_agreement, screening_answer
                            if _declined_agreement(label):
                                raise ManualRequired(f"you chose not to auto-agree: {label[:80]}")
                            matched, val = screening_answer(Field(label, "checkbox", ["Yes", "No"]), ctx.job.company)
                            agree = True if matched and val.lower().startswith("y") else None
                        if agree is None:
                            raise NeedsHuman(label, "check", ["check", "leave unchecked"])
                        if agree and not checked:
                            await ctx.human.click(await _clickable(ctx, loc))
                        filled[label] = "checked" if agree else "unchecked"
                        continue
                    if CONSENT_RE.search(label):
                        agree = consent_ok or _consent_answer(label)
                        if agree is None:
                            raise NeedsHuman(label, "check", ["check", "leave unchecked"])
                        if agree and not checked:
                            await ctx.human.click(await _clickable(ctx, loc))
                        filled[label] = "checked" if agree else "unchecked"
                        continue
                    if (f["required"] or WORK_HISTORY_RE.match(f.get("selector", ""))) and not checked:
                        answer = await ctx.answer(Field(label, "checkbox", ["Yes", "No"], True, f.get("selector", "")))
                        if answer.lower().startswith("y"):
                            await ctx.human.click(await _clickable(ctx, loc))
                        filled[label] = answer
                    continue

                if f.get("value"):  # prefilled (e.g. LinkedIn profile data) — leave as-is
                    continue
                if kind == "select":
                    answer = await ctx.answer(Field(label, "select", f.get("options") or [], f["required"], f.get("selector", "")))
                    if answer:
                        await ctx.human.select(loc, answer)
                        filled[label] = answer
                elif kind == "combobox":
                    options = await _combobox_options(ctx, loc, label)
                    answer = await ctx.answer(Field(label, "select" if options else "text", options or None, f["required"],
                                                    f.get("selector", "")))
                    if answer:
                        if not await _pick_combobox(ctx, loc, answer):
                            if not f["required"]:
                                # An optional menu without a matching choice (demographic surveys) is left
                                # blank: it must not park the whole application.
                                await loc.fill("")
                                db.log(f"Left optional menu blank (no matching choice): {label[:80]}", kind="apply")
                                continue
                            raise NeedsHuman(label, answer, options)
                        filled[label] = answer
                else:
                    answer = await ctx.answer(Field(label, kind, None, f["required"], f.get("selector", "")))
                    if answer:
                        await ctx.human.type(loc, answer, typos=kind == "textarea")
                        filled[label] = answer
            except NeedsHuman as nh:
                pending.append((nh.question, nh.proposed, nh.options))
            except PlaywrightTimeout:
                # One stubborn field must not sink the whole application.
                if f.get("required"):
                    pending.append((label.rstrip("* ").strip() or "A required field", "", f.get("options") or []))
                else:
                    db.log(f"Skipped optional field that wouldn't respond: {label[:80]}", level="warning", kind="apply")
    await _restore_wiped(ctx, root_selector, filled)
    if pending:
        unique = {q: (q, proposed, options) for q, proposed, options in reversed(pending)}
        raise NeedsInput([unique[q] for q in dict.fromkeys(q for q, _, _ in pending)])
    return filled


TYPED_KINDS = {"input", "text", "email", "tel", "url", "number", "textarea"}


async def _restore_wiped(ctx: ApplyContext, root_selector: str, filled: dict[str, str]) -> None:
    """A late resume-parse can blank a box the bot already typed in (Ashby: "Missing entry for required
    field: Phone Number"). Before submitting, type those answers back."""
    try:
        fields = await _scan(ctx, root_selector, 50_000)
    except Exception:  # noqa: BLE001 — page navigating; submit will report what's missing
        return
    for f in fields:
        label = f.get("label", "")
        if f["kind"] in TYPED_KINDS and f.get("required") and not f.get("value") and filled.get(label):
            try:
                await ctx.human.type(_locator(ctx, f), filled[label], typos=False)
                db.log(f"Re-typed an answer the form had cleared: {label[:60]}", kind="apply")
            except PlaywrightTimeout:
                pass


async def click_button(ctx: ApplyContext, *names: str, root: str = "body") -> bool:
    """Click the first visible button/link matching any of the names (regex, case-insensitive)."""
    scope = ctx.page.locator(root).first
    for name in names:
        # The first VISIBLE match: pages keep hidden duplicates of buttons (Thomson Reuters' Workday sign-in page,
        # 2026-10-14), and checking only `.first` missed the real one.
        for role in ("button", "link"):
            hit = scope.get_by_role(role, name=re.compile(name, re.I)).filter(visible=True)
            if await hit.count():
                await ctx.human.click(hit.first)
                return True
    return False


async def page_has_text(ctx: ApplyContext, pattern: str, timeout: float = 15) -> bool:
    rx = re.compile(pattern, re.I)
    for _ in range(int(timeout * 2)):
        try:
            if rx.search(await ctx.page.locator("body").inner_text(timeout=2000)):
                return True
        except Exception:
            pass
        await asyncio.sleep(0.5)
    return False
