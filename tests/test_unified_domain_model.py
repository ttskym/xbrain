"""Phase 1A Unified Memory Domain Model tests (design 2026-12-11)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.embedder import Reranker
from xbrain.entity_path import (
    derive_repo_entity_path,
    normalize_entity_path,
    resolve_entity_path,
)
from xbrain.mem_service import MemService
from xbrain.orchestrator import sanitize_route_fields, sanitize_scope_key
from xbrain.policy import PolicyConfig, load_policy_config, parse_policy_dict
from xbrain.search_service import SearchService
import xbrain.server as server_mod
from xbrain.server import (
    create_app,
    external_kb_tree,
    kb_get,
    kb_search,
    kb_tree,
    short_memory_close,
    short_memory_get,
    short_memory_save,
)
from xbrain.truth_service import TruthService

ROOT = Path(__file__).resolve().parents[1]


def test_normalize_entity_path_and_depth_warning(caplog: pytest.LogCaptureFixture) -> None:
    assert normalize_entity_path("  /XBrain/Python3.12//v0.3/  ") == "xbrain/python3.12/v0.3"
    assert normalize_entity_path("", allow_empty=True) == ""
    for bad in ("", "   ", "a b", "../etc", "a/./b", "x" * 201):
        with pytest.raises(ValueError):
            normalize_entity_path(bad)
    with caplog.at_level("WARNING"):
        deep = normalize_entity_path("a/b/c/d/e/f")
    assert deep == "a/b/c/d/e/f"
    assert any("soft limit" in r.getMessage() for r in caplog.records)


def test_derive_repo_entity_path() -> None:
    assert derive_repo_entity_path(git_remote="https://github.com/org/xbrain.git") == "xbrain"
    assert derive_repo_entity_path(git_remote="git@github.com:org/my-repo.git") == "my-repo"


async def test_resolve_entity_path_applies_longest_prefix_alias() -> None:
    db = MagicMock()
    db.fetchone = AsyncMock(return_value={"alias_path": "homebrain", "canonical_path": "xbrain"})
    assert await resolve_entity_path(db, "homebrain/ops") == "xbrain/ops"
    assert await resolve_entity_path(db, "homebrain") == "xbrain"


def test_policy_memory_registry_round_trip() -> None:
    cfg = load_policy_config(ROOT / "policy.yaml")
    reg = cfg.memory_registry
    assert reg.is_valid_kind("entities", channel="truth")
    assert reg.is_valid_kind("preferences", channel="truth")
    assert reg.is_valid_kind("resources", channel="doc")
    assert reg.is_valid_kind("session", channel="short_term")
    assert reg.is_valid_kind("cases", channel="memory")
    assert reg.is_valid_kind("events", channel="memory")  # enabled in Phase 2
    assert not reg.is_valid_kind("skills")
    round_tripped = parse_policy_dict(cfg.to_dict())
    assert round_tripped.memory_registry.to_dict() == cfg.memory_registry.to_dict()


async def test_truth_service_supports_kind_and_slash_nas_path(tmp_path: Path) -> None:
    embedder = MagicMock()
    embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])

    conn = MagicMock()
    conn.transaction = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock()))

    async def execute(sql, params=()):
        cur = MagicMock()
        if "FROM truth_facts" in sql and "FOR UPDATE" in sql:
            cur.fetchone = AsyncMock(return_value=None)
        elif "INSERT INTO truth_facts" in sql:
            cur.fetchone = AsyncMock(
                return_value={
                    "id": "t-1",
                    "key": params[0],
                    "kind": params[1],
                    "entity_path": params[2],
                    "title": params[3],
                    "content": params[4],
                    "tags": params[5],
                    "visibility": params[6],
                    "version": 1,
                    "source": params[9],
                    "updated_at": "2026-12-11T00:00:00+00:00",
                }
            )
        else:
            cur.fetchone = AsyncMock(return_value=None)
        return cur

    conn.execute = AsyncMock(side_effect=execute)
    db = MagicMock()
    db.fetchone = AsyncMock(return_value=None)
    db.connection = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(return_value=conn), __aexit__=AsyncMock()))

    svc = TruthService(db=db, embedder=embedder, nas_root=str(tmp_path))
    saved = await svc.upsert(
        key="xbrain/style",
        title="沟通偏好",
        content="一次只讲一个点",
        kind="preferences",
    )
    assert saved["kind"] == "preferences"
    assert saved["resolved_entity_path"] == "xbrain/style"
    assert (tmp_path / "truth" / "preferences" / "xbrain" / "style.md").is_file()


def test_orchestrator_sanitize_route_fields_and_scope_key() -> None:
    assert sanitize_scope_key("xbrain/macos-evolution") == "xbrain/macos-evolution"
    out = sanitize_route_fields(
        {
            "worth_saving": True,
            "episodic_facts": [{"fact": "pgvector index needs guard", "entity_path": "XBrain/DB"}],
            "state_change_candidates": [
                {"fact": "一次只讲一个点", "evidence": "以后一次只讲一个点", "kind": "preferences", "entity_path": "me/comm"}
            ],
            "active_work_context": {"should_update": True, "scope_key": "xbrain/phase1a", "title": "P1A", "summary": "ok"},
        }
    )
    assert out["episodic_facts"] == [{"fact": "pgvector index needs guard", "entity_path": "xbrain/db"}]
    assert out["state_change_candidates"][0]["kind"] == "preferences"
    assert out["state_change_candidates"][0]["entity_path"] == "me/comm"
    assert out["active_work_context"]["scope_key"] == "xbrain/phase1a"


async def test_kb_search_scope_filtering_and_soft_fallback() -> None:
    seen_sql: list[str] = []
    call_count = {"truth": 0}

    async def fetchall(sql, params=()):
        seen_sql.append(sql)
        if "FROM truth_facts" in sql:
            call_count["truth"] += 1
            # First pass (scoped to typo) returns empty; second pass (soft fallback) returns hit
            if call_count["truth"] == 1:
                return []
            return [
                {
                    "id": "t1",
                    "key": "xbrain/deploy",
                    "domain_kind": "entities",
                    "entity_path": "xbrain/deploy",
                    "title": "Deploy",
                    "content": "port 8765",
                    "tags": ["xbrain"],
                    "visibility": "private",
                    "version": 1,
                    "updated_at": "2026-12-11T00:00:00+00:00",
                    "vec_score": 0.85,
                    "trgm_score": 0.1,
                }
            ]
        return []

    db = MagicMock()
    db.fetchall = AsyncMock(side_effect=fetchall)
    db.fetchone = AsyncMock(return_value=None)
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)
    mem = MagicMock()
    mem.owner_id = "owner"
    mem.policy_config = PolicyConfig.default()

    svc = SearchService(db=db, embedder=embedder, reranker=Reranker(mode="off"), mem_service=mem)
    res = await svc.kb_search("port", scope="xbrin/typo", kinds=["entities"])
    assert len(res["truths"]) == 1
    assert res["truths"][0]["domain_kind"] == "entities"
    assert res["truths"][0]["kind"] == "truth"  # backward compat
    assert "scope_fallback_hint" in res
    assert res["scope_fallback_hint"]["matched_paths"] == ["xbrain/deploy"]
    assert not any("doc_chunks" in s or "xbrain_mem0" in s for s in seen_sql)


async def test_kb_tree_and_kb_get() -> None:
    seen_sql: list[str] = []

    async def fetchall(sql, params=()):
        seen_sql.append(sql)
        if "FROM truth_facts" in sql and "GROUP BY" in sql:
            return [{"entity_path": "xbrain/ops", "kind": "entities", "cnt": 2}]
        if "FROM documents" in sql and "GROUP BY" in sql:
            return [{"entity_path": "xbrain/spec", "kind": "resources", "cnt": 1}]
        if "FROM entity_aliases" in sql:
            return [{"alias_path": "homebrain", "canonical_path": "xbrain"}]
        return []

    db = MagicMock()
    db.fetchall = AsyncMock(side_effect=fetchall)
    db.fetchone = AsyncMock(return_value=None)
    embedder = MagicMock()
    mem = MagicMock()
    mem.owner_id = "owner"
    mem.policy_config = PolicyConfig.default()
    doc_svc = MagicMock()
    doc_svc.get_document_by_source_path = AsyncMock(
        return_value={"document": {"id": "d1", "visibility": "private"}, "content": "# Full", "content_source": "db", "chunks": []}
    )

    svc = SearchService(db=db, embedder=embedder, reranker=Reranker(mode="off"), mem_service=mem, doc_service=doc_svc)
    tree = await svc.kb_tree(depth=2, include_active_sessions=False)
    by_path = {n["entity_path"]: n for n in tree["nodes"]}
    assert by_path["xbrain"]["total"] == 3
    assert by_path["xbrain"]["aliases"] == ["homebrain"]
    assert by_path["xbrain/ops"]["counts"] == {"entities": 2}
    mem_sql = [s for s in seen_sql if "FROM xbrain_mem0" in s]
    assert mem_sql and "COALESCE(payload->>'kind', 'cases') <> 'events'" in mem_sql[0]

    doc_res = await svc.kb_get(doc_id_or_path="docs/superpowers/specs/foo.md")
    assert doc_res["found"] is True
    assert doc_res["content"] == "# Full"


async def test_mcp_kb_tree_compacts_sessions_and_excludes_events() -> None:
    import inspect

    assert "recent_days" not in inspect.signature(kb_tree).parameters
    assert "recent_days" not in inspect.signature(external_kb_tree).parameters

    mock_search = MagicMock()
    mock_search.kb_tree = AsyncMock(
        return_value={
            "scope": "",
            "depth": 2,
            "nodes": [
                {"entity_path": "home/network", "depth": 2, "counts": {"entities": 2}, "total": 2, "aliases": []},
                {"entity_path": "xbrain", "depth": 1, "counts": {"entities": 1}, "total": 1, "aliases": ["homebrain"]},
            ],
            "active_sessions": [
                {
                    "scope_key": "home/router",
                    "entity_path": "home/network",
                    "title": "Router setup",
                    "summary": "Very long summary that should be omitted",
                    "anchors": ["192.168.1.1"],
                    "next_actions": ["Check DNS"],
                    "source_refs": [{"agent": "claude", "locator": "/tmp/a"}],
                    "tags": ["home"],
                    "updated_at": "2026-12-27T10:00:00+00:00",
                },
                {
                    "scope_key": "work/secret",
                    "entity_path": "work/proj",
                    "title": "Work task",
                    "summary": "Secret work summary",
                    "tags": ["work"],
                    "updated_at": "2026-12-27T09:00:00+00:00",
                },
            ],
            "recent_events": [{"id": "ev-1", "content": "should not leak"}],
        }
    )

    prev_search = server_mod._RUNTIME.get("search")
    server_mod._RUNTIME["search"] = mock_search
    try:
        res = await kb_tree(depth=2)
        mock_search.kb_tree.assert_awaited_with(
            scope=None,
            depth=2,
            include_active_sessions=True,
            active_sessions_limit=10,
            visibility_scope="all",
        )
        assert "recent_events" not in res
        assert res["nodes"][0] == {"entity_path": "home/network", "depth": 2, "counts": {"entities": 2}, "total": 2}
        assert res["nodes"][1]["aliases"] == ["homebrain"]
        assert len(res["active_sessions"]) == 2
        assert set(res["active_sessions"][0].keys()) == {"scope_key", "entity_path", "title", "updated_at"}

        ext_res = await external_kb_tree(depth=2)
        assert "recent_events" not in ext_res
        assert [s["scope_key"] for s in ext_res["active_sessions"]] == ["home/router"]
        assert set(ext_res["active_sessions"][0].keys()) == {"scope_key", "entity_path", "title", "updated_at"}
    finally:
        if prev_search is None:
            server_mod._RUNTIME.pop("search", None)
        else:
            server_mod._RUNTIME["search"] = prev_search


async def test_mcp_search_get_and_short_memory_compaction() -> None:
    import inspect

    assert inspect.signature(short_memory_get).parameters["limit"].default == 5

    long_summary = "A" * 650
    refs = [
        {"agent": "a1", "host": "h1", "session_id": "s1", "locator": "/tmp/1", "saved_at": "t1"},
        {"agent": "a2", "host": "h2", "session_id": "s2", "locator": "/tmp/2", "saved_at": "t2"},
        {"agent": "a3", "host": "h3", "session_id": "s3", "locator": "/tmp/3", "saved_at": "t3"},
        {"agent": "a4", "host": "h4", "session_id": "s4", "locator": "/tmp/4", "saved_at": "t4"},
    ]

    mock_search = MagicMock()
    mock_search.kb_search = AsyncMock(
        return_value={
            "truths": [
                {
                    "id": "t1",
                    "key": "home/router",
                    "entity_path": "home/router",
                    "title": "Router",
                    "content": "192.168.1.1",
                    "score": 0.91,
                    "vec_score": 0.91,
                    "lexical_hit": True,
                }
            ],
            "short_term_memories": [
                {
                    "id": "s1",
                    "scope_key": "home/router",
                    "entity_path": "home/router",
                    "title": "Router debug",
                    "summary": long_summary,
                    "anchors": ["eth0"],
                    "next_actions": ["check mtu"],
                    "source_refs": refs,
                    "owner": "default",
                    "ttl_hours": 72,
                    "updated_at": "2026-12-27T10:00:00Z",
                    "score": 0.85,
                    "lexical_hit": False,
                }
            ],
            "results": [
                {
                    "id": "m1",
                    "kind": "memory",
                    "domain_kind": "cases",
                    "entity_path": "home/router",
                    "content": "Use VLAN 10",
                    "score": 0.82,
                    "lexical_hit": True,
                    "created_at": "2026-12-20T00:00:00Z",
                    "updated_at": "2026-12-20T00:00:00Z",
                    "metadata": {
                        "tags": ["home"],
                        "visibility": "private",
                        "source": "claude",
                        "kind": "cases",
                        "entity_path": "home/router",
                    },
                }
            ],
            "pending_review_count": 0,
        }
    )
    mock_search.kb_get = AsyncMock(
        return_value={
            "entity_path": "home/router",
            "resolved_entity_path": "home/router",
            "aliases": [],
            "truths": [],
            "documents": [],
            "short_term_memories": [
                {
                    "id": "s1",
                    "scope_key": "home/router",
                    "entity_path": "home/router",
                    "title": "Router debug",
                    "summary": "short",
                    "anchors": [],
                    "next_actions": [],
                    "source_refs": refs,
                    "owner": "default",
                    "ttl_hours": 72,
                    "visibility": "private",
                    "status": "active",
                    "expires_at": "2026-12-30T00:00:00Z",
                    "updated_at": "2026-12-27T10:00:00Z",
                }
            ],
            "memories": [],
        }
    )

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(
        return_value=[
            {
                "id": "s1",
                "scope_key": "home/router",
                "entity_path": "home/router",
                "title": "Router debug",
                "summary": "Full summary",
                "anchors": ["eth0"],
                "next_actions": ["check mtu"],
                "tags": ["home"],
                "visibility": "private",
                "owner": "default",
                "source_agent": "a4",
                "source_host": "h4",
                "source_session": "s4",
                "source_refs": refs,
                "status": "active",
                "ttl_hours": 72,
                "expires_at": "2026-12-30T00:00:00Z",
                "created_at": "2026-12-25T00:00:00Z",
                "updated_at": "2026-12-27T10:00:00Z",
            }
        ]
    )
    mock_stm.save = AsyncMock(
        return_value={
            "id": "s1",
            "scope_key": "home/router",
            "entity_path": "home/router",
            "title": "Router debug",
            "summary": "Full summary",
            "anchors": ["eth0"],
            "next_actions": ["check mtu"],
            "source_refs": refs,
            "status": "active",
            "expires_at": "2026-12-30T00:00:00Z",
            "updated_at": "2026-12-27T10:00:00Z",
        }
    )
    mock_stm.close = AsyncMock(
        return_value={
            "item": {
                "scope_key": "home/router",
                "entity_path": "home/router",
                "title": "Router debug",
                "summary": "Full summary",
                "anchors": ["eth0"],
                "source_refs": refs,
                "status": "completed",
                "updated_at": "2026-12-27T11:00:00Z",
            },
            "promoted": False,
            "memory_result": None,
            "queued_truth_reviews": [],
        }
    )

    prev_search = server_mod._RUNTIME.get("search")
    prev_stm = server_mod._RUNTIME.get("short_term")
    server_mod._RUNTIME["search"] = mock_search
    server_mod._RUNTIME["short_term"] = mock_stm
    try:
        # kb_search compaction
        sres = await kb_search(query="router")
        assert "pending_review_count" not in sres
        assert set(sres["truths"][0].keys()) == {"key", "entity_path", "title", "content", "score"}
        stm_hit = sres["short_term_memories"][0]
        assert stm_hit["truncated"] is True
        assert len(stm_hit["summary"]) <= 601
        assert "source_refs" not in stm_hit
        assert "owner" not in stm_hit
        mem_hit = sres["results"][0]
        assert "id" not in mem_hit and "lexical_hit" not in mem_hit and "created_at" not in mem_hit
        assert mem_hit["metadata"] == {"tags": ["home"], "source": "claude"}

        # pending_review_count kept when > 0
        mock_search.kb_search.return_value["pending_review_count"] = 2
        sres2 = await kb_search(query="router")
        assert sres2["pending_review_count"] == 2

        # short_memory_get list mode (max 1 source_ref) vs exact mode (max 3 source_refs)
        list_items = await short_memory_get()
        assert len(list_items[0]["source_refs"]) == 1
        assert list_items[0]["source_refs"][0]["agent"] == "a4"
        for dropped in ("id", "owner", "ttl_hours", "source_agent", "source_host", "source_session"):
            assert dropped not in list_items[0]

        exact_items = await short_memory_get(scope_key="home/router")
        assert [r["agent"] for r in exact_items[0]["source_refs"]] == ["a2", "a3", "a4"]

        # short_memory_save & short_memory_close receipts
        saved = await short_memory_save(scope_key="home/router", title="Router debug", summary="Full summary")
        assert set(saved.keys()) == {"scope_key", "entity_path", "title", "status", "expires_at", "updated_at"}

        closed = await short_memory_close(scope_key="home/router")
        assert closed == {
            "item": {
                "scope_key": "home/router",
                "entity_path": "home/router",
                "status": "completed",
                "updated_at": "2026-12-27T11:00:00Z",
            },
            "promoted": False,
        }

        # kb_get compacts short_term_memories to max 1 source_ref
        gres = await kb_get(entity_path="home/router")
        assert len(gres["short_term_memories"][0]["source_refs"]) == 1
        assert "owner" not in gres["short_term_memories"][0]
    finally:
        if prev_search is None:
            server_mod._RUNTIME.pop("search", None)
        else:
            server_mod._RUNTIME["search"] = prev_search
        if prev_stm is None:
            server_mod._RUNTIME.pop("short_term", None)
        else:
            server_mod._RUNTIME["short_term"] = prev_stm


def test_admin_routes_slash_keys_precedence_and_new_endpoints(tmp_path: Path) -> None:
    truth = MagicMock()
    truth.upsert = AsyncMock(return_value={"id": "t1", "key": "xbrain/ops", "kind": "entities", "entity_path": "xbrain/ops"})
    truth.get_history = AsyncMock(return_value=[{"version": 1}])
    truth.rollback = AsyncMock(return_value={"id": "t1", "key": "xbrain/ops", "version": 2})
    truth.delete = AsyncMock(return_value=True)
    truth.get_by_id = AsyncMock(return_value={"id": "t1", "key": "xbrain/ops"})

    stm = MagicMock()
    stm.save = AsyncMock(return_value={"id": "s1", "scope_key": "xbrain/phase1a"})
    stm.close = AsyncMock(return_value={"item": {"scope_key": "xbrain/phase1a"}, "promoted": False})
    stm.extend_ttl = AsyncMock(return_value={"scope_key": "xbrain/phase1a"})
    stm.run_gc = AsyncMock(return_value={"expired_count": 0, "deleted_count": 0})
    stm.delete = AsyncMock(return_value=True)

    search = MagicMock()
    search.kb_tree = AsyncMock(return_value={"scope": "", "depth": 2, "nodes": [], "active_sessions": [], "recent_events": []})
    search.kb_get = AsyncMock(return_value={"entity_path": "xbrain/ops", "resolved_entity_path": "xbrain/ops", "aliases": [], "truths": [], "documents": [], "short_term_memories": [], "memories": []})

    app = create_app(
        override_deps={
            "db": MagicMock(),
            "embedder": MagicMock(),
            "router": MagicMock(),
            "search": search,
            "truth": truth,
            "doc": MagicMock(),
            "mem": MagicMock(),
            "short_term": stm,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    # Slash-containing truth keys + sub-route precedence
    assert client.put("/api/v1/admin/truths/xbrain/ops", json={"title": "Ops", "content": "ok"}).status_code == 200
    assert client.get("/api/v1/admin/truths/xbrain/ops/history").status_code == 200
    assert client.post("/api/v1/admin/truths/xbrain/ops/rollback", json={"version": 1}).status_code == 200
    assert client.get("/api/v1/admin/truths/by-id/t1").status_code == 200
    assert client.delete("/api/v1/admin/truths/xbrain/ops").status_code == 200

    # Slash-containing short-term keys + gc/close/extend precedence
    assert client.post("/api/v1/admin/short-term/gc").status_code == 200
    assert client.put("/api/v1/admin/short-term/xbrain/phase1a", json={"title": "P1A", "summary": "s"}).status_code == 200
    assert client.post("/api/v1/admin/short-term/xbrain/phase1a/close", json={}).status_code == 200
    assert client.post("/api/v1/admin/short-term/xbrain/phase1a/extend", json={"ttl_hours": 48}).status_code == 200
    assert client.delete("/api/v1/admin/short-term/xbrain/phase1a").status_code == 200

    # New Phase 1A endpoints
    assert client.get("/api/v1/admin/tree").status_code == 200
    assert client.get("/api/v1/admin/scope/xbrain/ops").status_code == 200
