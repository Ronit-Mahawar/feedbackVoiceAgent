"""Feedback dashboard: server-rendered FastAPI + Jinja2 pages (D28) and the JSON API for the
React dashboard in apps/dashboard (D39). The Jinja pages stay until the React one matches them.

    uv run python -m web                                  # real data (data/feedback.db)
    FEEDBACK_DB=data/demo.db uv run python -m web         # demo data (run `python -m db.demo` first)

Pages:  /  overview · /calls/{id} transcript + extracted feedback · /escalations
        /campaigns · /campaigns/{id}   what each business wants to learn and escalate (D37)
API:    /api/...  same queries and actions as the pages, behind a Clerk login + email list (web/auth.py)

The overview, escalations and API take ?campaign=<id>&version=<n> to narrow to one campaign.
"""
import csv
import io
from concurrent.futures import ThreadPoolExecutor
import json
import re
import secrets
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

import campaigns as cmp
import customers as cust
from db import database as db
from db.database import ROOT, connect
from telephony import plivo, vault
from web import queries as q
from web import talk
from web.auth import dashboard_origins, require_user

HERE = Path(__file__).resolve().parent
CALLS_DIR = ROOT / "calls"

app = FastAPI(title="Feedback calls")
# The React dashboard (apps/dashboard) calls /api from its own origin once deployed;
# in development Vite proxies /api, so this only matters later. Bearer tokens, no cookies.
app.add_middleware(CORSMiddleware, allow_origins=dashboard_origins(), allow_credentials=False,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                   allow_headers=["Authorization", "Content-Type"])
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


# Jinja2Templates autoescapes .html templates: transcripts are customer speech, i.e.
# untrusted input, so they must never be rendered as raw HTML (tested in test_phase4).
templates = Jinja2Templates(directory=HERE / "templates")


def fmt_duration(s):
    if s is None:
        return "-"
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


templates.env.filters["duration"] = fmt_duration
templates.env.filters["label"] = lambda s: (s or "-").replace("_", " ").capitalize()


def latency_stats(call: dict) -> dict | None:
    """Per-reply voice latency. Stored with the call since D47 (the bot's files don't outlive
    a Pipecat Cloud session); calls ingested earlier still have it in calls/<id>/latency.jsonl."""
    if call.get("latency"):
        rows = json.loads(call["latency"])
    else:
        path = CALLS_DIR / call["id"] / "latency.jsonl"
        if not path.exists():
            return None
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    totals = sorted(r["total_ms"] for r in rows)
    if not totals:
        return None
    p90 = totals[min(len(totals) - 1, round(0.9 * (len(totals) - 1)))]
    return {"n": len(totals), "median": round(statistics.median(totals)), "p90": p90,
            "max": totals[-1], "rows": rows}


def sentiment_bar(overview: dict) -> list[dict]:
    """Three-part split for the tall segmented bar: positive | neutral or mixed | negative."""
    s = overview["sentiment"]
    parts = [("positive", "Positive", s["positive"]),
             ("middle", "Neutral or mixed", s["neutral"] + s["mixed"]),
             ("negative", "Negative", s["negative"])]
    total = sum(n for _, _, n in parts) or 1
    return [{"key": k, "label": label, "n": n, "pct": round(100 * n / total)} for k, label, n in parts]


def topic_rows(topics: list[dict]) -> tuple[list[dict], int]:
    """Diverging layout: widths as % of the larger half, so both sides share one scale."""
    side = max([max(t["negative"], t["positive"]) + t["middle"] / 2 for t in topics] or [1]) or 1
    for t in topics:
        t["w_neg"] = 100 * t["negative"] / side
        t["w_mid"] = 100 * (t["middle"] / 2) / side
        t["w_pos"] = 100 * t["positive"] / side
    return topics, side


RANGES = (7, 30, 90)  # days the dashboard offers (D70); anything else means all time


def since_of(days: int | None) -> str | None:
    """?days=7|30|90 as the earliest created_at to include (UTC, like datetime('now'))."""
    if days not in RANGES:
        return None
    start = datetime.now(timezone.utc) - timedelta(days=days)
    return start.strftime("%Y-%m-%d %H:%M:%S")


def get_scope(conn, campaign: str | None, version: int | None, owner: str | None = None,
              days: int | None = None) -> dict:
    """Validated ?campaign=&version= filter; unknown values fall back to 'all'. With an owner
    (the JSON API, D53), only that workspace's campaigns are known and every query is limited
    to them. `days` (7, 30 or 90) keeps only that many recent days of calls (D70)."""
    known = {c["id"]: c for c in db.list_campaigns(conn, owner)}
    base = {"owner": owner} if owner is not None else {}
    if since_of(days):
        base.update({"since": since_of(days), "days": days})
    if not campaign or campaign not in known:
        return {**base, "campaign": None, "version": None, "campaigns": list(known.values()), "versions": []}
    versions = db.campaign_versions(conn, campaign)
    if version not in {v["version"] for v in versions}:
        version = None
    return {**base, "campaign": campaign, "version": version, "campaigns": list(known.values()),
            "versions": versions, "name": known[campaign]["name"]}


