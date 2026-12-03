"""Feedback dashboard: server-rendered FastAPI + Jinja2 pages (D28) and the JSON API for the
React dashboard in apps/dashboard (D39). The Jinja pages stay until the React one matches them.

    uv run python -m web                                  # real data (data/feedback.db)
    FEEDBACK_DB=data/demo.db uv run python -m web         # demo data (run `python -m db.demo` first)

Pages:  /  overview · /calls/{id} transcript + extracted feedback · /escalations
        /campaigns · /campaigns/{id}   what each business wants to learn and escalate (D37)
API:    /api/...  same queries and actions as the pages, behind a Clerk login + email list (web/auth.py)

The overview, escalations and API take ?campaign=<id>&version=<n> to narrow to one campaign.
"""
import json
import statistics
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

import campaigns as cmp
from db import database as db
from db.database import ROOT, connect
from web import queries as q
from web import talk
from web.auth import dashboard_origins, require_user

HERE = Path(__file__).resolve().parent
CALLS_DIR = ROOT / "calls"

app = FastAPI(title="Feedback calls")
# The React dashboard (apps/dashboard) calls /api from its own origin once deployed;
# in development Vite proxies /api, so this only matters later. Bearer tokens, no cookies.
app.add_middleware(CORSMiddleware, allow_origins=dashboard_origins(), allow_credentials=False,
                   allow_methods=["GET", "POST", "PUT"], allow_headers=["Authorization", "Content-Type"])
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


def get_scope(conn, campaign: str | None, version: int | None) -> dict:
    """Validated ?campaign=&version= filter; unknown values fall back to 'all'."""
    known = {c["id"]: c for c in db.list_campaigns(conn)}
    if not campaign or campaign not in known:
        return {"campaign": None, "version": None, "campaigns": list(known.values()), "versions": []}
    versions = db.campaign_versions(conn, campaign)
    if version not in {v["version"] for v in versions}:
        version = None
    return {"campaign": campaign, "version": version, "campaigns": list(known.values()),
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
          "text": cmp.TEXT_MAX, "safety": cmp.SAFETY_BASE, "severities": cmp.SEVERITIES}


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


def _campaign_ctx(conn, campaign_id: str) -> dict:
    versions = db.campaign_versions(conn, campaign_id)
    if not versions:
        raise HTTPException(404, "Campaign not found")
    customers = db.list_customers(conn)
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


class TriggerIn(BaseModel):
    id: str = ""
    when: str = ""
    severity: str = "normal"


class VersionIn(BaseModel):
    company: str = ""
    agent_name: str = ""
    topics: list[TopicIn] = []
    triggers: list[TriggerIn] = []


class CustomerMove(BaseModel):
    customer_id: str


class InvalidIn(BaseModel):
    note: str


class TalkIn(BaseModel):
    customer_id: str


def problems(e: cmp.CampaignError) -> HTTPException:
    return HTTPException(400, {"code": "invalid", "problems": e.problems})


api = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


@api.get("/me")
def api_me(user: dict = Depends(require_user)):
    with connect() as conn:
        return {**user, "is_demo": q.overview(conn)["is_demo"]}


@api.get("/overview")
def api_overview(campaign: str | None = None, version: int | None = None):
    with connect() as conn:
        scope = get_scope(conn, campaign, version)
        ov = q.overview(conn, scope)
        topics, _ = topic_rows(q.topic_sentiment(conn, scope))
        return {"overview": ov, "scope": scope, "sentiment_parts": sentiment_bar(ov),
                "outcomes": q.outcomes(conn, scope), "topics": topics,
                "issue_categories": q.issue_categories(conn, scope),
                "open_issues": q.open_issues(conn, scope=scope), "calls": q.recent_calls(conn, 50, scope),
                "callbacks": q.callbacks(conn, scope)}


@api.get("/calls")
def api_calls(limit: int = 100, campaign: str | None = None, version: int | None = None):
    with connect() as conn:
        return q.recent_calls(conn, min(limit, 500), get_scope(conn, campaign, version))


