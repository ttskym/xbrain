"""B-R2: single-pass router load reduction + router-failure anti-stall (spec §3.1-§3.3, §3.5, §6)."""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.config import Settings
from xbrain.mem_service import MemService
from xbrain.orchestrator import (
    CognitiveOrchestrator,
    RouterTransientError,
    compute_fail_key,
    sanitize_route_fields,
    tail_first_excerpt,
)
from xbrain.policy import PolicyConfig


# ---------------------------------------------------------------- §3.1 tail-first excerpt


def test_tail_first_excerpt_keeps_all_24_short_messages_no_16_cap() -> None:
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(24)]
    lines = tail_first_excerpt(msgs, budget_chars=12000)
    assert len(lines) == 24
    assert lines[-1].endswith("m23")  # chronological order preserved


def test_tail_first_excerpt_drops_oldest_when_over_budget_but_keeps_task_start() -> None:
    msgs = [{"role": "user", "content": "TASK " + "a" * 50}] + [
        {"role": "assistant", "content": f"turn{i} " + "x" * 480} for i in range(10)
    ]
    lines = tail_first_excerpt(msgs, budget_chars=2500)
    assert any(line.startswith("user: TASK ") for line in lines)  # head of first user turn kept
    assert lines[-1].startswith("assistant: turn9 ")  # latest conclusion kept
    assert any("略" in line for line in lines)  # placeholder for dropped head
    joined = "\n".join(lines)
    assert "turn0 " not in joined and "turn1 " not in joined  # oldest full turns dropped


def test_tail_first_excerpt_keeps_chronological_order_when_first_user_is_last() -> None:
    # B-R2 review bug 2: a batch that starts with assistant turns and ends with the only user
    # turn must stay in order and must not be cut to 400 chars.
    msgs = [{"role": "assistant", "content": f"a{i}"} for i in range(23)] + [{"role": "user", "content": "u" * 900}]
    lines = tail_first_excerpt(msgs, budget_chars=12000)
    assert len(lines) == 24
    assert lines[0].startswith("assistant: a0")
    assert lines[-1].startswith("user: ") and lines[-1].count("u") >= 900


def test_tail_first_excerpt_prepends_first_user_head_only_when_it_fell_in_the_dropped_region() -> None:
    msgs = [{"role": "assistant", "content": "x" * 900}, {"role": "user", "content": "QUESTION " + "q" * 100}] + [
        {"role": "assistant", "content": f"t{i} " + "y" * 480} for i in range(10)
    ]
    lines = tail_first_excerpt(msgs, budget_chars=1500)
    assert lines[0] == "user: QUESTION " + "q" * 100  # head of the dropped first user turn
    # dropped region = a0, u1, t0..t6 (9 messages); u1 is prepended as the head line, so 8 remain elided
    assert lines[1] == "[…前 8 条略…]"
    assert lines[2].startswith("assistant: t7 ")  # suffix stays in order
    assert lines[-1].startswith("assistant: t9 ")


def test_tail_first_excerpt_truncates_long_message_head_and_tail() -> None:
    long_text = "HEAD" + "b" * 2000 + "TAIL"
    lines = tail_first_excerpt([{"role": "assistant", "content": long_text}], budget_chars=12000)
    assert len(lines) == 1
    assert "[truncated]" in lines[0]
    assert "HEAD" in lines[0] and "TAIL" in lines[0]
    assert lines[0].count("b") < 1200  # middle removed


# ---------------------------------------------------------------- §3.3 field validation