@app.get("/", response_class=HTMLResponse)
def overview_page(request: Request, campaign: str | None = None, version: int | None = None):
    with connect() as conn:
        scope = get_scope(conn, campaign, version)
        ov = q.overview(conn, scope)
        topics, _ = topic_rows(q.topic_sentiment(conn, scope))
        issue_cats = q.issue_categories(conn, scope)
        outcomes = q.outcomes(conn, scope)
        ctx = {
            "ov": ov, "scope": scope, "sentiment_parts": sentiment_bar(ov), "topics": topics,
            "issue_cats": issue_cats, "issue_max": max([c["open"] for c in issue_cats] or [1]) or 1,
            "outcomes": outcomes, "outcome_max": max([o["n"] for o in outcomes] or [1]),
            "open_issues": q.open_issues(conn, scope=scope), "calls": q.recent_calls(conn, 50, scope),
            "callbacks": q.callbacks(conn, scope),
        }
    return templates.TemplateResponse(request, "index.html", ctx)


@app.get("/calls/{call_id}", response_class=HTMLResponse)
def call_page(request: Request, call_id: str):
    with connect() as conn:
        call = q.call_detail(conn, call_id)
        is_demo = q.overview(conn)["is_demo"]
        cv = (db.get_campaign_version(conn, call["campaign_id"], call["campaign_version"])
              if call and call.get("campaign_id") else None)
    if call is None:
        raise HTTPException(404, "Call not found")
    return templates.TemplateResponse(request, "call.html", {
        "call": call, "cv": cv, "latency": latency_stats(call), "ov": {"is_demo": is_demo}})


@app.get("/escalations", response_class=HTMLResponse)
def escalations_page(request: Request, campaign: str | None = None):
    with connect() as conn:
        scope = get_scope(conn, campaign, None)
        rows = q.escalations(conn, scope)
        is_demo = q.overview(conn)["is_demo"]
    return templates.TemplateResponse(request, "escalations.html",
                                      {"escalations": rows, "scope": scope, "ov": {"is_demo": is_demo}})


# ---------- campaigns (D37) ----------
# Localhost-only internal tool, like the rest of the dashboard: no auth/CSRF yet (D28).

LIMITS = {"topics": cmp.MAX_TOPICS, "triggers": cmp.MAX_TRIGGERS, "name": cmp.NAME_MAX,
          "text": cmp.TEXT_MAX, "safety": cmp.SAFETY_BASE, "severities": cmp.SEVERITIES,
          "product": cmp.PRODUCT_LIMITS, "agent": cmp.AGENT_OPTIONS}


def form_version(form) -> dict:
    """Read the campaign form's fixed slots (topic_name_0.., trigger_when_0..) into a dict."""
    return {
        "company": form.get("company", ""), "agent_name": form.get("agent_name", ""),
        "topics": [{"id": form.get(f"topic_id_{i}", ""), "name": form.get(f"topic_name_{i}", ""),
                    "learn": form.get(f"topic_learn_{i}", "")} for i in range(cmp.MAX_TOPICS)],
        "triggers": [{"id": form.get(f"trigger_id_{i}", ""), "when": form.get(f"trigger_when_{i}", ""),
                      "severity": form.get(f"trigger_severity_{i}", "normal")}
                     for i in range(cmp.MAX_TRIGGERS)],
    }


@app.get("/campaigns", response_class=HTMLResponse)
def campaigns_page(request: Request):
    with connect() as conn:
        rows = db.list_campaigns(conn)
        is_demo = q.overview(conn)["is_demo"]
    return templates.TemplateResponse(request, "campaigns.html", {
        "campaigns": rows, "ov": {"is_demo": is_demo}, "errors": [], "form": {}})


@app.post("/campaigns")
async def create_campaign(request: Request):
    form = await request.form()
    with connect() as conn:
        try:
            # A new campaign starts from the default topics and triggers, then gets edited.
            cid = db.create_campaign(conn, form.get("name", ""), {
                **cmp.DEFAULT_CAMPAIGN, "company": form.get("company", "")})
        except cmp.CampaignError as e:
            rows = db.list_campaigns(conn)
            return templates.TemplateResponse(request, "campaigns.html", {
                "campaigns": rows, "ov": {}, "errors": e.problems, "form": dict(form)}, status_code=400)
    return RedirectResponse(f"/campaigns/{cid}?created=1", status_code=303)


def _campaign_ctx(conn, campaign_id: str, owner: str | None = None) -> dict:
    versions = db.campaign_versions(conn, campaign_id)
    if not versions:
        raise HTTPException(404, "Campaign not found")
    customers = db.list_customers(conn) if owner is None else db.list_customers_of(conn, owner)
    return {"campaign_id": campaign_id, "versions": versions, "current": versions[0],
            "members": [c for c in customers if c["campaign_id"] == campaign_id],
            "others": [c for c in customers if c["campaign_id"] != campaign_id],
            "limits": LIMITS, "ov": {"is_demo": q.overview(conn)["is_demo"]}}


@app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
def campaign_page(request: Request, campaign_id: str, saved: int | None = None, created: int = 0):
    with connect() as conn:
        ctx = _campaign_ctx(conn, campaign_id)
    return templates.TemplateResponse(request, "campaign.html", {
        **ctx, "edit": ctx["current"], "errors": [], "saved": saved, "created": created})


@app.post("/campaigns/{campaign_id}")
async def save_campaign(request: Request, campaign_id: str):
    form = await request.form()
    data = form_version(form)
    with connect() as conn:
        ctx = _campaign_ctx(conn, campaign_id)
        try:
            before = ctx["current"]["version"]
            number = db.save_campaign_version(conn, campaign_id, data)
        except cmp.CampaignError as e:
            return templates.TemplateResponse(request, "campaign.html", {
                **ctx, "edit": data, "errors": e.problems, "saved": None, "created": 0}, status_code=400)
    return RedirectResponse(f"/campaigns/{campaign_id}?saved={number if number != before else 0}",
                            status_code=303)


