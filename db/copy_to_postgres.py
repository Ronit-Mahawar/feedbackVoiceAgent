"""Copy the local SQLite data into Postgres (decision.md D49).

    uv run python -m db.copy_to_postgres --to 'postgresql://...'             # copy
    uv run python -m db.copy_to_postgres --to 'postgresql://...' --dry-run   # only count
    uv run python -m db.copy_to_postgres --to ... --from data/demo.db       # another file

The URL can also come from DATABASE_URL. The SQLite file is only read.

Safe to run again: a row already in Postgres (same id) is left as it is, so calls made in the
cloud and edits made there are never overwritten. `--overwrite` makes the SQLite copy win for
rows that exist in both, e.g. to push a campaign you edited locally.
"""
import argparse
import os
import sqlite3
import sys

from db.database import DEFAULT_DB, connect

# Parents before children, for the foreign keys.
TABLES = [
    ("campaigns", ["id"]),
    ("campaign_versions", ["campaign_id", "version"]),
    ("customers", ["id"]),
    ("calls", ["id"]),
    ("feedback", ["call_id"]),
    ("escalations", ["ticket"]),
]


def _columns(conn, table: str) -> list[str]:
    cur = conn.execute(f"SELECT * FROM {table} LIMIT 0")
    return [d[0] for d in cur.description]


def copy(src, dst, overwrite: bool = False, dry_run: bool = False) -> dict[str, tuple[int, int]]:
    """Copy every table from `src` to `dst` (open connections). Returns {table: (rows read, rows added or updated)}."""
    report = {}
    for table, key in TABLES:
        cols = [c for c in _columns(src, table) if c in set(_columns(dst, table))]
        rows = src.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
        if dry_run or not rows:
            report[table] = (len(rows), 0)
            continue
        rest = [c for c in cols if c not in key]
        on_conflict = (f"DO UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in rest)}"
                       if overwrite and rest else "DO NOTHING")
        sql = (f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
               f"ON CONFLICT ({', '.join(key)}) {on_conflict}")
        changed = 0
        for r in rows:
            changed += dst.execute(sql, tuple(r)).rowcount
        report[table] = (len(rows), changed)
    return report


def main(argv=None):
    from pathlib import Path
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="src", type=Path, default=Path(os.getenv("FEEDBACK_DB", DEFAULT_DB)))
    ap.add_argument("--to", dest="url", default=os.getenv("DATABASE_URL", ""))
    ap.add_argument("--overwrite", action="store_true", help="the SQLite copy wins for rows in both")
    ap.add_argument("--dry-run", action="store_true", help="count the rows, write nothing")
    args = ap.parse_args(argv)
    if not args.url.startswith(("postgres://", "postgresql://")):
        sys.exit("Give the Postgres URL with --to or DATABASE_URL.")
    if not args.src.exists():
        sys.exit(f"No SQLite file at {args.src}")

    # Read-only: the SQLite file isn't even migrated. Columns it lacks are simply not copied.
    src = sqlite3.connect(args.src.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        with connect(url=args.url) as dst:
            report = copy(src, dst, overwrite=args.overwrite, dry_run=args.dry_run)
    finally:
        src.close()
    verb = "would copy" if args.dry_run else ("added or updated" if args.overwrite else "added")
    for table, (read, changed) in report.items():
        print(f"{table:18} {read:5} in SQLite" + ("" if args.dry_run else f", {changed} {verb}"))
    if not args.dry_run:
        print("Rows already in Postgres were left as they were." if not args.overwrite
              else "Rows in both now match SQLite.")


if __name__ == "__main__":
    main()
