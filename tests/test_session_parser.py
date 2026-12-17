from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mem0.configs.base import MemoryConfig
from mem0.utils.factory import EmbedderFactory, LlmFactory

from xbrain.embedder import OllamaEmbedder, Reranker
from xbrain.orchestrator import RouterTransientError
from xbrain.policy import PolicyConfig
from xbrain.mem_service import (
    MemService,
    parse_antigravity_transcript_incremental,
    parse_antigravity_transcript_rich,
    parse_claude_jsonl_incremental,
    parse_claude_jsonl_rich,
)
from xbrain.search_service import SearchService, _build_safe_tsquery
from xbrain.text_utils import scrub_secrets


def test_parse_claude_jsonl_incremental_skips_noise_and_respects_offset(tmp_path: Path) -> None:
    p = tmp_path / "sess.jsonl"
    lines = [
        json.dumps({"type": "user", "message": {"content": "<local-command-caveat>ignore</local-command-caveat>"}}),
        json.dumps({"type": "user", "message": {"content": "客厅换了BE3600 Pro"}}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "已确认BE3600 Pro为.1主路由"}]}}),
        json.dumps({"type": "user", "message": {"content": "另外把NAS绑定到192.0.2.2"}}),
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    msgs1, off1 = parse_claude_jsonl_incremental(p, start_offset=0)
    assert off1 == 4
    assert len(msgs1) == 3
    assert msgs1[0]["content"] == "客厅换了BE3600 Pro"

    msgs2, off2 = parse_claude_jsonl_incremental(p, start_offset=3)
    assert off2 == 4
    assert len(msgs2) == 1
    assert "192.0.2.2" in msgs2[0]["content"]


