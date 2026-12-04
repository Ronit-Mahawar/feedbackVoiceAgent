"""Shared test setup.

Tests must never touch the real database. db/database.py prefers DATABASE_URL over FEEDBACK_DB,
so if it is set (from the shell, or from .env) every test that points FEEDBACK_DB at a temp
file would write to the real Postgres instead. Two guards:
- DATABASE_URL is removed before every test (the Postgres tests set their own, from
  TEST_DATABASE_URL, after this runs);
- python-dotenv is switched off, so a command-line tool's main() (db.assign_owner,
  db.set_customer, agent/dial.py...) can't load .env and bring DATABASE_URL back mid-test.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_real_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    import sys
    for name in ("db.assign_owner", "db.set_customer", "dial"):  # already imported: their own binding
        if (mod := sys.modules.get(name)) is not None and hasattr(mod, "load_dotenv"):
            monkeypatch.setattr(mod, "load_dotenv", lambda *a, **k: False)
