from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from xbrain.alerts import AlertManager
from xbrain.config import load_models_config
from xbrain.llm_router import LLMRouter
from xbrain.server import create_app, kb_search


def test_models_yaml_has_generic_providers() -> None:
    cfg = load_models_config(Path(__file__).resolve().parents[1] / "models.yaml")
    router_cfg = cfg["llm_router"]
    providers = router_cfg["providers"]
    assert "qwen_plan" not in providers
    assert "mimo_api" not in providers
    for expected in ("openai", "deepseek", "dashscope", "gemini", "openrouter", "ollama"):
        assert expected in providers
    default_providers = [item["provider"] for item in router_cfg["routes"]["default"]]
    ingest_providers = [item["provider"] for item in router_cfg["routes"]["bulk_ingest"]]
    assert default_providers == ["openai", "deepseek", "dashscope"]
    assert ingest_providers == ["deepseek", "openai", "dashscope"]
    assert "sensitive" not in router_cfg.get("routes", {})


def test_alert_manager_cooldown_and_recovery() -> None:
    now = [1000.0]
    sent: list[tuple[str, str]] = []
    mgr = AlertManager(
        cooldown_seconds=1800,
        notify_fn=lambda t, m: sent.append((t, m)),
        clock_fn=lambda: now[0],
    )

    assert mgr.status()["active"] is False
    assert mgr.trigger("llm_all_failed", "down 1") is True
    assert len(sent) == 1
    assert mgr.status()["active"] is True
    assert mgr.status()["count"] == 1
    assert "xBrain Alert" in sent[0][0]

    # Within 30-min cooldown: increments count, suppresses duplicate notification
    now[0] += 600.0
    assert mgr.trigger("llm_all_failed", "down 2") is False
    assert len(sent) == 1
    assert mgr.status()["count"] == 2

    # After 30-min cooldown: notifies again
    now[0] += 1300.0
    assert mgr.trigger("llm_all_failed", "down 3") is True
    assert len(sent) == 2

    # Recovery clears active state and emits one recovery notification
    assert mgr.resolve("llm_all_failed", "ok via mimo") is True
    assert len(sent) == 3
    assert "xBrain Recovered" in sent[-1][0]
    assert mgr.status()["active"] is False
    assert mgr.resolve("llm_all_failed", "noop") is False


@respx.mock
async def test_llm_router_triggers_and_resolves_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeLedger:
        async def get_spend(self, provider: str, billing_cycle_day: int) -> tuple[float, float]:
            return 0.0, 0.0

        async def record(self, entry: dict) -> None:
            return None

    monkeypatch.setenv("TEST_MIMO_KEY", "m-key")
    cfg = {
        "llm_router": {
            "timeout_seconds": 5,
            "default_chain": [
                {
                    "name": "mimo",
                    "model": "mimo-v2.6-flash",
                    "base_url": "https://mimo.example/v1",
                    "api_key_env": "TEST_MIMO_KEY",
                    "proxy": None,
                }
            ],
        }
    }
    sent: list[tuple[str, str]] = []
    alerts = AlertManager(cooldown_seconds=1800, notify_fn=lambda t, m: sent.append((t, m)))
    router = LLMRouter(cfg, FakeLedger(), alert_manager=alerts)

    route = respx.post("https://mimo.example/v1/chat/completions").mock(return_value=httpx.Response(503, text="down"))
    with pytest.raises(RuntimeError, match="All LLM providers failed"):
        await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    assert alerts.status()["active"] is True
    assert len(sent) == 1

    route.mock(return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}}))
    await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    assert alerts.status()["active"] is False
    assert len(sent) == 2


async def test_health_and_kb_search_expose_active_alert(tmp_path: Path) -> None:
    alerts = AlertManager(notify_fn=lambda _t, _m: None)
    alerts.trigger("llm_all_failed", "mimo 503 and deepseek timeout")

    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(return_value={"ok": 1})
    mock_search = MagicMock()
    mock_search.kb_search = AsyncMock(return_value={"truths": [], "results": [], "pending_review_count": 0})

    app = create_app(
        override_deps={
            "db": mock_db,
            "search": mock_search,
            "alerts": alerts,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["alert"]["active"] is True
    assert h.json()["alert"]["kind"] == "llm_all_failed"

    sr = await kb_search(query="test")
    assert sr["system_alert"]["active"] is True
    assert "deepseek timeout" in sr["system_alert"]["message"]


@respx.mock
async def test_llm_router_tracks_single_provider_degradation_across_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeLedger:
        def __init__(self, gemini_monthly: float = 0.0) -> None:
            self.gemini_monthly = gemini_monthly

        async def get_spend(self, provider: str, billing_cycle_day: int) -> tuple[float, float]:
            if provider == "gemini":
                return self.gemini_monthly, 0.0
            return 0.0, 0.0

        async def record(self, entry: dict) -> None:
            return None

    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_MIMO_KEY", "m-key")
    cfg = {
        "llm_router": {
            "timeout_seconds": 5,
            "default_chain": [
                {
                    "name": "gemini",
                    "model": "gemini-3.5-flash-lite",
                    "base_url": "https://gemini.example/v1",
                    "api_key_env": "TEST_GEMINI_KEY",
                    "proxy": None,
                    "budget": {"monthly_limit_usd": 8.0, "daily_limit_usd": 1.5, "billing_cycle_day": 1},
                },
                {
                    "name": "mimo",
                    "model": "mimo-v2-flash",
                    "base_url": "https://mimo.example/v1",
                    "api_key_env": "TEST_MIMO_KEY",
                    "proxy": None,
                },
            ],
        }
    }
    sent: list[tuple[str, str]] = []
    alerts = AlertManager(cooldown_seconds=1800, notify_fn=lambda t, m: sent.append((t, m)))
    ledger = FakeLedger(gemini_monthly=9.0)
    router = LLMRouter(cfg, ledger, alert_manager=alerts)

    mimo_route = respx.post("https://mimo.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})
    )
    gemini_route = respx.post("https://gemini.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "gemini ok"}}], "usage": {}})
    )

    # 1) Gemini over budget -> falls back to mimo; provider_degraded:gemini must stay active!
    resp = await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    assert resp["choices"][0]["message"]["content"] == "ok"
    assert mimo_route.call_count == 1
    assert gemini_route.call_count == 0
    st = alerts.status()
    assert st["active"] is True
    assert st["kind"] == "provider_degraded:gemini"
    assert "budget" in st["message"]
    assert len(st["active_alerts"]) == 1
    assert len(sent) == 1

    # 2) Budget reset -> gemini succeeds -> provider_degraded:gemini resolves
    ledger.gemini_monthly = 0.0
    resp2 = await router.chat_completions({"messages": [{"role": "user", "content": "hi again"}]})
    assert resp2["choices"][0]["message"]["content"] == "gemini ok"
    assert alerts.status()["active"] is False
    assert alerts.status()["active_alerts"] == []
    assert len(sent) == 2
    assert "Recovered" in sent[-1][0]