def test_sanitize_route_fields_caps_every_channel_field(caplog: pytest.LogCaptureFixture) -> None:
    parsed = {
        "worth_saving": True,
        "tags": ["A", "b"],
        "visibility": "family",
        "episodic_facts": [f"fact {i}" for i in range(7)],
        "state_change_candidates": [f"change {i}" for i in range(4)],
        "active_work_context": {
            "should_update": True,
            "scope_key": "Project XBrain!!",
            "status": "active",
            "title": "t" * 300,
            "summary": "s" * 50,
            "anchors": [f"a{i}" for i in range(10)] + ["z" * 300],
            "next_actions": [f"n{i}" for i in range(6)] + ["w" * 200],
        },
        "approved_artifacts": [{"rel_path": "docs/x.md", "doc_kind": "spec", "title": "X"}, "junk"],
    }
    with caplog.at_level(logging.WARNING, logger="xbrain.orchestrator"):
        out = sanitize_route_fields(parsed)
    assert len(out["episodic_facts"]) == 5
    assert len(out["state_change_candidates"]) == 3
    l0 = out["active_work_context"]
    assert l0["scope_key"] == "project.xbrain"  # lowercased, "!!" stripped
    assert len(l0["title"]) <= 120
    assert len(l0["anchors"]) == 8 and max(len(a) for a in l0["anchors"]) <= 200
    assert len(l0["next_actions"]) == 5 and max(len(n) for n in l0["next_actions"]) <= 160
    assert out["approved_artifacts"] == [{"rel_path": "docs/x.md", "doc_kind": "spec", "title": "X"}]
    assert out["tags"] == ["a", "b"] and out["visibility"] == "family"  # caps only; work-forcing happens later
    assert any("episodic_facts" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- §3.5 failure key


def test_compute_fail_key_is_stable_for_same_raw_batch_and_slice_independent() -> None:
    msgs = [{"role": "user", "content": "first " * 50}, {"role": "assistant", "content": "x" * 5000}]
    k1 = compute_fail_key("mac", "claude", "sess-1", msgs)
    k2 = compute_fail_key("mac", "claude", "sess-1", msgs[:1] + [{"role": "assistant", "content": "trimmed"}])
    k3 = compute_fail_key("mac", "claude", "sess-1", [{"role": "user", "content": "different"}])
    assert k1 == k2  # derived from the raw first message, not from the sliced excerpt
    assert k1 != k3
    assert len(k1) == 64


# ---------------------------------------------------------------- §3.5 failure counter (MemService)


async def test_record_router_failure_counts_same_batch_and_resets_on_abandon(tmp_path) -> None:
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "p.yaml"))
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(side_effect=[{"fail_count": 1}, {"fail_count": 2}, {"fail_count": 3}])
    fake_db.execute = AsyncMock()
    svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=False, policy_config=PolicyConfig.default())
    key = "k" * 64
    assert await svc.record_router_failure("mac", "claude", "sess-1", key, "router down", max_retries=3) == (False, 1)
    assert await svc.record_router_failure("mac", "claude", "sess-1", key, "router down", max_retries=3) == (False, 2)
    assert await svc.record_router_failure("mac", "claude", "sess-1", key, "router down", max_retries=3) == (True, 3)
    sql = fake_db.fetchone.call_args_list[0].args[0]
    assert "INSERT INTO session_watermarks" in sql and "ON CONFLICT" in sql and "fail_key" in sql
    assert fake_db.fetchone.call_args_list[2].args[0] != sql or fake_db.execute.called  # reset after abandon


async def test_upsert_watermark_resets_stale_router_failure_counter(tmp_path) -> None:
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "p.yaml"))
    fake_db = MagicMock()
    fake_db.execute = AsyncMock()
    svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=False, policy_config=PolicyConfig.default())
    await svc.upsert_watermark("mac", "claude", "sess-1", "/tmp/s.jsonl", 31, "sha")
    sql = fake_db.execute.call_args.args[0]
    assert "fail_count = 0" in sql and "fail_key = ''" in sql


# ---------------------------------------------------------------- orchestrator wiring


def _router_payload(**overrides):
    payload = {
        "worth_saving": True,
        "tags": ["ops"],
        "visibility": "private",
        "episodic_facts": [],
        "state_change_candidates": [],
        "active_work_context": {"should_update": False},
        "approved_artifacts": [],
    }
    payload.update(overrides)
    payload = {k: v for k, v in payload.items() if v is not None}
    return {"choices": [{"message": {"content": json.dumps(payload)}}]}


def _orch(tmp_path, router_payload, stm_get=None, doc_ingest=None):
    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(tmp_path / "policy.yaml"),
        orchestrator_daily_max_calls=120,
    )
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.execute = AsyncMock()
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[])
    fake_mem0.embedding_model.embed = MagicMock(return_value=[0.0] * 1024)
    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(return_value=router_payload)
    mem_svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=True, llm_router=fake_router, policy_config=PolicyConfig.default())
    mem_svc.mem0 = fake_mem0
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])
    stm = MagicMock()
    stm.get = AsyncMock(return_value=stm_get or [])
    stm.save = AsyncMock(return_value={})
    stm.close = AsyncMock(return_value={})
    doc = MagicMock()
    doc.ingest = AsyncMock(return_value={"status": "ingested", "source_path": "docs/specs/x.md"})
    if doc_ingest is not None:
        doc.ingest = AsyncMock(return_value=doc_ingest)
    orch = CognitiveOrchestrator(mem_service=mem_svc, short_term_service=stm, doc_service=doc, settings=cfg, llm_router=fake_router)
    return orch, mem_svc, stm, doc, fake_router


async def test_router_payload_injects_active_l0_list(tmp_path) -> None:
    orch, _, stm, _, fake_router = _orch(tmp_path, _router_payload(), stm_get=[{"scope_key": "project.xbrain.a", "title": "A"}, {"scope_key": "doc.docs.specs.y", "title": "Y"}])
    await orch.ingest_session(messages=[{"role": "user", "content": "hi"}], session_id="s1", source_host="mac", agent_type="claude")
    stm.get.assert_awaited_once_with(include_inactive=False, limit=10)
    user_msg = fake_router.chat_completions.call_args.args[0]["messages"][1]["content"]
    assert "active_l0" in user_msg
    assert "project.xbrain.a | A" in user_msg and "doc.docs.specs.y | Y" in user_msg


