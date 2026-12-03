"""Pipecat Cloud entry point (decision.md D45).

Pipecat Cloud's base image runs `bot.py` at the project root and calls its `bot()`. The
real bot lives in agent/bot.py (with its sibling modules), so this file only loads it.
Locally, keep using `uv run python agent/bot.py`.
"""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "feedback_agent_bot", Path(__file__).resolve().parent / "agent" / "bot.py")
_agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_agent)

bot = _agent.bot