def test_parse_antigravity_transcript_incremental(tmp_path: Path) -> None:
    p = tmp_path / "transcript.jsonl"
    lines = [
        json.dumps({"role": "user", "content": "排查prod-node隧道"}),
        json.dumps({"role": "assistant", "content": "阿里2224与腾讯2225均正常"}),
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    msgs, off = parse_antigravity_transcript_incremental(p, start_offset=0)
    assert off == 2
    assert msgs[1]["role"] == "assistant"


def test_build_mem0_config_valid_for_mem0ai_2_2_1(tmp_path: Path) -> None:
    settings = MagicMock(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        server_port=8765,
        database_url="postgresql://homebrain:pw@127.0.0.1:5432/homebrain",
        embedding_dims=1024,
        embedding_model="qwen3-embedding:4b",
    )
    cfg = MemService._build_mem0_config(settings)
    # B-R1: xBrain is the only extractor; mem0's extraction prompt is dead and must be gone.
    assert "custom_instructions" not in cfg
    # ...but the llm block must never be omitted (mem0ai 2.2.1 silently falls back to public OpenAI).
    assert cfg["llm"]["config"]["openai_base_url"].startswith("http://127.0.0.1")

    mc = MemoryConfig(**cfg)
    assert not mc.custom_instructions
    llm = LlmFactory.create(mc.llm.provider, mc.llm.config)
    emb = EmbedderFactory.create(mc.embedder.provider, mc.embedder.config, mc.vector_store.config)
    assert llm is not None
    assert emb is not None


async def test_truth_guard_queues_conflict_without_overwriting(tmp_path: Path) -> None:
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(
        return_value=[{"key": "home.network.topology", "title": "全屋网络拓扑", "content": "BE3600 Pro (.1)"}]
    )
    fake_db.fetchone = AsyncMock(
        side_effect=[
            None,
            {"id": "rev-1", "target_key": "home.network.topology", "status": "pending", "reason": "unverified_router_offline"},
        ]
    )

    svc = MemService(
        db=fake_db,
        settings=MagicMock(
            nas_brain_root=str(tmp_path),
            local_data_dir=str(tmp_path),
            server_port=8765,
            database_url="postgresql://x",
        ),
        truth_service=MagicMock(),
        enable_mem0=False,
    )
    queued = await svc.check_and_queue_truth_conflicts(
        extracted_texts=["家里主路由已经换成BE7200 Pro了，不再用BE3600 Pro"],
        source_session="sess-123",
    )
    assert len(queued) == 1
    assert queued[0]["target_key"] == "home.network.topology"


async def test_mem_service_lazy_init_and_list_or_dict_results(tmp_path: Path) -> None:
    settings = MagicMock(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        server_port=8765,
        database_url="postgresql://homebrain:pw@127.0.0.1:5432/homebrain",
        embedding_dims=1024,
        embedding_model="qwen3-embedding:4b",
        owner_id="owner",
    )
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[{"memory": "主路由 BE3600 Pro IP 为 192.0.2.1"}])
    fake_mem0.search = MagicMock(
        return_value=[{"id": "m1", "memory": "192.0.2.1", "score": 0.9, "metadata": {"tags": ["network"]}}]
    )

    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(
        return_value=[{"key": "home.network.topology", "title": "全屋网络拓扑", "content": "BE3600 Pro (.1)"}]
    )
    # B-R1 writer: L1/L2 dedup lookups miss, index ensure succeeds.
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_db.execute = AsyncMock()

    with patch.object(MemService, "_build_mem0", return_value=fake_mem0) as build_mock:
        svc = MemService(db=fake_db, settings=settings, truth_service=MagicMock(), enable_mem0=True)
        # Must NOT build mem0 eagerly in __init__
        build_mock.assert_not_called()
        assert svc._mem0 is None

        # First write initializes mem0 lazily and handles list return from mem0.add
        add_res = await svc.add_memory("主路由改为192.0.2.1", tags=["network"], visibility="private", source="agent")
        build_mock.assert_called_once_with(settings)
        assert add_res["added"] == 1
        assert add_res["results"][0]["memory"] == "主路由 BE3600 Pro IP 为 192.0.2.1"

        # Subsequent search reuses initialized mem0 and passes top_k + filters={"user_id": "owner", ...}
        found_family = await svc.search_memories("主路由", limit=5, visibility_scope="family")
        build_mock.assert_called_once()
        assert len(found_family) == 1
        assert found_family[0]["id"] == "m1"
        fake_mem0.search.assert_called_with(
            "主路由",
            top_k=5,
            filters={"user_id": "owner", "visibility": "family"},
        )

        await svc.search_memories("主路由", limit=7, visibility_scope="all")
        fake_mem0.search.assert_called_with(
            "主路由",
            top_k=7,
            filters={"user_id": "owner"},
        )

        # Also handles dict return from mem0.add / mem0.search
        fake_mem0.add.return_value = {"results": [{"id": "m2", "memory": "NAS IP 192.0.2.2"}]}
        add_res = await svc.add_memory("NAS IP 192.0.2.2", tags=["nas"], visibility="private", source="mcp")
        assert add_res["results"][0]["id"] == "m2"


async def test_manage_pending_truth_list_approve_reject(tmp_path: Path) -> None:
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(return_value=[{"id": "rev-1", "target_key": "home.nas", "proposed_content": "192.0.2.20"}])
    fake_db.fetchone = AsyncMock(return_value={"id": "rev-1", "target_key": "home.nas", "proposed_content": "192.0.2.20"})
    fake_db.execute = AsyncMock()

    fake_truth = MagicMock()
    fake_truth.get = AsyncMock(return_value=[{"title": "NAS", "tags": ["nas"], "visibility": "family"}])
    fake_truth.upsert = AsyncMock()

    svc = MemService(
        db=fake_db,
        settings=MagicMock(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), server_port=8765, database_url="postgresql://x"),
        truth_service=fake_truth,
        enable_mem0=False,
    )

    listed = await svc.manage_pending_truth("list")
    assert len(listed["pending"]) == 1

    approved = await svc.manage_pending_truth("approve", review_id="rev-1")
    assert approved == {"status": "approved", "target_key": "home.nas"}
    fake_truth.upsert.assert_awaited_once()

    rejected = await svc.manage_pending_truth("reject", review_id="rev-1")
    assert rejected == {"status": "rejected", "target_key": "home.nas"}

    with pytest.raises(ValueError, match="review_id"):
        await svc.manage_pending_truth("approve")


