from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.config import Settings
from xbrain.policy import PolicyConfig, WorkspacePolicy, WorkspaceRule
from xbrain.search_service import SearchService
from xbrain.server import create_app
from xbrain.short_term_service import MAX_TTL_HOURS, MIN_TTL_HOURS, ShortTermMemoryService, validate_scope_key


def _make_stm_service(
    *,
    policy_config: PolicyConfig | None = None,
    mem_service: MagicMock | None = None,
) -> tuple[ShortTermMemoryService, MagicMock, MagicMock]:
    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(return_value=None)
    mock_db.fetchall = AsyncMock(return_value=[])
    mock_embedder = MagicMock()
    mock_embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])
    svc = ShortTermMemoryService(
        db=mock_db,
        embedder=mock_embedder,
        mem_service=mem_service,
        policy_config=policy_config or PolicyConfig.default(),
        owner="owner",
    )
    return svc, mock_db, mock_embedder


def test_validate_scope_key() -> None:
    assert validate_scope_key(" home:dishwasher ") == "home:dishwasher"
    assert validate_scope_key(" xbrain/macos-evolution ") == "xbrain/macos-evolution"
    for bad in ("", "   ", "has space", "/leading", "trailing/", "a//b", "a\\b", "../etc", "x" * 201):
        with pytest.raises(ValueError):
            validate_scope_key(bad)


async def test_save_domain_agnostic_and_secret_scrubbing() -> None:
    svc, mock_db, _ = _make_stm_service()
    now = datetime.now(timezone.utc)
    saved_row = {
        "id": "11111111-1111-1111-1111-111111111111",
        "scope_key": "home:baby-care",
        "title": "小女儿发烧护理",
        "summary": "体温降至 37.2 度",
        "anchors": ["体重 5.2kg", "token [REDACTED]"],
        "next_actions": ["明早复测体温"],
        "tags": ["home", "family"],
        "visibility": "family",
        "owner": "owner",
        "source_agent": "gemini_app",
        "source_host": "",
        "source_session": "s-1",
        "source_refs": [
            {
                "agent": "gemini_app",
                "host": "",
                "session_id": "s-1",
                "locator": "",
                "saved_at": now.isoformat(),
            }
        ],
        "status": "active",
        "ttl_hours": 72,
        "expires_at": now,
        "created_at": now,
        "updated_at": now,
    }
    mock_db.fetchone = AsyncMock(side_effect=[None, saved_row])

    saved = await svc.save(
        scope_key="home:baby-care",
        title="小女儿发烧护理",
        summary="体温降至 37.2 度 Bearer secret_token_1234567890",
        anchors=["体重 5.2kg", "token sk-abcdef1234567890", "体重 5.2kg"],
        next_actions=["明早复测体温"],
        tags=["Home", "Family"],
        visibility="family",
        ttl_hours=72,
        source_agent="gemini_app",
        source_session="s-1",
    )

    assert saved["visibility"] == "family"
    assert saved["tags"] == ["home", "family"]
    assert "work" not in saved["tags"]
    params = mock_db.fetchone.call_args.args[1]
    assert "[REDACTED]" in params[2]
    assert params[5] == ["home", "family"]
    assert params[6] == "family"


