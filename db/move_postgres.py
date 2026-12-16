"""Move the Postgres database to a new one, e.g. Neon in Singapore to Neon in Mumbai (decision.md D75).

    uv run python -m db.move_postgres --dry-run   # check both databases and count, change nothing
    uv run python -m db.move_postgres             # from DATABASE_URL to NEW_DATABASE_URL
    uv run python -m db.move_postgres --replace   # the new one has rows (e.g. the demo customers
                                                  # the app adds on first start): replace them

1. Backs up the old database with pg_dump, to data/backups/ (git, Docker and Cloud Build ignore it).
2. Restores that backup into the new database, in one transaction: all of it or nothing.
   The new database must hold no rows yet, unless --replace says to drop what's there.
3. Counts every table's rows on both sides; they must match.

The old database is only read. Afterwards, point DATABASE_URL at the new one (.env, and the
deploy scripts' secret) and keep the old one until you're sure. The URLs reach pg_dump and
pg_restore through environment variables, never the command line, and are never printed.
Neon's pooled hosts (-pooler) are swapped for the direct ones, as Neon advises for pg_dump.
"""
import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg

ROOT = Path(__file__).resolve().parent.parent
BACKUPS = ROOT / "data" / "backups"


class MoveError(Exception):
    pass


def direct(url: str) -> str:
    """Neon's pooler (PgBouncer) can't serve pg_dump; its direct host is the same without -pooler."""
    return re.sub(r"^([^@]*@[^./:]+)-pooler\.", r"\1.", url, count=1)


def libpq_env(url: str) -> dict[str, str]:
    """The URL as libpq environment variables, so no password shows up in `ps`."""
    u = urlsplit(url)
    if u.scheme not in ("postgres", "postgresql") or not u.hostname:
        raise MoveError("Not a Postgres URL (postgresql://user:password@host/db).")
    env = {"PGHOST": u.hostname, "PGPORT": str(u.port or 5432),
           "PGDATABASE": unquote(u.path.lstrip("/")) or "postgres"}
    if u.username:
        env["PGUSER"] = unquote(u.username)
    if u.password:
        env["PGPASSWORD"] = unquote(u.password)
    names = {"sslmode": "PGSSLMODE", "channel_binding": "PGCHANNELBINDING", "options": "PGOPTIONS",
             "sslrootcert": "PGSSLROOTCERT"}
    for key, values in parse_qs(u.query).items():
        if key in names:
            env[names[key]] = values[-1]
    return env


def where(url: str) -> str:
    """Enough of the host to tell the two apart (Neon: the region), without the account part."""
    host = urlsplit(url).hostname or "?"
    parts = host.split(".")
    if len(parts) <= 2 or all(p.isdigit() for p in parts):
        return host
    return ".".join(parts[1:])


def counts(url: str) -> dict[str, int]:
    with psycopg.connect(url, connect_timeout=15) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name")]
        return {t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


def server_major(url: str) -> int:
    with psycopg.connect(url, connect_timeout=15) as conn:
        return int(conn.execute("SHOW server_version_num").fetchone()[0]) // 10000


def tool_major(tool: str) -> int:
    out = subprocess.run([tool, "--version"], capture_output=True, text=True, check=True).stdout
    found = re.search(r"\(PostgreSQL\)\s+(\d+)", out)
    if not found:
        raise MoveError(f"Can't tell which version {tool} is: {out.strip()}")
    return int(found.group(1))


def _run(tool: str, args: list[str], url: str) -> None:
    env = {**os.environ, **libpq_env(url)}
    for leak in ("DATABASE_URL", "NEW_DATABASE_URL"):
        env.pop(leak, None)
    res = subprocess.run([tool, *args], env=env, capture_output=True, text=True)
    if res.returncode:
        raise MoveError(f"{tool} failed:\n{res.stderr.strip()[-2000:]}")


def move(old: str, new: str, backups: Path = BACKUPS, dry_run: bool = False, replace: bool = False,
         log=print) -> dict:
    old, new = direct(old), direct(new)
    if urlsplit(old).hostname == urlsplit(new).hostname and urlsplit(old).path == urlsplit(new).path:
        raise MoveError("DATABASE_URL and NEW_DATABASE_URL are the same database.")
    for tool in ("pg_dump", "pg_restore"):
        for url in (old, new):
            if tool_major(tool) < server_major(url):
                raise MoveError(f"{tool} is older than the server at {where(url)}; install a newer PostgreSQL client.")
    before = counts(old)
    target = counts(new)
    full = ", ".join(f"{t} ({n})" for t, n in target.items() if n)
    if full and not replace:
        raise MoveError(f"The new database at {where(new)} already has rows: {full}. Use an empty one, "
                        "or --replace to drop them (e.g. the demo customers the app adds on first start).")
    log(f"From {where(old)}: {sum(before.values())} rows in {len(before)} tables")
    log(f"To   {where(new)}: " + (f"has {full}; they'll be replaced" if full else "empty"))
    if dry_run:
        return {"backup": None, "counts": before}

    backups.mkdir(parents=True, exist_ok=True)
    os.chmod(backups, 0o700)  # customer names and numbers: this user only
    stem = f"{where(old).split('.')[0]}-{time.strftime('%Y%m%d-%H%M%S')}"
    dump, n = backups / f"{stem}.dump", 1
    while dump.exists():  # never overwrite an earlier backup
        n += 1
        dump = backups / f"{stem}-{n}.dump"
    log(f"Backing up to {dump.relative_to(ROOT) if dump.is_relative_to(ROOT) else dump}")
    _run("pg_dump", ["--format=custom", "--no-owner", "--no-privileges", f"--file={dump}"], old)
    os.chmod(dump, 0o600)

    log("Restoring into the new database (one transaction)")
    # --clean drops the empty tables the app may have created there, so the copy's schema wins.
    _run("pg_restore", ["--clean", "--if-exists", "--no-owner", "--no-privileges",
                        "--single-transaction", "--exit-on-error", f"--dbname={libpq_env(new)['PGDATABASE']}",
                        str(dump)], new)

    after = counts(new)
    wrong = {t: (n, after.get(t)) for t, n in before.items() if after.get(t) != n}
    if wrong:
        raise MoveError("Row counts differ after the copy: " +
                        ", ".join(f"{t} {a} -> {b}" for t, (a, b) in wrong.items()))
    for t, n in before.items():
        log(f"  {t:20} {n:6}  copied, counts match")
    return {"backup": dump, "counts": after}


def main(argv=None) -> int:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="check both databases and count, change nothing")
    ap.add_argument("--replace", action="store_true", help="drop the rows the new database already has")
    args = ap.parse_args(argv)
    old, new = os.getenv("DATABASE_URL", "").strip(), os.getenv("NEW_DATABASE_URL", "").strip()
    if not old or not new:
        print("Set DATABASE_URL (the old database) and NEW_DATABASE_URL (the new, empty one) in .env.",
              file=sys.stderr)
        return 1
    try:
        done = move(old, new, dry_run=args.dry_run, replace=args.replace)
    except (MoveError, psycopg.Error) as e:
        print(f"Nothing was changed in the old database. {e}", file=sys.stderr)
        return 1
    if not args.dry_run:
        print(f"Done. The backup is {done['backup'].name} in data/backups/. Next: put the new URL in "
              "DATABASE_URL, and keep the old database until you're sure.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