def test_build_safe_tsquery_sanitizes_urls_and_falls_back() -> None:
    expr, param = _build_safe_tsquery("http://192.0.2.1:8080/api&v1!(test)")
    assert expr == "to_tsquery('simple', %s)"
    for unsafe_ch in (":", "/", "(", ")", "&", "!", "'", "*", "<", ">"):
        assert unsafe_ch not in param
    assert "192.0.2.1" in param
    assert "8080" in param

    expr_zh, param_zh = _build_safe_tsquery("主路由怎么配置？")
    assert expr_zh == "to_tsquery('simple', %s)"
    assert "？" not in param_zh
    assert "路由" in param_zh
    assert "配置" in param_zh
    assert all(tok.strip() for tok in param_zh.split(" | "))

    expr_mix, param_mix = _build_safe_tsquery("BE3600 Pro, IP是什么?")
    assert expr_mix == "to_tsquery('simple', %s)"
    for ch in (",", "?"):
        assert ch not in param_mix
    assert "BE3600" in param_mix
    assert all(tok.strip() for tok in param_mix.split(" | "))

    expr_fallback, param_fallback = _build_safe_tsquery("::: /// !() &| ？")
    assert expr_fallback == "plainto_tsquery('simple', %s)"
    assert param_fallback == "::: /// !() &| ？"


async def test_search_service_kb_search_combines_channels_and_filters_tags() -> None:
    # B-R3 contract: one cosine scale, thresholds, and C3 read via own SQL (mem0.search is no longer used).
    truth_rows = [
        {"id": "t1", "key": "home.network", "title": "拓扑", "content": "BE3600 Pro", "tags": ["network"], "visibility": "family",
         "version": 1, "updated_at": None, "vec_score": 0.9, "trgm_score": 0.5}
    ]
    doc_row = {"id": "d1", "content": "交换机端口配置", "heading_path": "网络 > 交换机", "title": "网络笔记", "source_path": "net.md",
               "media_asset_id": "media-1", "tags": ["network"], "visibility": "family", "doc_updated_at": None, "vec_score": 0.8, "trgm_score": 0.4}
    mem_rows = [
        {"id": "m1", "memory": "TEG2205D 在客厅", "vec_score": 0.85, "lex": 0.0,
         "payload": {"tags": ["network"], "visibility": "family", "source": "s", "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z"}},
        {"id": "m2", "memory": "无关记忆", "vec_score": 0.70, "lex": 0.0,
         "payload": {"tags": ["other"], "visibility": "private", "source": "s", "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z"}},
    ]

    async def fetchall(sql, params=()):
        if "FROM truth_facts" in sql:
            return truth_rows
        if "FROM doc_chunks" in sql and "ts_rank" in sql:
            return [{**doc_row, "fts_hit": 1}]
        if "FROM doc_chunks" in sql:
            return [doc_row]
        if "FROM xbrain_mem0" in sql:
            return mem_rows
        return []

    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(side_effect=fetchall)
    fake_db.fetchone = AsyncMock(return_value={"cnt": 2})
    fake_embedder = MagicMock(spec=OllamaEmbedder)
    fake_embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)
    fake_mem = MagicMock()
    fake_mem.owner_id = "owner"
    fake_mem.policy_config = PolicyConfig.default()
    search_svc = SearchService(db=fake_db, embedder=fake_embedder, reranker=Reranker(mode="off"), mem_service=fake_mem)
    res = await search_svc.kb_search(query="交换机 TEG2205D", top_k=5, tags=["network"], visibility_scope="family")
    assert res["pending_review_count"] == 2
    assert len(res["truths"]) == 1 and res["truths"][0]["kind"] == "truth"
    assert res["truths"][0]["score"] == pytest.approx(0.9)  # raw cosine; (vec+trgm)*1.35 and the rrf_score alias are gone (D5)
    assert "rrf_score" not in res["truths"][0] and all("rrf_score" not in r for r in res["results"])
    # m2 is filtered out by tags=["network"], leaving d1 and m1
    kinds = {r["id"]: r["kind"] for r in res["results"]}
    assert kinds == {"d1": "doc_chunk", "m1": "memory"}
    doc_item = next(r for r in res["results"] if r["id"] == "d1")
    assert doc_item["media_url"] == "/media/media-1"
    mem_item = next(r for r in res["results"] if r["id"] == "m1")
    assert mem_item["created_at"] == "2026-12-01T00:00:00Z"
    fake_mem.search_memories.assert_not_called()