async def test_save_enforces_work_policy_and_ttl_clamping() -> None:
    policy = PolicyConfig(
        workspace_policy=WorkspacePolicy(
            rules=[
                WorkspaceRule(
                    name="corp",
                    path_prefixes=["/work/corp"],
                    force_tags=["work"],
                    force_visibility="private",
                )
            ]
        )
    )
    svc, mock_db, _ = _make_stm_service(policy_config=policy)
    now = datetime.now(timezone.utc)
    saved_row = {
        "id": "22222222-2222-2222-2222-222222222222",
        "scope_key": "project:soc",
        "title": "SOC",
        "summary": "progress",
        "anchors": [],
        "next_actions": [],
        "tags": ["tech", "work"],
        "visibility": "private",
        "owner": "owner",
        "source_agent": "claude",
        "source_host": "",
        "source_session": "",
        "source_refs": [],
        "status": "active",
        "ttl_hours": MAX_TTL_HOURS,
        "expires_at": now,
        "created_at": now,
        "updated_at": now,
    }
    mock_db.fetchone = AsyncMock(side_effect=[None, saved_row, None, saved_row])

    await svc.save(
        scope_key="project:soc",
        title="SOC",
        summary="progress",
        tags=["tech"],
        visibility="family",
        ttl_hours=9999,
        cwd="/work/corp/repo",
    )
    params = mock_db.fetchone.call_args.args[1]
    assert params[5] == ["tech", "work"]
    assert params[6] == "private"
    assert params[12] == MAX_TTL_HOURS

    await svc.save(
        scope_key="work:incident",
        title="Incident",
        summary="triaging",
        visibility="family",
        ttl_hours=0,
    )
    params2 = mock_db.fetchone.call_args.args[1]
    assert "work" in params2[5]
    assert params2[6] == "private"
    assert params2[12] == MIN_TTL_HOURS


async def test_save_merges_cross_agent_source_refs_and_caps_history() -> None:
    import json

    svc, mock_db, _ = _make_stm_service()
    now = datetime.now(timezone.utc)
    stored_refs: list[dict[str, str]] = []

    async def fake_fetchone(sql: str, params: tuple = ()) -> dict | None:
        if sql.strip().startswith("SELECT source_refs"):
            return {"source_refs": list(stored_refs)} if stored_refs else None
        refs_json = params[11]
        stored_refs.clear()
        stored_refs.extend(json.loads(refs_json))
        return {
            "id": "33333333-3333-3333-3333-333333333333",
            "scope_key": params[0],
            "title": params[1],
            "summary": params[2],
            "anchors": params[3],
            "next_actions": params[4],
            "tags": params[5],
            "visibility": params[6],
            "owner": params[7],
            "source_agent": params[8],
            "source_host": params[9],
            "source_session": params[10],
            "source_refs": list(stored_refs),
            "status": "active",
            "ttl_hours": params[12],
            "expires_at": now,
            "created_at": now,
            "updated_at": now,
        }

    mock_db.fetchone = AsyncMock(side_effect=fake_fetchone)

    await svc.save(
        scope_key="project:xbrain",
        title="xBrain",
        summary="step 1",
        source_agent="antigravity",
        source_host="macbook",
        source_session="ag-1",
        source_locator="/Users/me/.gemini/antigravity/brain/ag-1/transcript.jsonl?token=sk-secret1234567890",
    )
    r2 = await svc.save(
        scope_key="project:xbrain",
        title="xBrain",
        summary="step 2",
        source_agent="claude",
        source_host="macbook",
        source_session="cl-1",
        source_locator="/Users/me/.claude/projects/xbrain/cl-1.jsonl",
    )
    assert [r["agent"] for r in r2["source_refs"]] == ["antigravity", "claude"]
    assert "[REDACTED]" in r2["source_refs"][0]["locator"]

    # Re-saving from antigravity without locator preserves its old locator and moves it to end
    r3 = await svc.save(
        scope_key="project:xbrain",
        title="xBrain",
        summary="step 3",
        source_agent="antigravity",
        source_host="macbook",
        source_session="ag-1",
    )
    assert [r["session_id"] for r in r3["source_refs"]] == ["cl-1", "ag-1"]
    assert r3["source_refs"][1]["locator"] != ""

    # Cap at 10 entries
    for idx in range(12):
        res_cap = await svc.save(
            scope_key="project:xbrain",
            title="xBrain",
            summary=f"step {idx}",
            source_agent="claude",
            source_host="macbook",
            source_session=f"extra-{idx}",
        )
    assert len(res_cap["source_refs"]) == 10
    assert res_cap["source_refs"][-1]["session_id"] == "extra-11"