@app.post("/campaigns/{campaign_id}/customers")
def move_customer(campaign_id: str, customer_id: str = Form(...)):
    with connect() as conn:
        if not db.set_customer_campaign(conn, customer_id, campaign_id):
            raise HTTPException(404, "Campaign or customer not found")
    return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)


@app.post("/escalations/{ticket}/resolve")
def resolve(ticket: str, request: Request):
    # Localhost-only internal tool: no auth/CSRF yet (decision.md D28, known limitation).
    with connect() as conn:
        q.resolve_escalation(conn, ticket)
    back = request.headers.get("referer") or "/escalations"
    return RedirectResponse(back if back.startswith(str(request.base_url)) else "/escalations",
                            status_code=303)


# ---------- JSON API (React dashboard, D39) ----------
# Same queries as the pages above. Every route needs a Clerk login on the email list (web/auth.py).

class CampaignIn(BaseModel):
    name: str = ""
    company: str = ""


class TopicIn(BaseModel):
    id: str = ""
    name: str = ""
    learn: str = ""
    must: bool = False  # must ask (D69)


class TriggerIn(BaseModel):
    id: str = ""
    when: str = ""
    severity: str = "normal"


class IssueIn(BaseModel):
    issue: str = ""
    reply: str = ""


class FaqIn(BaseModel):
    q: str = ""
    a: str = ""


class ProductIn(BaseModel):
    description: str = ""
    issues: list[IssueIn] = []
    faqs: list[FaqIn] = []
    never: list[str] = []


class AgentIn(BaseModel):
    name: str = ""  # used for the company's default agent (D72); a campaign sends agent_name
    gender: str = ""
    voice: str = ""
    tone: str = ""
    language: str = ""
    length: str = ""


class VersionIn(BaseModel):
    company: str = ""
    agent_name: str = ""
    topics: list[TopicIn] = []
    triggers: list[TriggerIn] = []
    product: ProductIn | None = None  # left out: the current product info is kept (D67)
    agent: AgentIn | None = None  # left out: the current agent settings are kept (D68)
    use_company_agent: bool | None = None  # true: the company's agent settings (D72)


class CustomerMove(BaseModel):
    customer_id: str


class InvalidIn(BaseModel):
    note: str


class TalkIn(BaseModel):
    customer_id: str


class CompanyIn(BaseModel):
    name: str = ""
    support_contact: str = ""
    agent: AgentIn = AgentIn()


class CatalogueProductIn(BaseModel):
    name: str = ""
    facts: ProductIn | None = None


class CustomerIn(BaseModel):
    campaign_id: str
    name: str = ""
    phone: str = ""
    product: str = ""          # a name: matched to the catalogue, or added to it (D72)
    product_id: str | None = None
    consented: bool = False
    language_hint: str = ""


class CustomerPatch(BaseModel):
    name: str | None = None
    phone: str | None = None
    product: str | None = None
    product_id: str | None = None
    consented: bool | None = None
    language_hint: str | None = None
    campaign_id: str | None = None


class CustomerImport(BaseModel):
    campaign_id: str
    csv: str


class PhoneIn(BaseModel):
    auth_id: str = ""
    auth_token: str = ""       # empty keeps the saved token, when the Auth ID is the same
    number: str = ""


def problems(e) -> HTTPException:
    return HTTPException(400, {"code": "invalid", "problems": e.problems})


api = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


# ---------- workspaces (D53) ----------
# Every signed-in person has their own workspace: the campaigns they own, and the customers,
# calls and tickets in those campaigns. Someone else's id answers 404, as if it didn't exist.

def owner_of(user: dict = Depends(require_user)) -> str:
    return user["email"]


def _own_campaign(conn, campaign_id: str, owner: str) -> None:
    exists, who = db.campaign_owner(conn, campaign_id)
    if not exists or who != owner:
        raise HTTPException(404, "Campaign not found")


def _own_customer(conn, customer_id: str, owner: str) -> dict:
    exists, who = db.customer_owner(conn, customer_id)
    if not exists or who != owner:
        raise HTTPException(404, "Customer not found")
    return db.get_customer(conn, customer_id)


def _own_call(conn, call_id: str, owner: str) -> None:
    row = conn.execute("SELECT k.owner FROM calls c LEFT JOIN campaigns k ON k.id = c.campaign_id "
                       "WHERE c.id = ?", (call_id,)).fetchone()
    if row is None or row["owner"] != owner:
        raise HTTPException(404, "Call not found")


def _own_ticket(conn, ticket: str, owner: str) -> dict:
    row = conn.execute("""SELECT e.status, k.owner FROM escalations e JOIN calls c ON c.id = e.call_id
                          LEFT JOIN campaigns k ON k.id = c.campaign_id WHERE e.ticket = ?""",
                       (ticket,)).fetchone()
    if row is None or row["owner"] != owner:
        raise HTTPException(404, "Ticket not found")
    return dict(row)


@api.get("/me")
def api_me(user: dict = Depends(require_user)):
    with connect(read_only=True) as conn:
        setup = q.setup_status(conn, user["email"])  # one round trip, demo flag included (D70, D71)
    demo = setup.pop("demo")
    return {**user, "is_demo": demo, "has_campaigns": setup["campaigns"] > 0, "setup": setup}


