from __future__ import annotations

import base64
import hashlib
import hmac
import html
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from xbrain.config import Settings

_CODE_TTL_SECONDS = 120
_CSRF_TTL_SECONDS = 600


def hash_token(raw: str) -> str:
    """Return SHA-256 hex digest of a raw OAuth token."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_pkce(code_verifier: str, code_challenge: str, method: str) -> bool:
    """Verify OAuth 2.1 PKCE code_verifier against stored code_challenge."""
    if not code_challenge:
        return True
    if not code_verifier:
        return False
    m = (method or "plain").upper()
    if m == "S256":
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return hmac.compare_digest(computed, code_challenge)
    if m == "PLAIN":
        return hmac.compare_digest(code_verifier, code_challenge)
    return False


def _append_query_params(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing.update({k: v for k, v in params.items() if v != ""})
    return urlunparse(parsed._replace(query=urlencode(existing)))


class OAuthService:
    """Minimal single-user OAuth 2.0/2.1 Authorization Server backed by PostgreSQL token storage."""

    def __init__(self, cfg: Settings, db_getter: Any) -> None:
        self.cfg = cfg
        self._db_getter = db_getter
        self._codes: dict[str, dict[str, Any]] = {}
        self._csrf_nonces: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return self.cfg.oauth_enabled

    @property
    def issuer(self) -> str:
        return self.cfg.oauth_issuer.rstrip("/")

    def _prune_memory(self) -> None:
        now = time.time()
        self._codes = {k: v for k, v in self._codes.items() if v["expires_at"] > now}
        self._csrf_nonces = {k: exp for k, exp in self._csrf_nonces.items() if exp > now}

    def is_redirect_allowed(self, redirect_uri: str) -> bool:
        if not redirect_uri:
            return False
        return any(redirect_uri.startswith(prefix) for prefix in self.cfg.oauth_redirect_prefixes)

    def issue_csrf_nonce(self) -> str:
        self._prune_memory()
        nonce = secrets.token_urlsafe(24)
        self._csrf_nonces[nonce] = time.time() + _CSRF_TTL_SECONDS
        return nonce

    def consume_csrf_nonce(self, nonce: str) -> bool:
        self._prune_memory()
        exp = self._csrf_nonces.pop(nonce, None)
        return exp is not None and exp > time.time()

    def issue_auth_code(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        scope: str,
        code_challenge: str,
        code_challenge_method: str,
    ) -> str:
        self._prune_memory()
        code = secrets.token_urlsafe(32)
        self._codes[code] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope or "mcp",
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method or "S256",
            "expires_at": time.time() + _CODE_TTL_SECONDS,
        }
        return code

    def consume_auth_code(self, code: str) -> dict[str, Any] | None:
        self._prune_memory()
        entry = self._codes.pop(code, None)
        if not entry or entry["expires_at"] <= time.time():
            return None
        return entry

    async def issue_tokens(self, client_id: str, scope: str = "mcp") -> dict[str, Any]:
        db = self._db_getter()
        now = datetime.now(timezone.utc)
        access_raw = secrets.token_urlsafe(32)
        refresh_raw = secrets.token_urlsafe(40)
        access_exp = now + timedelta(seconds=self.cfg.oauth_access_token_ttl)
        refresh_exp = now + timedelta(seconds=self.cfg.oauth_refresh_token_ttl)

        await db.execute(
            """
            INSERT INTO oauth_tokens (token_hash, token_type, client_id, scope, expires_at)
            VALUES (%s, 'access', %s, %s, %s), (%s, 'refresh', %s, %s, %s)
            """,
            (
                hash_token(access_raw),
                client_id,
                scope,
                access_exp,
                hash_token(refresh_raw),
                client_id,
                scope,
                refresh_exp,
            ),
        )
        return {
            "access_token": access_raw,
            "token_type": "Bearer",
            "expires_in": self.cfg.oauth_access_token_ttl,
            "refresh_token": refresh_raw,
            "scope": scope,
        }

    async def refresh_access_token(self, refresh_raw: str, client_id: str) -> dict[str, Any] | None:
        db = self._db_getter()
        row = await db.fetchone(
            """
            SELECT client_id, scope, expires_at, revoked
            FROM oauth_tokens
            WHERE token_hash = %s AND token_type = 'refresh'
            """,
            (hash_token(refresh_raw),),
        )
        if not row or row["revoked"]:
            return None
        if row["client_id"] != client_id:
            return None
        exp = row["expires_at"]
        if isinstance(exp, datetime) and exp <= datetime.now(timezone.utc):
            return None

        now = datetime.now(timezone.utc)
        access_raw = secrets.token_urlsafe(32)
        access_exp = now + timedelta(seconds=self.cfg.oauth_access_token_ttl)
        scope = row.get("scope") or "mcp"
        await db.execute(
            """
            INSERT INTO oauth_tokens (token_hash, token_type, client_id, scope, expires_at)
            VALUES (%s, 'access', %s, %s, %s)
            """,
            (hash_token(access_raw), client_id, scope, access_exp),
        )
        return {
            "access_token": access_raw,
            "token_type": "Bearer",
            "expires_in": self.cfg.oauth_access_token_ttl,
            "refresh_token": refresh_raw,
            "scope": scope,
        }

    async def verify_access_token(self, raw_token: str) -> bool:
        if not raw_token or not self.enabled:
            return False
        db = self._db_getter()
        row = await db.fetchone(
            """
            SELECT expires_at, revoked
            FROM oauth_tokens
            WHERE token_hash = %s AND token_type = 'access'
            """,
            (hash_token(raw_token),),
        )
        if not row or row["revoked"]:
            return False
        exp = row["expires_at"]
        if isinstance(exp, datetime) and exp <= datetime.now(timezone.utc):
            return False
        return True

    def verify_client_credentials(self, client_id: str, client_secret: str) -> bool:
        if not self.enabled:
            return False
        return hmac.compare_digest(client_id, self.cfg.oauth_client_id) and hmac.compare_digest(
            client_secret, self.cfg.oauth_client_secret
        )

    def render_consent_page(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        state: str,
        scope: str,
        code_challenge: str,
        code_challenge_method: str,
        csrf_nonce: str,
        error: str = "",
    ) -> str:
        err_html = f'<p style="color:#dc2626;margin:0 0 12px;font-size:14px;">{html.escape(error)}</p>' if error else ""
        return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>授权访问 xBrain</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:#f8fafc; margin:0; padding:24px; display:flex; justify-content:center; align-items:center; min-height:100vh; box-sizing:border-box; }}
    .card {{ background:#fff; border:1px solid #e2e8f0; border-radius:12px; padding:24px; width:100%; max-width:380px; box-shadow:0 4px 16px rgba(15,23,42,.06); }}
    h1 {{ font-size:20px; margin:0 0 8px; color:#0f172a; }}
    p.meta {{ font-size:13px; color:#475569; margin:0 0 18px; line-height:1.5; }}
    label {{ display:block; font-size:13px; color:#334155; margin-bottom:6px; }}
    input[type=password] {{ width:100%; padding:10px 12px; border:1px solid #cbd5e1; border-radius:8px; font-size:15px; box-sizing:border-box; margin-bottom:16px; }}
    button {{ width:100%; padding:11px; border:0; border-radius:8px; background:#2563eb; color:#fff; font-size:15px; font-weight:600; cursor:pointer; }}
    button:hover {{ background:#1d4ed8; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>xBrain 授权确认</h1>
    <p class="meta">客户端 <code>{html.escape(client_id)}</code> 请求通过外部 MCP 访问你的知识库（已排除 <code>{html.escape(self.cfg.external_exclude_tags or "无")}</code> 标签）。</p>
    {err_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
      <input type="hidden" name="state" value="{html.escape(state)}" />
      <input type="hidden" name="scope" value="{html.escape(scope)}" />
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}" />
      <input type="hidden" name="csrf_nonce" value="{html.escape(csrf_nonce)}" />
      <label for="password">管理员口令</label>
      <input id="password" name="password" type="password" autocomplete="current-password" required autofocus />
      <button type="submit">允许授权</button>
    </form>
  </div>
</body>
</html>"""


