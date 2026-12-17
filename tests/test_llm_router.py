from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
import respx

from xbrain.llm_router import (
    LLMRouter,
    PgLedgerRepo,
    UsageLedgerRepo,
    compute_cost,
    compute_cost_usd,
    is_beijing_peak,
)


class FakeLedger:
    def __init__(self, monthly_usd: float = 0.0, daily_usd: float = 0.0) -> None:
        self.monthly_usd = monthly_usd
        self.daily_usd = daily_usd
        self.records: list[dict[str, Any]] = []

    async def get_spend(self, provider: str, billing_cycle_day: int) -> tuple[float, float]:
        return self.monthly_usd, self.daily_usd

    async def record(self, entry: dict[str, Any]) -> None:
        self.records.append(entry)


class FakeDB:
    def __init__(self, row: dict[str, Any] | None = None) -> None:
        self.row = row
        self.executed: list[tuple[str, tuple[Any, ...] | dict[str, Any]]] = []
        self.fetched: list[tuple[str, tuple[Any, ...] | dict[str, Any]]] = []

    async def fetchone(self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> dict[str, Any] | None:
        self.fetched.append((query, params))
        return self.row

    async def execute(self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> None:
        self.executed.append((query, params))


BASE_CFG = {
    "llm_router": {
        "timeout_seconds": 5,
        "default_chain": [
            {
                "name": "gemini",
                "model": "gemini-4-hydrogen",
                "base_url": "https://gemini.example/v1",
                "api_key_env": "TEST_GEMINI_KEY",
                "extra_body": {"reasoning_effort": "low"},
                "pricing_per_1m_usd": {"input": 1.50, "cached_input": 0.15, "output": 7.50},
                "budget": {"monthly_limit_usd": 8.00, "daily_limit_usd": 1.50, "billing_cycle_day": 1},
            },
            {
                "name": "mimo",
                "model": "model-b-flash",
                "base_url": "https://mimo.example/v1",
                "api_key_env": "TEST_MIMO_KEY",
                "pricing_per_1m_usd": {"input": 0.0, "cached_input": 0.0, "output": 0.0},
            },
            {
                "name": "local_ollama",
                "model": "deepseek-r1:14b",
                "base_url": "http://127.0.0.1:11434/v1",
                "api_key_env": "TEST_OLLAMA_KEY",
                "pricing_per_1m_usd": {"input": 0.0, "cached_input": 0.0, "output": 0.0},
            },
        ],
        "task_routes": {"bulk_ingest": ["mimo", "gemini"], "sensitive": ["local_ollama"]},
    }
}


def test_beijing_peak_hours_and_deepseek_cost() -> None:
    tz = timezone(timedelta(hours=8))
    peak_dt = datetime(2026, 11, 26, 10, 30, tzinfo=tz)  # Thu 10:30 Beijing
    off_dt = datetime(2026, 11, 26, 22, 0, tzinfo=tz)   # Thu 22:00 Beijing
    sat_dt = datetime(2026, 11, 28, 10, 30, tzinfo=tz)  # Sat 10:30 Beijing
    assert is_beijing_peak(peak_dt) is True
    assert is_beijing_peak(off_dt) is False
    assert is_beijing_peak(sat_dt) is False

    ds_cfg = {
        "pricing_per_1m_usd": {
            "peak": {"input": 0.30, "cached_input": 0.006, "output": 1.20},
            "off_peak": {"input": 0.15, "cached_input": 0.003, "output": 0.60},
        }
    }
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000, "prompt_tokens_details": {"cached_tokens": 0}}
    assert abs(compute_cost_usd(ds_cfg, usage, peak_dt) - 1.50) < 1e-6
    assert abs(compute_cost_usd(ds_cfg, usage, off_dt) - 0.75) < 1e-6


@respx.mock
async def test_budget_exceeded_skips_gemini_without_http_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_MIMO_KEY", "m-key")
    gemini_route = respx.post("https://gemini.example/v1/chat/completions").mock(return_value=httpx.Response(200, json={}))
    mimo_route = respx.post("https://mimo.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    )

    router = LLMRouter(BASE_CFG, FakeLedger(monthly_usd=8.05, daily_usd=0.10))
    resp = await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    assert resp["choices"][0]["message"]["content"] == "ok"
    assert gemini_route.call_count == 0
    assert mimo_route.call_count == 1
    assert router.ledger.records[-1]["fallback_from"] == "gemini"


@respx.mock
async def test_daily_budget_exceeded_skips_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_MIMO_KEY", "m-key")
    gemini_route = respx.post("https://gemini.example/v1/chat/completions").mock(return_value=httpx.Response(200, json={}))
    mimo_route = respx.post("https://mimo.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    )

    router = LLMRouter(BASE_CFG, FakeLedger(monthly_usd=1.60, daily_usd=1.50))
    resp = await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    assert resp["choices"][0]["message"]["content"] == "ok"
    assert gemini_route.call_count == 0
    assert mimo_route.call_count == 1
    assert router.ledger.records[0]["status"] == "budget_skipped"
    assert router.ledger.records[-1]["fallback_from"] == "gemini"


@respx.mock
async def test_location_400_and_invalid_json_trigger_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_MIMO_KEY", "m-key")
    respx.post("https://gemini.example/v1/chat/completions").mock(
        return_value=httpx.Response(400, json={"error": {"message": "User location is not supported for the API use."}})
    )
    respx.post("https://mimo.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": '{"facts": ["ok"]}'}}], "usage": {"prompt_tokens": 20, "completion_tokens": 8}})
    )

    router = LLMRouter(BASE_CFG, FakeLedger())
    resp = await router.chat_completions(
        {"messages": [{"role": "user", "content": "hi"}], "response_format": {"type": "json_object"}}
    )
    assert '"facts"' in resp["choices"][0]["message"]["content"]
    assert any(r["status"] == "fallback_error" and r["provider"] == "gemini" for r in router.ledger.records)
    assert router.ledger.records[-1]["provider"] == "mimo"
    assert router.ledger.records[-1]["fallback_from"] == "gemini"