# Independent queries of one page run at the same time, each on its own pooled connection (D71).
# Every query is a round trip to the database (about 100 ms from India to Neon in Singapore), so
# a page that needed 24 of them in a row took over 2 s; side by side it takes about the slowest.
_DB_THREADS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="db")


def in_parallel(tasks: dict) -> dict:
    """{"name": fn(conn)} -> {"name": result}, each task with its own connection."""
    def run(fn):
        with connect(read_only=True) as conn:  # these tasks only read
            return fn(conn)
    futures = {name: _DB_THREADS.submit(run, fn) for name, fn in tasks.items()}
    return {name: f.result() for name, f in futures.items()}


def _query_scope(owner: str, campaign: str | None, version: int | None, days: int | None) -> dict:
    """The filter the queries need, without the database. Safe to use before get_scope() has
    validated the campaign: every query is limited to the owner's campaigns anyway."""
    out = {"owner": owner, "campaign": campaign, "version": version if campaign else None}
    if since_of(days):
        out["since"] = since_of(days)
    return out


def _overview_parts(qs: dict) -> dict:
    """The overview's independent pieces; with get_scope that's 8, one per pooled connection."""
    return {
        "overview": lambda c: (q.overview(c, qs), q.calls_per_day(c, qs)),
        "topics": lambda c: topic_rows(q.topic_sentiment(c, qs))[0],
        "issue_categories": lambda c: q.issue_categories(c, qs),
        "open_issues": lambda c: q.open_issues(c, scope=qs),
        "outcomes": lambda c: q.outcomes(c, qs),
        "callbacks": lambda c: q.callbacks(c, qs),
        "calls": lambda c: q.recent_calls(c, 10, qs),
    }


@api.get("/overview")
def api_overview(campaign: str | None = None, version: int | None = None, days: int | None = None,
                 owner: str = Depends(owner_of)):
    qs = _query_scope(owner, campaign, version, days)
    r = in_parallel({"scope": lambda c: get_scope(c, campaign, version, owner, days), **_overview_parts(qs)})
    scope = r["scope"]
    if (scope["campaign"], scope["version"]) != (qs["campaign"], qs["version"]):
        # an unknown campaign or version in the URL means "all": redo the numbers for that
        r.update(in_parallel(_overview_parts(_query_scope(owner, scope["campaign"], scope["version"], days))))
    ov, per_day = r["overview"]
    return {"overview": ov, "scope": scope, "sentiment_parts": sentiment_bar(ov), "outcomes": r["outcomes"],
            "topics": r["topics"], "issue_categories": r["issue_categories"], "open_issues": r["open_issues"],
            "calls": r["calls"], "callbacks": r["callbacks"], "per_day": per_day}


def _call_filters(conn, owner, campaign, version, days, outcome, sentiment, status, search):
    scope = get_scope(conn, campaign, version, owner, days)
    return scope, {"outcome": outcome or None, "sentiment": sentiment or None, "status": status or None,
                   "text": (search or "").strip()[:80] or None}


def _with_missed(conn, calls: list[dict]) -> list[dict]:
    """Each call's missed must-ask topics (D69); every campaign version in one round trip (D71)."""
    versions = db.campaign_versions_by_key(conn, {(c.get("campaign_id"), c.get("campaign_version")) for c in calls})
    for c in calls:
        fb = {"feedback_depth": c.get("feedback_depth"), "topics": c.get("topics")} if c.get("feedback_depth") else None
        c["missed_must_ask"] = cmp.missed_must_ask(versions.get((c.get("campaign_id"), c.get("campaign_version"))), fb)
    return calls


@api.get("/calls")
def api_calls(campaign: str | None = None, version: int | None = None, days: int | None = None,
              outcome: str | None = None, sentiment: str | None = None, status: str | None = None,
              search: str | None = None, page: int = 1, per_page: int = 25, owner: str = Depends(owner_of)):
    """The Calls page (D70): filters, search, paging."""
    per_page = max(1, min(per_page, 100))
    f = {"outcome": outcome or None, "sentiment": sentiment or None, "status": status or None,
         "text": (search or "").strip()[:80] or None}
    offset = (max(page, 1) - 1) * per_page

    def calls_for(qs):
        def run(c):
            found = q.search_calls(c, qs, **f, limit=per_page, offset=offset)
            _with_missed(c, found["calls"])
            return found
        return run

    qs = _query_scope(owner, campaign, version, days)
    r = in_parallel({"scope": lambda c: get_scope(c, campaign, version, owner, days), "found": calls_for(qs)})
    scope, found = r["scope"], r["found"]
    if (scope["campaign"], scope["version"]) != (qs["campaign"], qs["version"]):
        found = in_parallel({"found": calls_for(_query_scope(owner, scope["campaign"], scope["version"], days))})["found"]
    return {**found, "page": max(page, 1), "per_page": per_page, "scope": scope,
            "outcomes": q.OUTCOME_LABELS, "ranges": list(RANGES)}


EXPORT_COLUMNS = ["id", "created_at", "name", "phone", "product", "campaign_id", "campaign_version", "channel",
                  "duration_s", "outcome_label", "overall_sentiment", "overall_rating", "summary",
                  "follow_up_needed", "extraction_status", "missed_must_ask"]


