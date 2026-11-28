"""uv run python -m web   ->  http://127.0.0.1:8050

Bound to 127.0.0.1 only: the dashboard shows customer names and phone numbers and has
no login yet, so it must not be reachable from the network (decision.md D28).
"""
import os
import socket
import sys

import uvicorn

from db.database import db_path

HOST = "127.0.0.1"

if __name__ == "__main__":
    port = int(os.getenv("DASHBOARD_PORT", "8050"))
    # Check before uvicorn starts: if the port is taken, uvicorn logs an error and exits,
    # but the URL still answers - from the *other* app - which looks like a bug in ours.
    with socket.socket() as s:
        if s.connect_ex((HOST, port)) == 0:
            sys.exit(f"Port {port} is already in use by another program. "
                     f"Pick another: DASHBOARD_PORT=8051 uv run python -m web")
    print(f"Dashboard on http://{HOST}:{port}  (database: {db_path()})")
    uvicorn.run("web.app:app", host=HOST, port=port, reload=bool(os.getenv("DEV")))