@api.get("/calls/{call_id}")
def api_call(call_id: str):
    with connect() as conn:
        call = q.call_detail(conn, call_id)
        if call is None:
            raise HTTPException(404, "Call not found")
        cv = (db.get_campaign_version(conn, call["campaign_id"], call["campaign_version"])
              if call.get("campaign_id") else None)
    return {**call, "cv": cv, "latency": latency_stats(call)}


@api.get("/escalations")
def api_escalations(campaign: str | None = None):
    with connect() as conn:
        scope = get_scope(conn, campaign, None)
        return {"escalations": q.escalations(conn, scope), "scope": scope}


@api.post("/escalations/{ticket}/resolve")
def api_resolve(ticket: str):
    with connect() as conn:
        changed = q.resolve_escalation(conn, ticket)
    return {"ticket": ticket, "resolved": changed}


@api.post("/escalations/{ticket}/invalid")
def api_mark_invalid(ticket: str, body: InvalidIn):
    """A ticket raised by mistake, e.g. from a mistranscription (D43, D48). Kept, with the reason."""
    note = body.note.strip()
    if not note:
        raise HTTPException(400, {"code": "invalid", "message": "Say why the ticket is invalid."})
    if len(note) > 300:
        raise HTTPException(400, {"code": "invalid", "message": "Keep the reason under 300 characters."})
    with connect() as conn:
        row = conn.execute("SELECT status FROM escalations WHERE ticket = ?", (ticket,)).fetchone()
        if row is None:
            raise HTTPException(404, "Ticket not found")
        if row["status"] != "open":
            raise HTTPException(409, {"code": "not_open", "message": f"{ticket} is already {row['status']}."})
        db.mark_escalation_invalid(conn, ticket, note)
    return {"ticket": ticket, "status": "invalid", "note": note}


@api.get("/campaigns")
def api_campaigns():
    with connect() as conn:
        return [{**c, "versions": db.campaign_versions(conn, c["id"])} for c in db.list_campaigns(conn)]


@api.post("/campaigns", status_code=201)
def api_create_campaign(body: CampaignIn):
    with connect() as conn:
        try:
            cid = db.create_campaign(conn, body.name, {**cmp.DEFAULT_CAMPAIGN, "company": body.company})
        except cmp.CampaignError as e:
            raise problems(e)
    return {"id": cid}


@api.get("/campaigns/{campaign_id}")
def api_campaign(campaign_id: str):
    with connect() as conn:
        ctx = _campaign_ctx(conn, campaign_id)
    ctx.pop("ov")
    return {**ctx, "limits": {**LIMITS, "severities": list(cmp.SEVERITIES)}}


@api.put("/campaigns/{campaign_id}")
def api_save_campaign(campaign_id: str, body: VersionIn):
    with connect() as conn:
        before = _campaign_ctx(conn, campaign_id)["current"]["version"]
        try:
            number = db.save_campaign_version(conn, campaign_id, body.model_dump())
        except cmp.CampaignError as e:
            raise problems(e)
    return {"version": number, "changed": number != before}


@api.post("/campaigns/{campaign_id}/customers")
def api_move_customer(campaign_id: str, body: CustomerMove):
    with connect() as conn:
        if not db.set_customer_campaign(conn, body.customer_id, campaign_id):
            raise HTTPException(404, "Campaign or customer not found")
    return {"customer_id": body.customer_id, "campaign_id": campaign_id}




# ---------- Talk: browser calls on Pipecat Cloud (D51) ----------

@api.get("/talk")
def api_talk():
    with connect() as conn:
        customers = talk.callable_customers(db.list_customers(conn))
    return {"configured": talk.configured(), "customers": customers}


@api.post("/talk/start")
def api_talk_start(body: TalkIn):
    with connect() as conn:
        customer = db.get_customer(conn, body.customer_id)
    if customer is None:
        raise HTTPException(404, "Customer not found")
    if not customer.get("consented"):
        raise HTTPException(400, {"code": "not_consented",
                                  "message": f"{customer['name']} hasn't agreed to be called."})
    return talk.start_session(customer["id"])


# Last, so every /api route above is registered (include_router copies the routes it has now).
app.include_router(api)
