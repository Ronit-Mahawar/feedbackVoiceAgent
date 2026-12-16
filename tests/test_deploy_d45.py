"""What gets deployed (decision.md D45): the public API serves no login-free pages, the
Pipecat Cloud entry point loads, and the images never contain secrets or local data."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402


def test_public_api_has_no_unauthenticated_pages(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("CLERK_JWKS_URL", raising=False)
    from web.public import app
    c = TestClient(app)
    assert c.get("/healthz").json() == {"ok": True}
    for path in ["/", "/escalations", "/campaigns", "/calls/x", "/docs", "/openapi.json", "/static/app.css"]:
        assert c.get(path).status_code == 404, path
    assert c.get("/api/overview").status_code == 503  # Clerk not configured: closed, not open
    assert c.post("/escalations/ESC-1/resolve").status_code in (404, 405)


def test_pipecat_cloud_entry_point_exposes_the_bot():
    import importlib.util
    import inspect
    # Load ROOT/bot.py by path: other tests put agent/ on sys.path, where `bot` is agent/bot.py.
    spec = importlib.util.spec_from_file_location("pcc_entry", ROOT / "bot.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    assert inspect.iscoroutinefunction(entry.bot)
    assert set(entry._agent.transport_params) == {"webrtc", "daily", "twilio", "telnyx", "plivo"}  # phone: D52, D74


def test_images_keep_secrets_and_local_data_out():
    ignore = (ROOT / ".dockerignore").read_text().split()
    for pattern in [".env", "calls", "data/*.db", ".git", "apps"]:
        assert pattern in ignore, pattern
    for dockerfile in ["Dockerfile", "Dockerfile.api"]:
        text = (ROOT / dockerfile).read_text()
        assert "COPY . " not in text and "COPY ./ " not in text, dockerfile  # nothing copied wholesale
        copies = [line for line in text.splitlines() if line.startswith("COPY")]
        assert not any(".env" in line for line in copies), dockerfile


def test_api_image_is_slim_and_self_contained():
    """Cloud Run image (D46): only the api dependency group and the API's own modules."""
    text = (ROOT / "Dockerfile.api").read_text()
    assert "--only-group api" in text
    copies = " ".join(line for line in text.splitlines() if line.startswith("COPY ./"))
    for needed in ["./web", "./db", "./campaigns.py", "./customers.py", "./telephony", "data/customers.json"]:
        assert needed in copies, needed
    for not_needed in ["./agent", "./extraction", "llm_provider"]:
        assert not_needed not in copies, not_needed
    assert "${PORT" in text  # Cloud Run tells the container which port to use


def test_api_group_covers_what_the_public_api_imports():
    import tomllib
    group = tomllib.loads((ROOT / "pyproject.toml").read_text())["dependency-groups"]["api"]
    names = {g.split("[")[0].split(">")[0].split("=")[0].strip().lower() for g in group}
    assert {"fastapi", "uvicorn", "jinja2", "python-multipart", "pyjwt", "psycopg"} <= names


def test_cloud_upload_and_deploy_keep_secrets_out():
    ignore = (ROOT / ".gcloudignore").read_text().split()
    for pattern in [".env", ".env.*", "calls/", "data/*.db", ".git", "apps/", ".venv"]:
        assert pattern in ignore, pattern
    script = (ROOT / "deploy" / "cloudrun.sh").read_text()
    assert 'SECRETS="DATABASE_URL=${SECRET}:latest"' in script    # from Secret Manager
    assert 'PIPECAT_PUBLIC_KEY=${PIPECAT_SECRET}:latest' in script  # D51, also a secret
    assert '--set-secrets "$SECRETS"' in script
    assert script.count("--data-file=-") == 3                       # values via stdin, not argv (D75: + the phone key)
    env_block = script.split('<<YAML\n', 1)[1].split("\nYAML", 1)[0]
    assert "CLERK_JWKS_URL" in env_block                            # plain env vars...
    assert "DATABASE_URL" not in env_block and "PIPECAT_PUBLIC_KEY" not in env_block  # ...not secrets
