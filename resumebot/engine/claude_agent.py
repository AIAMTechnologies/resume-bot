"""Hand a free-form request from Telegram to Claude Code running in this repository.

This is the "anything else" path behind the natural-language assistant: changing filters, adding boards,
writing a cover letter, explaining a failure. Claude Code gets the repo as its working directory, a fixed
tool allowlist (edit files, read the database, call the dashboard, commit — never push, never restart),
and the project's own rules (CLAUDE.md, docs/HANDOFF.md). One request runs at a time.
"""
from __future__ import annotations

import asyncio
import os

from .. import db
from ..config import ROOT, env
from ..llm.claude_cli import find_claude_cli

TIMEOUT_SECONDS = 15 * 60
MAX_TURNS = 40
ALLOWED_TOOLS = [
    "Read", "Grep", "Glob", "Edit", "Write",
    "Bash(sqlite3 *)", "Bash(curl *)", "Bash(ls *)", "Bash(cat *)", "Bash(tail *)", "Bash(head *)", "Bash(wc *)",
    "Bash(git status *)", "Bash(git status)", "Bash(git add *)", "Bash(git commit *)", "Bash(git log *)",
    "Bash(git diff *)", "Bash(git diff)", "Bash(git show *)",
    "Bash(.venv/bin/python *)", "Bash(PYTHONPATH=. .venv/bin/python *)",
]
SYSTEM_PROMPT = """You are operating the Resume Bot repository on Ammar's Mac. He is messaging you from his phone
through the bot's Telegram chat, so he cannot see your tool calls — only your final reply.
- Read CLAUDE.md and docs/HANDOFF.md before changing anything; follow the standing rules there.
- The bot is running. Change its state through the dashboard API (http://127.0.0.1:8765) or sqlite3 on this Mac;
  never copy or open the database from anywhere else. Never push to GitHub. Never start or stop the bot process —
  config/code changes take effect after Ammar sends /restart on Telegram; say so when that applies.
- Employers, titles, dates, degrees and certifications in resumes must match the master profile; everything
  else is written to the posting (Ammar's instruction, 2026-10-05).
- Commit code changes you make (git add + git commit, with the Co-Authored-By line from the repo's rules).
- Reply in plain text (no Markdown), under 1500 characters: what you did, what changed, what he must do next."""

_lock = asyncio.Lock()


def available() -> bool:
    return bool(find_claude_cli())


async def run(request: str, via: str = "Telegram") -> str:
    """Run one request through Claude Code and return its final answer (plain text)."""
    path = find_claude_cli()
    if not path:
        return "Claude Code CLI not found on this Mac (set CLAUDE_CLI_PATH in .env)."
    args = [path, "-p", request, "--output-format", "text", "--permission-mode", "acceptEdits",
            "--max-turns", str(MAX_TURNS), "--append-system-prompt", SYSTEM_PROMPT, "--allowedTools", *ALLOWED_TOOLS]
    environ = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    environ["CLAUDE_CODE_ENTRYPOINT"] = "resumebot-telegram"
    if env().claude_code_oauth_token:
        environ["CLAUDE_CODE_OAUTH_TOKEN"] = env().claude_code_oauth_token
    async with _lock:
        db.log(f"Claude Code request via {via}: {request[:160]}", kind="control")
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=str(ROOT), env=environ,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return f"Claude Code did not finish within {TIMEOUT_SECONDS // 60} minutes; the request was stopped."
    text = out.decode(errors="replace").strip()
    if proc.returncode != 0 and not text:
        return f"Claude Code failed ({proc.returncode}): {err.decode(errors='replace')[:600]}"
    return text or "Claude Code finished without a reply."