@respx.mock
async def test_invalid_json_content_triggers_fallback_and_fenced_json_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_MIMO_KEY", "m-key")
    respx.post("https://gemini.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "not valid json"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}})
    )
    respx.post("https://mimo.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": '```json\n{"facts": ["fenced"]}\n```'}}], "usage": {"prompt_tokens": 12, "completion_tokens": 6}})
    )

    router = LLMRouter(BASE_CFG, FakeLedger())
    resp = await router.chat_completions(
        {"messages": [{"role": "user", "content": "extract"}], "response_format": {"type": "json_object"}}
    )
    assert '"fenced"' in resp["choices"][0]["message"]["content"]
    assert router.ledger.records[0]["status"] == "fallback_error"
    assert router.ledger.records[0]["provider"] == "gemini"
    assert router.ledger.records[1]["status"] == "ok"
    assert router.ledger.records[1]["provider"] == "mimo"
    assert router.ledger.records[1]["fallback_from"] == "gemini"


@respx.mock
async def test_sensitive_route_uses_only_local_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_GEMINI_KEY", "g-key")
    monkeypatch.setenv("TEST_OLLAMA_KEY", "ollama")
    gemini_route = respx.post("https://gemini.example/v1/chat/completions").mock(return_value=httpx.Response(200, json={}))
    ollama_route = respx.post("http://127.0.0.1:11434/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "local"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}})
    )

    router = LLMRouter(BASE_CFG, FakeLedger())
    resp = await router.chat_completions({"messages": [{"role": "user", "content": "medical"}]}, task_type="sensitive")
    assert resp["choices"][0]["message"]["content"] == "local"
    assert gemini_route.call_count == 0
    assert ollama_route.call_count == 1


@respx.mock
async def test_all_providers_failed_raises_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_GEMINI_KEY", raising=False)
    monkeypatch.delenv("TEST_MIMO_KEY", raising=False)
    respx.post("http://127.0.0.1:11434/v1/chat/completions").mock(return_value=httpx.Response(503, text="unavailable"))

    router = LLMRouter(BASE_CFG, FakeLedger())
    with pytest.raises(RuntimeError, match="All LLM providers failed"):
        await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})


async def test_pg_ledger_repo_get_spend_and_record() -> None:
    assert UsageLedgerRepo is PgLedgerRepo
    db = FakeDB(row={"monthly": "3.25", "daily": "0.50"})
    repo = PgLedgerRepo(db)

    monthly, daily = await repo.get_spend("gemini", billing_cycle_day=1)
    assert monthly == 3.25
    assert daily == 0.50
    assert len(db.fetched) == 1
    assert "llm_usage_ledger" in db.fetched[0][0]

    await repo.record(
        {
            "provider": "gemini",
            "model": "gemini-4-hydrogen",
            "task_type": "default",
            "prompt_tokens": 100,
            "cached_tokens": 20,
            "completion_tokens": 50,
            "cost_usd": 0.001,
            "latency_ms": 120,
            "status": "ok",
            "fallback_from": None,
        }
    )
    assert len(db.executed) == 1
    assert "INSERT INTO llm_usage_ledger" in db.executed[0][0]


