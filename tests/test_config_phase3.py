from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx
import yaml
from fastapi.testclient import TestClient

from xbrain.config_service import mask_secret, upsert_env_vars
from xbrain.embedder import HotSwappableEmbedder, build_embedder
from xbrain.llm_router import LLMRouter
from xbrain.reembed_service import ReembedService
from xbrain.server import create_app


def test_mask_secret_and_upsert_env_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert mask_secret("") == ""
    assert mask_secret("short") == "***"
    assert mask_secret("sk-1234567890abcd") == "sk-***abcd"

    env_path = tmp_path / ".env"
    env_path.write_text("# comment\nFOO=bar\nOPENAI_API_KEY=old\n", encoding="utf-8")
    upsert_env_vars(env_path, {"OPENAI_API_KEY": "sk-new-secret-9999", "NEW_KEY": "val1"})

    text = env_path.read_text(encoding="utf-8")
    assert "# comment" in text
    assert "FOO=bar" in text
    assert "OPENAI_API_KEY=sk-new-secret-9999" in text
    assert "NEW_KEY=val1" in text
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("NEW_KEY", raising=False)


@respx.mock
def test_admin_config_llm_and_diagnostics_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    models_path = tmp_path / "models.yaml"
    models_path.write_text(
        yaml.safe_dump(
            {
                "llm_router": {
                    "providers": {
                        "openai": {"base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY"}
                    },
                    "routes": {
                        "default": [{"provider": "openai", "model": "gpt-4o-mini"}],
                        "bulk_ingest": [{"provider": "openai", "model": "gpt-4o-mini"}],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    env_path = tmp_path / ".env"
    env_path.write_text("", encoding="utf-8")

    class _NoopLedger:
        async def get_spend(self, provider: str, billing_cycle_day: int) -> tuple[float, float]:
            return 0.0, 0.0

        async def record(self, entry: dict) -> None:
            return None

    router = LLMRouter(yaml.safe_load(models_path.read_text(encoding="utf-8")), _NoopLedger())

    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value={"ok": 1, "cnt": 0, "total": 0.0, "value": {"provider": "ollama", "model": "bge-m3", "dims": 1024}})
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_alerts = MagicMock()
    fake_alerts.status.return_value = {"active": False, "active_alerts": []}
    fake_orch = MagicMock()
    fake_orch.get_metrics.return_value = {"daily_calls": 0, "daily_max_calls": 120, "channel_hits": {}}

    proxy = HotSwappableEmbedder(build_embedder("ollama", model="bge-m3"))
    reembed_svc = ReembedService(fake_db, proxy)

    app = create_app(
        override_deps={
            "db": fake_db,
            "router": router,
            "embedder": proxy,
            "reembed": reembed_svc,
            "embedding_fingerprint_status": {"matched": True},
            "alerts": fake_alerts,
            "orchestrator": fake_orch,
            "models_path": models_path,
            "env_path": env_path,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    # PUT /config/llm saves secret to .env (NOT models.yaml) and hot-reloads router
    secret = "sk-deepseek-supersecret-1234"
    put_res = client.put(
        "/api/v1/admin/config/llm",
        json={
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": secret,
            "default_model": "deepseek-chat",
            "ingest_model": "deepseek-chat",
        },
    )
    assert put_res.status_code == 200
    data = put_res.json()
    assert data["configured"] is True
    assert data["routes"]["default"][0] == {"provider": "deepseek", "model": "deepseek-chat"}
    assert secret not in models_path.read_text(encoding="utf-8")
    assert f"DEEPSEEK_API_KEY={secret}" in env_path.read_text(encoding="utf-8")
    assert "deepseek" in router.providers_by_name

    # POST /config/llm/test uses stored env key when api_key is omitted
    respx.post("https://api.deepseek.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "pong"}}]})
    )
    test_res = client.post(
        "/api/v1/admin/config/llm/test",
        json={"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    )
    assert test_res.status_code == 200
    assert test_res.json()["ok"] is True

    # GET /diagnostics/export must never contain plaintext secret
    diag = client.get("/api/v1/admin/diagnostics/export")
    assert diag.status_code == 200
    diag_text = json.dumps(diag.json())
    assert secret not in diag_text
    assert "server_version" in diag.json()

    # Append a fallback provider (as_fallback=True) and verify route order
    fb_res = client.put(
        "/api/v1/admin/config/llm",
        json={
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-openai-fallback-9999",
            "default_model": "gpt-4o-mini",
            "ingest_model": "gpt-4o-mini",
            "as_fallback": True,
        },
    )
    assert fb_res.status_code == 200
    assert fb_res.json()["routes"]["default"] == [
        {"provider": "deepseek", "model": "deepseek-chat"},
        {"provider": "openai", "model": "gpt-4o-mini"},
    ]

    # Reorder and trim route chain via PUT /config/llm/routes with sync_bulk_ingest=True
    reorder_res = client.put(
        "/api/v1/admin/config/llm/routes",
        json={
            "default": [
                {"provider": "openai", "model": "gpt-4o-mini"},
                {"provider": "deepseek", "model": "deepseek-chat"},
            ],
            "sync_bulk_ingest": True,
        },
    )
    assert reorder_res.status_code == 200
    assert reorder_res.json()["routes"]["default"][0]["provider"] == "openai"
    assert reorder_res.json()["routes"]["bulk_ingest"] == reorder_res.json()["routes"]["default"]

    # Upsert custom provider, list models via /v1/models, and delete unused provider
    up_res = client.put(
        "/api/v1/admin/config/llm/providers/my_relay",
        json={
            "base_url": "https://relay.example.com/v1",
            "api_key": "  sk-relay-secret-1234\n",
            "currency": "CNY",
        },
    )
    assert up_res.status_code == 200
    assert any(p["name"] == "my_relay" and p["has_key"] for p in up_res.json()["providers"])
    assert "MY_RELAY_API_KEY=sk-relay-secret-1234" in env_path.read_text(encoding="utf-8")

    respx.get("https://relay.example.com/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "qwen-max"}, {"id": "deepseek-v3"}]})
    )
    models_res = client.post("/api/v1/admin/config/llm/providers/models", json={"provider": "my_relay"})
    assert models_res.status_code == 200
    assert models_res.json()["models"] == ["deepseek-v3", "qwen-max"]

    del_res = client.delete("/api/v1/admin/config/llm/providers/my_relay")
    assert del_res.status_code == 200
    assert not any(p["name"] == "my_relay" for p in del_res.json()["providers"])

    # Secret scrubbing on 502 probe errors (newline-padded key must never leak in error detail)
    dirty_key = "sk-leakcheck-secret-9999\n"
    respx.post("https://relay.example.com/v1/embeddings").mock(
        side_effect=RuntimeError(f"Illegal header value b'Bearer {dirty_key}'")
    )
    emb_err = client.post(
        "/api/v1/admin/embedding/test",
        json={
            "provider": "openai_compatible",
            "base_url": "https://relay.example.com/v1",
            "api_key": dirty_key,
            "model": "text-embedding-v4",
        },
    )
    assert emb_err.status_code == 502
    assert "sk-leakcheck-secret-9999" not in emb_err.json()["detail"]

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("MY_RELAY_API_KEY", raising=False)