async def test_search_service_empty_tags_normalized_and_nothing_padded_below_threshold() -> None:
    good_docs = [
        {"id": f"d{i}", "content": f"doc {i}", "heading_path": "H", "title": "T", "source_path": f"p{i}.md", "media_asset_id": None,
         "tags": [], "visibility": "private", "doc_updated_at": None, "vec_score": 0.9, "trgm_score": 0.0}
        for i in range(8)
    ]
    weak_docs = [
        {"id": f"w{i}", "content": f"weak {i}", "heading_path": "H", "title": "T", "source_path": f"w{i}.md", "media_asset_id": None,
         "tags": [], "visibility": "private", "doc_updated_at": None, "vec_score": 0.3, "trgm_score": 0.0}
        for i in range(3)
    ]
    mem_rows = [
        {"id": "m1", "memory": "记忆1", "vec_score": 0.9, "lex": 0.0, "payload": {"tags": [], "visibility": "private", "created_at": None, "updated_at": None}},
        {"id": "m2", "memory": "记忆2", "vec_score": 0.8, "lex": 0.0, "payload": {"tags": [], "visibility": "private", "created_at": None, "updated_at": None}},
    ]

    async def fetchall(sql, params=()):
        if "FROM doc_chunks" in sql and "ts_rank" in sql:
            return []
        if "FROM doc_chunks" in sql:
            return good_docs + weak_docs
        if "FROM xbrain_mem0" in sql:
            return mem_rows
        return []

    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(side_effect=fetchall)
    fake_db.fetchone = AsyncMock(return_value={"cnt": 0})
    fake_embedder = MagicMock(spec=OllamaEmbedder)
    fake_embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)
    fake_mem = MagicMock()
    fake_mem.owner_id = "owner"
    fake_mem.policy_config = PolicyConfig.default()
    search_svc = SearchService(db=fake_db, embedder=fake_embedder, reranker=Reranker(mode="off"), mem_service=fake_mem)
    res = await search_svc.kb_search(query="http://192.0.2.1:8080", top_k=6, tags=[])
    # Empty tags=[] must normalize to None in SQL params
    for call in fake_db.fetchall.call_args_list:
        params = call.args[1]
        assert [] not in params
        assert None in params
    # Docs and memories compete on one scale (no 6:2 quota) and weak docs are never padded in.
    assert len(res["results"]) == 6
    assert all(r["score"] >= 0.45 for r in res["results"])
    assert not any(r["id"].startswith("w") for r in res["results"])


def test_scrub_secrets_redacts_tokens_while_preserving_ips_and_models() -> None:
    raw = (
        "主机 192.0.2.10:8765 型号 BE3600 Pro，"
        "key=sk-abcdefgh1234567890ABCD，"
        "google=AIzaSyA123456789012345678901234567890，"
        "header Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9，"
        "repo https://oauth2:secret_token_12345@git.n.xiaomi.com/infosec/repo.git"
    )
    cleaned = scrub_secrets(raw)
    assert "192.0.2.10:8765" in cleaned
    assert "BE3600 Pro" in cleaned
    assert "sk-abcdefgh1234567890ABCD" not in cleaned
    assert "AIzaSyA123456789012345678901234567890" not in cleaned
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in cleaned
    assert "secret_token_12345" not in cleaned
    assert "[REDACTED]" in cleaned