async def test_get_and_search_active_filtering() -> None:
    svc, mock_db, _ = _make_stm_service()
    now = datetime.now(timezone.utc)
    mock_db.fetchall = AsyncMock(
        return_value=[
            {
                "id": "id-1",
                "scope_key": "life:trip-japan",
                "title": "日本行程",
                "summary": "酒店已订好",
                "anchors": ["预算 20000"],
                "next_actions": ["办签证"],
                "tags": ["life", "family"],
                "visibility": "family",
                "source_agent": "gemini_app",
                "source_session": "s2",
                "status": "active",
                "ttl_hours": 72,
                "expires_at": now,
                "updated_at": now,
                "vec_score": 0.65,
                "trgm_score": 0.10,
                "fts_hit": 1,
            },
            {
                "id": "id-2",
                "scope_key": "life:unrelated",
                "title": "Other",
                "summary": "low score",
                "anchors": [],
                "next_actions": [],
                "tags": ["life"],
                "visibility": "private",
                "source_agent": "claude",
                "source_session": "s3",
                "status": "active",
                "ttl_hours": 72,
                "expires_at": now,
                "updated_at": now,
                "vec_score": 0.10,
                "trgm_score": 0.05,
                "fts_hit": 0,
            },
        ]
    )

    hits = await svc.search_active(
        query="日本签证",
        q_vec=[0.1] * 1024,
        ts_expr="to_tsquery('simple', %s)",
        fts_param="日本 | 签证",
        visibility_scope="family",
    )
    assert len(hits) == 1
    assert hits[0]["scope_key"] == "life:trip-japan"
    assert hits[0]["kind"] == "short_term"
    assert hits[0]["score"] == 1.0


async def test_close_promote_and_gc() -> None:
    mock_mem = MagicMock()
    mock_mem.add_memory = AsyncMock(return_value={"results": [{"id": "m1"}]})
    mock_mem.check_and_queue_truth_conflicts = AsyncMock(return_value=[{"id": "r1", "target_key": "home.appliance"}])
    svc, mock_db, _ = _make_stm_service(mem_service=mock_mem)
    now = datetime.now(timezone.utc)
    existing_row = {
        "id": "id-1",
        "scope_key": "home:dishwasher",
        "title": "洗碗机选型",
        "summary": "最终选定西门子 14 套",
        "anchors": ["橱柜高度 775mm"],
        "next_actions": [],
        "tags": ["home", "family"],
        "visibility": "family",
        "owner": "owner",
        "source_agent": "gemini_app",
        "source_host": "",
        "source_session": "s-9",
        "status": "active",
        "ttl_hours": 72,
        "expires_at": now,
        "created_at": now,
        "updated_at": now,
    }
    mock_db.fetchone = AsyncMock(
        side_effect=[
            existing_row,
            {**existing_row, "status": "completed"},
            existing_row,
            {**existing_row, "status": "promoted"},
            None,
        ]
    )

    res_plain = await svc.close("home:dishwasher", promote_to_memory=False)
    assert res_plain["item"]["status"] == "completed"
    mock_mem.add_memory.assert_not_awaited()

    res_promo = await svc.close("home:dishwasher", promote_to_memory=True)
    assert res_promo["item"]["status"] == "promoted"
    assert res_promo["promoted"] is True
    assert len(res_promo["queued_truth_reviews"]) == 1
    mock_mem.add_memory.assert_awaited_once()
    mock_mem.check_and_queue_truth_conflicts.assert_awaited_once()

    with pytest.raises(KeyError):
        await svc.close("home:missing")

    mock_db.fetchall = AsyncMock(side_effect=[[{"id": "e1"}, {"id": "e2"}], [{"id": "d1"}]])
    gc_res = await svc.run_gc()
    assert gc_res == {"expired_count": 2, "deleted_count": 1}