@respx.mock
async def test_providers_and_routes_cross_provider_fallback_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_QWEN_PLAN_KEY", "qp-key")
    monkeypatch.setenv("TEST_DS_API_KEY", "ds-key")
    cfg = {
        "llm_router": {
            "timeout_seconds": 5,
            "providers": {
                "provider_a": {
                    "base_url": "https://plan.qwen.example/v1",
                    "api_key_env": "TEST_QWEN_PLAN_KEY",
                    "extra_body": {"enable_thinking": False},
                },
                "deepseek_api": {
                    "base_url": "https://api.deepseek.example/v1",
                    "api_key_env": "TEST_DS_API_KEY",
                },
            },
            "routes": {
                "default": [
                    {"provider": "provider_a", "model": "qwen3.8-max"},
                    {"provider": "deepseek_api", "model": "deepseek-chat"},
                ],
                "bulk_ingest": [
                    "provider_a/qwen3.8-flash",
                    "deepseek_api/deepseek-chat",
                ],
            },
        }
    }

    qwen_route = respx.post("https://plan.qwen.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {}})
    )
    ds_route = respx.post("https://api.deepseek.example/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": "ds"}'}}], "usage": {}})
    )

    router = LLMRouter(cfg, FakeLedger())
    resp = await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    assert '"ok": true' in resp["choices"][0]["message"]["content"]
    assert qwen_route.call_count == 1
    assert ds_route.call_count == 0
    sent_json = qwen_route.calls[0].request.content.decode()
    assert '"model":"qwen3.8-max"' in sent_json or '"model": "qwen3.8-max"' in sent_json
    assert '"enable_thinking":false' in sent_json or '"enable_thinking": false' in sent_json

    # Env-var hot override swaps primary to deepseek_api without changing yaml/code
    monkeypatch.setenv("HB_ROUTE_DEFAULT", "deepseek_api/deepseek-chat,provider_a/qwen3.8-max")
    resp2 = await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    assert '"ok": "ds"' in resp2["choices"][0]["message"]["content"]
    assert ds_route.call_count == 1


@respx.mock
async def test_all_providers_failed_preserves_all_reasons_and_json_finish_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xbrain.alerts import AlertManager

    monkeypatch.setenv("TEST_PA_KEY", "qp-key")
    monkeypatch.setenv("TEST_DS_KEY", "ds-key")
    monkeypatch.setenv("TEST_PB_KEY", "mm-key")
    cfg = {
        "llm_router": {
            "timeout_seconds": 5,
            "providers": {
                "provider_a": {"base_url": "https://pa.example/v1", "api_key_env": "TEST_PA_KEY"},
                "deepseek_api": {"base_url": "https://ds.example/v1", "api_key_env": "TEST_DS_KEY"},
                "provider_b": {"base_url": "https://pb.example/v1", "api_key_env": "TEST_PB_KEY"},
            },
            "routes": {
                "default": ["provider_a/qwen3.8-max", "deepseek_api/deepseek-chat", "provider_b/model-b-flash"],
            },
        }
    }

    respx.post("https://pa.example/v1/chat/completions").mock(side_effect=httpx.ReadTimeout(""))
    respx.post("https://ds.example/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"facts": ["unterminated'}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 2000},
            },
        )
    )
    respx.post("https://pb.example/v1/chat/completions").mock(
        return_value=httpx.Response(402, text='{"error":{"code":"402","message":"Insufficient account balance"}}')
    )

    alerts = AlertManager(notify_fn=lambda *_: None)
    router = LLMRouter(cfg, FakeLedger(), alert_manager=alerts)
    with pytest.raises(RuntimeError) as exc_info:
        await router.chat_completions(
            {"messages": [{"role": "user", "content": "extract"}], "response_format": {"type": "json_object"}}
        )

    err_msg = str(exc_info.value)
    assert "provider_a ReadTimeout" in err_msg
    assert "finish_reason=length" in err_msg
    assert "provider_b HTTP 402" in err_msg
    snap = alerts.status()
    assert snap["active"] is True
    assert "provider_a ReadTimeout" in snap["message"]
    assert "finish_reason=length" in snap["message"]
    assert "provider_b HTTP 402" in snap["message"]
    assert len(router.ledger.records) == 3
    assert "ReadTimeout" in router.ledger.records[0]["error_message"]
    assert "finish_reason=length" in router.ledger.records[1]["error_message"]
    assert "HTTP 402" in router.ledger.records[2]["error_message"]


