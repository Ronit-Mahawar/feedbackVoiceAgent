"""Copying the local SQLite data into Postgres (decision.md D49).

copy() works on any destination connection, so it's tested against a second SQLite file
always, and against Postgres when TEST_DATABASE_URL is set (that database is wiped).
"""
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import demo  # noqa: E402
from db.copy_to_postgres import TABLES, copy, main  # noqa: E402
from db.database import connect  # noqa: E402

PG = os.getenv("TEST_DATABASE_URL")


def _src(tmp_path) -> sqlite3.Connection:
    path = tmp_path / "src.db"
    demo.build(path)
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _check(src, dst_ctx):
    with dst_ctx() as dst:
        first = copy(src, dst)
    with dst_ctx() as dst:
        for table, _ in TABLES:
            # A new database already holds the sample customers and default campaign, so
            # those tables can have more rows than the source; the call data can't.
            if table in ("calls", "feedback", "escalations"):
                assert _count(dst, table) == _count(src, table), table
            else:
                assert _count(dst, table) >= _count(src, table), table
        assert all(changed == 0 for _, changed in copy(src, dst).values())  # nothing twice
        dst.execute("UPDATE calls SET outcome = 'edited_in_cloud' WHERE id = (SELECT MIN(id) FROM calls)")
        copy(src, dst)
        assert dst.execute("SELECT COUNT(*) FROM calls WHERE outcome = 'edited_in_cloud'").fetchone()[0] == 1
        copy(src, dst, overwrite=True)
        assert dst.execute("SELECT COUNT(*) FROM calls WHERE outcome = 'edited_in_cloud'").fetchone()[0] == 0
    assert first["calls"][1] == _count(src, "calls")


def test_copy_into_an_empty_database(tmp_path):
    src = _src(tmp_path)
    _check(src, lambda: connect(path=tmp_path / "dst.db"))


def test_dry_run_writes_nothing(tmp_path):
    src = _src(tmp_path)
    with connect(path=tmp_path / "dst.db") as dst:
        report = copy(src, dst, dry_run=True)
        assert report["calls"][0] > 0 and _count(dst, "calls") == 0


def test_cli_refuses_without_a_postgres_url(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="Postgres URL"):
        main(["--from", str(tmp_path / "x.db")])


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL to a throwaway Postgres database")
def test_copy_into_postgres(tmp_path):
    import psycopg
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    from db import database
    database._PG_READY.discard(PG)
    _check(_src(tmp_path), lambda: connect(url=PG))