async def test_search_service_integrates_short_term_memories() -> None:
    mock_db = MagicMock()
    mock_db.fetchall = AsyncMock(return_value=[])
    mock_db.fetchone = AsyncMock(return_value={"cnt": 0})
    mock_embedder = MagicMock()
    mock_embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)
    mock_reranker = MagicMock()
    mock_reranker.mode = "off"
    mock_mem = MagicMock()
    mock_mem.search_memories = AsyncMock(return_value=[])
    mock_stm = MagicMock()
    mock_stm.search_active = AsyncMock(
        return_value=[{"scope_key": "life:trip", "title": "Trip", "summary": "ok", "kind": "short_term"}]
    )

    search = SearchService(mock_db, mock_embedder, mock_reranker, mock_mem, short_term_service=mock_stm)
    res = await search.kb_search("trip", top_k=5)
    assert res["short_term_memories"][0]["scope_key"] == "life:trip"
    mock_stm.search_active.assert_awaited_once()


def test_admin_short_term_endpoints(tmp_path: Path) -> None:
    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(tmp_path / "policy.yaml"),
        admin_api_token="",
    )
    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(return_value={"ok": 1, "cnt": 1, "total": 0.0})
    mock_db.fetchall = AsyncMock(return_value=[])
    mock_mem = MagicMock()
    mock_mem.policy_config = PolicyConfig.default()
    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(return_value=[{"scope_key": "home:trip", "status": "active"}])
    mock_stm.save = AsyncMock(return_value={"scope_key": "home:trip", "status": "active"})
    mock_stm.close = AsyncMock(return_value={"item": {"scope_key": "home:trip", "status": "promoted"}, "promoted": True})
    mock_stm.extend_ttl = AsyncMock(return_value={"scope_key": "home:trip", "ttl_hours": 120})
    mock_stm.delete = AsyncMock(side_effect=[True, False])
    mock_stm.run_gc = AsyncMock(return_value={"expired_count": 1, "deleted_count": 0})

    app = create_app(
        settings=cfg,
        override_deps={
            "db": mock_db,
            "mem": mock_mem,
            "short_term": mock_stm,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    assert client.get("/api/v1/admin/overview").json()["counts"]["active_short_term_memories"] == 1
    assert client.get("/api/v1/admin/short-term").json()["short_term_memories"][0]["scope_key"] == "home:trip"
    assert (
        client.put(
            "/api/v1/admin/short-term/home:trip",
            json={"title": "Trip", "summary": "Planning", "tags": ["home", "family"], "visibility": "family"},
        ).status_code
        == 200
    )
    assert client.put("/api/v1/admin/short-term/..bad", json={"title": "x", "summary": "y"}).status_code == 400
    assert client.post("/api/v1/admin/short-term/home:trip/close", json={"promote_to_memory": True}).status_code == 200
    assert client.post("/api/v1/admin/short-term/home:trip/extend", json={"ttl_hours": 120}).status_code == 200
    assert client.delete("/api/v1/admin/short-term/home:trip").status_code == 200
    assert client.delete("/api/v1/admin/short-term/home:missing").status_code == 404
    assert client.post("/api/v1/admin/short-term/gc").json() == {"expired_count": 1, "deleted_count": 0}

    pol_resp = client.put("/api/v1/admin/policy", json=PolicyConfig.default().to_dict())
    assert pol_resp.status_code == 200
    assert mock_stm.policy_config is not None


async def test_run_gc_settles_substantive_expired_records_to_mem0() -> None:
    import json

    mock_db = MagicMock()
    mock_embedder = MagicMock()
    mock_embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])
    mock_mem = MagicMock()
    mock_mem.add_memory = AsyncMock(return_value={"results": [{"id": "m-gc-1"}]})

    mock_router = MagicMock()
    mock_router.chat_completions = AsyncMock(
        side_effect=[
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "worth_promoting": True,
                                    "takeaways": [
                                        "macOS QuickBar must use nonactivatingPanel without NSApp.activate to avoid stealing focus."
                                    ],
                                }
                            )
                        }
                    }
                ]
            },
            RuntimeError("LLM temporarily unavailable"),
        ]
    )

    svc = ShortTermMemoryService(
        db=mock_db,
        embedder=mock_embedder,
        mem_service=mock_mem,
        policy_config=PolicyConfig.default(),
        owner="default",
        llm_router=mock_router,
        gc_settlement_enabled=True,
        gc_settlement_min_chars=150,
        gc_settlement_max_per_run=5,
    )

    long_summary = (
        "Investigated macOS NSPanel focus behavior in QuickBar. Confirmed that calling NSApp.activate "
        "brings background Console windows forward, whereas nonactivatingPanel with orderFrontRegardless "
        "and makeKey accepts keyboard input without disturbing active IDE windows."
    )
    candidates = [
        {
            "id": "e1",
            "scope_key": "project.xbrain.quickbar",
            "title": "QuickBar Focus Investigation",
            "summary": long_summary,
            "anchors": ["QuickBarPanel.swift"],
            "next_actions": [],
            "tags": ["xbrain", "macos"],
            "visibility": "private",
        },
        {
            "id": "e2",
            "scope_key": "temp.short",
            "title": "Short note",
            "summary": "Too short to distill",
            "anchors": [],
            "next_actions": [],
            "tags": ["temp"],
            "visibility": "private",
        },
        {
            "id": "e3",
            "scope_key": "project.xbrain.err",
            "title": "Another substantive item",
            "summary": long_summary,
            "anchors": [],
            "next_actions": [],
            "tags": ["xbrain"],
            "visibility": "private",
        },
    ]

    mock_db.fetchall = AsyncMock(
        side_effect=[
            candidates,
            [{"id": "e1"}, {"id": "e2"}, {"id": "e3"}],
            [],
        ]
    )

    res = await svc.run_gc()
    assert res == {"expired_count": 3, "deleted_count": 0, "settled_count": 1}
    mock_mem.add_memory.assert_awaited_once_with(
        content="macOS QuickBar must use nonactivatingPanel without NSApp.activate to avoid stealing focus.",
        tags=["xbrain", "macos"],
        visibility="private",
        source="",
        entity_path="project.xbrain.quickbar",
    )


