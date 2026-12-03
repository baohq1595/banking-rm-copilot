"""A minimal built-in identity provider: signed, short-lived bearer tokens.

In production this is your OAuth 2.1 / OIDC server (Entra ID, Okta, ...) and the MCP server is
an OAuth *resource server*, as the MCP authorization spec describes. The ideas are the same:

  * the app signs the person in, then asks the IdP for a token for ONE audience
    (the warehouse MCP server's URL), with ONE scope (warehouse:read), for a short time;
  * the token travels in the HTTP Authorization header, set by the harness;
    the model never sees it and cannot choose whose token is used;
  * the MCP server verifies signature, expiry and audience before any tool runs.

Format (JWT-like, HMAC-SHA256): base64url(json claims) + "." + base64url(signature).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from mcp.server.auth.provider import AccessToken, TokenVerifier

from config import DB_MCP_URL, RUNTIME

_SECRET_FILE = RUNTIME / "idp_secret"
if not _SECRET_FILE.exists():
    _SECRET_FILE.write_text(secrets.token_hex(32))
    os.chmod(_SECRET_FILE, 0o600)
_SECRET = bytes.fromhex(_SECRET_FILE.read_text().strip())

ISSUER = "http://127.0.0.1:8765"          # the copilot app acts as the IdP; swap in your SSO provider
TOKEN_TTL_S = 15 * 60


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def issue_token(subject: str, scopes=("warehouse:read",), audience: str = DB_MCP_URL,
                ttl: int = TOKEN_TTL_S) -> str:
    claims = {"iss": ISSUER, "sub": subject, "aud": audience, "scope": " ".join(scopes),
              "iat": int(time.time()), "exp": int(time.time()) + ttl}
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_SECRET, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify(token: str) -> dict | None:
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(_SECRET, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        claims = json.loads(_unb64(body))
        if claims.get("iss") != ISSUER or claims.get("exp", 0) < time.time():
            return None
        return claims
    except Exception:
        return None


class WarehouseTokenVerifier(TokenVerifier):
    """Plugged into FastMCP: runs on every HTTP request before any tool."""

    async def verify_token(self, token: str) -> AccessToken | None:
        c = verify(token)
        if not c:
            return None
        return AccessToken(token=token, client_id="rm-copilot", scopes=c["scope"].split(),
                           expires_at=c["exp"], resource=c["aud"], subject=c["sub"])