def _csv_cell(value) -> str:
    """Text for a spreadsheet cell. A leading =, +, - or @ makes Excel run it as a formula, and
    summaries quote what customers said, so those get a leading apostrophe."""
    text = "; ".join(value) if isinstance(value, list) else "" if value is None else str(value)
    return "'" + text if re.match(r"^[=+\-@]", text) else text


@api.get("/calls/export")
def api_calls_export(campaign: str | None = None, version: int | None = None, days: int | None = None,
                     outcome: str | None = None, sentiment: str | None = None, status: str | None = None,
                     search: str | None = None, owner: str = Depends(owner_of)):
    """The Calls page's current filters as a CSV, up to 5,000 calls (D70)."""
    with connect() as conn:
        scope, f = _call_filters(conn, owner, campaign, version, days, outcome, sentiment, status, search)
        calls = _with_missed(conn, q.search_calls(conn, scope, **f, limit=5000, offset=0)["calls"])
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(EXPORT_COLUMNS)
    for c in calls:
        w.writerow([_csv_cell(c.get(k)) for k in EXPORT_COLUMNS])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="calls.csv"'})


@api.get("/calls/{call_id}")
def api_call(call_id: str, owner: str = Depends(owner_of)):
    with connect() as conn:
        _own_call(conn, call_id, owner)
        call = q.call_detail(conn, call_id)
        cv = (db.get_campaign_version(conn, call["campaign_id"], call["campaign_version"])
              if call.get("campaign_id") else None)
    # Must-ask topics this call's feedback says nothing about (D69).
    return {**call, "cv": cv, "latency": latency_stats(call),
            "missed_must_ask": cmp.missed_must_ask(cv, call.get("feedback")),
            # What's saved on this machine for the call (D63, D66): on Pipecat Cloud there's none.
            "has_audio": _call_file(call_id, "audio.wav") is not None,
            "has_events": _call_file(call_id, "events.jsonl") is not None}


CALL_ID = re.compile(r"^[0-9]{8}-[0-9]{6}(-[0-9a-f]{4})?$")  # how CallLog names a call (agent/bot.py)


def _call_file(call_id: str, name: str) -> Path | None:
    """A file from calls/<id>/, if the call id has the shape CallLog gives it and the file exists."""
    if not CALL_ID.match(call_id):
        return None
    f = ROOT / "calls" / call_id / name
    return f if f.is_file() else None


@api.get("/calls/{call_id}/audio")
def api_call_audio(call_id: str, owner: str = Depends(owner_of)):
    """The call's recording (D63): customer left, agent right."""
    with connect() as conn:
        _own_call(conn, call_id, owner)
    f = _call_file(call_id, "audio.wav")
    if f is None:
        raise HTTPException(404, "No recording for this call")
    return FileResponse(f, media_type="audio/wav")


@api.get("/calls/{call_id}/events")
def api_call_events(call_id: str, owner: str = Depends(owner_of)):
    """Every step of the call (D66), and where the recording starts on the same clock."""
    with connect() as conn:
        _own_call(conn, call_id, owner)
    f = _call_file(call_id, "events.jsonl")
    if f is None:
        raise HTTPException(404, "No timeline for this call")
    events = [json.loads(line) for line in f.read_text().splitlines() if line.strip()]
    audio = _call_file(call_id, "audio.json")
    latency = _call_file(call_id, "latency.jsonl")
    return {"events": events,
            "audio_starts_at": json.loads(audio.read_text()).get("starts_at_t") if audio else None,
            "latency": [json.loads(x) for x in latency.read_text().splitlines() if x.strip()] if latency else []}


@api.post("/calls/{call_id}/extract")
def api_call_extract(call_id: str, owner: str = Depends(owner_of)):
    """Run the post-call extraction again, e.g. after a provider outage (D70)."""
    from extraction.ingest import reextract_from_db
    with connect() as conn:
        _own_call(conn, call_id, owner)
        status = conn.execute("SELECT extraction_status FROM calls WHERE id = ?", (call_id,)).fetchone()[0]
    if status not in ("failed", "pending"):
        raise HTTPException(409, f"This call's extraction is {status}; only failed or pending ones are retried.")
    result = reextract_from_db(call_id)
    if result.get("status") == "failed":
        raise HTTPException(502, {"code": "extraction_failed", "message": str(result.get("error", ""))[:300]})
    return result


@api.get("/escalations")
def api_escalations(campaign: str | None = None, owner: str = Depends(owner_of)):
    with connect() as conn:
        scope = get_scope(conn, campaign, None, owner)
        return {"escalations": q.escalations(conn, scope), "scope": scope}


@api.post("/escalations/{ticket}/resolve")
def api_resolve(ticket: str, owner: str = Depends(owner_of)):
    with connect() as conn:
        _own_ticket(conn, ticket, owner)
        changed = q.resolve_escalation(conn, ticket)
    return {"ticket": ticket, "resolved": changed}


@api.post("/escalations/{ticket}/invalid")
def api_mark_invalid(ticket: str, body: InvalidIn, owner: str = Depends(owner_of)):
    """A ticket raised by mistake, e.g. from a mistranscription (D43, D48). Kept, with the reason."""
    note = body.note.strip()
    if not note:
        raise HTTPException(400, {"code": "invalid", "message": "Say why the ticket is invalid."})
    if len(note) > 300:
        raise HTTPException(400, {"code": "invalid", "message": "Keep the reason under 300 characters."})
    with connect() as conn:
        row = _own_ticket(conn, ticket, owner)
        if row["status"] != "open":
            raise HTTPException(409, {"code": "not_open", "message": f"{ticket} is already {row['status']}."})
        db.mark_escalation_invalid(conn, ticket, note)
    return {"ticket": ticket, "status": "invalid", "note": note}


