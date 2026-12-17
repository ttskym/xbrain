"""Phase 2 Automated Governance, Backlog & Activity Events tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.backlog_service import BacklogService
from xbrain.consolidation_service import ConsolidationService
from xbrain.embedder import Reranker
from xbrain.events_service import EventsService
from xbrain.mem_service import AddFactsResult
from xbrain.node_merge_service import NodeMergeService, compute_node_similarity
from xbrain.policy import PolicyConfig
from xbrain.search_service import SearchService
from xbrain.server import create_app


def test_compute_node_similarity() -> None:
    sim1, sig1 = compute_node_similarity("ai-tools", "ai-tooling")
    assert sim1 >= 0.65 and sig1
    sim2, _ = compute_node_similarity("xbrain/ops", "home/network")
    assert sim2 == 0.0  # different parent prefix


async def test_node_merge_alias_cycle_and_approve() -> None:
    db = MagicMock()
    db.fetchone = AsyncMock(side_effect=[
        {"canonical_path": "xbrain"},  # cycle check for xbrain -> homebrain when homebrain -> xbrain
    ])
    svc = NodeMergeService(db)
    with pytest.raises(ValueError, match="Cycle detected"):
        await svc.add_alias("xbrain", "homebrain")

    # Test single-transaction approve
    executed: list[str] = []
    conn = MagicMock()
    conn.transaction = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock()))

    async def conn_exec(sql, params=()):
        executed.append(sql)
        cur = MagicMock()
        if "FROM truth_facts" in sql and "COALESCE(entity_path, key)" in sql:
            cur.fetchall = AsyncMock(return_value=[{"id": "t1", "kind": "entities", "ep": "ai-tooling"}])
        else:
            cur.fetchall = AsyncMock(return_value=[])
        cur.fetchone = AsyncMock(return_value=None)
        return cur

    conn.execute = AsyncMock(side_effect=conn_exec)
    db2 = MagicMock()
    db2.fetchone = AsyncMock(return_value={"id": "nm-1", "source_path": "ai-tooling", "target_path": "ai-tools", "status": "pending"})
    db2.connection = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(return_value=conn), __aexit__=AsyncMock()))

    svc2 = NodeMergeService(db2)
    res = await svc2.resolve_proposal("nm-1", action="approve", resolved_by="tester")
    assert res["status"] == "approved"
    assert any("UPDATE truth_facts" in s for s in executed)
    assert any("UPDATE documents" in s for s in executed)
    assert any("UPDATE short_term_memories" in s for s in executed)
    assert any("INSERT INTO entity_aliases" in s for s in executed)


async def test_backlog_activate_and_search_wakeup() -> None:
    db = MagicMock()
    db.fetchone = AsyncMock(side_effect=[
        {"id": "b1", "entity_path": "xbrain/ops", "title": "Tune HNSW", "summary": "Check ef_search", "anchors": ["sql/001_init.sql"], "status": "deferred", "visibility": "private"},
        {"id": "b1", "entity_path": "xbrain/ops", "title": "Tune HNSW", "summary": "Check ef_search", "anchors": ["sql/001_init.sql"], "status": "activated", "remind_after": None, "visibility": "private", "owner": "default", "created_at": "2026-12-11", "updated_at": "2026-12-11"},
    ])
    stm = MagicMock()
    stm.save = AsyncMock(return_value={"scope_key": "xbrain/ops", "status": "active"})
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)

    backlog_svc = BacklogService(db=db, embedder=embedder, short_term_service=stm)
    activated = await backlog_svc.activate("b1")
    assert activated["item"]["status"] == "activated"
    stm.save.assert_awaited_once()
    assert "backlog:b1" in stm.save.call_args.kwargs["anchors"]

    # Search wakeup attaches at most 1 related_backlog when cosine >= 0.72
    db_search = MagicMock()
    db_search.fetchall = AsyncMock(return_value=[
        {
            "id": "t1",
            "key": "xbrain",
            "domain_kind": "entities",
            "entity_path": "xbrain",
            "title": "xBrain",
            "content": "Refactor X",
            "tags": ["xbrain"],
            "visibility": "private",
            "version": 1,
            "updated_at": "2026-12-11T00:00:00+00:00",
            "vec_score": 0.85,
            "trgm_score": 0.1,
        }
    ])
    db_search.fetchone = AsyncMock(side_effect=[
        None,  # resolve_entity_path
        {"cnt": 0},  # count_pending
    ])
    backlog_for_search = BacklogService(
        db=MagicMock(fetchone=AsyncMock(return_value={
            "id": "b2", "entity_path": "xbrain", "title": "Refactor X", "summary": "Later", "status": "deferred", "remind_after": None, "score": 0.81
        })),
        embedder=embedder,
        short_term_service=stm,
    )
    mem = MagicMock()
    mem.owner_id = "owner"
    mem.policy_config = PolicyConfig.default()
    search_svc = SearchService(db=db_search, embedder=embedder, reranker=Reranker(mode="off"), mem_service=mem, backlog_service=backlog_for_search)
    res = await search_svc.kb_search("Refactor X", scope="xbrain", channels=["truth"])
    assert res["related_backlog"]["id"] == "b2"
    assert res["related_backlog"]["score"] == 0.81


async def test_events_cleanup_rollup_and_consolidation_skips_events() -> None:
    db = MagicMock()
    db.fetchall = AsyncMock(side_effect=[
        [{"id": 1}, {"id": 2}],  # cleanup_old_activity_logs
        [
            {"session_id": "sess-1", "source_host": "mbp", "worth_saving": True, "tags": ["xbrain"], "reason": "调整知识树对齐", "created_at": "2026-12-17T08:00:00Z"},
            {"session_id": "sess-2", "source_host": "mbp", "worth_saving": True, "tags": ["xbrain"], "reason": "优化按钮样式", "created_at": "2026-12-17T09:00:00Z"},
            {"session_id": "sess-trivial", "source_host": "mbp", "worth_saving": False, "tags": [], "reason": "随便问个问题", "created_at": "2026-12-17T09:30:00Z"},
        ],  # generate_period_summary
        [],  # existing events lookup
    ])
    db.execute = AsyncMock()
    mem = MagicMock()
    mem.owner_id = "owner"
    mem.add_episodic_facts = AsyncMock(return_value=AddFactsResult(added=1))
    router = MagicMock()
    router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": '{"operations": [{"action": "create", "target_event_id": "", "session_ids": ["sess-1", "sess-2"], "content": "**优化知识树界面**\\n- 调整三层对齐与按钮样式"}]}'
                    }
                }
            ]
        }
    )

    ev_svc = EventsService(db=db, mem_service=mem, llm_router=router)
    deleted = await ev_svc.cleanup_old_activity_logs(retention_days=90)
    assert deleted == 2

    rep = await ev_svc.generate_period_summary(days=7, dry_run=False)
    assert rep["sessions_count"] == 3
    assert rep["written"] == 1  # N:1 merged 2 sessions into 1 event; trivial session filtered out
    assert rep["ignored"] == 1
    assert rep["added"] == 1
    assert rep["updated"] == 0
    assert rep["skipped"] == 0
    router.chat_completions.assert_awaited_once()
    mem.add_episodic_facts.assert_awaited_once()
    db.execute.assert_awaited_once()

    # Consolidation knn_pairs SQL excludes events
    c_db = MagicMock()
    c_db.fetchall = AsyncMock(return_value=[])
    c_svc = ConsolidationService(c_db, PolicyConfig.default(), llm=AsyncMock(), embedder=MagicMock(), mem=mem)
    await c_svc.knn_pairs()
    sql = c_db.fetchall.call_args.args[0]
    assert "COALESCE(a.payload->>'kind', 'cases') <> 'events'" in sql
    assert "COALESCE(b.payload->>'kind', 'cases') <> 'events'" in sql


async def test_events_rollup_same_day_idempotent_skip_and_replace() -> None:
    import hashlib
    import json

    act_rows = [{"session_id": "sess-1", "source_host": "mbp", "worth_saving": True, "tags": ["xbrain"], "reason": "explored design", "created_at": "2026-12-17T08:00:00Z"}]
    fp = hashlib.sha256(json.dumps({"tags": ["xbrain"], "reasons": ["explored design"]}, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]

    # 1) Unchanged session fingerprint -> skip with 0 LLM calls and 0 DB writes
    db_skip = MagicMock()
    db_skip.fetchall = AsyncMock(
        side_effect=[
            act_rows,
            [{"id": "e-existing", "content": "**#xbrain**", "payload": {"event_session_ids": ["sess-1"], "event_fingerprints": {"sess-1": fp}, "tags": ["events"]}}],
        ]
    )
    db_skip.execute = AsyncMock()
    mem_skip = MagicMock()
    mem_skip.owner_id = "owner"
    mem_skip.add_episodic_facts = AsyncMock(return_value=AddFactsResult(added=1))
    router_skip = MagicMock()
    router_skip.chat_completions = AsyncMock()

    res_skip = await EventsService(db=db_skip, mem_service=mem_skip, llm_router=router_skip).generate_period_summary(days=7, dry_run=False)
    assert res_skip["written"] == 0
    assert res_skip["skipped"] == 1
    router_skip.chat_completions.assert_not_called()
    mem_skip.add_episodic_facts.assert_not_called()
    db_skip.execute.assert_not_called()

    # 2) New session merged into existing event -> delete old event and write revised merged event
    db_merge = MagicMock()
    db_merge.fetchall = AsyncMock(
        side_effect=[
            [{"session_id": "sess-2", "source_host": "mbp", "worth_saving": True, "tags": ["xbrain"], "reason": "补充测试", "created_at": "2026-12-17T10:00:00Z"}],
            [{"id": "e-old", "content": "**设计讨论**", "payload": {"event_session_ids": ["sess-1"], "event_fingerprints": {"sess-1": "fp-1"}, "tags": ["events", "xbrain"], "created_at": "2026-12-17T08:00:00Z", "updated_at": "2026-12-17T08:00:00Z"}}],
        ]
    )
    db_merge.execute = AsyncMock()
    mem_merge = MagicMock()
    mem_merge.owner_id = "owner"
    mem_merge.add_episodic_facts = AsyncMock(return_value=AddFactsResult(added=1))
    router_merge = MagicMock()
    router_merge.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": '{"operations": [{"action": "merge", "target_event_id": "e-old", "session_ids": ["sess-2"], "content": "**设计讨论与测试**"}]}'
                    }
                }
            ]
        }
    )

    res_merge = await EventsService(db=db_merge, mem_service=mem_merge, llm_router=router_merge).generate_period_summary(days=7, dry_run=False)
    assert res_merge["written"] == 1
    assert res_merge["updated"] == 1
    assert res_merge["added"] == 0
    assert "DELETE FROM" in db_merge.execute.call_args_list[0].args[0]
    assert "UPDATE" in db_merge.execute.call_args_list[1].args[0]
    mem_merge.add_episodic_facts.assert_awaited_once()

    # 3) LLM marks minor Q&A in ignored_session_ids -> skipped without creating event
    db_ig = MagicMock()
    db_ig.fetchall = AsyncMock(
        side_effect=[
            [{"session_id": "sess-chat", "source_host": "mbp", "worth_saving": True, "tags": ["chat"], "reason": "问候闲聊", "created_at": "2026-12-17T11:00:00Z"}],
            [],
        ]
    )
    db_ig.execute = AsyncMock()
    mem_ig = MagicMock()
    mem_ig.owner_id = "owner"
    mem_ig.add_episodic_facts = AsyncMock()
    router_ig = MagicMock()
    router_ig.chat_completions = AsyncMock(
        return_value={"choices": [{"message": {"content": '{"operations": [], "ignored_session_ids": ["sess-chat"]}'}}]}
    )
    res_ig = await EventsService(db=db_ig, mem_service=mem_ig, llm_router=router_ig).generate_period_summary(days=7, dry_run=False)
    assert res_ig["written"] == 0
    assert res_ig["ignored"] == 1
    mem_ig.add_episodic_facts.assert_not_called()


def test_phase2_admin_endpoints(tmp_path: Path) -> None:
    node_merge = MagicMock()
    node_merge.list_aliases = AsyncMock(return_value=[{"alias_path": "homebrain", "canonical_path": "xbrain"}])
    node_merge.add_alias = AsyncMock(return_value={"alias_path": "hb", "canonical_path": "xbrain"})
    node_merge.delete_alias = AsyncMock(return_value=True)
    node_merge.list_proposals = AsyncMock(return_value={"proposals": [], "total": 0})
    node_merge.discover_candidates = AsyncMock(return_value={"discovered": 0, "created": 0, "candidates": []})
    node_merge.resolve_proposal = AsyncMock(return_value={"status": "approved", "id": "p1"})

    backlog = MagicMock()
    backlog.list_items = AsyncMock(return_value=[])
    backlog.create = AsyncMock(return_value={"id": "b1", "title": "Later", "status": "deferred"})
    backlog.activate = AsyncMock(return_value={"item": {"id": "b1", "status": "activated"}, "session": None})
    backlog.archive = AsyncMock(return_value={"id": "b1", "status": "archived"})
    backlog.delete = AsyncMock(return_value=True)

    events = MagicMock()
    events.list_events = AsyncMock(return_value=[])
    events.generate_period_summary = AsyncMock(return_value={"days": 7, "sessions_count": 0, "written": 0, "summary": ""})

    app = create_app(
        override_deps={
            "db": MagicMock(),
            "embedder": MagicMock(),
            "router": MagicMock(),
            "search": MagicMock(),
            "truth": MagicMock(),
            "doc": MagicMock(),
            "mem": MagicMock(),
            "short_term": MagicMock(),
            "node_merge": node_merge,
            "backlog": backlog,
            "events": events,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    assert client.get("/api/v1/admin/aliases").status_code == 200
    assert client.post("/api/v1/admin/aliases", json={"alias_path": "hb", "canonical_path": "xbrain"}).status_code == 200
    assert client.delete("/api/v1/admin/aliases/hb").status_code == 200
    assert client.get("/api/v1/admin/node-merges").status_code == 200
    assert client.post("/api/v1/admin/node-merges/discover", json={}).status_code == 200
    assert client.post("/api/v1/admin/node-merges/p1/resolve", json={"action": "approve"}).status_code == 200

    assert client.get("/api/v1/admin/backlog").status_code == 200
    assert client.post("/api/v1/admin/backlog", json={"title": "Later"}).status_code == 200
    assert client.post("/api/v1/admin/backlog/b1/activate").status_code == 200
    assert client.post("/api/v1/admin/backlog/b1/archive").status_code == 200
    assert client.delete("/api/v1/admin/backlog/b1").status_code == 200

    assert client.get("/api/v1/admin/events").status_code == 200
    assert client.post("/api/v1/admin/events/rollup", json={"days": 7}).status_code == 200


@pytest.mark.asyncio
async def test_kb_get_includes_backlog_items():
    from xbrain.search_service import SearchService

    db = MagicMock()
    db.fetchone = AsyncMock(return_value=None)
    db.fetchall = AsyncMock(return_value=[])
    backlog_svc = MagicMock()
    backlog_svc.list_items = AsyncMock(
        return_value=[{"id": "b1", "title": "Deferred task", "entity_path": "xbrain/ops", "status": "deferred"}]
    )

    svc = SearchService(
        db=db,
        embedder=MagicMock(),
        reranker=MagicMock(),
        mem_service=MagicMock(),
        short_term_service=None,
        doc_service=None,
        backlog_service=backlog_svc,
    )
    res = await svc.kb_get(entity_path="xbrain/ops")
    assert len(res["backlog_items"]) == 1
    assert res["backlog_items"][0]["id"] == "b1"
    backlog_svc.list_items.assert_awaited_once_with(status="deferred", scope="xbrain/ops", limit=30)


@pytest.mark.asyncio
async def test_list_memories_query_ilike_fallback():
    from xbrain.mem_service import MemService

    db = MagicMock()
    db.fetchall = AsyncMock(
        return_value=[
            {
                "id": "m1",
                "memory": "PostgreSQL vector literal fix",
                "vec_score": None,
                "payload": {"kind": "cases", "entity_path": "xbrain/ops", "tags": ["db"]},
            }
        ]
    )
    settings = MagicMock()
    settings.mem0_user_id = "default"
    svc = MemService(db=db, settings=settings, truth_service=MagicMock(), enable_mem0=False)

    fake_mem0 = MagicMock()
    fake_mem0.embedding_model.embed.side_effect = RuntimeError("ollama timeout")
    svc._get_mem0 = MagicMock(return_value=fake_mem0)

    res = await svc.list_memories(query="PostgreSQL")
    assert res["total"] == 1
    assert res["memories"][0]["id"] == "m1"

    # Also verify embedding success passes a pgvector string literal "[...]"
    fake_mem0.embedding_model.embed.side_effect = None
    fake_mem0.embedding_model.embed.return_value = [0.1, 0.2]
    await svc.list_memories(query="PostgreSQL")
    last_params = db.fetchall.call_args.args[1]
    assert any(isinstance(p, str) and p.startswith("[0.10000000") for p in last_params)


@pytest.mark.asyncio
async def test_list_memories_by_id():
    from xbrain.mem_service import MemService

    db = MagicMock()
    db.fetchone = AsyncMock(return_value={"cnt": 1})
    db.fetchall = AsyncMock(
        return_value=[
            {
                "id": "mem-uuid-123",
                "memory": "Exact located memory",
                "vec_score": None,
                "payload": {"kind": "cases", "entity_path": "xbrain/ops", "tags": []},
            }
        ]
    )
    settings = MagicMock()
    settings.mem0_user_id = "default"
    svc = MemService(db=db, settings=settings, truth_service=MagicMock(), enable_mem0=False)
    svc._get_mem0 = MagicMock(return_value=MagicMock())

    res = await svc.list_memories(memory_id="mem-uuid-123")
    assert res["total"] == 1
    assert res["memories"][0]["id"] == "mem-uuid-123"
    assert "mem-uuid-123" in db.fetchall.call_args.args[1]


@pytest.mark.asyncio
async def test_node_merge_move_rename_and_delete_subtree():
    # 1. move_item for document & memory
    db_move = MagicMock()
    db_move.fetchone = AsyncMock(side_effect=[
        None,  # resolve_entity_path alias lookup
        {"id": "d1"},  # UPDATE documents
        None,  # resolve_entity_path alias lookup
        {"id": "m1"},  # UPDATE mem0
    ])
    svc_move = NodeMergeService(db_move)
    res_doc = await svc_move.move_item("document", "d1", "xbrain/ops")
    assert res_doc["status"] == "moved" and res_doc["entity_path"] == "xbrain/ops"
    res_mem = await svc_move.move_item("memory", "m1", "home/network")
    assert res_mem["status"] == "moved" and res_mem["entity_path"] == "home/network"

    with pytest.raises(ValueError, match="Unsupported item_type"):
        await svc_move.move_item("unknown", "x1", "xbrain")

    # 2. rename_subtree
    executed_rename: list[str] = []
    conn_r = MagicMock()
    conn_r.transaction = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock()))

    async def exec_rename(sql, params=()):
        executed_rename.append(sql)
        cur = MagicMock()
        cur.fetchall = AsyncMock(return_value=[])
        cur.fetchone = AsyncMock(return_value=None)
        return cur

    conn_r.execute = AsyncMock(side_effect=exec_rename)
    db_rename = MagicMock()
    db_rename.connection = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(return_value=conn_r), __aexit__=AsyncMock()))
    svc_rename = NodeMergeService(db_rename)
    res_ren = await svc_rename.rename_subtree("old/node", "new/node", record_alias=True)
    assert res_ren["status"] == "renamed"
    assert any("UPDATE backlog_items" in s for s in executed_rename)
    assert any("INSERT INTO entity_aliases" in s for s in executed_rename)

    with pytest.raises(ValueError, match="Cannot rename 'inbox'"):
        await svc_rename.rename_subtree("inbox", "xbrain")

    # 3. delete_subtree dissolve & purge
    executed_del: list[str] = []
    conn_d = MagicMock()
    conn_d.transaction = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock()))

    async def exec_del(sql, params=()):
        executed_del.append(sql)
        cur = MagicMock()
        cur.fetchall = AsyncMock(return_value=[])
        cur.fetchone = AsyncMock(return_value=None)
        return cur

    conn_d.execute = AsyncMock(side_effect=exec_del)
    db_del = MagicMock()
    db_del.connection = MagicMock(return_value=MagicMock(__aenter__=AsyncMock(return_value=conn_d), __aexit__=AsyncMock()))
    svc_del = NodeMergeService(db_del)
    res_dis = await svc_del.delete_subtree("temp/node", mode="dissolve")
    assert res_dis["status"] == "dissolved"
    assert any("UPDATE documents SET entity_path = 'inbox'" in s for s in executed_del)

    executed_del.clear()
    res_prg = await svc_del.delete_subtree("temp/node", mode="purge")
    assert res_prg["status"] == "purged"
    assert any("DELETE FROM documents" in s for s in executed_del)
    assert any("DELETE FROM backlog_items" in s for s in executed_del)


def test_admin_scope_move_rename_delete_routes():
    from xbrain.admin_routes import create_admin_router
    from fastapi import FastAPI

    node_merge_mock = MagicMock()
    node_merge_mock.move_item = AsyncMock(return_value={"status": "moved", "item_type": "memory", "item_id": "m1", "entity_path": "xbrain/ops"})
    node_merge_mock.rename_subtree = AsyncMock(return_value={"status": "renamed", "source_path": "a", "target_path": "b", "record_alias": True})
    node_merge_mock.delete_subtree = AsyncMock(return_value={"status": "dissolved", "entity_path": "a", "target_path": "inbox"})

    def get_rt(name: str):
        if name == "node_merge":
            return node_merge_mock
        cfg = MagicMock()
        cfg.admin_api_token = ""
        return cfg

    app = FastAPI()
    app.include_router(create_admin_router(get_rt))
    client = TestClient(app)

    r1 = client.post("/api/v1/admin/items/move", json={"item_type": "memory", "item_id": "m1", "target_entity_path": "xbrain/ops"})
    assert r1.status_code == 200 and r1.json()["entity_path"] == "xbrain/ops"

    r2 = client.post("/api/v1/admin/scope/rename", json={"source_path": "a", "target_path": "b", "record_alias": True})
    assert r2.status_code == 200 and r2.json()["status"] == "renamed"

    r3 = client.post("/api/v1/admin/scope/delete", json={"entity_path": "a", "mode": "dissolve"})
    assert r3.status_code == 200 and r3.json()["status"] == "dissolved"

    node_merge_mock.plan_tidy = AsyncMock(return_value={"subtree_merges": [], "item_moves": [], "total_actions": 0})
    node_merge_mock.apply_tidy = AsyncMock(return_value={"renamed": 1, "moved": 2, "errors": []})

    r4 = client.post("/api/v1/admin/scope/tidy-plan")
    assert r4.status_code == 200 and r4.json()["total_actions"] == 0

    r5 = client.post("/api/v1/admin/scope/tidy-apply", json={
        "subtree_merges": [{"source_path": "backend", "target_path": "dev/backend"}],
        "item_moves": [{"item_type": "memory", "item_id": "m1", "target_path": "dev/backend"}],
    })
    assert r5.status_code == 200 and r5.json()["renamed"] == 1 and r5.json()["moved"] == 2


@pytest.mark.asyncio
async def test_node_merge_plan_and_apply_tidy():
    db = MagicMock()
    db.fetchall = AsyncMock(side_effect=[
        [],  # truth_facts counts
        [],  # documents counts
        [],  # short_term_memories counts
        [
            {"ep": "backend", "cnt": 3},
            {"ep": "home.haos.sensors", "cnt": 1},
            {"ep": "alpha", "cnt": 10},
            {"ep": "alpha-ui", "cnt": 2},
        ],  # xbrain_mem0 counts
        [],  # list_aliases
        [],  # inbox documents
        [],  # inbox backlog
        [],  # inbox sessions
        [{"id": "m-in-1", "content": "router dns fix", "tags": ["openwrt"]}],  # inbox memories
    ])
    svc = NodeMergeService(db)
    plan = await svc.plan_tidy()
    src_map = {m["source_path"]: m["target_path"] for m in plan["subtree_merges"]}
    assert src_map["backend"] == "dev/backend"
    assert src_map["home.haos.sensors"] == "home/iot" or src_map["home.haos.sensors"] == "home/haos/sensors"
    assert src_map["alpha-ui"] == "alpha/ui"
    assert len(plan["item_moves"]) == 1
    assert plan["item_moves"][0]["target_path"] == "home/network"

    svc.rename_subtree = AsyncMock(return_value={"status": "renamed"})
    svc.move_item = AsyncMock(side_effect=[{"status": "moved"}, ValueError("dup")])
    res = await svc.apply_tidy(
        subtree_merges=[{"source_path": "backend", "target_path": "dev/backend"}],
        item_moves=[
            {"item_type": "memory", "item_id": "m1", "target_path": "home/network"},
            {"item_type": "truth", "item_id": "t1", "target_path": "home/network"},
        ],
    )
    assert res["renamed"] == 1 and res["moved"] == 1 and len(res["errors"]) == 1


@pytest.mark.asyncio
async def test_node_merge_plan_tidy_llm_fallback():
    db = MagicMock()
    db.fetchall = AsyncMock(side_effect=[
        [],  # truth_facts counts
        [],  # documents counts
        [],  # short_term_memories counts
        [{"ep": "xbrain", "cnt": 10}],  # xbrain_mem0 counts
        [],  # list_aliases
        [],  # inbox documents
        [],  # inbox backlog
        [],  # inbox sessions
        [{"id": "m-zh-1", "content": "修复了知识树右侧详情为空的查询逻辑", "tags": []}],  # unmatched Chinese inbox memory
    ])
    llm_router = MagicMock()
    llm_router.chat_completions = AsyncMock(return_value={
        "choices": [{"message": {"content": '{"moves": [{"id": "m-zh-1", "target_path": "xbrain/macos"}]}'}}]
    })
    svc = NodeMergeService(db, llm_router=llm_router)
    plan = await svc.plan_tidy()
    assert len(plan["item_moves"]) == 1
    assert plan["item_moves"][0]["target_path"] == "xbrain/macos"
    assert plan["item_moves"][0]["reason"] == "llm"
    assert llm_router.chat_completions.call_args.kwargs["task_type"] == "bulk_ingest"


@pytest.mark.asyncio
async def test_kb_get_inbox_matches_empty_entity_path():
    db = MagicMock()
    db.fetchone = AsyncMock(return_value=None)
    executed_sqls: list[str] = []

    async def fake_fetchall(sql, params=()):
        executed_sqls.append(sql)
        return []

    db.fetchall = AsyncMock(side_effect=fake_fetchall)
    mem_svc = MagicMock()
    mem_svc.owner_id = "default"
    svc = SearchService(db=db, embedder=MagicMock(), reranker=MagicMock(), mem_service=mem_svc, policy_config=PolicyConfig.default())
    await svc.kb_get(entity_path="inbox")
    doc_sql = next(s for s in executed_sqls if "FROM documents" in s)
    mem_sql = next(s for s in executed_sqls if "FROM xbrain_mem0" in s)
    assert "COALESCE(NULLIF(entity_path, ''), 'inbox')" in doc_sql
    assert "COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox')" in mem_sql


@pytest.mark.asyncio
async def test_kb_get_memories_pagination():
    db = MagicMock()
    db.fetchone = AsyncMock(side_effect=[
        None,  # resolve_entity_path alias
        {"cnt": 75},  # mem0 count
    ])
    mem_params_seen: list[tuple] = []

    async def fake_fetchall(sql, params=()):
        if "FROM xbrain_mem0" in sql:
            mem_params_seen.append(params)
            return [{"id": "m41", "content": "item 41", "kind": "cases", "entity_path": "home/network", "payload": {}}]
        return []

    db.fetchall = AsyncMock(side_effect=fake_fetchall)
    mem_svc = MagicMock()
    mem_svc.owner_id = "default"
    svc = SearchService(db=db, embedder=MagicMock(), reranker=MagicMock(), mem_service=mem_svc, policy_config=PolicyConfig.default())
    res = await svc.kb_get(entity_path="home/network", memories_limit=20, memories_offset=40)
    assert res["memories_total"] == 75
    assert res["memories_has_more"] is True
    assert mem_params_seen[0][-2:] == (20, 40)
