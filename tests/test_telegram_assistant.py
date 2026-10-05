"""Telegram: /findjobs, /restart, and plain-language messages mapped to actions."""
from unittest.mock import AsyncMock

import pytest

from resumebot import db
from resumebot.engine import findjobs, scheduler
from resumebot.notify import assistant, telegram


async def test_findjobs_searches_every_available_source_then_screens(monkeypatch):
    searched = []

    async def discover(name):
        searched.append(name)
        return 2
    monkeypatch.setattr(findjobs.pipeline, "discover", discover)
    monkeypatch.setattr(findjobs.screening, "start", lambda via="": "Screening 4 waiting job(s).")
    monkeypatch.setattr(findjobs.screening, "running", lambda: False)
    monkeypatch.setattr(findjobs.screening, "waiting", lambda: 4)
    sent = []

    async def send(text, *a, **k):
        sent.append(text)
    monkeypatch.setattr("resumebot.notify.telegram.send", send)
    monkeypatch.setattr(findjobs, "sources_to_search", lambda: ["greenhouse", "ashby", "lever"])
    reply = findjobs.start(via="test")
    assert "3 sources" in reply
    await findjobs._task
    assert searched == ["greenhouse", "ashby", "lever"]
    assert any("6 new posting(s)" in t for t in sent) and any("Done" in t for t in sent)


def test_findjobs_skips_paused_browser_sources_but_not_paused_boards(monkeypatch):
    from resumebot.engine.pacing import Gate
    Gate.set_paused("indeed", True, "test")
    Gate.set_paused("greenhouse", True, "test")
    try:
        names = findjobs.sources_to_search()
        assert "indeed" not in names and "greenhouse" in names and "ashby" in names
    finally:
        Gate.set_paused("indeed", False, "")
        Gate.set_paused("greenhouse", False, "")


async def test_plain_words_pause_a_source(monkeypatch):
    async def fake_complete(prompt, system="", max_tokens=0, *, context="", fast=False):
        return {"action": "pause", "args": {"source": "greenhouse"}, "say": "Pausing Greenhouse.", "confidence": 0.95}
    monkeypatch.setattr(assistant, "complete_json", fake_complete)
    reply = await assistant.handle("stop greenhouse for now")
    assert "Paused: greenhouse" in reply
    assert db.source_state("greenhouse").paused
    from resumebot.engine.pacing import Gate
    Gate.set_paused("greenhouse", False, "")


async def test_low_confidence_or_unknown_requests_go_to_claude_code(monkeypatch):
    async def fake_complete(prompt, system="", max_tokens=0, *, context="", fast=False):
        return {"action": "pause", "args": {"source": "greenhouse"}, "confidence": 0.3}
    monkeypatch.setattr(assistant, "complete_json", fake_complete)
    handed = []

    async def fake_ask(request):
        handed.append(request)
        return "passing to Claude Code"
    monkeypatch.setattr(assistant, "_ask_claude", fake_ask)
    await assistant.handle("add wealthsimple's board and rescreen")
    assert handed == ["add wealthsimple's board and rescreen"]
    # an explicit "claude, …" prefix skips the model entirely
    await assistant.handle("claude, write a cover letter for GreenShield")
    assert handed[-1] == "write a cover letter for GreenShield"


async def test_restart_command_waits_for_open_forms(monkeypatch):
    reply = await telegram.handle_command("/restart")
    assert "Restart scheduled" in reply or "already pending" in reply
    assert scheduler._restart_task is not None
    scheduler._restart_task.cancel()
    try:
        await scheduler._restart_task
    except BaseException:  # noqa: BLE001
        pass
    from resumebot.engine import outcomes
    outcomes.set_global_pause(False, via="test")
    assert "/findjobs" in telegram.HELP and "/restart" in telegram.HELP