@respx.mock
async def test_cny_provider_compute_cost_and_records_native_currency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_DS_CNY_KEY", "ds-cny-key")
    tz = timezone(timedelta(hours=8))
    peak_dt = datetime(2026, 11, 26, 10, 30, tzinfo=tz)
    off_dt = datetime(2026, 11, 26, 22, 0, tzinfo=tz)

    ds_cny_cfg = {
        "currency": "CNY",
        "pricing_per_1m": {
            "peak": {"input": 2.0, "cached_input": 0.5, "output": 8.0},
            "off_peak": {"input": 1.0, "cached_input": 0.25, "output": 4.0},
        },
    }
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 500_000, "prompt_tokens_details": {"cached_tokens": 200_000}}
    # peak: (800k * 2.0 + 200k * 0.5 + 500k * 8.0) / 1M = 1.6 + 0.1 + 4.0 = 5.7 CNY
    local_peak, usd_peak, cur_peak = compute_cost(ds_cny_cfg, usage, now=peak_dt, cny_per_usd=7.2)
    assert cur_peak == "CNY"
    assert abs(local_peak - 5.7) < 1e-6
    assert abs(usd_peak - (5.7 / 7.2)) < 1e-6

    # off_peak: (800k * 1.0 + 200k * 0.25 + 500k * 4.0) / 1M = 0.8 + 0.05 + 2.0 = 2.85 CNY
    local_off, usd_off, cur_off = compute_cost(ds_cny_cfg, usage, now=off_dt, cny_per_usd=7.2)
    assert cur_off == "CNY"
    assert abs(local_off - 2.85) < 1e-6
    assert abs(usd_off - (2.85 / 7.2)) < 1e-6

    cfg = {
        "llm_router": {
            "timeout_seconds": 5,
            "cny_per_usd": 7.2,
            "providers": {
                "deepseek_api": {
                    "base_url": "https://ds-cny.example/v1",
                    "api_key_env": "TEST_DS_CNY_KEY",
                    "currency": "CNY",
                    "pricing_per_1m": {"input": 2.0, "cached_input": 0.5, "output": 8.0},
                }
            },
            "routes": {"default": ["deepseek_api/deepseek-chat"]},
        }
    }
    respx.post("https://ds-cny.example/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 500_000, "completion_tokens": 125_000},
            },
        )
    )
    router = LLMRouter(cfg, FakeLedger())
    await router.chat_completions({"messages": [{"role": "user", "content": "hi"}]})
    rec = router.ledger.records[-1]
    assert rec["currency"] == "CNY"
    # 500k * 2.0 / 1M + 125k * 8.0 / 1M = 1.0 + 1.0 = 2.0 CNY
    assert abs(rec["cost_local"] - 2.0) < 1e-6
    assert abs(rec["cost_usd"] - (2.0 / 7.2)) < 1e-6


@respx.mock
async def test_probe_model_records_health_probe_and_resolves_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    from xbrain.alerts import AlertManager

    monkeypatch.setenv("TEST_DS_PROBE_KEY", "ds-key")
    cfg = {
        "llm_router": {
            "timeout_seconds": 5,
            "providers": {
                "deepseek_api": {
                    "base_url": "https://ds-probe.example/v1",
                    "api_key_env": "TEST_DS_PROBE_KEY",
                    "currency": "CNY",
                }
            },
            "routes": {"default": ["deepseek_api/deepseek-chat"]},
        }
    }
    route = respx.post("https://ds-probe.example/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(400, text="Model Not Exist"),
            httpx.Response(200, json={"choices": [{"message": {"content": "pong"}}], "usage": {"prompt_tokens": 2, "completion_tokens": 1}}),
        ]
    )
    alerts = AlertManager(notify_fn=lambda *_: None)
    alerts.trigger("provider_degraded:deepseek_api", "prev failure")
    router = LLMRouter(cfg, FakeLedger(), alert_manager=alerts)

    fail_res = await router.probe_model("deepseek_api", "deepseek-chat")
    assert fail_res["ok"] is False
    assert fail_res["status"] == "degraded"
    assert "HTTP 400" in fail_res["error_message"]
    assert router.ledger.records[-1]["task_type"] == "health_probe"
    assert router.ledger.records[-1]["status"] == "fallback_error"
    assert alerts.status()["active"] is True

    ok_res = await router.probe_model("deepseek_api", "deepseek-chat")
    assert ok_res["ok"] is True
    assert ok_res["status"] == "ok"
    assert router.ledger.records[-1]["task_type"] == "health_probe"
    assert router.ledger.records[-1]["status"] == "ok"
    assert alerts.status()["active"] is False
    assert route.call_count == 2