class OAuthBearerMiddleware:
    """ASGI wrapper enforcing OAuth 2.0 Bearer token verification for `/mcp-external`."""

    def __init__(self, app: ASGIApp, oauth: OAuthService) -> None:
        self.app = app
        self.oauth = oauth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if not self.oauth.enabled:
            resp = JSONResponse({"error": "external_mcp_disabled"}, status_code=503)
            await resp(scope, receive, send)
            return

        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        auth_val = headers.get("authorization", "")
        token = ""
        if auth_val.lower().startswith("bearer "):
            token = auth_val[7:].strip()

        if not await self.oauth.verify_access_token(token):
            meta_url = f"{self.oauth.issuer}/.well-known/oauth-protected-resource"
            resp = JSONResponse(
                {"error": "invalid_token", "error_description": "Missing or invalid Bearer access token"},
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer resource_metadata="{meta_url}"'},
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


def _extract_basic_credentials(auth_header: str) -> tuple[str, str]:
    if not auth_header.lower().startswith("basic "):
        return "", ""
    try:
        decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
        cid, _, csec = decoded.partition(":")
        return cid, csec
    except Exception:
        return "", ""


def register_oauth_routes(app: FastAPI, oauth: OAuthService) -> None:
    """Register OAuth 2.0/2.1 discovery, authorization, and token endpoints on FastAPI."""

    @app.get("/.well-known/oauth-protected-resource")
    @app.get("/.well-known/oauth-protected-resource/mcp-external")
    async def oauth_protected_resource() -> JSONResponse:
        if not oauth.enabled:
            raise HTTPException(status_code=404, detail="OAuth not configured")
        return JSONResponse(
            {
                "resource": f"{oauth.issuer}/mcp-external",
                "authorization_servers": [oauth.issuer],
                "bearer_methods_supported": ["header"],
                "scopes_supported": ["mcp"],
            }
        )

    @app.get("/.well-known/oauth-authorization-server")
    async def oauth_authorization_server() -> JSONResponse:
        if not oauth.enabled:
            raise HTTPException(status_code=404, detail="OAuth not configured")
        return JSONResponse(
            {
                "issuer": oauth.issuer,
                "authorization_endpoint": f"{oauth.issuer}/oauth/authorize",
                "token_endpoint": f"{oauth.issuer}/oauth/token",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256", "plain"],
                "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
                "scopes_supported": ["mcp"],
            }
        )

    @app.get("/oauth/authorize")
    async def oauth_authorize_get(
        response_type: str = "",
        client_id: str = "",
        redirect_uri: str = "",
        state: str = "",
        scope: str = "mcp",
        code_challenge: str = "",
        code_challenge_method: str = "",
    ) -> HTMLResponse:
        if not oauth.enabled:
            raise HTTPException(status_code=503, detail="OAuth not configured")
        if response_type != "code":
            raise HTTPException(status_code=400, detail="Unsupported response_type")
        if not hmac.compare_digest(client_id, oauth.cfg.oauth_client_id):
            raise HTTPException(status_code=400, detail="Invalid client_id")
        if not oauth.is_redirect_allowed(redirect_uri):
            raise HTTPException(status_code=400, detail="Disallowed redirect_uri")
        nonce = oauth.issue_csrf_nonce()
        page = oauth.render_consent_page(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            csrf_nonce=nonce,
        )
        return HTMLResponse(page)

    @app.post("/oauth/authorize")
    async def oauth_authorize_post(request: Request) -> Any:
        if not oauth.enabled:
            raise HTTPException(status_code=503, detail="OAuth not configured")
        raw_body = (await request.body()).decode("utf-8")
        form = dict(parse_qsl(raw_body, keep_blank_values=True))
        client_id = form.get("client_id", "")
        redirect_uri = form.get("redirect_uri", "")
        state = form.get("state", "")
        scope = form.get("scope", "mcp")
        code_challenge = form.get("code_challenge", "")
        code_challenge_method = form.get("code_challenge_method", "")
        csrf_nonce = form.get("csrf_nonce", "")
        password = form.get("password", "")

        if not hmac.compare_digest(client_id, oauth.cfg.oauth_client_id) or not oauth.is_redirect_allowed(redirect_uri):
            raise HTTPException(status_code=400, detail="Invalid client_id or redirect_uri")

        if not oauth.consume_csrf_nonce(csrf_nonce) or not hmac.compare_digest(password, oauth.cfg.oauth_admin_password):
            new_nonce = oauth.issue_csrf_nonce()
            page = oauth.render_consent_page(
                client_id=client_id,
                redirect_uri=redirect_uri,
                state=state,
                scope=scope,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                csrf_nonce=new_nonce,
                error="口令错误或页面已过期，请重试。",
            )
            return HTMLResponse(page, status_code=401)

        code = oauth.issue_auth_code(
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
        )
        target = _append_query_params(redirect_uri, {"code": code, "state": state})
        return RedirectResponse(url=target, status_code=302)

    @app.post("/oauth/token")
    async def oauth_token(request: Request) -> JSONResponse:
        if not oauth.enabled:
            raise HTTPException(status_code=503, detail="OAuth not configured")
        ctype = (request.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            data = await request.json()
        else:
            raw_body = (await request.body()).decode("utf-8")
            data = dict(parse_qsl(raw_body, keep_blank_values=True))

        basic_cid, basic_csec = _extract_basic_credentials(request.headers.get("authorization", ""))
        client_id = str(data.get("client_id") or basic_cid)
        client_secret = str(data.get("client_secret") or basic_csec)
        if not oauth.verify_client_credentials(client_id, client_secret):
            return JSONResponse({"error": "invalid_client"}, status_code=401)

        grant_type = str(data.get("grant_type") or "")
        if grant_type == "authorization_code":
            code = str(data.get("code") or "")
            redirect_uri = str(data.get("redirect_uri") or "")
            code_verifier = str(data.get("code_verifier") or "")
            entry = oauth.consume_auth_code(code)
            if not entry or entry["client_id"] != client_id:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            if redirect_uri and redirect_uri != entry["redirect_uri"]:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            if not verify_pkce(code_verifier, entry["code_challenge"], entry["code_challenge_method"]):
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            tokens = await oauth.issue_tokens(client_id=client_id, scope=entry["scope"])
            return JSONResponse(tokens, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

        if grant_type == "refresh_token":
            refresh_raw = str(data.get("refresh_token") or "")
            tokens = await oauth.refresh_access_token(refresh_raw, client_id=client_id)
            if not tokens:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            return JSONResponse(tokens, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
