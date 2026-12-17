from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from xbrain.config import Settings
from xbrain.oauth import hash_token
from xbrain.server import (
    create_app,
    external_kb_search,
    external_memory_add,
    external_short_memory_close,
    external_short_memory_get,
    external_short_memory_save,
    external_truth_get,
    external_truth_upsert,
    mcp_external,
)


class _FakeOAuthDB:
    def __init__(self) -> None:
        self.tokens: dict[str, dict[str, Any]] = {}

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        if "INSERT INTO oauth_tokens" in sql:
            if len(params) == 8:
                self.tokens[params[0]] = {
                    "token_type": "access",
                    "client_id": params[1],
                    "scope": params[2],
                    "expires_at": params[3],
                    "revoked": False,
                }
                self.tokens[params[4]] = {
                    "token_type": "refresh",
                    "client_id": params[5],
                    "scope": params[6],
                    "expires_at": params[7],
                    "revoked": False,
                }
            elif len(params) == 4:
                self.tokens[params[0]] = {
                    "token_type": "access",
                    "client_id": params[1],
                    "scope": params[2],
                    "expires_at": params[3],
                    "revoked": False,
                }

    async def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        if "SELECT 1 AS ok" in sql:
            return {"ok": 1}
        tok = self.tokens.get(params[0])
        if not tok:
            return None
        if "token_type = 'access'" in sql and tok["token_type"] != "access":
            return None
        if "token_type = 'refresh'" in sql and tok["token_type"] != "refresh":
            return None
        return dict(tok)


def _make_oauth_settings() -> Settings:
    return Settings(
        oauth_issuer="https://hb.example.com",
        oauth_client_id="gemini-client",
        oauth_client_secret="super-secret-xyz",
        oauth_admin_password="my-admin-pass",
        external_exclude_tags="work",
    )


async def test_external_mcp_exposes_expected_tools() -> None:
    tool_names = {t.name for t in await mcp_external.list_tools()}
    assert tool_names == {
        "kb_search",
        "kb_tree",
        "kb_get",
        "truth_get",
        "memory_add",
        "truth_upsert",
        "short_memory_save",
        "short_memory_get",
        "short_memory_close",
    }