async def test_close_miss_is_logged_and_counted_not_swallowed(tmp_path, caplog) -> None:
    orch, _, stm, _, _ = _orch(tmp_path, _router_payload(active_work_context={"should_update": True, "scope_key": "project.ghost", "status": "completed", "summary": "done"}))
    stm.close = AsyncMock(side_effect=KeyError("Short-term memory 'project.ghost' not found"))
    with caplog.at_level(logging.WARNING, logger="xbrain.orchestrator"):
        res = await orch.ingest_session(messages=[{"role": "user", "content": "hi"}], session_id="s1", source_host="mac", agent_type="claude")
    assert res["short_term_closed"] is None
    assert orch.get_metrics()["channel_hits"]["l0_close_missed"] == 1
    assert any("project.ghost" in r.getMessage() for r in caplog.records)


async def test_doc_coupled_l0_is_reused_instead_of_creating_a_second_context(tmp_path) -> None:
    coupled = {"status": "ingested", "source_path": "docs/specs/x.md", "coupled_short_term_scope": "doc.docs.specs.x"}
    orch, _, stm, doc, _ = _orch(
        tmp_path,
        _router_payload(
            approved_artifacts=[{"rel_path": "docs/specs/x.md", "doc_kind": "spec", "title": "X"}],
            active_work_context={"should_update": True, "scope_key": "project.xbrain.invented", "status": "active", "title": "T", "summary": "S", "anchors": ["docs/specs/x.md"], "next_actions": []},
        ),
        stm_get=[{"scope_key": "project.other", "title": "Other"}],
        doc_ingest=coupled,
    )
    res = await orch.ingest_session(messages=[{"role": "user", "content": "write spec"}], session_id="s1", source_host="mac", agent_type="claude", artifact_candidates=[{"rel_path": "docs/specs/x.md", "title": "X", "content": "# X\n## a\n## b\n" + "c" * 700}])
    assert res["ingested_docs"] == ["docs/specs/x.md"]
    assert stm.save.call_args.kwargs["scope_key"] == "doc.docs.specs.x"
    assert res["short_term_updated"] == "doc.docs.specs.x"


# ---------------------------------------------------------------- HTTP: 503 -> 503 -> abandoned


def test_api_session_returns_503_then_abandons_on_repeated_router_failure(tmp_path) -> None:
    from xbrain.server import create_app

    from xbrain.alerts import AlertManager

    mock_mem = MagicMock()
    mock_mem.ingest_session = AsyncMock(side_effect=RouterTransientError("router down"))
    mock_mem.record_router_failure = AsyncMock(side_effect=[(False, 1), (False, 2), (True, 3)])
    mock_mem._append_journal = MagicMock()
    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(return_value={"cnt": 0})
    alerts = AlertManager(cooldown_seconds=0, notify_fn=lambda t, m: None)
    app = create_app(
        override_deps={
            "db": mock_db,
            "embedder": MagicMock(),
            "router": MagicMock(),
            "search": MagicMock(),
            "truth": MagicMock(),
            "doc": MagicMock(),
            "mem": mock_mem,
            "nas_root": str(tmp_path),
            "alerts": alerts,
        },
        manage_lifespan=False,
    )
    client = TestClient(app)
    body = {"messages": [{"role": "user", "content": "hello"}], "session_id": "sess-x", "source_host": "mac", "agent_type": "claude",
            "explicit_writes": {"truth_keys": [], "doc_paths": [], "short_term_scopes": [], "memory_count": 0}}  # v2 scanner protocol
    r1 = client.post("/api/v1/ingest/session", json=body)
    r2 = client.post("/api/v1/ingest/session", json=body)
    r3 = client.post("/api/v1/ingest/session", json=body)
    assert r1.status_code == 503 and r1.json()["detail"]["error"] == "router_transient" and r1.json()["detail"]["attempt"] == 1
    assert r2.status_code == 503 and r2.json()["detail"]["attempt"] == 2
    assert r3.status_code == 200 and r3.json()["abandoned"] is True and r3.json()["reason"] == "router_repeated_failure"
    assert mock_mem.record_router_failure.await_count == 3
    # Spec §7 acceptance: the abandonment is visible in /health (scanner surfaces it locally).
    kinds = {a.get("kind") for a in client.get("/health").json()["alert"]["active_alerts"]}
    assert "router_batch_abandoned" in kinds
    assert "router_not_configured" not in kinds

    # A later successful ingest resolves a stale router_not_configured alert.
    alerts.trigger("router_not_configured", "stale")
    mock_mem.ingest_session = AsyncMock(return_value={"added": 0, "queued_reviews": 0, "memories": [], "skipped_by_triage": True})
    ok = client.post("/api/v1/ingest/session", json={**body, "session_id": "sess-ok"})
    assert ok.status_code == 200
    kinds_after = {a.get("kind") for a in client.get("/health").json()["alert"]["active_alerts"]}
    assert "router_not_configured" not in kinds_after
