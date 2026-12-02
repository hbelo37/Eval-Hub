"""Sign-in for the hosted Quality Hub (Supabase Auth).

Turned on by setting SUPABASE_URL (and SUPABASE_ANON_KEY for the browser). Without it, Quality Hub runs open, as on
a laptop. When on, every /api call except the agent endpoints (which use the agent's API key) needs a Supabase
access token, sent as "Authorization: Bearer <token>" or in the qh_token cookie.

Who gets in:
- ADMIN_EMAILS set (approval mode): anyone can ask by signing in; they wait until an admin approves them on the
  Access page. Admins always get in, and ALLOWED_EMAILS are approved in advance.
- ADMIN_EMAILS empty (invite-only): only people invited in Supabase, and, when set, only ALLOWED_EMAILS.

Tokens are checked with the project's signing keys (JWKS, current Supabase projects) or, for projects on the
legacy shared secret, with SUPABASE_JWT_SECRET.
"""

import os
import re
from functools import lru_cache
from typing import Optional
from urllib.parse import urlparse

import jwt

# called by agents with their API key, or needed before signing in (the How to use guides hold no data)
OPEN_PATHS = ("/api/auth/config", "/api/auth/request", "/api/health", "/api/ingest", "/api/sdk/config", "/api/guides/")


def enabled() -> bool:
    return bool(os.environ.get("SUPABASE_URL", "").strip())


def supabase_url() -> str:
    """The project address, e.g. https://abcd1234.supabase.co. Anything after it is dropped (a copied
    .../rest/v1/ breaks sign-in), and a dashboard link .../project/<ref> is turned into the project address."""
    raw = os.environ.get("SUPABASE_URL", "").strip()
    u = urlparse(raw if "://" in raw else "https://" + raw)
    m = re.search(r"/project/([a-z0-9]+)", u.path)
    if u.hostname in ("supabase.com", "app.supabase.com") and m:
        return f"https://{m.group(1)}.supabase.co"
    return f"{u.scheme or 'https'}://{u.netloc}"


def public_config() -> dict:
    """What the browser needs to show the sign-in screen (the anon key is public by design)."""
    if not enabled():
        return {"enabled": False}
    return {"enabled": True, "supabase_url": supabase_url(),
            "anon_key": os.environ.get("SUPABASE_ANON_KEY", ""), "approval": approval_mode(), "self_signup": self_signup()}


def _emails(var: str) -> set:
    return {e.strip().lower() for e in os.environ.get(var, "").split(",") if e.strip()}


def allowed_emails() -> set:
    return _emails("ALLOWED_EMAILS")


def admin_emails() -> set:
    return _emails("ADMIN_EMAILS")


def self_signup() -> bool:
    """Anyone may get a sign-in link because Quality Hub itself decides who gets in (admins approve, or
    ALLOWED_EMAILS). Without either list, Supabase's own user list is the only lock, so links go to existing users only."""
    return approval_mode() or bool(allowed_emails())


def approval_mode() -> bool:
    """New people ask for access and an admin approves them (instead of being invited in Supabase)."""
    return bool(admin_emails())


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{url}/auth/v1/.well-known/jwks.json", cache_keys=True, lifespan=3600)


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def user_from_token(token: Optional[str]) -> str:
    """The signed-in user's email, or AuthError."""
    if not token:
        raise AuthError(401, "Sign in to use Quality Hub")
    try:
        alg = jwt.get_unverified_header(token).get("alg", "")
        secret = os.environ.get("SUPABASE_JWT_SECRET", "")
        if alg == "HS256":
            if not secret:
                raise AuthError(401, "This token needs SUPABASE_JWT_SECRET on the server")
            claims = jwt.decode(token, secret, algorithms=["HS256"], audience="authenticated")
        else:
            key = _jwks_client(supabase_url()).get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key.key, algorithms=["ES256", "RS256"], audience="authenticated")
    except AuthError:
        raise
    except jwt.ExpiredSignatureError:
        raise AuthError(401, "Your sign-in has expired; sign in again")
    except Exception:
        raise AuthError(401, "Invalid sign-in token")
    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise AuthError(401, "The sign-in token has no email")
    return email


def token_from(headers, cookies) -> Optional[str]:
    h = headers.get("authorization") or ""
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return cookies.get("qh_token")