def test_oauth_full_pkce_flow_and_external_mcp_access(tmp_path: Path) -> None:
    fake_db = _FakeOAuthDB()
    mock_search = MagicMock()
    mock_search.kb_search = AsyncMock(return_value={"truths": [], "results": [], "pending_review_count": 0})
    cfg = _make_oauth_settings()

    app = create_app(
        settings=cfg,
        override_deps={"db": fake_db, "search": mock_search, "nas_root": str(tmp_path)},
    )

    with TestClient(app, base_url="https://hb.example.com") as client:
        # 1. Discovery endpoints
        pr = client.get("/.well-known/oauth-protected-resource")
        assert pr.status_code == 200
        assert pr.json()["resource"] == "https://hb.example.com/mcp-external"

        as_meta = client.get("/.well-known/oauth-authorization-server")
        assert as_meta.status_code == 200
        assert as_meta.json()["token_endpoint"] == "https://hb.example.com/oauth/token"

        # 2. Unauthenticated /mcp-external returns 401 + WWW-Authenticate
        unauth = client.post("/mcp-external", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert unauth.status_code == 401
        assert "resource_metadata=" in unauth.headers["www-authenticate"]

        # 3. Disallowed redirect_uri rejected
        bad_redir = client.get(
            "/oauth/authorize",
            params={"response_type": "code", "client_id": "gemini-client", "redirect_uri": "https://evil.example/cb"},
        )
        assert bad_redir.status_code == 400

        # 4. Consent page GET + PKCE S256
        verifier = "test-pkce-verifier-0123456789abcdefghijklmnopqrstuvwxyz"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        redirect_uri = "https://oauth-redirect.googleusercontent.com/r/abc123"
        get_auth = client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": "gemini-client",
                "redirect_uri": redirect_uri,
                "state": "st-99",
                "scope": "mcp",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert get_auth.status_code == 200
        m = re.search(r'name="csrf_nonce" value="([^"]+)"', get_auth.text)
        assert m is not None
        nonce = m.group(1)

        # Wrong password rejected
        wrong_pw = client.post(
            "/oauth/authorize",
            data={
                "client_id": "gemini-client",
                "redirect_uri": redirect_uri,
                "state": "st-99",
                "scope": "mcp",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "csrf_nonce": nonce,
                "password": "wrong",
            },
            follow_redirects=False,
        )
        assert wrong_pw.status_code == 401
        m2 = re.search(r'name="csrf_nonce" value="([^"]+)"', wrong_pw.text)
        assert m2 is not None
        nonce2 = m2.group(1)

        # Correct password issues 302 with code
        ok_auth = client.post(
            "/oauth/authorize",
            data={
                "client_id": "gemini-client",
                "redirect_uri": redirect_uri,
                "state": "st-99",
                "scope": "mcp",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "csrf_nonce": nonce2,
                "password": "my-admin-pass",
            },
            follow_redirects=False,
        )
        assert ok_auth.status_code == 302
        loc = urlparse(ok_auth.headers["location"])
        qs = parse_qs(loc.query)
        assert qs["state"] == ["st-99"]
        code = qs["code"][0]

        # 5. Exchange code for tokens via Basic auth + PKCE verifier
        basic = base64.b64encode(b"gemini-client:super-secret-xyz").decode("ascii")
        tok_resp = client.post(
            "/oauth/token",
            headers={"Authorization": f"Basic {basic}"},
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200
        tok_data = tok_resp.json()
        access_token = tok_data["access_token"]
        refresh_token = tok_data["refresh_token"]
        assert hash_token(access_token) in fake_db.tokens

        # 6. Access /mcp-external with valid Bearer token
        mcp_resp = client.post(
            "/mcp-external",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "gemini", "version": "1.0.0"},
                },
            },
        )
        assert mcp_resp.status_code == 200
        assert "xBrain External" in mcp_resp.text

        # 7. Refresh token flow
        ref_resp = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": "gemini-client",
                "client_secret": "super-secret-xyz",
                "refresh_token": refresh_token,
            },
        )
        assert ref_resp.status_code == 200
        new_access = ref_resp.json()["access_token"]
        assert new_access != access_token

        # 8. Expired token rejected
        fake_db.tokens[hash_token(new_access)]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=5)
        expired = client.post(
            "/mcp-external",
            headers={"Authorization": f"Bearer {new_access}"},
            json={"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}},
        )
        assert expired.status_code == 401


async def test_external_mcp_filters_work_tags(tmp_path: Path) -> None:
    mock_search = MagicMock()
    mock_search.kb_search = AsyncMock(
        return_value={
            "truths": [
                {"key": "home.network.topology", "tags": ["home", "network"], "content": "ok"},
                {"key": "work.office.proxy", "tags": ["work", "proxy"], "content": "secret"},
                {"key": "project.acme.arch", "tags": ["work", "acme"], "content": "secret2"},
            ],
            "short_term_memories": [
                {
                    "scope_key": "home:dishwasher-selection",
                    "tags": ["home", "family"],
                    "summary": "ok",
                    "source_refs": [
                        {
                            "agent": "antigravity",
                            "host": "macbook",
                            "session_id": "ag-1",
                            "locator": "/Users/alice/.gemini/antigravity/brain/ag-1/transcript.jsonl",
                        }
                    ],
                },
                {"scope_key": "work:soc-refactor", "tags": ["work"], "summary": "secret"},
                {"scope_key": "project:secret", "tags": ["work", "tech"], "summary": "secret2"},
            ],
            "results": [
                {"kind": "doc_chunk", "tags": ["home"], "content": "home doc"},
                {"kind": "doc_chunk", "tags": ["work", "security"], "content": "work doc"},
                {"kind": "memory", "content": "personal note", "metadata": {"tags": ["personal"]}},
                {"kind": "memory", "content": "work note", "metadata": {"tags": ["work"]}},
            ],
            "pending_review_count": 3,
        }
    )
    mock_truth = MagicMock()
    mock_truth.get = AsyncMock(
        return_value=[
            {"key": "home.nas", "tags": ["home"]},
            {"key": "work.secret", "tags": ["internal"]},
        ]
    )
    mock_truth.upsert = AsyncMock(return_value={"key": "home.test", "version": 1})
    mock_stm = MagicMock()
    mock_stm.save = AsyncMock(return_value={"scope_key": "home:trip", "visibility": "family"})
    mock_stm.get = AsyncMock(
        return_value=[
            {
                "scope_key": "home:trip",
                "tags": ["home", "family"],
                "source_refs": [
                    {
                        "agent": "claude",
                        "host": "macbook",
                        "session_id": "cl-1",
                        "locator": "/Users/alice/.claude/projects/cl-1.jsonl",
                    }
                ],
            },
            {"scope_key": "work:incident", "tags": ["work"]},
        ]
    )
    mock_stm.get_exact = AsyncMock(
        side_effect=[
            {"scope_key": "project:internal", "tags": ["work"]},
            {"scope_key": "home:trip", "tags": ["home", "family"]},
        ]
    )
    mock_stm.close = AsyncMock(return_value={"item": {"scope_key": "home:trip", "status": "completed"}})

    create_app(
        settings=_make_oauth_settings(),
        override_deps={
            "search": mock_search,
            "truth": mock_truth,
            "short_term": mock_stm,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )

    res = await external_kb_search(query="test")
    assert [t["key"] for t in res["truths"]] == ["home.network.topology"]
    assert [s["scope_key"] for s in res["short_term_memories"]] == ["home:dishwasher-selection"]
    assert "locator" not in res["short_term_memories"][0]["source_refs"][0]
    assert res["short_term_memories"][0]["source_refs"][0]["session_id"] == "ag-1"
    assert [r["content"] for r in res["results"]] == ["home doc", "personal note"]

    truths = await external_truth_get("all")
    assert [t["key"] for t in truths] == ["home.nas"]

    denied = await external_truth_upsert(key="work.foo", title="t", content="c")
    assert denied["error"] == "forbidden_scope"

    allowed = await external_truth_upsert(key="home.test", title="t", content="c", tags=["home"])
    assert allowed["key"] == "home.test"

    stm_denied = await external_short_memory_save(
        scope_key="work:secret-task", title="t", summary="s", tags=["tech"]
    )
    assert stm_denied["error"] == "forbidden_scope"

    stm_denied_tag = await external_short_memory_save(
        scope_key="project:foo", title="t", summary="s", tags=["work"]
    )
    assert stm_denied_tag["error"] == "forbidden_scope"

    stm_allowed = await external_short_memory_save(
        scope_key="home:trip", title="日本行程", summary="筹备中", tags=["home", "family"], visibility="family"
    )
    assert stm_allowed["scope_key"] == "home:trip"

    stm_list = await external_short_memory_get()
    assert [s["scope_key"] for s in stm_list] == ["home:trip"]
    assert "locator" not in stm_list[0]["source_refs"][0]
    assert stm_list[0]["source_refs"][0]["agent"] == "claude"
    assert await external_short_memory_get(scope_key="work:incident") == []

    stm_close_denied_prefix = await external_short_memory_close(scope_key="work:incident")
    assert stm_close_denied_prefix["error"] == "forbidden_scope"

    stm_close_denied_tag = await external_short_memory_close(scope_key="project:internal")
    assert stm_close_denied_tag["error"] == "forbidden_scope"

    stm_close_ok = await external_short_memory_close(scope_key="home:trip")
    assert stm_close_ok["item"]["status"] == "completed"


async def test_external_mcp_domain_model_params(tmp_path: Path) -> None:
    tools = {t.name: t for t in await mcp_external.list_tools()}
    assert "kind" in tools["truth_upsert"].input_schema["properties"]
    assert "kind" in tools["memory_add"].input_schema["properties"]
    assert "entity_path" in tools["memory_add"].input_schema["properties"]
    assert "kind" in tools["truth_get"].input_schema["properties"]

    mock_truth = MagicMock()
    mock_truth.upsert = AsyncMock(return_value={"key": "me/preferences/travel", "kind": "preferences", "version": 1})
    mock_truth.get = AsyncMock(return_value=[{"key": "me/preferences/travel", "kind": "preferences", "tags": ["me"]}])
    mock_mem = MagicMock()
    mock_mem.add_memory = AsyncMock(return_value={"id": "mem-1", "kind": "patterns", "entity_path": "me/travel"})

    create_app(
        settings=_make_oauth_settings(),
        override_deps={
            "truth": mock_truth,
            "mem": mock_mem,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )

    pref_res = await external_truth_upsert(
        key="me/preferences/travel",
        title="Travel Preference",
        content="Prefer aisle seats.",
        tags=["me"],
        kind="preferences",
    )
    assert pref_res["kind"] == "preferences"
    mock_truth.upsert.assert_awaited_once_with(
        key="me/preferences/travel",
        title="Travel Preference",
        content="Prefer aisle seats.",
        tags=["me"],
        visibility="private",
        reason="",
        source="gemini_app",
        kind="preferences",
    )

    mock_truth.upsert.reset_mock()
    await external_truth_upsert(
        key="home/network/router",
        title="Router",
        content="192.168.1.1",
    )
    mock_truth.upsert.assert_awaited_once_with(
        key="home/network/router",
        title="Router",
        content="192.168.1.1",
        tags=None,
        visibility="private",
        reason="",
        source="gemini_app",
    )

    got = await external_truth_get("me/preferences", kind="preferences")
    assert len(got) == 1
    mock_truth.get.assert_awaited_once_with(key_or_prefix="me/preferences", kind="preferences")

    mem_res = await external_memory_add(
        content="Always book direct flights when possible.",
        tags=["travel"],
        kind="patterns",
        entity_path="me/travel",
    )
    assert mem_res["kind"] == "patterns"
    mock_mem.add_memory.assert_awaited_once_with(
        content="Always book direct flights when possible.",
        tags=["travel"],
        visibility="private",
        source="gemini_app",
        kind="patterns",
        entity_path="me/travel",
    )

    mock_mem.add_memory.reset_mock()
    for blocked_path in ("work/secret", "work", "me/cognition/notes"):
        denied = await external_memory_add(
            content="should be blocked",
            entity_path=blocked_path,
        )
        assert denied["error"] == "forbidden_scope"
    mock_mem.add_memory.assert_not_awaited()
