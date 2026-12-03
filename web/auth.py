"""Login for the JSON API (decision.md D39): Clerk session tokens plus an email allow-list.

The React dashboard signs people in with Clerk and sends the session token as
`Authorization: Bearer <jwt>`. Every /api route checks it here:

    CLERK_JWKS_URL     https://<your-app>.clerk.accounts.dev/.well-known/jwks.json
    ALLOWED_EMAILS     comma-separated; everyone else gets 403 even with a valid login
    DASHBOARD_ORIGINS  where the dashboard runs (checked against the token's `azp`)

Clerk's session token has no email by default: add `"email": "{{user.primary_email_address}}"`
under Sessions → Customize session token (guide.md). With CLERK_JWKS_URL unset the API
answers 503: there is deliberately no "auth off" switch.
"""
import os
from functools import lru_cache

import jwt
from fastapi import HTTPException, Request

JWKS_SUFFIX = "/.well-known/jwks.json"


def _csv(name: str, default: str = "") -> list[str]:
    return [s.strip() for s in os.getenv(name, default).split(",") if s.strip()]


def dashboard_origins() -> list[str]:
    return [o.rstrip("/") for o in _csv("DASHBOARD_ORIGINS", "http://localhost:5173")]


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    # Keys are cached for an hour; an unknown `kid` (Clerk rotated keys) triggers a refetch.
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=3600, timeout=5)


def _deny(status: int, code: str, message: str):
    raise HTTPException(status, {"code": code, "message": message},
                        headers={"WWW-Authenticate": "Bearer"} if status == 401 else None)


def require_user(request: Request) -> dict:
    """FastAPI dependency: the signed-in, allowed user, or an HTTP error the dashboard can show."""
    url = os.getenv("CLERK_JWKS_URL", "").strip()
    if not url:
        _deny(503, "login_not_configured", "Login isn't set up: add CLERK_JWKS_URL to .env (see guide.md).")

    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        _deny(401, "signed_out", "Sign in to see the dashboard.")

    try:
        key = _jwks_client(url).get_signing_key_from_jwt(token.strip()).key
    except jwt.PyJWKClientConnectionError:
        _deny(503, "login_unreachable", "Couldn't reach Clerk to check your session. Try again shortly.")
    except jwt.PyJWTError:
        _deny(401, "bad_token", "Your session isn't valid. Sign in again.")

    issuer = url[: -len(JWKS_SUFFIX)] if url.endswith(JWKS_SUFFIX) else None
    try:
        claims = jwt.decode(token.strip(), key, algorithms=["RS256"], issuer=issuer, leeway=5,
                            options={"require": ["exp", "iat", "sub"], "verify_aud": False})
    except jwt.ExpiredSignatureError:
        _deny(401, "expired", "Your session expired. Sign in again.")
    except jwt.PyJWTError:
        _deny(401, "bad_token", "Your session isn't valid. Sign in again.")

    # Clerk puts the page's origin in `azp`; a token minted for another site must not work here.
    azp = (claims.get("azp") or "").rstrip("/")
    if azp and azp not in dashboard_origins():
        _deny(401, "bad_token", "This session belongs to a different site.")

    email = (claims.get("email") or "").strip().lower()
    if not email:
        _deny(403, "no_email_claim",
              "Clerk's session token has no email. Add the email claim in Clerk (see guide.md).")
    if email not in {e.lower() for e in _csv("ALLOWED_EMAILS")}:
        _deny(403, "not_allowed", f"{email} isn't on this dashboard's access list.")
    return {"id": claims["sub"], "email": email}
