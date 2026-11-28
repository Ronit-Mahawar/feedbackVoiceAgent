"""Feedback dashboard: server-rendered FastAPI + Jinja2, no JS build step (decision.md D28).

    uv run python -m web                                  # real data (data/feedback.db)
    FEEDBACK_DB=data/demo.db uv run python -m web         # demo data (run `python -m db.demo` first)

Pages:  /  overview · /calls/{id} transcript + extracted feedback · /escalations
API:    /api/overview · /api/calls · /api/calls/{id}   (same queries as the pages)
"""
import json
import statistics
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from db.database import ROOT, connect
from web import queries as q

HERE = Path(__file__).resolve().parent
CALLS_DIR = ROOT / "calls"

app = FastAPI(title="Acme feedback calls")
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


def latency_stats(call_id: str) -> dict | None:
    """Voice calls log per-reply latency next to the transcript (agent/bot.py)."""
    path = CALLS_DIR / call_id / "latency.jsonl"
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


@app.get("/", response_class=HTMLResponse)
def overview_page(request: Request):
    with connect() as conn:
        ov = q.overview(conn)
        topics, _ = topic_rows(q.topic_sentiment(conn))
        issue_cats = q.issue_categories(conn)
        outcomes = q.outcomes(conn)
        ctx = {
            "ov": ov, "sentiment_parts": sentiment_bar(ov), "topics": topics,
            "issue_cats": issue_cats, "issue_max": max([c["open"] for c in issue_cats] or [1]) or 1,
            "outcomes": outcomes, "outcome_max": max([o["n"] for o in outcomes] or [1]),
            "open_issues": q.open_issues(conn), "calls": q.recent_calls(conn, 50),
            "callbacks": q.callbacks(conn),
        }
    return templates.TemplateResponse(request, "index.html", ctx)


@app.get("/calls/{call_id}", response_class=HTMLResponse)
def call_page(request: Request, call_id: str):
    with connect() as conn:
        call = q.call_detail(conn, call_id)
        is_demo = q.overview(conn)["is_demo"]
    if call is None:
        raise HTTPException(404, "Call not found")
    return templates.TemplateResponse(request, "call.html", {
        "call": call, "latency": latency_stats(call_id), "ov": {"is_demo": is_demo}})


@app.get("/escalations", response_class=HTMLResponse)
def escalations_page(request: Request):
    with connect() as conn:
        rows = q.escalations(conn)
        is_demo = q.overview(conn)["is_demo"]
    return templates.TemplateResponse(request, "escalations.html",
                                      {"escalations": rows, "ov": {"is_demo": is_demo}})


@app.post("/escalations/{ticket}/resolve")
def resolve(ticket: str, request: Request):
    # Localhost-only internal tool: no auth/CSRF yet (decision.md D28, known limitation).
    with connect() as conn:
        q.resolve_escalation(conn, ticket)
    back = request.headers.get("referer") or "/escalations"
    return RedirectResponse(back if back.startswith(str(request.base_url)) else "/escalations",
                            status_code=303)


# ---------- JSON API ----------

@app.get("/api/overview")
def api_overview():
    with connect() as conn:
        return {"overview": q.overview(conn), "outcomes": q.outcomes(conn),
                "topics": q.topic_sentiment(conn), "issue_categories": q.issue_categories(conn)}


@app.get("/api/calls")
def api_calls(limit: int = 100):
    with connect() as conn:
        return q.recent_calls(conn, min(limit, 500))


@app.get("/api/calls/{call_id}")
def api_call(call_id: str):
    with connect() as conn:
        call = q.call_detail(conn, call_id)
    if call is None:
        raise HTTPException(404, "Call not found")
    return call
