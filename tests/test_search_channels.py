"""B-R3 (spec §4.1, §4.2, §6, §10.1): channel selection, unified cosine + thresholds, own-SQL
memory retrieval/listing, and deep-merge policy updates."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from xbrain.config import Settings
from xbrain.embedder import Reranker
from xbrain.mem_service import MemService
from xbrain.policy import PolicyConfig, deep_merge_policy, parse_policy_dict
from xbrain.policy import save_policy_config, load_policy_config
from xbrain.search_service import SearchService, VALID_CHANNELS
from xbrain.short_term_service import ShortTermMemoryService


# ---------------------------------------------------------------- §6 policy deep merge


def test_deep_merge_policy_merges_dicts_recursively_and_replaces_lists() -> None:
    base = {
        "workspace_policy": {"public_git_hosts": ["github.com"], "rules": [{"name": "r1"}]},
        "truth_guard": {"enabled": True, "vec_threshold": 0.58, "max_candidates": 5, "create_proposals": True},
        "search": {"min_cosine": 0.62},
        "future_block": {"a": 1},
    }
    # What an old macOS client sends: only the two blocks it knows, truth_guard missing the new sub-key.
    patch = {"workspace_policy": {"public_git_hosts": ["github.com", "gitee.com"]}, "truth_guard": {"vec_threshold": 0.6}}
    merged = deep_merge_policy(base, patch)
    assert merged["truth_guard"]["vec_threshold"] == 0.6
    assert merged["truth_guard"]["create_proposals"] is True  # nested key preserved
    assert merged["search"] == {"min_cosine": 0.62}  # unknown-to-client block preserved
    assert merged["future_block"] == {"a": 1}
    assert merged["workspace_policy"]["public_git_hosts"] == ["github.com", "gitee.com"]  # list replaced
    assert merged["workspace_policy"]["rules"] == [{"name": "r1"}]


def test_policy_config_round_trips_search_compat_and_unknown_blocks(tmp_path) -> None:
    raw = {
        "workspace_policy": {"public_git_hosts": ["github.com"]},
        "truth_guard": {"enabled": True, "vec_threshold": 0.58, "trgm_threshold": 0.22, "max_candidates": 3},
        "search": {"min_cosine": 0.7, "min_cosine_with_lexical_hit": 0.5, "recency_boost": 0.02, "recency_half_life_days": 20},
        "compat_exceptions": [{"id": "future-exception", "kind": "api_alias", "violates": "unified-score", "expires_after": "B-R6"}],
        "future_block_b5": {"max_chars": 1200},  # a block this version does not know yet must survive a round trip untouched
    }
    cfg = parse_policy_dict(raw)
    assert cfg.search.min_cosine == 0.7 and cfg.search.recency_half_life_days == 20
    assert cfg.compat_exceptions[0]["id"] == "future-exception"
    out = cfg.to_dict()
    assert out["future_block_b5"] == {"max_chars": 1200}
    path = tmp_path / "policy.yaml"
    save_policy_config(path, cfg)
    again = load_policy_config(path)
    assert again.to_dict() == out


# ---------------------------------------------------------------- §4.1 channels


def _dispatch_db(truth_rows=None, vec_doc_rows=None, fts_doc_rows=None, mem_rows=None, pending=0):
    db = MagicMock()
    seen_sql: list[str] = []

    async def fetchall(sql, params=()):
        seen_sql.append(sql)
        if "FROM truth_facts" in sql:
            return truth_rows or []
        if "FROM doc_chunks" in sql and "ts_rank" in sql:
            return fts_doc_rows or []
        if "FROM doc_chunks" in sql:
            return vec_doc_rows or []
        if "FROM xbrain_mem0" in sql:
            return mem_rows or []
        return []

    async def fetchone(sql, params=()):
        seen_sql.append(sql)
        return {"cnt": pending}

    db.fetchall = AsyncMock(side_effect=fetchall)
    db.fetchone = AsyncMock(side_effect=fetchone)
    return db, seen_sql


def _search(db, stm=None, policy=None):
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)
    mem = MagicMock()
    mem.owner_id = "owner"
    mem.policy_config = policy or PolicyConfig.default()
    if stm is None:
        stm = MagicMock()
        stm.search_active = AsyncMock(return_value=[])
    return SearchService(db=db, embedder=embedder, reranker=Reranker(mode="off"), mem_service=mem, short_term_service=stm)


async def test_kb_search_rejects_unknown_channel_instead_of_returning_empty() -> None:
    db, _ = _dispatch_db()
    svc = _search(db)
    with pytest.raises(ValueError, match="unknown channel"):
        await svc.kb_search("q", channels=["truth", "telepathy"])
    assert VALID_CHANNELS == {"truth", "short_term", "doc", "memory"}


async def test_kb_search_truth_only_runs_no_other_channel_sql_and_keeps_response_shape() -> None:
    truth_rows = [
        {"id": "t1", "key": "project.xbrain.deploy", "title": "部署", "content": "服务端口 8765", "tags": ["xbrain"], "visibility": "private",
         "version": 3, "vec_score": 0.9, "trgm_score": 0.1, "updated_at": "2026-12-02T10:00:00+00:00"},
    ]
    db, seen = _dispatch_db(truth_rows=truth_rows, pending=0)
    stm = MagicMock()
    stm.search_active = AsyncMock(return_value=[])
    svc = _search(db, stm=stm)
    res = await svc.kb_search("xBrain 服务端口是多少", channels=["truth"])
    assert set(res) == {"truths", "short_term_memories", "results", "pending_review_count"}
    assert len(res["truths"]) == 1 and res["results"] == [] and res["short_term_memories"] == []
    assert res["truths"][0]["score"] == pytest.approx(0.9)
    assert "rrf_score" not in res["truths"][0]  # D5: alias removed
    assert res["truths"][0]["updated_at"] == "2026-12-02T10:00:00+00:00"
    stm.search_active.assert_not_awaited()
    assert not any("doc_chunks" in s or "xbrain_mem0" in s or "short_term_memories" in s for s in seen)


# ---------------------------------------------------------------- §4.2 thresholds + unified score


async def test_truth_channel_uses_its_calibrated_gate() -> None:
    # B-R6 calibration: truths separate cleanly at 0.70 (intended top1 0.76 vs unrelated 0.66-0.68)
    policy = parse_policy_dict({"search": {"min_cosine": 0.62, "min_cosine_by_lexical_hit": 0.45, "min_cosine_by_channel": {"truth": 0.70}}})
    assert policy.search.for_channel("truth") == 0.70 and policy.search.for_channel("doc") == 0.62
    assert policy.to_dict()["search"]["min_cosine_by_channel"] == {"truth": 0.70}
    truth_rows = [
        {"id": "t-mid", "key": "home.net", "title": "n", "content": "c", "tags": [], "visibility": "private", "version": 1, "vec_score": 0.66, "trgm_score": 0.0, "updated_at": None},
        {"id": "t-hi", "key": "project.x", "title": "x", "content": "y", "tags": [], "visibility": "private", "version": 1, "vec_score": 0.75, "trgm_score": 0.0, "updated_at": None},
    ]
    db, _ = _dispatch_db(truth_rows=truth_rows)
    svc = _search(db, policy=policy)
    res = await svc.kb_search("q", channels=["truth"])
    assert [t["key"] for t in res["truths"]] == ["project.x"]  # 0.66 passes the global 0.62 but not the truth gate 0.70


async def test_kb_search_applies_cosine_thresholds_with_lexical_hit_pass() -> None:
    truth_rows = [
        {"id": "t-low", "key": "home.net", "title": "全屋网络拓扑", "content": "光猫 路由器 交换机", "tags": ["home"], "visibility": "family",
         "version": 1, "vec_score": 0.59, "trgm_score": 0.05, "updated_at": None},  # below 0.62, no lexical hit -> dropped
        {"id": "t-lex", "key": "home.nas", "title": "NAS", "content": "端口 8765 的服务", "tags": ["home"], "visibility": "family",
         "version": 1, "vec_score": 0.5, "trgm_score": 0.4, "updated_at": None},  # lexical hit -> kept at 0.5
        {"id": "t-hi", "key": "project.x", "title": "x", "content": "服务端口", "tags": ["x"], "visibility": "private",
         "version": 1, "vec_score": 0.8, "trgm_score": 0.0, "updated_at": None},  # cosine pass
    ]
    db, _ = _dispatch_db(truth_rows=truth_rows)
    svc = _search(db)
    res = await svc.kb_search("服务端口", channels=["truth"])
    keys = [t["key"] for t in res["truths"]]
    assert keys == ["project.x", "home.nas"]  # ordered by score, low one dropped


async def test_kb_search_memory_and_docs_compete_on_one_scale_without_6_2_quota() -> None:
    docs = [
        {"id": "d1", "content": "端口文档", "heading_path": "H", "title": "T", "source_path": "p.md", "media_asset_id": None, "tags": [], "visibility": "private",
         "vec_score": 0.3, "doc_updated_at": "2026-12-01T00:00:00+00:00", "trgm_score": 0.0},
    ]
    mems = [
        {"id": f"m{i}", "memory": f"经验 {i}", "vec_score": 0.9 - i * 0.01, "lex": 0.0,
         "payload": {"tags": [], "visibility": "private", "source": "s", "created_at": "2026-12-02T00:00:00+00:00", "updated_at": "2026-12-02T00:00:00+00:00"}}
        for i in range(8)
    ]
    db, seen = _dispatch_db(vec_doc_rows=docs, fts_doc_rows=[], mem_rows=mems)
    svc = _search(db)
    res = await svc.kb_search("经验", channels=["doc", "memory"], top_k=8)
    kinds = [r["kind"] for r in res["results"]]
    assert kinds.count("memory") == 8 and kinds.count("doc_chunk") == 0  # old code capped memories at 2; d1 (0.3) is below the gate
    assert "d1" not in [r["id"] for r in res["results"]]
    mem_item = next(r for r in res["results"] if r["kind"] == "memory")
    assert mem_item["created_at"] == "2026-12-02T00:00:00+00:00" and mem_item["updated_at"] == "2026-12-02T00:00:00+00:00"
    assert "rrf_score" not in mem_item  # D5
    mem_sql = next(s for s in seen if "xbrain_mem0" in s)
    assert "archived" in mem_sql and "payload->>'user_id' = %s" in mem_sql


async def test_kb_search_recency_boost_breaks_ties_toward_newer_items() -> None:
    docs_new = [
        {"id": "d-new", "content": "新文档", "heading_path": "H", "title": "T", "source_path": "n.md", "media_asset_id": None, "tags": [], "visibility": "private",
         "vec_score": 0.70, "doc_updated_at": "2026-12-02T00:00:00+00:00", "trgm_score": 0.0},
    ]
    docs_old = [
        {"id": "d-old", "content": "旧文档", "heading_path": "H", "title": "T", "source_path": "o.md", "media_asset_id": None, "tags": [], "visibility": "private",
         "vec_score": 0.705, "doc_updated_at": "2026-06-01T00:00:00+00:00", "trgm_score": 0.0},
    ]
    # both come through the two doc lists (vec list); fuse dedups by id
    db, _ = _dispatch_db(vec_doc_rows=docs_new + docs_old, fts_doc_rows=[])
    svc = _search(db)
    res = await svc.kb_search("文档", channels=["doc"], top_k=2)
    ids = [r["id"] for r in res["results"]]
    assert set(ids) == {"d-new", "d-old"}
    # 0.03 * 0.5^(0/30) = +0.03 beats a 0.005 raw-cosine lead of the old doc
    assert ids[0] == "d-new"


# ---------------------------------------------------------------- L0 search alignment


async def test_short_term_search_active_honours_cosine_threshold_with_lexical_pass() -> None:
    db = MagicMock()
    db.fetchall = AsyncMock(return_value=[
        {"id": "s-low", "scope_key": "project.low", "title": "低分", "summary": "无关", "anchors": [], "next_actions": [], "tags": [], "visibility": "private",
         "source_agent": "claude", "source_session": "s", "source_refs": [], "status": "active", "ttl_hours": 72, "expires_at": None,
         "updated_at": "2026-12-02T00:00:00+00:00", "vec_score": 0.5, "trgm_score": 0.1, "fts_hit": 0},
        {"id": "s-lex", "scope_key": "project.lex", "title": "端口", "summary": "x", "anchors": [], "next_actions": [], "tags": [], "visibility": "private",
         "source_agent": "claude", "source_session": "s", "source_refs": [], "status": "active", "ttl_hours": 72, "expires_at": None,
         "updated_at": "2026-12-02T00:00:00+00:00", "vec_score": 0.5, "trgm_score": 0.1, "fts_hit": 1},
    ])
    svc = ShortTermMemoryService(db=db, embedder=MagicMock(), mem_service=MagicMock(), policy_config=PolicyConfig.default(), owner="owner")
    out = await svc.search_active("端口", [0.1] * 1024, "plainto_tsquery('simple', %s)", "端口", min_cosine=0.62, min_cosine_with_lexical_hit=0.45)
    assert [i["scope_key"] for i in out] == ["project.lex"]
    assert out[0]["score"] == pytest.approx(0.5)


# ---------------------------------------------------------------- §10.1 admin memory list


async def test_list_memories_uses_own_sql_excludes_archived_and_paginates_with_total(tmp_path) -> None:
    cfg = Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), policy_config_path=str(tmp_path / "p.yaml"), owner_id="owner")
    fake_db = MagicMock()
    fake_mem0 = MagicMock()
    fake_mem0.embedding_model.embed = MagicMock(return_value=[0.1] * 1024)
    rows = [
        {"id": f"m{i}", "memory": f"记忆 {i}", "vec_score": 0.9, "lex": 1.0,
         "payload": {"tags": ["t"], "visibility": "private", "source": "s", "created_at": "2026-12-02T00:00:00+00:00", "updated_at": "2026-12-02T00:00:00+00:00"}}
        for i in range(5)
    ]

    async def fetchall(sql, params=()):
        return rows if "FROM xbrain_mem0" in sql and "COUNT" not in sql else [{"cnt": 5}]

    async def fetchone(sql, params=()):
        return {"cnt": 5}

    fake_db.fetchall = AsyncMock(side_effect=fetchall)
    fake_db.fetchone = AsyncMock(side_effect=fetchone)
    svc = MemService(db=fake_db, settings=cfg, truth_service=MagicMock(), enable_mem0=True, policy_config=PolicyConfig.default())
    svc.mem0 = fake_mem0
    res = await svc.list_memories(query="记忆", limit=2, offset=1)
    assert res["total"] == 5  # all 5 rows clear the 0.30 cosine floor for a search
    assert [m["id"] for m in res["memories"]] == ["m1", "m2"]  # offset/limit window
    paged = await svc.list_memories(query="记忆", limit=10, offset=0)
    assert [m["id"] for m in paged["memories"]] == ["m0", "m1", "m2", "m3", "m4"]
    assert set(res["memories"][0]) >= {"id", "content", "tags", "visibility", "source", "created_at", "updated_at", "score"}
    sqls = " ".join(c.args[0] for c in fake_db.fetchall.call_args_list) + " ".join(c.args[0] for c in fake_db.fetchone.call_args_list)
    assert "archived" in sqls and "payload->>'user_id' = %s" in sqls
    fake_mem0.get_all.assert_not_called()


async def test_kb_search_default_top_k_and_doc_chunk_truncation() -> None:
    long_doc = "A" * 900
    short_doc = "B" * 120
    long_mem = "M" * 900
    docs = [
        {
            "id": f"d{i}",
            "content": long_doc if i == 0 else short_doc,
            "heading_path": "H",
            "title": "T",
            "source_path": f"doc{i}.md",
            "media_asset_id": None,
            "tags": [],
            "visibility": "private",
            "vec_score": 0.90 - i * 0.01,
            "doc_updated_at": "2026-12-02T00:00:00+00:00",
            "trgm_score": 0.0,
        }
        for i in range(6)
    ]
    mems = [
        {
            "id": f"m{i}",
            "memory": long_mem if i == 0 else "short mem",
            "vec_score": 0.89 - i * 0.01,
            "lex": 0.0,
            "payload": {"tags": [], "visibility": "private", "kind": "cases", "entity_path": "dev/xbrain"},
        }
        for i in range(4)
    ]
    db, _ = _dispatch_db(vec_doc_rows=docs, mem_rows=mems)
    svc = _search(db)

    res = await svc.kb_search("测试", channels=["doc", "memory"])
    assert len(res["results"]) == 6

    by_id = {r["id"]: r for r in res["results"]}
    assert by_id["d0"]["truncated"] is True
    assert by_id["d0"]["content"].endswith("…")
    assert len(by_id["d0"]["content"]) <= 601
    assert "truncated" not in by_id["d1"]
    assert by_id["d1"]["content"] == short_doc
    assert "truncated" not in by_id["m0"]
    assert by_id["m0"]["content"] == long_mem
