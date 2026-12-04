"""Customers a workspace adds itself, one by one or from a CSV file (decision.md D53).

The single place for what a customer record may contain. The name and product go into the
agent's prompt, so they get the same one-line cleaning as campaign text (campaigns.clean).
Consent must be given explicitly per customer (D9): the agent refuses to call anyone without it.
"""
import csv
import io
import re

from campaigns import clean

NAME_MAX = 80
PRODUCT_MAX = 80
CSV_MAX_ROWS = 500
CSV_MAX_BYTES = 200_000
E164 = re.compile(r"^\+[1-9]\d{7,14}$")
LANGUAGES = ("hinglish", "hindi", "english")
YES = {"yes", "y", "true", "1", "consented", "agreed"}
NO = {"no", "n", "false", "0", ""}
CSV_COLUMNS = ("name", "phone", "product", "consented", "language")


class CustomerError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def validate_customer(data: dict, partial: bool = False) -> dict:
    """Cleaned fields, or CustomerError listing every problem. `partial` allows missing fields."""
    out, problems = {}, []
    if "name" in data or not partial:
        name = clean(data.get("name"))
        if not name or len(name) > NAME_MAX:
            problems.append(f"Name is required ({NAME_MAX} characters or fewer).")
        out["name"] = name
    if "phone" in data or not partial:
        phone = re.sub(r"[\s\-()]", "", str(data.get("phone") or ""))
        if not E164.match(phone):
            problems.append("Phone must be +<country code><number>, e.g. +919812345678.")
        out["phone"] = phone
    if "product" in data:
        product = clean(data.get("product")) or None
        if product and len(product) > PRODUCT_MAX:
            problems.append(f"Product must be {PRODUCT_MAX} characters or fewer.")
        out["product"] = product
    if "language_hint" in data:
        lang = clean(data.get("language_hint")).lower() or None
        if lang and lang not in LANGUAGES:
            problems.append(f"Language must be one of: {', '.join(LANGUAGES)} (or empty).")
        out["language_hint"] = lang
    if "consented" in data or not partial:
        consented = data.get("consented", False)
        if isinstance(consented, str):
            v = consented.strip().lower()
            if v not in YES | NO:
                problems.append("Consent must be yes or no.")
            consented = v in YES
        out["consented"] = bool(consented)
    if problems:
        raise CustomerError(problems)
    return out


def parse_csv(text: str) -> tuple[list[dict], list[str]]:
    """Rows from a CSV with a header (name, phone, product, consented, language; extra columns are
    ignored). Returns (customers, problems); any problem means nothing should be imported."""
    if len(text.encode()) > CSV_MAX_BYTES:
        return [], [f"The file is too big (over {CSV_MAX_BYTES // 1000} KB)."]
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    header = [h.strip().lower() for h in (reader.fieldnames or [])]
    missing = [c for c in ("name", "phone") if c not in header]
    if missing:
        return [], [f"The first row must be a header with at least: name, phone (missing: {', '.join(missing)})."]
    rows, problems = [], []
    for n, raw in enumerate(reader, start=2):  # row 1 is the header
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue
        if len(rows) >= CSV_MAX_ROWS:
            return [], [f"At most {CSV_MAX_ROWS} customers per file."]
        try:
            rows.append(validate_customer({
                "name": row.get("name"), "phone": row.get("phone"), "product": row.get("product", ""),
                "consented": row.get("consented", ""), "language_hint": row.get("language", "")}))
        except CustomerError as e:
            problems.extend(f"Row {n}: {p}" for p in e.problems)
    if not rows and not problems:
        problems.append("The file has no customers.")
    return rows, problems
