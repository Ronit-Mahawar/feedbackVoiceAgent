"""Give campaigns that have no owner to one workspace (decision.md D53).

    uv run python -m db.assign_owner you@example.com             # assign
    uv run python -m db.assign_owner you@example.com --dry-run   # only show what would change

Campaigns made before workspaces existed (and the default campaign a new database seeds)
belong to nobody, so no signed-in user sees them. This hands them, with their customers,
calls and tickets, to one email. Campaigns that already have an owner are never touched.
Uses DATABASE_URL from .env if set (Neon), else SQLite.
"""
import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    load_dotenv(ROOT / ".env", override=False)
    from db.database import assign_unowned, connect, database_url

    p = argparse.ArgumentParser(prog="python -m db.assign_owner", description=__doc__.split("\n")[0])
    p.add_argument("email")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    email = a.email.strip().lower()
    if "@" not in email:
        print("Give the email the person signs in with.", file=sys.stderr)
        return 2
    where = "Postgres (DATABASE_URL)" if database_url() else "SQLite"
    with connect() as conn:
        rows = conn.execute("""SELECT c.id, c.name,
                                      (SELECT COUNT(*) FROM customers u WHERE u.campaign_id = c.id) AS customers,
                                      (SELECT COUNT(*) FROM calls k WHERE k.campaign_id = c.id) AS calls
                               FROM campaigns c WHERE c.owner IS NULL ORDER BY c.id""").fetchall()
        for r in rows:
            print(f"  {r['id']}: {r['name']} ({r['customers']} customers, {r['calls']} calls)")
        if not rows:
            print(f"No campaigns without an owner in {where}.")
            return 0
        if a.dry_run:
            print(f"Would give these {len(rows)} campaign(s) to {email} in {where} (dry run, nothing changed).")
            return 0
        n = assign_unowned(conn, email)
    print(f"Gave {n} campaign(s) to {email} in {where}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
