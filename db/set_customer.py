"""Add a test customer or change one, in the database only (decision.md D52).

    uv run python -m db.set_customer c005 --phone +91XXXXXXXXXX
    uv run python -m db.set_customer c006 --name "Amit" --phone +91XXXXXXXXXX \
        --product "Acme kettle" --consented
    uv run python -m db.set_customer c006 --no-consent       # stop calls to them
    uv run python -m db.set_customer --list                  # ids, names, masked phones

Real phone numbers go here, never in data/customers.json: that file is in git, and it only
seeds an empty database anyway. Uses DATABASE_URL from .env if set (Neon), else SQLite.
A new customer needs --name and --phone; they can't be called until --consented is given,
which should mean the person really agreed (D9).
"""
import argparse
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
E164 = re.compile(r"^\+[1-9]\d{7,14}$")
FIELDS = ("name", "phone", "product", "language_hint")


def mask(phone: str) -> str:
    return phone[:3] + "*" * max(0, len(phone) - 5) + phone[-2:]


def set_customer(conn, cid: str, changes: dict) -> str:
    """Insert or update one customer. Returns "added" or "updated"."""
    from db.database import get_customer
    if "phone" in changes:
        changes["phone"] = changes["phone"].replace(" ", "")
        if not E164.match(changes["phone"]):
            raise ValueError("Phone must look like +<country code><number>, e.g. +919812345678.")
    if "consented" in changes:
        changes["consented"] = int(changes["consented"])
    if get_customer(conn, cid) is None:
        if not changes.get("name") or not changes.get("phone"):
            raise ValueError(f"{cid} is new: give --name and --phone.")
        cols = ["id", *changes]
        conn.execute(f"INSERT INTO customers ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                     (cid, *changes.values()))
        return "added"
    if not changes:
        raise ValueError("Nothing to change.")
    conn.execute(f"UPDATE customers SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                 (*changes.values(), cid))
    return "updated"


def main(argv: list[str]) -> int:
    load_dotenv(ROOT / ".env", override=False)
    from db.database import connect, database_url, get_customer, list_customers

    p = argparse.ArgumentParser(prog="python -m db.set_customer", description=__doc__.split("\n")[0])
    p.add_argument("id", nargs="?")
    p.add_argument("--list", action="store_true")
    for f in FIELDS:
        p.add_argument(f"--{f.replace('_', '-')}", dest=f)
    consent = p.add_mutually_exclusive_group()
    consent.add_argument("--consented", dest="consented", action="store_true", default=None)
    consent.add_argument("--no-consent", dest="consented", action="store_false")
    a = p.parse_args(argv)
    where = "Postgres (DATABASE_URL)" if database_url() else "SQLite"

    with connect() as conn:
        if a.list or not a.id:
            for c in list_customers(conn):
                print(f"{c['id']:6} {'callable' if c['consented'] else 'no consent':10} "
                      f"{mask(c['phone']):16} {c['name']} · {c.get('product') or '-'}")
            print(f"({where})")
            return 0
        changes = {f: getattr(a, f) for f in FIELDS if getattr(a, f) is not None}
        if a.consented is not None:
            changes["consented"] = a.consented
        try:
            what = set_customer(conn, a.id, changes)
        except ValueError as e:
            print(f"Not saved: {e}", file=sys.stderr)
            return 1
        c = get_customer(conn, a.id)
    print(f"{what} {c['id']} in {where}: {c['name']}, {mask(c['phone'])}, "
          f"{'can be called' if c['consented'] else 'will NOT be called (no consent)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
