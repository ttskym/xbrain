"""B-R1: C3 unified writer, two-layer read-only dedup, infer=False everywhere, LLM guard, telemetry off."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from xbrain.config import Settings
from xbrain.mem_service import (
    AddFactsResult,
    MemService,
    install_infer_guard,
    norm_hash,
    normalize_for_dedup,
    token_signature,
)
from xbrain.orchestrator import CognitiveOrchestrator, RouterTransientError
from xbrain.policy import PolicyConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- pure helpers


def test_normalize_for_dedup_strips_case_punctuation_and_whitespace() -> None:
    assert normalize_for_dedup("  Port: 8765 → 8766！ ") == normalize_for_dedup("port 8765 8766")
    assert normalize_for_dedup("mem0ai 2.2.1") == "mem0ai 221"


def test_norm_hash_is_stable_and_content_derived() -> None:
    assert norm_hash("Port changed to 8766") == norm_hash("port  changed to 8766!")
    assert norm_hash("Port changed to 8766") != norm_hash("Port changed to 8765")


def test_token_signature_captures_numbers_identifiers_and_negations() -> None:
    sig_a = token_signature("Port 8765 changed to 8766, do not use WARP")
    sig_b = token_signature("port 8765 changed to 8766, do not use warp")
    sig_c = token_signature("Port 8765 changed to 8767, do not use WARP")
    sig_d = token_signature("Port 8765 changed to 8766, use WARP")
    assert sig_a == sig_b
    assert sig_a != sig_c  # number differs
    assert sig_a != sig_d  # negation differs


# ---------------------------------------------------------------- writer


def _svc(tmp_path: Path, fetchone_side_effect: list) -> tuple[MemService, MagicMock, MagicMock]:
    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(tmp_path / "policy.yaml"),
        database_url="postgresql://homebrain:pw@127.0.0.1:5432/homebrain",
        server_port=8765,
        embedding_dims=1024,
        embedding_model="qwen3-embedding:4b",
        owner_id="owner",
    )
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(side_effect=fetchone_side_effect)
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.execute = AsyncMock()
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[{"id": "m-1", "memory": "FACT", "event": "ADD"}])
    fake_mem0.embedding_model.embed = MagicMock(return_value=[0.01] * 1024)
    svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=True, policy_config=PolicyConfig.default())
    svc.mem0 = fake_mem0
    return svc, fake_db, fake_mem0


async def test_add_episodic_facts_inserts_with_infer_false_and_norm_hash(tmp_path: Path) -> None:
    svc, fake_db, fake_mem0 = _svc(tmp_path, [None, None])  # L1 miss, L2 miss
    fact = "Port changed to 8766"
    res = await svc.add_episodic_facts([fact], tags=["ops"], visibility="private", source="t")
    assert isinstance(res, AddFactsResult)
    assert (res.added, res.skipped_exact, res.skipped_near) == (1, 0, 0)
    assert res.items == [{"id": "m-1", "memory": "FACT", "event": "ADD"}]
    fake_mem0.add.assert_called_once()
    kwargs = fake_mem0.add.call_args.kwargs
    assert kwargs["infer"] is False
    assert kwargs["user_id"] == "owner"
    assert fake_mem0.add.call_args.args[0] == [{"role": "user", "content": fact}]
    assert kwargs["metadata"]["norm_hash"] == norm_hash(fact)
    assert kwargs["metadata"]["tags"] == ["ops"]
    # L2 must embed the raw sentence, exactly as mem0 will store it
    fake_mem0.embedding_model.embed.assert_called_once_with(fact, "add")


async def test_add_episodic_facts_skips_exact_duplicate(tmp_path: Path) -> None:
    svc, fake_db, fake_mem0 = _svc(tmp_path, [{"?column?": 1}])  # L1 hit
    res = await svc.add_episodic_facts(["Port changed to 8766"], tags=[], visibility="private", source="t")
    assert (res.added, res.skipped_exact, res.skipped_near) == (0, 1, 0)
    fake_mem0.add.assert_not_called()
    l1_sql = fake_db.fetchone.call_args_list[0].args[0]
    assert "payload->>'norm_hash' = %s" in l1_sql
    assert "payload->>'user_id' = %s" in l1_sql
    assert "archived" in l1_sql  # archived rows must never block a rewrite


async def test_add_episodic_facts_skips_near_duplicate_with_identical_signature(tmp_path: Path) -> None:
    svc, fake_db, fake_mem0 = _svc(tmp_path, [None, {"data": "port  changed to 8766 !", "dist": 0.011}])
    res = await svc.add_episodic_facts(["Port changed to 8766"], tags=[], visibility="private", source="t")
    assert (res.added, res.skipped_exact, res.skipped_near) == (0, 0, 1)
    fake_mem0.add.assert_not_called()
    l2_sql = fake_db.fetchone.call_args_list[1].args[0]
    assert "ORDER BY vector <=> %s::vector LIMIT 1" in l2_sql
    assert "archived" in l2_sql


async def test_add_episodic_facts_keeps_fact_when_only_number_differs(tmp_path: Path) -> None:
    svc, fake_db, fake_mem0 = _svc(tmp_path, [None, {"data": "Port changed to 8765", "dist": 0.011}])
    res = await svc.add_episodic_facts(["Port changed to 8766"], tags=[], visibility="private", source="t")
    assert (res.added, res.skipped_exact, res.skipped_near) == (1, 0, 0)
    fake_mem0.add.assert_called_once()


async def test_add_episodic_facts_normalizes_tags_and_forces_private_for_work(tmp_path: Path) -> None:
    svc, _, fake_mem0 = _svc(tmp_path, [None, None])
    await svc.add_episodic_facts(["x"], tags=[" Work ", "Ops"], visibility="family", source="t")
    meta = fake_mem0.add.call_args.kwargs["metadata"]
    assert meta["tags"] == ["work", "ops"]
    assert meta["visibility"] == "private"


async def test_add_episodic_facts_drops_empty_and_scrubbed_blank(tmp_path: Path) -> None:
    svc, _, fake_mem0 = _svc(tmp_path, [])
    res = await svc.add_episodic_facts(["   ", ""], tags=[], visibility="private", source="t")
    assert res.added == 0
    fake_mem0.add.assert_not_called()


async def test_dedup_lookups_only_consider_same_visibility(tmp_path: Path) -> None:
    # A private row must never swallow a later `family` write of the same content (spec §2.2).
    svc, fake_db, _ = _svc(tmp_path, [None, None])
    await svc.add_episodic_facts(["Home NAS IP is 192.0.2.2"], tags=[], visibility="family", source="t")
    l1_sql, l1_params = fake_db.fetchone.call_args_list[0].args
    l2_sql, l2_params = fake_db.fetchone.call_args_list[1].args
    assert "payload->>'visibility'" in l1_sql and "family" in l1_params
    assert "payload->>'visibility'" in l2_sql and "family" in l2_params


async def test_add_memory_delegates_to_add_episodic_facts(tmp_path: Path) -> None:
    svc, _, _ = _svc(tmp_path, [])
    svc.add_episodic_facts = AsyncMock(return_value=AddFactsResult(added=1, skipped_exact=0, skipped_near=0, items=[{"id": "m", "memory": "k"}]))
    out = await svc.add_memory("k", tags=["t"], visibility="private", source="agent")
    svc.add_episodic_facts.assert_awaited_once()
    assert svc.add_episodic_facts.call_args.args[0] == ["k"]
    assert out["results"] == [{"id": "m", "memory": "k"}]
    assert out["added"] == 1


# ---------------------------------------------------------------- guard, telemetry, pin


def test_install_infer_guard_makes_generate_response_raise() -> None:
    fake = MagicMock()
    install_infer_guard(fake)
    with pytest.raises(RuntimeError, match="mem0 infer disabled"):
        fake.llm.generate_response([{"role": "user", "content": "x"}])


def test_mem0_config_never_omits_llm_and_has_no_custom_instructions(tmp_path: Path) -> None:
    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        server_port=8765,
        database_url="postgresql://homebrain:pw@127.0.0.1:5432/homebrain",
        embedding_dims=1024,
        embedding_model="qwen3-embedding:4b",
    )
    mc = MemService._build_mem0_config(cfg)
    assert "llm" in mc and mc["llm"]["config"]["openai_base_url"].startswith("http://127.0.0.1")
    assert "custom_instructions" not in mc


def test_mem0_telemetry_disabled_before_import() -> None:
    src = (REPO_ROOT / "src/xbrain/mem_service.py").read_text(encoding="utf-8")
    set_line = src.index('os.environ.setdefault("MEM0_TELEMETRY", "false")')
    import_line = src.index("from mem0 import")
    assert set_line < import_line
    import os

    import xbrain.mem_service  # noqa: F401  (import order guard already exercised)

    assert os.environ.get("MEM0_TELEMETRY") == "false"


def test_pyproject_pins_mem0ai_exactly() -> None:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"mem0ai==2\.2\.1"', text)
    assert "mem0ai>=" not in text


# ---------------------------------------------------------------- orchestrator entry points


def _router_payload(**overrides):
    """Router JSON; a key passed as None is removed entirely (that is what triggers legacy mode)."""
    payload = {
        "worth_saving": True,
        "tags": ["ops"],
        "visibility": "private",
        "episodic_facts": ["Port changed to 8766"],
        "state_change_candidates": [],
        "active_work_context": {"should_update": False},
        "approved_artifacts": [],
    }
    payload.update(overrides)
    payload = {k: v for k, v in payload.items() if v is not None}
    return {"choices": [{"message": {"content": json.dumps(payload)}}]}


def _orch(tmp_path: Path, router_payload: dict) -> tuple[CognitiveOrchestrator, MemService, MagicMock, MagicMock]:
    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(tmp_path / "policy.yaml"),
        orchestrator_daily_max_calls=120,
    )
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[{"id": "m-1", "memory": "Port changed to 8766", "event": "ADD"}])
    fake_mem0.embedding_model.embed = MagicMock(return_value=[0.01] * 1024)
    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(return_value=router_payload)
    mem_svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=True, llm_router=fake_router, policy_config=PolicyConfig.default())
    mem_svc.mem0 = fake_mem0
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])
    stm = MagicMock()
    stm.save = AsyncMock(return_value={})
    stm.close = AsyncMock(return_value={})
    orch = CognitiveOrchestrator(mem_service=mem_svc, short_term_service=stm, doc_service=MagicMock(), settings=cfg, llm_router=fake_router)
    return orch, mem_svc, fake_mem0, fake_router


async def test_orchestrator_c3_path_writes_via_unified_writer_infer_false(tmp_path: Path) -> None:
    orch, mem_svc, fake_mem0, _ = _orch(tmp_path, _router_payload())
    res = await orch.ingest_session(
        messages=[{"role": "user", "content": "migrate port"}, {"role": "assistant", "content": "Port changed to 8766"}],
        session_id="sess-1",
        source_host="laptop",
        agent_type="claude",
    )
    assert res["added"] == 1
    fake_mem0.add.assert_called_once()
    assert fake_mem0.add.call_args.kwargs["infer"] is False
    assert fake_mem0.add.call_args.args[0][0]["role"] == "user"
    assert "norm_hash" in fake_mem0.add.call_args.kwargs["metadata"]


async def test_legacy_mode_raises_transient_and_never_writes_c3(tmp_path: Path) -> None:
    # Router answered with legacy shape (no 4-channel keys) -> must not dump raw conversation into C3.
    orch, mem_svc, fake_mem0, _ = _orch(tmp_path, _router_payload(episodic_facts=None, state_change_candidates=None, active_work_context=None, approved_artifacts=None))
    with pytest.raises(RouterTransientError):
        await orch.ingest_session(
            messages=[{"role": "user", "content": "raw chatter"}],
            session_id="sess-legacy",
            source_host="laptop",
            agent_type="claude",
        )
    fake_mem0.add.assert_not_called()