@api.get("/campaigns")
def api_campaigns(owner: str = Depends(owner_of)):
    with connect() as conn:
        return [{**c, "versions": db.campaign_versions(conn, c["id"])} for c in db.list_campaigns(conn, owner)]


@api.post("/campaigns", status_code=201)
def api_create_campaign(body: CampaignIn, owner: str = Depends(owner_of)):
    with connect() as conn:
        try:
            # Ids are global, so a short random suffix keeps one workspace's names from
            # colliding with (or revealing) another's.
            slug = cmp.slugify(cmp.clean(body.name)) or "campaign"
            company = db.seed_company(conn, owner)
            data = {**cmp.DEFAULT_CAMPAIGN, "company": body.company}
            if company:  # D72: the company's name and agent, nothing to type again
                data.update(company=company["name"], agent_name=company["agent"].get("name") or "Kabir",
                            use_company_agent=True, company_agent=cmp.company_agent(company))
            cid = db.create_campaign(conn, body.name, data, campaign_id=f"{slug}-{secrets.token_hex(2)}",
                                     owner=owner)
            db.seed_company(conn, owner)  # the first campaign also sets up the company
        except cmp.CampaignError as e:
            raise problems(e)
    return {"id": cid}


@api.get("/campaigns/{campaign_id}")
def api_campaign(campaign_id: str, owner: str = Depends(owner_of)):
    with connect() as conn:
        _own_campaign(conn, campaign_id, owner)
        ctx = _campaign_ctx(conn, campaign_id, owner)
        company = db.seed_company(conn, owner)
    ctx.pop("ov")
    return {**ctx, "company": company, "limits": {**LIMITS, "severities": list(cmp.SEVERITIES)}}


@api.put("/campaigns/{campaign_id}")
def api_save_campaign(campaign_id: str, body: VersionIn, owner: str = Depends(owner_of)):
    with connect() as conn:
        _own_campaign(conn, campaign_id, owner)
        before = _campaign_ctx(conn, campaign_id, owner)["current"]["version"]
        data = body.model_dump()
        if data.get("use_company_agent") is None:
            data.pop("use_company_agent")  # not sent: keep what the campaign has (D68, D72)
        company = db.seed_company(conn, owner)
        if company:  # D72: the name comes from the Company page; so may the agent
            data["company"] = company["name"]
            data["company_agent"] = cmp.company_agent(company)
            if data.get("use_company_agent"):
                data["agent"] = None
                data["agent_name"] = company["agent"].get("name") or data.get("agent_name")
        try:
            number = db.save_campaign_version(conn, campaign_id, data)
        except cmp.CampaignError as e:
            raise problems(e)
    return {"version": number, "changed": number != before}


@api.post("/campaigns/{campaign_id}/customers")
def api_move_customer(campaign_id: str, body: CustomerMove, owner: str = Depends(owner_of)):
    with connect() as conn:
        _own_campaign(conn, campaign_id, owner)
        _own_customer(conn, body.customer_id, owner)
        db.set_customer_campaign(conn, body.customer_id, campaign_id)
    return {"customer_id": body.customer_id, "campaign_id": campaign_id}


# ---------- the company and its products (D72) ----------

COMPANY_LIMITS = {"name": cmp.NAME_MAX, "support": cmp.SUPPORT_MAX, "product_name": cmp.PRODUCT_NAME_MAX,
                  "text": cmp.TEXT_MAX, "product": cmp.PRODUCT_LIMITS, "agent": cmp.AGENT_OPTIONS}


@api.get("/company")
def api_company(owner: str = Depends(owner_of)):
    """The company (made from the first campaign for workspaces from before D72) and its products."""
    with connect() as conn:
        company = db.seed_company(conn, owner)
        return {"company": company, "products": db.list_products(conn, owner), "limits": COMPANY_LIMITS}


@api.put("/company")
def api_save_company(body: CompanyIn, owner: str = Depends(owner_of)):
    try:
        company = cmp.validate_company(body.model_dump())
    except cmp.CampaignError as e:
        raise problems(e)
    with connect() as conn:
        db.save_company(conn, owner, company)
        return db.get_company(conn, owner)


@api.post("/products", status_code=201)
def api_add_product(body: CatalogueProductIn, owner: str = Depends(owner_of)):
    try:
        product = cmp.validate_catalogue_product(body.model_dump())
    except cmp.CampaignError as e:
        raise problems(e)
    with connect() as conn:
        if db.product_named(conn, owner, product["name"]):
            raise HTTPException(400, {"code": "invalid", "problems": [f"There's already a product called {product['name']!r}."]})
        return db.get_product(conn, db.create_product(conn, owner, product))


@api.put("/products/{product_id}")
def api_save_product(product_id: str, body: CatalogueProductIn, owner: str = Depends(owner_of)):
    try:
        product = cmp.validate_catalogue_product(body.model_dump())
    except cmp.CampaignError as e:
        raise problems(e)
    with connect() as conn:
        _own_product(conn, product_id, owner)
        same = db.product_named(conn, owner, product["name"])
        if same and same["id"] != product_id:
            raise HTTPException(400, {"code": "invalid", "problems": [f"There's already a product called {product['name']!r}."]})
        db.update_product(conn, product_id, product)
        return db.get_product(conn, product_id)