def test_parse_antigravity_transcript_rich_real_format_and_subagent_filter(tmp_path: Path) -> None:
    main_log = tmp_path / "main_transcript.jsonl"
    main_lines = [
        json.dumps(
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": (
                    "<USER_REQUEST>\n分析 acme-collector 阈值规则\n</USER_REQUEST>\n"
                    "<ADDITIONAL_METADATA>\nThe current local time is: 2026-11-27\n</ADDITIONAL_METADATA>"
                ),
            }
        ),
        json.dumps(
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "call_mcp_tool", "args": {"ServerName": "homebrain", "ToolName": "truth_upsert"}}],
            }
        ),
        json.dumps({"step_index": 2, "source": "MODEL", "type": "GENERIC", "content": "huge tool output noise"}),
        json.dumps({"step_index": 3, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "Reminder"}),
        json.dumps({"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "已拆解 #stage1 和 #stage2 并写入真值。"}),
    ]
    main_log.write_text("\n".join(main_lines) + "\n", encoding="utf-8")

    rich = parse_antigravity_transcript_rich(main_log, start_offset=0)
    assert rich["new_offset"] == 5
    assert rich["is_subagent"] is False
    assert rich["already_wrote_kb"] is True
    assert len(rich["messages"]) == 2
    assert rich["messages"][0] == {"role": "user", "content": "分析 acme-collector 阈值规则"}
    assert "huge tool output noise" not in rich["messages"][1]["content"]
    assert "#stage1" in rich["messages"][1]["content"]

    sub_log = tmp_path / "sub_transcript.jsonl"
    sub_lines = [
        json.dumps({"step_index": 0, "source": "SYSTEM", "type": "USER_INPUT", "content": "Subagent task prompt"}),
        json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Subagent output"}),
    ]
    sub_log.write_text("\n".join(sub_lines) + "\n", encoding="utf-8")
    sub_rich = parse_antigravity_transcript_rich(sub_log, start_offset=0)
    assert sub_rich["is_subagent"] is True
    assert sub_rich["messages"] == []


def test_parse_claude_jsonl_rich_skips_sidechain_extracts_cwd_and_kb_write(tmp_path: Path) -> None:
    p = tmp_path / "claude_sess.jsonl"
    lines = [
        json.dumps({"type": "user", "cwd": "/Users/alice/Project/acme-collector", "isSidechain": True, "message": {"content": "subagent msg"}}),
        json.dumps({"type": "user", "cwd": "/Users/alice/Project/acme-collector", "isSidechain": False, "message": {"content": "排查 stage2 source_name 置空问题"}}),
        json.dumps(
            {
                "type": "assistant",
                "cwd": "/Users/alice/Project/acme-collector",
                "isSidechain": False,
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "mcp__homebrain__memory_add", "input": {"content": "xxx"}},
                        {"type": "text", "text": "根因是 _origin_source_name 未透传，已修复并记入记忆。"},
                    ]
                },
            }
        ),
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rich = parse_claude_jsonl_rich(p, start_offset=0)
    assert rich["new_offset"] == 3
    assert rich["cwd"] == "/Users/alice/Project/acme-collector"
    assert rich["already_wrote_kb"] is True
    assert len(rich["messages"]) == 2
    assert rich["messages"][0]["content"] == "排查 stage2 source_name 置空问题"