async def test_close_promote_to_memory_passes_entity_path() -> None:
    from xbrain.short_term_service import ShortTermMemoryService

    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(
        side_effect=[
            {
                "id": "stm-1",
                "scope_key": "xbrain/macos-ui-refactor",
                "entity_path": "xbrain",
                "title": "UI Refactor",
                "summary": "Finished Explorer UI polish.",
                "anchors": [],
                "next_actions": [],
                "tags": ["xbrain"],
                "visibility": "private",
                "owner": "default",
                "source_agent": "antigravity",
                "source_host": "MacBook",
                "source_session": "sess-1",
                "source_refs": [],
                "status": "active",
                "ttl_hours": 168,
                "expires_at": None,
                "created_at": "2026-12-17T06:00:00Z",
                "updated_at": "2026-12-17T06:00:00Z",
            },
            {
                "id": "stm-1",
                "scope_key": "xbrain/macos-ui-refactor",
                "title": "UI Refactor",
                "summary": "Finished Explorer UI polish.",
                "anchors": [],
                "next_actions": [],
                "tags": ["xbrain"],
                "visibility": "private",
                "owner": "default",
                "source_agent": "antigravity",
                "source_host": "MacBook",
                "source_session": "sess-1",
                "source_refs": [],
                "status": "promoted",
                "ttl_hours": 168,
                "expires_at": None,
                "created_at": "2026-12-17T06:00:00Z",
                "updated_at": "2026-12-17T06:30:00Z",
            },
        ]
    )
    mock_mem = MagicMock()
    mock_mem.add_memory = AsyncMock(return_value={"results": [{"id": "mem-1"}]})

    svc = ShortTermMemoryService(db=mock_db, embedder=MagicMock(), mem_service=mock_mem)
    res = await svc.close("xbrain/macos-ui-refactor", promote_to_memory=True, check_truth_conflicts=False)
    assert res["item"]["status"] == "promoted"
    mock_mem.add_memory.assert_awaited_once_with(
        content="UI Refactor\nFinished Explorer UI polish.",
        tags=["xbrain"],
        visibility="private",
        source="antigravity",
        entity_path="xbrain",
    )