@api.delete("/products/{product_id}")
def api_delete_product(product_id: str, owner: str = Depends(owner_of)):
    """Customers who bought it keep their record; their calls just have no product facts."""
    with connect() as conn:
        _own_product(conn, product_id, owner)
        db.delete_product(conn, product_id)
    return {"deleted": product_id}


# ---------- customers (D53) ----------

@api.get("/customers")
def api_customers(owner: str = Depends(owner_of)):
    with connect() as conn:
        account = db.get_phone_account(conn, owner)
        return {"customers": db.list_customers_of(conn, owner),
                "campaigns": [{"id": c["id"], "name": c["name"]} for c in db.list_campaigns(conn, owner)],
                "products": [{"id": p["id"], "name": p["name"]} for p in db.list_products(conn, owner)],
                "limits": {"csv_rows": cust.CSV_MAX_ROWS, "languages": list(cust.LANGUAGES)},
                # Calling from the dashboard (D74): the business's number, and each customer's last call.
                "phone": {"connected": account is not None, "number": account["number"] if account else None},
                "dials": db.latest_dial_attempts(conn, owner)}


def _own_product(conn, product_id: str, owner: str) -> dict:
    p = db.get_product(conn, product_id)
    if p is None or p["owner"] != owner:
        raise HTTPException(404, "Product not found")
    return p


def _link_product(conn, owner: str, data: dict, product_id: str | None) -> dict:
    """A customer's product from the catalogue (D72): by id, or by name (matched without case,
    or added to the catalogue so a CSV never fails on a new product). An empty name unlinks."""
    if product_id:
        p = _own_product(conn, product_id, owner)
        return {**data, "product_id": p["id"], "product": p["name"]}
    if "product" in data:
        name = data.get("product")
        if not name:
            return {**data, "product_id": None, "product": None}
        p = db.product_named(conn, owner, name) or {"id": db.create_product(conn, owner, {"name": name}), "name": name}
        return {**data, "product_id": p["id"], "product": p["name"]}
    return data


@api.post("/customers", status_code=201)
def api_add_customer(body: CustomerIn, owner: str = Depends(owner_of)):
    try:
        data = cust.validate_customer(body.model_dump(exclude={"campaign_id", "product_id"}))
    except cust.CustomerError as e:
        raise problems(e)
    with connect() as conn:
        _own_campaign(conn, body.campaign_id, owner)
        data = _link_product(conn, owner, data, body.product_id)
        cid = db.add_customer(conn, {**data, "campaign_id": body.campaign_id})
        return db.get_customer(conn, cid)


@api.post("/customers/import", status_code=201)
def api_import_customers(body: CustomerImport, owner: str = Depends(owner_of)):
    """All or nothing: one bad row and nothing is added, with every problem listed."""
    rows, errors = cust.parse_csv(body.csv)
    if errors:
        raise HTTPException(400, {"code": "invalid", "problems": errors[:50]})
    with connect() as conn:
        _own_campaign(conn, body.campaign_id, owner)
        ids = [db.add_customer(conn, {**_link_product(conn, owner, r, None), "campaign_id": body.campaign_id})
               for r in rows]
    return {"added": len(ids), "without_consent": sum(1 for r in rows if not r["consented"])}


@api.patch("/customers/{customer_id}")
def api_update_customer(customer_id: str, body: CustomerPatch, owner: str = Depends(owner_of)):
    changes = body.model_dump(exclude_unset=True)
    campaign = changes.pop("campaign_id", None)
    product_id = changes.pop("product_id", None)
    try:
        data = cust.validate_customer(changes, partial=True)
    except cust.CustomerError as e:
        raise problems(e)
    with connect() as conn:
        _own_customer(conn, customer_id, owner)
        data = _link_product(conn, owner, data, product_id)
        if campaign is not None:
            _own_campaign(conn, campaign, owner)
            data["campaign_id"] = campaign
        if data:
            db.update_customer(conn, customer_id, data)
        return db.get_customer(conn, customer_id)


# ---------- the business's own number: a Plivo sub-account (D74) ----------
# The business rents an Indian number on Plivo, puts it on a sub-account, and gives Charcha that
# sub-account's Auth ID and Auth Token. Plivo bills them for the calls. The token is encrypted
# in the database and never sent back to the browser.

def _phone_view(account: dict | None) -> dict | None:
    if account is None:
        return None
    return {"auth_id": account["auth_id"], "number": account["number"], "updated_at": account["updated_at"]}


def _not_ready(missing: list[str]) -> HTTPException:
    return HTTPException(503, {"code": "phone_not_ready",
                               "message": "Phone calls aren't set up on the server yet. " + " ".join(missing)})


@api.get("/phone")
def api_phone(owner: str = Depends(owner_of)):
    with connect(read_only=True) as conn:
        account = db.get_phone_account(conn, owner)
    return {"missing": vault.missing_settings(), "account": _phone_view(account)}


