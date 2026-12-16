"""The API as deployed on the internet (decision.md D45).

Only the Clerk-protected /api routes and a health check. The server-rendered pages in
web/app.py (/, /calls, /campaigns...) have no login and stay localhost-only (D28), so they
are deliberately not part of this app.

    uvicorn web.public:app --host 0.0.0.0 --port 8080
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from web.app import api
from web.auth import dashboard_origins

app = FastAPI(title="Feedback calls API", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(CORSMiddleware, allow_origins=dashboard_origins(), allow_credentials=False,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                   allow_headers=["Authorization", "Content-Type"])
app.include_router(api)


@app.get("/healthz")
def healthz():
    """For the host's health check. Says nothing about the data."""
    return {"ok": True}