async def test_ingest_session_triage_gate_filters_ephemeral_enforces_work_privacy_and_falls_back(tmp_path: Path) -> None:
    settings = MagicMock(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        server_port=8765,
        database_url="postgresql://homebrain:pw@127.0.0.1:5432/homebrain",
        embedding_dims=1024,
        embedding_model="qwen3-embedding:4b",
    )
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[{"memory": "记入一条工作结论"}])

    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.fetchone = AsyncMock(return_value=None)

    fake_router = MagicMock()

    # Case 1: Ephemeral conversation -> triage skips Mem0
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": False,
                                "tags": [],
                                "visibility": "private",
                                "reason": "one-off regex syntax question",
                            }
                        )
                    }
                }
            ]
        }
    )
    svc = MemService(
        db=fake_db,
        settings=settings,
        truth_service=MagicMock(),
        enable_mem0=True,
        llm_router=fake_router,
    )
    svc.mem0 = fake_mem0

    res_skip = await svc.ingest_session(
        messages=[{"role": "user", "content": "python 正则怎么写非贪婪？"}, {"role": "assistant", "content": "用 .*?"}],
        session_id="sess-ephemeral",
        source_host="mbp",
        agent_type="claude",
    )
    assert res_skip["added"] == 0
    assert res_skip["skipped_by_triage"] is True
    fake_mem0.add.assert_not_called()

    # Case 2: Durable work conversation -> enforces private visibility even if model suggests family, scrubs secrets
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": True,
                                "tags": ["work", "acme"],
                                "visibility": "family",
                                "reason": "Acme architecture decision",
                                "episodic_facts": ["acme-collector token=sk-secret1234567890abcdef 的分析结论"],
                                "state_change_candidates": [],
                                "active_work_context": {"should_update": False},
                                "approved_artifacts": [],
                            }
                        )
                    }
                }
            ]
        }
    )
    res_save = await svc.ingest_session(
        messages=[
            {"role": "user", "content": "记一下 acme-collector token=sk-secret1234567890abcdef"},
            {"role": "assistant", "content": "已分析完毕"},
        ],
        session_id="sess-work-1",
        source_host="mbp",
        agent_type="antigravity",
        cwd="/Users/alice/Project/acme-collector",
    )
    assert res_save["added"] == 1
    assert res_save["skipped_by_triage"] is False
    call_args = fake_mem0.add.call_args
    passed_msgs = call_args.args[0]
    passed_meta = call_args.kwargs["metadata"]
    assert "sk-secret1234567890abcdef" not in passed_msgs[0]["content"]
    assert "[REDACTED]" in passed_msgs[0]["content"]
    assert passed_meta["visibility"] == "private"
    assert set(passed_meta["tags"]) >= {"work", "acme", "antigravity"}

    # Case 3 (B-R1 / spec §3.5): a router failure must NOT fall back to whole-conversation
    # extraction any more. It raises RouterTransientError -> HTTP 503 -> the scanner keeps its
    # watermark and retries next round, regardless of already_wrote_kb.
    fake_mem0.add.reset_mock()
    fake_router.chat_completions = AsyncMock(side_effect=RuntimeError("router down"))
    for already in (True, False):
        with pytest.raises(RouterTransientError):
            await svc.ingest_session(
                messages=[{"role": "user", "content": "排查内部服务聚合窗口"}, {"role": "assistant", "content": "结论如下"}],
                session_id=f"sess-fb-{int(already)}",
                source_host="mbp",
                agent_type="claude",
                cwd="/Users/alice/Work/service-a",
                git_remote="https://git.corp.internal/team/service-a.git",
                already_wrote_kb=already,
            )
    fake_mem0.add.assert_not_called()



def test_scan_sessions_script_is_stdlib_only_and_handles_idle_subagent_and_trivial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    import os
    import time

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"
    spec = importlib.util.spec_from_file_location("scan_sessions", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    # Active session (mtime = now) should be skipped under min_idle_minutes=20
    active_file = claude_dir / "active.jsonl"
    active_file.write_text(
        json.dumps({"type": "user", "message": {"content": "x" * 100}}) + "\n"
        + json.dumps({"type": "assistant", "message": {"content": "y" * 100}}) + "\n",
        encoding="utf-8",
    )

    # Idle trivial session -> skipped_local=1, watermark advanced without calling ingest
    trivial_file = claude_dir / "trivial.jsonl"
    trivial_file.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n", encoding="utf-8")

    # Idle substantive Antigravity session -> ingested
    agy_log = tmp_path / "agy" / "sess-ag-1" / ".system_generated" / "logs" / "transcript.jsonl"
    agy_log.parent.mkdir(parents=True)
    agy_log.write_text(
        json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\n分析 homebrain 隧道端口 18765 配置与故障排查\n</USER_REQUEST>"}) + "\n"
        + json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "已确认笔记本通过 18765 转发到 prod-node 8765，并在断连时切 backup-node。"}) + "\n",
        encoding="utf-8",
    )

    old_ts = time.time() - 3600
    os.utime(trivial_file, (old_ts, old_ts))
    os.utime(agy_log, (old_ts, old_ts))

    calls: list[tuple[str, str, Any]] = []

    def fake_http_json(method: str, url: str, payload: Any = None, timeout: float = 120.0) -> dict[str, Any]:
        calls.append((method, url, payload))
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": []}
        if method == "POST" and "/api/v1/ingest/session" in url:
            return {"added": 1, "skipped_by_triage": False}
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    stats = mod.scan(
        mode="live",
        limit_sessions=10,
        base_url="http://127.0.0.1:18765",
        host_id="test-mbp",
        min_idle_minutes=20.0,
        claude_root=tmp_path / "claude",
        agy_root=tmp_path / "agy",
    )
    assert stats["scanned"] == 2
    assert stats["skipped_local"] == 1
    assert stats["ingested"] == 1
    ingest_calls = [c for c in calls if "/api/v1/ingest/session" in c[1]]
    assert len(ingest_calls) == 1
    assert ingest_calls[0][2]["agent_type"] == "antigravity"
    assert ingest_calls[0][2]["source_host"] == "test-mbp"