@api.put("/phone")
def api_save_phone(body: PhoneIn, owner: str = Depends(owner_of)):
    """Checks the login and the number with Plivo before saving anything."""
    auth_id, token = body.auth_id.strip(), body.auth_token.strip()
    number = re.sub(r"[\s()-]", "", body.number)
    wrong = []
    if not plivo.AUTH_ID.match(auth_id):
        wrong.append("Paste the sub-account's Auth ID: letters and numbers, from the Plivo console.")
    elif plivo.is_main_account(auth_id):
        wrong.append("That's your main Plivo account's Auth ID. Create a sub-account (Account > "
                     "Subaccounts), move the number to it, and use the sub-account's Auth ID and Token.")
    if not plivo.E164.match(number):
        wrong.append("Write the number with its country code, e.g. +918012345678.")
    if wrong:
        raise HTTPException(400, {"code": "invalid", "problems": wrong})
    if missing := vault.missing_settings():
        raise _not_ready(missing)
    with connect(read_only=True) as conn:
        current = db.get_phone_account(conn, owner)
    if not token:
        if not current or current["auth_id"] != auth_id:
            raise HTTPException(400, {"code": "invalid", "problems": ["Paste the sub-account's Auth Token."]})
        try:
            token = vault.decrypt(current["auth_token"])
        except vault.VaultError as e:
            raise HTTPException(400, {"code": "invalid", "problems": [str(e)]})
    try:  # outside the database connection: these are two calls to Plivo
        plivo.check_login(auth_id, token)
        plivo.check_number(auth_id, token, number)
    except plivo.PlivoError as e:
        raise HTTPException(400, {"code": "plivo", "problems": [str(e)]})
    with connect() as conn:
        db.save_phone_account(conn, owner, auth_id, vault.encrypt(token), number)
        return {"missing": [], "account": _phone_view(db.get_phone_account(conn, owner))}


@api.delete("/phone")
def api_delete_phone(owner: str = Depends(owner_of)):
    with connect() as conn:
        db.delete_phone_account(conn, owner)
    return {"missing": vault.missing_settings(), "account": None}


def _voice_server_up(host: str) -> bool:
    """agent/phone.py answers /healthz through its public address (ngrok, or the server)."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"https://{host}/healthz", headers={"ngrok-skip-browser-warning": "1"})
    try:
        with urllib.request.urlopen(req, timeout=8) as res:
            return json.loads(res.read()).get("ok") is True
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


@api.post("/customers/{customer_id}/call", status_code=201)
def api_call_customer(customer_id: str, owner: str = Depends(owner_of)):
    """Ring a customer from the business's number. Plivo calls the voice server when they answer
    (agent/phone.py), through links signed here that name this workspace, customer and attempt."""
    with connect(read_only=True) as conn:
        customer = _own_customer(conn, customer_id, owner)
        account = db.get_phone_account(conn, owner)
        busy = db.calling_now(conn, customer_id)
    name = customer["name"]
    if not customer.get("consented"):
        raise HTTPException(400, {"code": "not_consented", "message": f"{name} hasn't agreed to be called."})
    phone = re.sub(r"[\s()-]", "", customer.get("phone") or "")
    if not plivo.E164.match(phone):
        raise HTTPException(400, {"code": "bad_number",
                                  "message": f"{name}'s number needs its country code, e.g. +919812345678."})
    if account is None:
        raise HTTPException(400, {"code": "no_phone", "message": "Connect your Plivo number on the Company page first."})
    if missing := vault.missing_settings():
        raise _not_ready(missing)
    if busy:
        raise HTTPException(409, {"code": "calling", "message": f"Already calling {name}."})
    try:
        token = vault.decrypt(account["auth_token"])
    except vault.VaultError as e:
        raise HTTPException(400, {"code": "phone_token", "message": str(e)})
    host = vault.public_host()
    if not _voice_server_up(host):
        raise HTTPException(503, {"code": "voice_server_down",
                                  "message": f"The voice server isn't answering at https://{host}. Start it "
                                             "(uv run python agent/phone.py) and the tunnel or server in front of it."})
    with connect() as conn:
        attempt = db.add_dial_attempt(conn, owner, customer_id)
    link = vault.sign({"c": customer_id, "o": owner, "a": attempt}, "stream", vault.STREAM_SECS)
    hangup = vault.sign({"o": owner, "a": attempt}, "hangup", vault.HANGUP_SECS)
    try:
        request_uuid = plivo.place_call(account["auth_id"], token, account["number"], phone,
                                        f"https://{host}/plivo/answer/{link}", f"https://{host}/plivo/hangup/{hangup}")
    except plivo.PlivoError as e:
        with connect() as conn:
            db.update_dial_attempt(conn, attempt, status="failed", reason=str(e))
        raise HTTPException(502 if (e.status or 0) >= 500 or e.status is None else 400,
                            {"code": "plivo", "message": str(e)})
    with connect() as conn:
        db.update_dial_attempt(conn, attempt, status="ringing", request_uuid=request_uuid)
        return db.get_dial_attempt(conn, attempt)


# ---------- Talk: browser calls (D51; local bot D53) ----------

@api.get("/talk")
def api_talk(owner: str = Depends(owner_of)):
    with connect() as conn:
        customers = talk.callable_customers(db.list_customers_of(conn, owner))
    return {"configured": talk.mode() != "off", "mode": talk.mode(), "customers": customers}


@api.post("/talk/start")
def api_talk_start(body: TalkIn, owner: str = Depends(owner_of)):
    with connect() as conn:
        customer = _own_customer(conn, body.customer_id, owner)
    if not customer.get("consented"):
        raise HTTPException(400, {"code": "not_consented",
                                  "message": f"{customer['name']} hasn't agreed to be called."})
    return talk.start_session(customer["id"], owner=owner)


# Last, so every /api route above is registered (include_router copies the routes it has now).
app.include_router(api)
