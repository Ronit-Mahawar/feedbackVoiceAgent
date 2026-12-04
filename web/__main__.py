"""uv run python -m web   ->  http://127.0.0.1:8050

Bound to 127.0.0.1 only: the HTML pages show every workspace's customers and phone numbers
with no login, so they must not be reachable from the network (decision.md D28). The JSON API
(/api, used by the React dashboard) needs a Clerk login and shows each user only their own
workspace (D53).
"""
import os
import socket
import sys

from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from db.database import database_url, db_path

HOST = "127.0.0.1"

if __name__ == "__main__":
    # Local runs read CLERK_JWKS_URL, ALLOWED_EMAILS, etc. from .env, like the bot does.
    # override=False: a variable set on the command line (FEEDBACK_DB=data/demo.db ...) wins.
    # Cloud Run doesn't use this file; it gets its env from deploy/cloudrun.sh.
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    # The Talk page calls the local bot (agent/bot.py) unless Pipecat Cloud is configured (D53).
    os.environ.setdefault("LOCAL_BOT_URL", "http://localhost:7860")
    port = int(os.getenv("DASHBOARD_PORT", "8050"))
    # Check before uvicorn starts: if the port is taken, uvicorn logs an error and exits,
    # but the URL still answers - from the *other* app - which looks like a bug in ours.
    with socket.socket() as s:
        if s.connect_ex((HOST, port)) == 0:
            sys.exit(f"Port {port} is already in use by another program. "
                     f"Pick another: DASHBOARD_PORT=8051 uv run python -m web")
    print(f"Dashboard on http://{HOST}:{port}  (database: {"Postgres from DATABASE_URL" if database_url() else db_path()})")
    uvicorn.run("web.app:app", host=HOST, port=port, reload=bool(os.getenv("DEV")))
