from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

def test_scanner_client_env_prefers_xbrain_with_homebrain_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"
    spec = importlib.util.spec_from_file_location("scan_sessions_stage_d", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    legacy_dir = tmp_path / ".config" / "homebrain"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "client.env").write_text(
        'HOMEBRAIN_URL="http://legacy.local:8765"\nHOMEBRAIN_HOST_ID="legacy-mac"\n',
        encoding="utf-8",
    )

    xbrain_dir = tmp_path / ".config" / "xbrain"
    xbrain_dir.mkdir(parents=True)
    (xbrain_dir / "client.env").write_text(
        'XBRAIN_URL="http://xbrain.local:18765"\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(mod, "_LEGACY_CLIENT_ENV", legacy_dir / "client.env")
    monkeypatch.setattr(mod, "_DEFAULT_CLIENT_ENV", xbrain_dir / "client.env")
    monkeypatch.delenv("XBRAIN_URL", raising=False)
    monkeypatch.delenv("HOMEBRAIN_URL", raising=False)
    monkeypatch.delenv("XBRAIN_HOST_ID", raising=False)
    monkeypatch.delenv("HOMEBRAIN_HOST_ID", raising=False)

    cfg = mod.load_client_env()
    assert mod.resolve_server_url(env_cfg=cfg) == "http://xbrain.local:18765"
    assert mod.resolve_host_id(env_cfg=cfg) == "legacy-mac"

    monkeypatch.setenv("XBRAIN_HOST_ID", "studio-m4")
    assert mod.resolve_host_id(env_cfg=cfg) == "studio-m4"


async def test_llm_router_aliases_cognitive_orchestrator_to_bulk_ingest_and_records_task_type() -> None:
    from xbrain.llm_router import LLMRouter

    cfg = {
        "llm_router": {
            "providers": {
                "mock_prov": {
                    "base_url": "http://127.0.0.1:9999/v1",
                    "api_key_env": "MOCK_KEY",
                    "model": "mock-mini",
                }
            },
            "routes": {
                "default": ["mock_prov/mock-pro"],
                "bulk_ingest": ["mock_prov/mock-mini"],
            },
        }
    }
    ledger = MagicMock()
    ledger.record = AsyncMock()
    router = LLMRouter(cfg, ledger)

    orch_chain = router._resolve_chain("cognitive_orchestrator")
    gc_chain = router._resolve_chain("stm_gc_settlement")
    assert len(orch_chain) == 1
    assert orch_chain[0]["model"] == "mock-mini"
    assert len(gc_chain) == 1
    assert gc_chain[0]["model"] == "mock-mini"

    await router._record_attempt(
        orch_chain[0],
        "cognitive_orchestrator",
        "ok",
        None,
        latency_ms=42,
        usage={"prompt_tokens": 100, "completion_tokens": 20},
    )
    assert ledger.record.await_count == 1
    assert ledger.record.call_args.args[0]["task_type"] == "cognitive_orchestrator"


async def test_orchestrator_metrics_and_admin_ledger_observability(tmp_path: Path) -> None:
    from xbrain.config import Settings
    from xbrain.mem_service import MemService
    from xbrain.orchestrator import CognitiveOrchestrator
    from xbrain.policy import PolicyConfig, parse_policy_dict
    from xbrain.server import create_app

    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(tmp_path / "policy.yaml"),
        orchestrator_daily_max_calls=1,
    )
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.fetchone = AsyncMock(return_value=None)

    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[{"memory": "Use SwiftPM for local builds."}])

    fake_router = MagicMock()
    fake_router.routes = {"default": [], "bulk_ingest": []}
    fake_router._resolve_chain = lambda _name: [{"name": "mock_prov", "model": "mock-mini"}]
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": True,
                                "tags": ["xbrain"],
                                "visibility": "private",
                                "episodic_facts": ["Use SwiftPM for local builds."],
                                "state_change_candidates": [],
                                "active_work_context": {
                                    "should_update": True,
                                    "scope_key": "project.xbrain.stage-d",
                                    "status": "active",
                                    "title": "Stage D",
                                    "summary": "Implementing Stage D",
                                    "anchors": ["Package.swift"],
                                    "next_actions": ["Run tests"],
                                },
                                "approved_artifacts": [
                                    {"rel_path": "docs/spec.md", "doc_kind": "spec", "title": "Spec"}
                                ],
                            }
                        )
                    }
                }
            ]
        }
    )

    mem_svc = MemService(
        db=fake_db,
        settings=cfg,
        truth_service=MagicMock(),
        enable_mem0=True,
        llm_router=fake_router,
        policy_config=parse_policy_dict({"artifact_funnel": {"whitelist_globs": ["docs/superpowers/specs/**"], "doc_kind_rules": [{"glob": "docs/superpowers/specs/**", "kind": "spec"}]}}),
    )
    mem_svc.mem0 = fake_mem0
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])

    mock_stm = MagicMock()
    mock_stm.save = AsyncMock(return_value={"scope_key": "project.xbrain.stage-d"})
    mock_doc = MagicMock()
    mock_doc.ingest = AsyncMock(return_value={"status": "ingested"})

    orch = CognitiveOrchestrator(
        mem_service=mem_svc,
        short_term_service=mock_stm,
        doc_service=mock_doc,
        settings=cfg,
        llm_router=fake_router,
    )

    await orch.ingest_session(
        messages=[
            {"role": "user", "content": "How should we build locally?"},
            {"role": "assistant", "content": "Use SwiftPM for local builds."},
        ],
        session_id="sess-obs-1",
        source_host="laptop",
        agent_type="claude",
        artifact_candidates=[
            {"rel_path": "docs/spec.md", "title": "Spec", "content": "# Spec\n\n## Details\n" + "- point " * 100}
        ],
    )
    assert fake_router.chat_completions.call_args.kwargs["task_type"] == "cognitive_orchestrator"

    # Second call hits daily quota (max=1)
    await orch.ingest_session(
        messages=[
            {"role": "user", "content": "Second call"},
            {"role": "assistant", "content": "Quota test"},
        ],
        session_id="sess-obs-2",
        source_host="laptop",
        agent_type="claude",
    )

    metrics = orch.get_metrics()
    assert metrics["daily_calls"] == 1
    assert metrics["daily_max_calls"] == 1
    assert metrics["quota_skipped_calls"] == 1
    assert metrics["channel_hits"]["memories"] == 1
    assert metrics["channel_hits"]["short_term_updates"] == 1
    assert metrics["channel_hits"]["ingested_docs"] == 1
    assert metrics["channel_hits"]["skipped_triage"] == 1

    fake_db.fetchall = AsyncMock(
        side_effect=[
            [
                {
                    "provider": "mock_prov",
                    "model": "mock-mini",
                    "currency": "USD",
                    "calls": 10,
                    "ok_calls": 9,
                    "error_calls": 1,
                    "prompt_tokens": 500,
                    "completion_tokens": 120,
                    "total_cost_usd": 0.02,
                    "total_cost_local": 0.02,
                    "orch_calls": 4,
                    "orch_ok_calls": 4,
                    "orch_error_calls": 0,
                    "orch_prompt_tokens": 300,
                    "orch_completion_tokens": 80,
                    "orch_cost_usd": 0.012,
                }
            ],
            [],
            [],
        ]
    )
    fake_db.fetchone = AsyncMock(return_value={"ok": 1, "cnt": 0, "total": 0.0})

    app = create_app(
        settings=cfg,
        override_deps={
            "db": fake_db,
            "mem": mem_svc,
            "truth": MagicMock(),
            "doc": mock_doc,
            "short_term": mock_stm,
            "router": fake_router,
            "orchestrator": orch,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    ledger_resp = client.get("/api/v1/admin/ledger", params={"days": 7})
    assert ledger_resp.status_code == 200
    ledger_body = ledger_resp.json()
    assert ledger_body["orchestrator"]["window_calls"] == 4
    assert ledger_body["orchestrator"]["ok_calls"] == 4
    assert ledger_body["orchestrator"]["total_cost_usd"] == pytest.approx(0.012)
    assert ledger_body["orchestrator"]["daily_calls"] == 1
    assert ledger_body["orchestrator"]["daily_max_calls"] == 1
    assert ledger_body["orchestrator"]["quota_skipped_calls"] == 1
    assert ledger_body["orchestrator"]["channel_hits"]["memories"] == 1

    ov_resp = client.get("/api/v1/admin/overview")
    assert ov_resp.status_code == 200
    ov_body = ov_resp.json()
    assert ov_body["orchestrator"]["daily_calls"] == 1
    assert ov_body["orchestrator"]["daily_max_calls"] == 1