def test_scan_sessions_notifies_on_ingest_failure_and_server_degraded_alert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    import os
    import time

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"
    spec = importlib.util.spec_from_file_location("scan_sessions_alerts", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    sess_file = claude_dir / "sess-err.jsonl"
    sess_file.write_text(
        json.dumps({"type": "user", "message": {"content": "分析 HomeBrain LLM 路由预算熔断问题 " * 3}}) + "\n"
        + json.dumps({"type": "assistant", "message": {"content": "已确认需要新增单 provider 降级告警与本地弹窗。"}}) + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 3600
    os.utime(sess_file, (old_ts, old_ts))

    notified: list[tuple[str, str]] = []
    wm_posts: list[Any] = []
    state_file = tmp_path / "notify_state.json"

    def fake_http_json(method: str, url: str, payload: Any = None, timeout: float = 120.0) -> dict[str, Any]:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": []}
        if method == "POST" and "/api/v1/ingest/session" in url:
            raise RuntimeError("HTTP Error 500: All LLM providers failed")
        if method == "POST" and "/api/v1/watermarks" in url:
            wm_posts.append(payload)
            return {"status": "ok"}
        if method == "GET" and "/health" in url:
            return {
                "status": "ok",
                "alert": {
                    "active": True,
                    "kind": "provider_degraded:gemini",
                    "message": "gemini budget limit exceeded -> fallback to mimo",
                    "active_alerts": [
                        {
                            "active": True,
                            "kind": "provider_degraded:gemini",
                            "message": "gemini budget limit exceeded -> fallback to mimo",
                        }
                    ],
                },
            }
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    stats = mod.scan(
        mode="live",
        limit_sessions=10,
        base_url="http://127.0.0.1:18765",
        host_id="test-mbp",
        min_idle_minutes=20.0,
        claude_root=tmp_path / "claude",
        agy_root=tmp_path / "agy",
        notify_state_path=state_file,
        notify_fn=lambda t, m: notified.append((t, m)),
    )
    assert stats["failed"] == 1
    # B-R2 (spec §3.5): a per-session ingest error is contained to that session — the scan
    # still "handles" it (and would continue to other sessions) instead of breaking globally;
    # only a connection-level failure (server unreachable) stops the whole scan.
    assert stats["scanned"] == 1
    assert wm_posts == []  # watermark must NOT advance on ingest failure
    assert len(notified) == 2
    assert any("扫描入库失败" in t for t, _ in notified)
    assert any("provider_degraded:gemini" in t for t, _ in notified)

    # Second run immediately within cooldown: no duplicate notifications emitted
    notified.clear()
    mod.scan(
        mode="live",
        limit_sessions=10,
        base_url="http://127.0.0.1:18765",
        host_id="test-mbp",
        min_idle_minutes=20.0,
        claude_root=tmp_path / "claude",
        agy_root=tmp_path / "agy",
        notify_state_path=state_file,
        notify_fn=lambda t, m: notified.append((t, m)),
    )
    assert notified == []
