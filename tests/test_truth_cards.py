"""B-R4 (spec §1.2, §3.4, §4.3, §5, §6, §7): truth cards, Truth Guard closure, C2 funnel, gates."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.config import Settings
from xbrain.mem_service import MemService
from xbrain.orchestrator import CognitiveOrchestrator, sanitize_route_fields
from xbrain.policy import PolicyConfig, classify_artifact, parse_policy_dict, posix_glob_match
from xbrain.truth_service import TruthTooLongError, TruthService


# ---------------------------------------------------------------- §6 policy: truth_limits + artifact_funnel


def test_posix_glob_matches_root_and_nested_paths() -> None:
    assert posix_glob_match("README.md", "README.md")
    assert posix_glob_match("docs/x/README.md", "README.md") is False  # bare name = root only
    assert posix_glob_match("docs/superpowers/specs/a.md", "docs/superpowers/specs/**")
    assert posix_glob_match("roadmap.md", "**/*roadmap*.md")  # root file matches a **/ pattern
    assert posix_glob_match("docs/x/roadmap-plan.md", "**/*roadmap*.md")
    assert posix_glob_match("src/sub/architecture.md", "src/**")
    assert posix_glob_match("src/sub/architecture.md", "**/*architecture*.md")
    assert posix_glob_match("docs/a.md", "src/**") is False


def test_policy_round_trips_truth_limits_and_artifact_funnel() -> None:
    raw = {
        "workspace_policy": {"public_git_hosts": ["github.com"]},
        "truth_guard": {"enabled": True, "vec_threshold": 0.58, "trgm_threshold": 0.22, "max_candidates": 5, "create_proposals": True},
        "truth_limits": {"max_chars": 1200, "legacy_allowlist": ["project.homebrain.architecture"]},
        "artifact_funnel": {
            "blacklist_globs": ["README.md", "src/**"],
            "whitelist_globs": ["docs/superpowers/specs/**"],
            "min_chars": 600, "min_headings": 2, "max_bytes": 65536,
            "doc_kind_rules": [{"glob": "docs/superpowers/specs/**", "kind": "spec"}],
        },
    }
    cfg = parse_policy_dict(raw)
    assert cfg.truth_limits.max_chars == 1200 and cfg.truth_limits.legacy_allowlist == ["project.homebrain.architecture"]
    assert cfg.truth_guard.max_candidates == 5 and cfg.truth_guard.create_proposals is True
    assert cfg.artifact_funnel.min_chars == 600 and cfg.artifact_funnel.doc_kind_rules[0]["kind"] == "spec"
    out = cfg.to_dict()
    assert out["truth_limits"]["legacy_allowlist"] == ["project.homebrain.architecture"]
    assert out["artifact_funnel"]["blacklist_globs"] == ["README.md", "src/**"]


def test_classify_artifact_blacklist_wins_then_whitelist_then_gray() -> None:
    cfg = parse_policy_dict(
        {
            "artifact_funnel": {
                "blacklist_globs": ["README.md", "TODO.md", "src/**", "docs/superpowers/plans/**"],
                "whitelist_globs": ["docs/superpowers/specs/**", "**/*roadmap*.md", "**/*architecture*.md"],
                "min_chars": 600, "min_headings": 2,
                "doc_kind_rules": [{"glob": "docs/superpowers/specs/**", "kind": "spec"}, {"glob": "**/*roadmap*.md", "kind": "roadmap"}],
            }
        }
    ).artifact_funnel
    body = "# T\n## a\n## b\n" + "x" * 700
    assert classify_artifact("README.md", body, cfg)[0] == "blacklist"
    assert classify_artifact("src/sub/architecture.md", body, cfg)[0] == "blacklist"  # blacklist wins over **/*architecture*
    assert classify_artifact("docs/superpowers/plans/p.md", body, cfg)[0] == "blacklist"
    assert classify_artifact("docs/superpowers/specs/a.md", body, cfg) == ("whitelist", "spec")
    assert classify_artifact("docs/x/roadmap-2027.md", body, cfg) == ("whitelist", "roadmap")
    assert classify_artifact("notes/research.md", body, cfg) == ("gray", "doc")
    assert classify_artifact("notes/research.md", "# T\nshort", cfg)[0] == "blacklist"  # too small / too few headings


# ---------------------------------------------------------------- §4.3 truth card red line


def _cursor(row):
    cur = MagicMock()
    cur.fetchone = AsyncMock(return_value=row)
    return cur


_SAVED_ROW = {"key": "k", "title": "t", "content": "c", "tags": [], "visibility": "private", "version": 1, "updated_at": None}


def _default_execute(sql):
    if "RETURNING" in sql:
        return _cursor(_SAVED_ROW)
    return _cursor(None)  # lookup: no existing row / not oversized


def _connection_with(execute):
    conn = MagicMock()
    conn.execute = AsyncMock(side_effect=execute)

    @asynccontextmanager
    async def transaction():
        yield None

    conn.transaction = transaction

    @asynccontextmanager
    async def connection():
        yield conn

    return connection


def _truth_svc(tmp_path, policy=None):
    cfg = policy or parse_policy_dict({"truth_limits": {"max_chars": 1200, "legacy_allowlist": ["project.big.legacy"]}})
    embedder = MagicMock()
    embedder.embed_passages = AsyncMock(return_value=[[0.0] * 1024])
    db = MagicMock()
    db.connection = _connection_with(lambda sql, params=(): _default_execute(sql))
    db.fetchone = AsyncMock(return_value=None)  # grandfathering lookup: stored truth is not oversized
    return TruthService(db=db, embedder=embedder, nas_root=str(tmp_path), owner="owner", policy_config=cfg)


async def test_truth_upsert_rejects_oversized_card_but_allowlists_legacy_keys(tmp_path) -> None:
    svc = _truth_svc(tmp_path)
    big = "x" * 1201
    with pytest.raises(TruthTooLongError, match="project.new.card"):
        await svc.upsert(key="project.new.card", title="t", content=big, write_nas=False)
    # exactly at the limit is fine
    await svc.upsert(key="project.new.card", title="t", content="x" * 1200, write_nas=False)
    # legacy oversized key is still allowed through (registered exception, removed in B-R6)
    await svc.upsert(key="project.big.legacy", title="t", content=big, write_nas=False)
    assert svc.embedder.embed_passages.await_count == 2  # the two accepted writes; the oversized new key never embedded


async def test_oversized_legacy_truth_is_grandfathered_from_the_db_not_from_config(tmp_path) -> None:
    # No personal key is ever committed to policy.yaml: a key whose stored truth is already
    # oversized may still be written until B-R6 splits it.
    svc = _truth_svc(tmp_path, policy=parse_policy_dict({"truth_limits": {"max_chars": 1200, "legacy_allowlist": []},
                                                        "compat_exceptions": [{"id": "oversized-truth-allowlist", "kind": "truth_limit", "violates": "truth-cards", "expires_after": "B-R6"}]}))
    big = "x" * 1300

    svc.db.fetchone = AsyncMock(side_effect=lambda sql, params=(): {"hit": 1} if params and params[0] == "project.legacy.huge" else None)
    await svc.upsert(key="project.legacy.huge", title="t", content=big, write_nas=False)  # stored truth oversized -> grandfathered
    with pytest.raises(TruthTooLongError):
        await svc.upsert(key="project.brand.new", title="t", content=big, write_nas=False)


def test_http_and_mcp_surfaces_map_truth_too_long_to_422_or_error_dict(tmp_path) -> None:
    from xbrain.server import create_app, truth_upsert as mcp_truth_upsert

    mock_truth = MagicMock()
    mock_truth.upsert = AsyncMock(side_effect=TruthTooLongError("project.new.card", 3000, 1200))
    app = create_app(
        override_deps={
            "db": MagicMock(), "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
            "truth": mock_truth, "doc": MagicMock(),
            "mem": MagicMock(), "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)
    r = client.post("/api/v1/truth", json={"key": "project.new.card", "title": "t", "content": "x" * 3000})
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "truth_too_long" and "拆分" in r.json()["detail"]["hint"]
    r2 = client.put("/api/v1/admin/truths/project.new.card", json={"title": "t", "content": "x" * 3000})
    assert r2.status_code == 422 and r2.json()["detail"]["error"] == "truth_too_long"


async def test_mcp_truth_upsert_returns_error_dict_on_oversize(tmp_path) -> None:
    from xbrain.server import create_app, truth_upsert as mcp_truth_upsert

    mock_truth = MagicMock()
    mock_truth.upsert = AsyncMock(side_effect=TruthTooLongError("project.new.card", 3000, 1200))
    create_app(
        override_deps={
            "db": MagicMock(), "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
            "truth": mock_truth, "doc": MagicMock(), "mem": MagicMock(), "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    out = await mcp_truth_upsert(key="project.new.card", title="t", content="x" * 3000)
    assert out["error"] == "truth_too_long" and "doc_ingest" in out["hint"]


# ---------------------------------------------------------------- §5.1/§5.3 Truth Guard


def test_sanitize_route_fields_accepts_fact_evidence_dicts_and_truncates_evidence() -> None:
    parsed = {
        "worth_saving": True, "tags": ["ops"], "visibility": "private",
        "state_change_candidates": [
            {"fact": "Port changed to 8766", "evidence": "e" * 300},
            "plain legacy string",
            {"fact": "", "evidence": "no fact"},
        ],
    }
    out = sanitize_route_fields(parsed)
    cands = out["state_change_candidates"]
    assert cands[0]["fact"] == "Port changed to 8766" and len(cands[0]["evidence"]) == 120
    assert cands[1] == {"fact": "plain legacy string", "evidence": ""}
    assert len(cands) == 2  # empty fact dropped


def _guard_svc(tmp_path, router_payload=None, fetchone_side=None, fetchall_side=None):
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "p.yaml"), owner_id="owner")
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(side_effect=fetchall_side or (lambda sql, params=(): []))
    fake_db.fetchone = AsyncMock(side_effect=fetchone_side or (lambda sql, params=(): None))
    fake_db.execute = AsyncMock()
    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(return_value=router_payload)
    svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=False, llm_router=fake_router, policy_config=PolicyConfig.default())
    svc._evaluate_truth_conflict = AsyncMock(return_value=None)
    return svc, fake_db, fake_router


async def test_recall_sql_matches_key_and_tags(tmp_path) -> None:
    svc, fake_db, _ = _guard_svc(tmp_path)
    svc.embedder = MagicMock()
    svc.embedder.embed_query = AsyncMock(return_value=[0.0] * 1024)
    await svc._recall_candidate_truths("端口改成 8766")
    sql = fake_db.fetchall.call_args.args[0]
    assert "similarity(key, %s)" in sql and "array_to_string(tags, ' ')" in sql
    svc.embedder = None
    await svc._recall_candidate_truths("端口改成 8766")
    sql2 = fake_db.fetchall.call_args.args[0]
    assert "similarity(key, %s)" in sql2 and "array_to_string(tags, ' ')" in sql2


def _bulk(payload):
    return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


async def test_zero_recall_facts_become_create_proposals_after_one_bulk_gate(tmp_path, caplog) -> None:
    router = _bulk({"proposals": [
        {"fact": "客厅新装了追觅 X40，IP 绑在 192.0.2.58", "admit": True, "key": "home.iot.dreame_x40", "title": "追觅 X40", "content": "- IP: 192.0.2.58", "tags": ["home", "iot"], "visibility": "family", "reason": "用户新设备陈述"},
        {"fact": "SUBAGENT_MODEL 设成 haiku", "admit": False, "key": "me.ai.subagent", "title": "x", "content": "y", "tags": [], "visibility": "private", "reason": "单机局部配置"},
        {"fact": "端口变了", "admit": True, "key": "Bad Key!", "title": "x", "content": "y" * 1300, "tags": [], "visibility": "private", "reason": "invalid"},
    ]})
    async def fetchone(sql, params=()):
        if "INSERT INTO pending_truth_reviews" in sql:
            return {"id": "rev-new-1", "target_key": params[0], "status": "pending", "reason": params[3] if len(params) > 3 else "", "review_kind": "create"}
        return None

    svc, fake_db, fake_router = _guard_svc(tmp_path, router_payload=router, fetchone_side=fetchone)
    queued = await svc.check_and_queue_truth_conflicts(
        [{"fact": "客厅新装了追觅 X40，IP 绑在 192.0.2.58", "evidence": "用户：家里客厅刚换了追觅 X40"},
         {"fact": "SUBAGENT_MODEL 设成 haiku", "evidence": ""}],
        source_session="mbp:s1",
    )
    assert fake_router.chat_completions.await_count == 1  # ONE bulk gate for all unmatched facts
    inserts = [c for c in fake_db.fetchone.call_args_list if "INSERT INTO pending_truth_reviews" in c.args[0] and "review_kind" in c.args[0]]
    assert len(inserts) == 1
    sql, params = inserts[0].args
    assert "review_kind" in sql and "proposed_title" in sql
    assert params[0] == "home.iot.dreame_x40"
    assert "review_kind" in sql and "'create'" in sql  # review_kind is a SQL literal, not a param
    assert "追觅 X40" in params and "[新建真值提案]" in params[3]
    assert queued and queued[0]["target_key"] == "home.iot.dreame_x40"


async def test_matched_fact_carries_evidence_and_marks_unconfirmed_when_empty(tmp_path) -> None:
    svc, fake_db, _ = _guard_svc(tmp_path, fetchall_side=lambda sql, params=(): ([{"key": "home.nas", "title": "NAS", "content": "IP 10.0.0.5"}] if "FROM truth_facts" in sql else []))
    svc._evaluate_truth_conflict = AsyncMock(return_value={"status": "conflict", "reason": "IP 从 10.0.0.5 变更为 10.0.0.99", "proposed_content": "- IP: 10.0.0.99"})
    await svc.check_and_queue_truth_conflicts([{"fact": "NAS IP changed to 10.0.0.99", "evidence": ""}], source_session="mbp:s1")
    insert = [c for c in fake_db.fetchone.call_args_list if "INSERT INTO pending_truth_reviews" in c.args[0]][0]
    assert insert.args[0].count("%s") >= 5
    assert insert.args[1][3].startswith("[待确认]")  # reason prefixed when evidence is empty
    fake_db.fetchone.reset_mock()
    svc._evaluate_truth_conflict = AsyncMock(return_value={"status": "conflict", "reason": "r", "proposed_content": "c"})
    await svc.check_and_queue_truth_conflicts([{"fact": "NAS IP changed to 10.0.0.99", "evidence": "user said so"}], source_session="mbp:s1")
    insert2 = [c for c in fake_db.fetchone.call_args_list if "INSERT INTO pending_truth_reviews" in c.args[0]][0]
    assert insert2.args[1][2] == "user said so" and not insert2.args[1][3].startswith("[待确认]")


async def test_create_proposal_for_existing_key_is_routed_to_update_not_blind_insert(tmp_path) -> None:
    router = _bulk({"proposals": [{"fact": "NAS IP 10.0.0.99", "admit": True, "key": "home.nas", "title": "NAS", "content": "- IP: 10.0.0.99", "tags": ["home"], "visibility": "private", "reason": "r"}]})
    existing = {"key": "home.nas", "title": "NAS", "content": "- IP: 10.0.0.5"}

    async def fetchone(sql, params=()):
        if "FROM truth_facts" in sql and "WHERE key = %s" in sql:
            return existing
        return None

    svc, fake_db, _ = _guard_svc(tmp_path, router_payload=router, fetchone_side=fetchone)
    svc._evaluate_truth_conflict = AsyncMock(return_value={"status": "conflict", "reason": "IP 变更", "proposed_content": "- IP: 10.0.0.99"})
    await svc.check_and_queue_truth_conflicts([{"fact": "NAS IP 10.0.0.99", "evidence": "user"}], source_session="mbp:s1")
    svc._evaluate_truth_conflict.assert_awaited()  # existing key -> merge proposal, not a create row
    assert not any("review_kind" in c.args[0] and "create" in c.args[1] for c in fake_db.fetchone.call_args_list if "INSERT" in c.args[0])


async def test_approve_create_uses_proposed_metadata_and_forces_private_for_work(tmp_path) -> None:
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "p.yaml"), owner_id="owner")
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value={"id": "rev-9", "target_key": "work.new.thing", "proposed_content": "body", "reason": "[新建真值提案] x",
                                               "review_kind": "create", "proposed_title": "New Thing", "proposed_tags": ["work", "x"], "proposed_visibility": "family"})
    fake_db.execute = AsyncMock()
    truth = MagicMock()
    truth.get = AsyncMock(return_value=[])  # truth does not exist yet
    truth.upsert = AsyncMock()
    svc = MemService(db=fake_db, settings=cfg, truth_service=truth, enable_mem0=False, policy_config=PolicyConfig.default())
    res = await svc.manage_pending_truth(action="approve", review_id="rev-9")
    assert res["status"] == "approved"
    kwargs = truth.upsert.call_args.kwargs
    assert kwargs["title"] == "New Thing" and kwargs["tags"] == ["work", "x"] and kwargs["visibility"] == "private"


async def test_pending_list_query_coalesces_missing_truth(tmp_path) -> None:
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "p.yaml"), owner_id="owner")
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(return_value=[])
    svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=False, policy_config=PolicyConfig.default())
    await svc.manage_pending_truth(action="list")
    sql = fake_db.fetchall.call_args.args[0]
    assert "COALESCE(tf.content, '')" in sql and "COALESCE(tf.title, ptr.proposed_title" in sql


# ---------------------------------------------------------------- §3.4 C2 funnel in the orchestrator


def _orch(tmp_path, router_payload, docs=None):
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "policy.yaml"), orchestrator_daily_max_calls=120)
    policy = parse_policy_dict({"artifact_funnel": {"blacklist_globs": ["README.md", "src/**", "docs/superpowers/plans/**"], "whitelist_globs": ["docs/superpowers/specs/**"], "min_chars": 600, "min_headings": 2, "doc_kind_rules": [{"glob": "docs/superpowers/specs/**", "kind": "spec"}]}})
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.execute = AsyncMock()
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[])
    fake_mem0.embedding_model.embed = MagicMock(return_value=[0.0] * 1024)
    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(return_value=router_payload)
    mem_svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=True, llm_router=fake_router, policy_config=policy)
    mem_svc.mem0 = fake_mem0
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])
    stm = MagicMock()
    stm.get = AsyncMock(return_value=[])
    stm.save = AsyncMock(return_value={})
    stm.close = AsyncMock(return_value={})
    doc = MagicMock()
    doc.ingest = AsyncMock(return_value={"status": "ingested", "source_path": "docs/superpowers/specs/x.md", "coupled_short_term_scope": "doc.docs.specs.x"})
    orch = CognitiveOrchestrator(mem_service=mem_svc, short_term_service=stm, doc_service=doc, settings=cfg, llm_router=fake_router)
    return orch, mem_svc, stm, doc, fake_router


def _payload(**overrides):
    p = {"worth_saving": False, "tags": [], "visibility": "private", "reason": "trivial chat"}
    p.update(overrides)
    return {"choices": [{"message": {"content": json.dumps(p)}}]}


def _cand(rel, body=None):
    return {"rel_path": rel, "title": "T", "content": body or ("# T\n## a\n## b\n" + "c" * 700)}


async def test_whitelist_doc_ingests_even_when_gate_says_not_worth_saving_and_mounts_l0(tmp_path) -> None:
    orch, mem_svc, stm, doc, fake_router = _orch(tmp_path, _payload())  # worth_saving=false
    res = await orch.ingest_session(messages=[{"role": "user", "content": "写好了提交吧"}], session_id="s1", source_host="mbp", agent_type="claude",
                                    artifact_candidates=[_cand("docs/superpowers/specs/x.md"), _cand("README.md"), _cand("src/sub/architecture.md")])
    assert res["skipped_by_triage"] is True
    assert res["ingested_docs"] == ["docs/superpowers/specs/x.md"]  # whitelisted doc still landed
    doc.ingest.assert_awaited_once()
    user_msg = fake_router.chat_completions.call_args.args[0]["messages"][1]["content"]
    assert "doc.docs.specs.x" in user_msg  # mounted scope injected into the same batch's active_l0
    assert "README" not in user_msg and "architecture.md" not in user_msg  # blacklisted never reach the router


async def test_gray_zone_docs_reach_router_as_outline_only_and_ingest_when_approved(tmp_path) -> None:
    orch, mem_svc, stm, doc, fake_router = _orch(tmp_path, _payload(worth_saving=True, approved_artifacts=[{"rel_path": "notes/research.md", "doc_kind": "doc", "title": "R"}]))
    body = "# Research\n## Background\n## Method\n" + "z" * 900
    res = await orch.ingest_session(messages=[{"role": "user", "content": "调研写完了"}], session_id="s2", source_host="mbp", agent_type="claude",
                                   artifact_candidates=[_cand("notes/research.md", body)])
    user_msg = fake_router.chat_completions.call_args.args[0]["messages"][1]["content"]
    assert "notes/research.md" in user_msg and "Background" in user_msg and "Method" in user_msg
    assert "z" * 100 not in user_msg  # no 400-char body preview any more
    assert res["ingested_docs"] == ["notes/research.md"]


# ---------------------------------------------------------------- hot refresh


def test_policy_put_refreshes_truth_service_too(tmp_path) -> None:
    from xbrain.admin_routes import create_admin_router
    from fastapi import FastAPI

    mem = MagicMock(); mem.policy_config = PolicyConfig.default()
    truth = MagicMock(); truth.policy_config = PolicyConfig.default()
    stm = MagicMock(); search = MagicMock()
    deps = {"mem": mem, "truth": truth, "short_term": stm, "search": search, "cfg": Settings(policy_config_path=str(tmp_path / "policy.yaml"))}

    def get_rt(name):
        return deps[name]

    app = FastAPI()
    app.include_router(create_admin_router(get_rt=get_rt))
    client = TestClient(app)
    r = client.put("/api/v1/admin/policy", json={"truth_guard": {"max_candidates": 5}})
    assert r.status_code == 200
    assert truth.policy_config.truth_guard.max_candidates == 5
    assert search.policy_config.truth_guard.max_candidates == 5


# ---------------------------------------------------------------- B-R4 rework (D6 = A + 5 fixes)


async def test_d6_db_grandfathering_only_while_the_registered_exception_exists(tmp_path) -> None:
    # With the registered exception, an oversized stored key may still be written ...
    policy = parse_policy_dict({"truth_limits": {"max_chars": 1200, "legacy_allowlist": []},
                                "compat_exceptions": [{"id": "oversized-truth-allowlist", "kind": "truth_limit", "violates": "truth-cards", "expires_after": "B-R6"}]})
    svc = _truth_svc(tmp_path, policy=policy)
    svc.db.fetchone = AsyncMock(return_value={"hit": 1})
    await svc.upsert(key="project.legacy.huge", title="t", content="x" * 1300, write_nas=False)
    # ... but once B-R6 removes the exception the DB exemption is dead, oversized row or not.
    closed = parse_policy_dict({"truth_limits": {"max_chars": 1200, "legacy_allowlist": []}, "compat_exceptions": []})
    svc.policy_config = closed
    with pytest.raises(TruthTooLongError):
        await svc.upsert(key="project.legacy.huge", title="t", content="x" * 1300, write_nas=False)


async def test_update_path_for_existing_key_drops_oversized_and_marks_unconfirmed(tmp_path) -> None:
    existing = {"key": "home.nas", "title": "NAS", "content": "- IP: 10.0.0.5"}

    async def fetchone(sql, params=()):
        if "FROM truth_facts WHERE key = %s" in sql:
            return existing
        if "INSERT INTO pending_truth_reviews" in sql:
            return {"id": "rev-u1", "target_key": params[0], "status": "pending", "reason": params[3]}
        return None

    svc, fake_db, _ = _guard_svc(tmp_path, fetchone_side=fetchone)
    svc._evaluate_truth_conflict = AsyncMock(return_value={"status": "conflict", "reason": "IP 变更", "proposed_content": "z" * 1300})
    assert await svc._queue_update_for_existing_key({"fact": "NAS IP 10.0.0.99", "evidence": "", "key": "home.nas"}, "mbp:s1") == []
    assert not any("INSERT" in c.args[0] for c in fake_db.fetchone.call_args_list)  # oversized merge never reaches the inbox

    svc._evaluate_truth_conflict = AsyncMock(return_value={"status": "conflict", "reason": "IP 变更", "proposed_content": "- IP: 10.0.0.99"})
    queued = await svc._queue_update_for_existing_key({"fact": "NAS IP 10.0.0.99", "evidence": "", "key": "home.nas"}, "mbp:s1")
    assert queued[0]["reason"].startswith("[待确认]")


async def test_create_proposal_without_evidence_is_marked_unconfirmed(tmp_path) -> None:
    router = _bulk({"proposals": [{"fact": "客厅新装了 X40", "admit": True, "key": "home.iot.x40", "title": "X40", "content": "- 位置: 客厅", "tags": ["home"], "visibility": "family", "reason": "用户陈述"}]})

    async def fetchone(sql, params=()):
        if "INSERT INTO pending_truth_reviews" in sql:
            return {"id": "rev-c1", "target_key": params[0], "status": "pending", "reason": params[3], "review_kind": "create"}
        return None

    svc, _, _ = _guard_svc(tmp_path, router_payload=router, fetchone_side=fetchone)
    queued = await svc.check_and_queue_truth_conflicts([{"fact": "客厅新装了 X40", "evidence": ""}], source_session="mbp:s1")
    assert "[待确认]" in queued[0]["reason"] and queued[0]["reason"].startswith("[新建真值提案]")


def test_mcp_pending_truth_manage_returns_error_dict_on_oversize(tmp_path) -> None:
    from xbrain.server import create_app, pending_truth_manage

    mock_mem = MagicMock()
    mock_mem.manage_pending_truth = AsyncMock(side_effect=TruthTooLongError("project.x", 3000, 1200))
    create_app(
        override_deps={
            "db": MagicMock(), "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
            "truth": MagicMock(), "doc": MagicMock(), "mem": mock_mem, "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    out = asyncio.run(pending_truth_manage(action="approve", review_id="rev-1"))
    assert out["error"] == "truth_too_long"


async def test_plan_only_batch_still_lands_l0_next_actions_even_if_model_says_not_worth_saving(tmp_path) -> None:
    orch, mem_svc, stm, doc, fake_router = _orch(
        tmp_path,
        _payload(worth_saving=False, active_work_context={"should_update": True, "scope_key": "project.gateway", "status": "active", "title": "网关改造", "summary": "正在做网关改造", "anchors": [], "next_actions": ["把测试网关端口改成 8766"]}),
    )
    res = await orch.ingest_session(
        messages=[{"role": "user", "content": "下一步打算把测试网关端口改成 8766，今天先不动配置"}],
        session_id="s-plan", source_host="mbp", agent_type="claude",
    )
    assert res["skipped_by_triage"] is False  # the L0 payload is honoured despite worth_saving=false
    assert res["short_term_updated"] == "project.gateway"
    assert stm.save.call_args.kwargs["next_actions"] == ["把测试网关端口改成 8766"]
    mem_svc.check_and_queue_truth_conflicts.assert_not_awaited()  # a plan never becomes a truth proposal


async def test_whitelist_docs_are_counted_in_metrics_when_gate_skips_the_batch(tmp_path) -> None:
    orch, mem_svc, stm, doc, fake_router = _orch(tmp_path, _payload())  # worth_saving=false, nothing else
    await orch.ingest_session(
        messages=[{"role": "user", "content": "设计稿顺手保存好了"}], session_id="s-wl", source_host="mbp", agent_type="claude",
        artifact_candidates=[_cand("docs/superpowers/specs/x.md")], tags=["Work"],
    )
    assert orch.get_metrics()["channel_hits"]["ingested_docs"] == 1
    wl_tags = doc.ingest.call_args.kwargs["tags"]
    assert "work" in wl_tags  # caller tags merged (lowercased)
    assert doc.ingest.call_args.kwargs["visibility"] == "private"


# ---------------------------------------------------------------- B-R4 收尾微调（2 处回归）


def test_mcp_doc_ingest_signature_stays_backward_compatible() -> None:
    import inspect

    from xbrain.server import doc_ingest

    sig = inspect.signature(doc_ingest)
    assert sig.parameters["source_path"].default is None, "doc_ingest(source_path=None) must keep working for older MCP callers"
    assert "repo-relative" in (doc_ingest.__doc__ or "")


def test_truth_admission_prompt_states_the_admit_and_reject_boundaries_explicitly() -> None:
    from xbrain.mem_service import TRUTH_ADMISSION_PROMPT as _admission_prompt_text

    # qwen3.8-flash read the English "single-host config" as "any single machine's LAN IP/port"
    # and rejected a home NAS; the prompt must spell out both sides with examples.
    prompt = _admission_prompt_text
    low = prompt.lower()
    assert "admit=true" in low and "admit=false" in low
    assert "nas" in low and "192.168" in low  # LAN devices/IPs are the canonical ADMIT example
    assert "127.0.0.1" in low and ".env" in low  # local-only config is the canonical REJECT example


# ---------------------------------------------------------------- P1.5: Truth Guard failures must not be silent


def _live_guard_svc(tmp_path, router_exc=None, router_payload=None):
    """Like `_guard_svc` but with the real `_evaluate_truth_conflict` / `_create_truth_proposals`."""
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "p.yaml"), owner_id="owner")
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(side_effect=lambda sql, params=(): [])
    fake_db.fetchone = AsyncMock(side_effect=lambda sql, params=(): None)
    fake_db.execute = AsyncMock()
    router = MagicMock()
    router.chat_completions = AsyncMock(side_effect=router_exc) if router_exc else AsyncMock(return_value=router_payload)
    svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=False, llm_router=router, policy_config=PolicyConfig.default())
    return svc, router


@pytest.mark.parametrize(
    "router_exc,router_payload",
    [
        (RuntimeError("router down"), None),
        (None, {"choices": [{"message": {"content": "not json at all"}}]}),
    ],
    ids=["raises", "malformed-json"],
)
async def test_truth_conflict_eval_failure_is_logged_and_counted(tmp_path, caplog, router_exc, router_payload) -> None:
    svc, _ = _live_guard_svc(tmp_path, router_exc=router_exc, router_payload=router_payload)
    with caplog.at_level(logging.WARNING, logger="xbrain.mem_service"):
        out = await svc._evaluate_truth_conflict({"key": "home.net.router", "title": "t", "content": "old"}, "router port is now 8766")
    assert out is None  # external behaviour unchanged: no proposal
    assert "truth_guard_conflict_error" in caplog.text and "home.net.router" in caplog.text
    assert svc.truth_guard_errors["conflict_eval"] == 1


@pytest.mark.parametrize(
    "router_exc,router_payload",
    [
        (RuntimeError("gate down"), None),
        (None, {"choices": [{"message": {"content": '{"proposals": "nope"}'}}]}),
    ],
    ids=["raises", "malformed-proposals"],
)
async def test_truth_create_gate_failure_is_logged_and_counted(tmp_path, caplog, router_exc, router_payload) -> None:
    svc, _ = _live_guard_svc(tmp_path, router_exc=router_exc, router_payload=router_payload)
    with caplog.at_level(logging.WARNING, logger="xbrain.mem_service"):
        queued, existing = await svc._create_truth_proposals([{"fact": "书房新增群晖 DS224+，固定 IP 192.0.2.88", "evidence": ""}], "s1", set())
    assert queued == [] and existing == []  # external behaviour unchanged
    assert "truth_guard_create_gate_error" in caplog.text
    assert svc.truth_guard_errors["create_gate"] == 1


def test_truth_guard_error_counters_start_at_zero(tmp_path) -> None:
    svc, _ = _live_guard_svc(tmp_path)
    assert svc.truth_guard_errors == {"conflict_eval": 0, "create_gate": 0}
