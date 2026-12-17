from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from xbrain.mem_service import (
    MemService,
    parse_antigravity_transcript_rich,
    parse_claude_jsonl_rich,
)
from xbrain.orchestrator import ExplicitWrites, normalize_explicit_writes


def test_normalize_explicit_writes() -> None:
    empty = normalize_explicit_writes(None)
    assert empty == ExplicitWrites()
    assert empty.has_any is False

    parsed = normalize_explicit_writes(
        {
            "truth_keys": ["project.xbrain.ops", "project.xbrain.ops", ""],
            "doc_paths": ["docs/spec.md"],
            "short_term_scopes": ["project.xbrain.ui"],
            "memory_count": 2,
        }
    )
    assert parsed.truth_keys == ["project.xbrain.ops"]
    assert parsed.doc_paths == ["docs/spec.md"]
    assert parsed.short_term_scopes == ["project.xbrain.ui"]
    assert parsed.memory_count == 2
    assert parsed.has_any is True


async def test_truth_guard_exclude_keys_skips_only_explicitly_written_key(tmp_path: Path) -> None:
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(
        return_value=[
            {"key": "project.xbrain.ops", "title": "Ops", "content": "port 8765"},
            {"key": "home.network", "title": "Net", "content": "gateway 192.168.1.1"},
        ]
    )
    fake_db.fetchone = AsyncMock(
        side_effect=[
            None,
            {"id": "rev-net", "target_key": "home.network", "status": "pending", "reason": "unverified_router_offline"},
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
        extracted_texts=["port 8766 and gateway 192.168.1.2"],
        source_session="sess-1",
        exclude_keys={"project.xbrain.ops"},
    )
    assert len(queued) == 1
    assert queued[0]["target_key"] == "home.network"


def test_parsers_extract_granular_explicit_writes_for_all_5_tools(tmp_path: Path) -> None:
    claude_log = tmp_path / "claude.jsonl"
    claude_lines = [
        json.dumps({"type": "user", "cwd": "/tmp/ws", "message": {"content": "Update everything"}}),
        json.dumps(
            {
                "type": "assistant",
                "cwd": "/tmp/ws",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "mcp__homebrain__truth_upsert", "input": {"key": "project.x.ops"}},
                        {"type": "tool_use", "name": "mcp__homebrain__doc_ingest", "input": {"source_path": "docs/arch.md", "title": "Arch"}},
                        {"type": "tool_use", "name": "mcp__homebrain__memory_add", "input": {"content": "tip 1"}},
                        {"type": "tool_use", "name": "mcp__homebrain__short_memory_save", "input": {"scope_key": "project.x.l0"}},
                        {"type": "tool_use", "name": "mcp__homebrain__short_memory_close", "input": {"scope_key": "project.x.old"}},
                        {"type": "text", "text": "Done updating all channels."},
                    ]
                },
            }
        ),
    ]
    claude_log.write_text("\n".join(claude_lines) + "\n", encoding="utf-8")

    c_rich = parse_claude_jsonl_rich(claude_log, start_offset=0)
    assert c_rich["already_wrote_kb"] is True
    assert c_rich["explicit_writes"] == {
        "truth_keys": ["project.x.ops"],
        "doc_paths": ["docs/arch.md"],
        "short_term_scopes": ["project.x.l0", "project.x.old"],
        "memory_count": 1,
    }

    agy_log = tmp_path / "transcript.jsonl"
    agy_lines = [
        json.dumps(
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>\nSave L0 and truth\n</USER_REQUEST>",
            }
        ),
        json.dumps(
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {
                        "name": "call_mcp_tool",
                        "args": {
                            "ServerName": "homebrain",
                            "ToolName": "short_memory_save",
                            "Arguments": {"scope_key": "project.x.stageb"},
                        },
                    },
                    {
                        "name": "call_mcp_tool",
                        "args": {
                            "ServerName": "homebrain",
                            "ToolName": "truth_upsert",
                            "Arguments": json.dumps({"key": "project.x.arch"}),
                        },
                    },
                    {
                        "name": "call_mcp_tool",
                        "args": {
                            "ServerName": "homebrain",
                            "ToolName": "doc_ingest",
                            "Arguments": {"source_path": "docs/roadmap.md"},
                        },
                    },
                    {
                        "name": "call_mcp_tool",
                        "args": {
                            "ServerName": "homebrain",
                            "ToolName": "memory_add",
                            "Arguments": {"content": "note"},
                        },
                    },
                ],
                "content": "Saved all items.",
            }
        ),
    ]
    agy_log.write_text("\n".join(agy_lines) + "\n", encoding="utf-8")

    a_rich = parse_antigravity_transcript_rich(agy_log, start_offset=0)
    assert a_rich["already_wrote_kb"] is True
    assert a_rich["explicit_writes"] == {
        "truth_keys": ["project.x.arch"],
        "doc_paths": ["docs/roadmap.md"],
        "short_term_scopes": ["project.x.stageb"],
        "memory_count": 1,
    }

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"
    spec = importlib.util.spec_from_file_location("scan_sessions_ew", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    sc_claude = mod.parse_claude_file(claude_log, start_offset=0)
    assert sc_claude["already_wrote_kb"] is True
    assert sc_claude["explicit_writes"] == c_rich["explicit_writes"]

    sc_agy = mod.parse_antigravity_file(agy_log, start_offset=0)
    assert sc_agy["already_wrote_kb"] is True
    assert sc_agy["explicit_writes"] == a_rich["explicit_writes"]


def test_scan_sessions_forwards_explicit_writes_in_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"
    spec = importlib.util.spec_from_file_location("scan_sessions_fwd", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    sess_file = claude_dir / "sess-ew.jsonl"
    sess_file.write_text(
        json.dumps({"type": "user", "message": {"content": "Please update our short-term memory scope for Stage B."}}) + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "mcp__homebrain__short_memory_save", "input": {"scope_key": "project.stageb"}},
                        {"type": "text", "text": "Updated short_memory_save for project.stageb successfully."},
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 3600
    os.utime(sess_file, (old_ts, old_ts))

    captured: list[dict] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": []}
        if method == "POST" and "/api/v1/ingest/session" in url and payload is not None:
            captured.append(payload)
            return {"added": 0, "skipped_by_triage": False}
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    stats = mod.scan(
        mode="live",
        limit_sessions=10,
        base_url="http://127.0.0.1:18765",
        host_id="test-host",
        min_idle_minutes=20.0,
        claude_root=tmp_path / "claude",
        agy_root=tmp_path / "agy",
    )
    assert stats["scanned"] == 1
    assert len(captured) == 1
    assert captured[0]["already_wrote_kb"] is True
    assert captured[0]["explicit_writes"] == {
        "truth_keys": [],
        "doc_paths": [],
        "short_term_scopes": ["project.stageb"],
        "memory_count": 0,
    }


async def test_cognitive_orchestrator_routes_four_channels_and_strips_host_paths(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from xbrain.config import Settings
    from xbrain.orchestrator import CognitiveOrchestrator
    from xbrain.policy import PolicyConfig, parse_policy_dict
    from xbrain.server import create_app

    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(tmp_path / "policy.yaml"),
        orchestrator_daily_max_calls=120,
    )
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.fetchone = AsyncMock(return_value=None)

    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(
        return_value=[{"memory": "NavigationSplitView requires fullSizeContentView + unified NSToolbar for full-height sidebar."}]
    )

    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": True,
                                "tags": ["xbrain", "macos"],
                                "visibility": "family",
                                "episodic_facts": [
                                    "NavigationSplitView requires fullSizeContentView + unified NSToolbar for full-height sidebar."
                                ],
                                "state_change_candidates": [],
                                "active_work_context": {
                                    "should_update": True,
                                    "scope_key": "project.xbrain.macos-evolution",
                                    "status": "active",
                                    "title": "xBrain macOS Stage B",
                                    "summary": "Completed architecture design, ready to build QuickBar 2.0.",
                                    "anchors": [
                                        "/tmp/work/xbrain/docs/superpowers/specs/stage-b.md",
                                        "/Users/alice/Project/xbrain/apps/macos/Package.swift",
                                    ],
                                    "next_actions": ["Build QuickBar 2.0"],
                                },
                                "approved_artifacts": [
                                    {
                                        "rel_path": "docs/superpowers/specs/stage-b.md",
                                        "doc_kind": "spec",
                                        "title": "Stage B Architecture",
                                    }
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
    mock_stm.save = AsyncMock(return_value={"scope_key": "project.xbrain.macos-evolution", "status": "active"})
    mock_stm.close = AsyncMock(return_value={"item": {"status": "promoted"}, "promoted": True})

    mock_doc = MagicMock()
    mock_doc.ingest = AsyncMock(return_value={"status": "ingested", "source_path": "docs/superpowers/specs/stage-b.md"})

    orch = CognitiveOrchestrator(
        mem_service=mem_svc,
        short_term_service=mock_stm,
        doc_service=mock_doc,
        settings=cfg,
        llm_router=fake_router,
    )

    res = await orch.ingest_session(
        messages=[
            {"role": "user", "content": "Let's design Stage B and plan QuickBar 2.0."},
            {"role": "assistant", "content": "We decided to use fullSizeContentView + unified NSToolbar."},
        ],
        session_id="sess-arch-1",
        source_host="laptop",
        agent_type="claude",
        cwd="/tmp/work/xbrain",
        git_remote="git@git.corp.internal:team/xbrain.git",
        artifact_candidates=[
            {
                "rel_path": "docs/superpowers/specs/stage-b.md",
                "title": "Stage B Architecture",
                "content": "# Stage B Architecture\n\n## Phase 3\n- detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail - detail ",
            }
        ],
    )

    assert res["added"] == 1
    assert res["queued_reviews"] == 0
    assert res["short_term_updated"] == "project.xbrain.macos-evolution"
    assert res["ingested_docs"] == ["docs/superpowers/specs/stage-b.md"]
    assert res["visibility"] == "private"
    assert "work" in res["tags"]

    # Truth Guard must NOT be called when state_change_candidates is empty
    mem_svc.check_and_queue_truth_conflicts.assert_not_awaited()

    # L0 anchors must have host cwd/home prefixes stripped
    stm_kwargs = mock_stm.save.call_args.kwargs
    assert stm_kwargs["anchors"] == [
        "docs/superpowers/specs/stage-b.md",
        "~/Project/xbrain/apps/macos/Package.swift",
    ]
    assert stm_kwargs["visibility"] == "private"
    assert "work" in stm_kwargs["tags"]

    # DocService receives the artifact candidate with enforced work/private policy
    doc_kwargs = mock_doc.ingest.call_args.kwargs
    assert doc_kwargs["source_path"] == "docs/superpowers/specs/stage-b.md"
    assert doc_kwargs["doc_kind"] == "spec"
    assert doc_kwargs["visibility"] == "private"
    assert "work" in doc_kwargs["tags"]

    # FastAPI endpoint routes through orchestrator when registered in _RUNTIME
    app = create_app(
        settings=cfg,
        override_deps={
            "db": fake_db,
            "mem": mem_svc,
            "orchestrator": orch,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/ingest/session",
        json={
            "messages": [
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "World"},
            ],
            "session_id": "sess-api-1",
            "source_host": "laptop",
            "already_wrote_kb": True,
            "explicit_writes": {
                "truth_keys": [],
                "doc_paths": ["docs/superpowers/specs/stage-b.md"],
                "short_term_scopes": ["project.xbrain.macos-evolution"],
                "memory_count": 1,
            },
            "artifact_candidates": [
                {
                    "rel_path": "docs/superpowers/specs/stage-b.md",
                    "title": "Stage B Architecture",
                    "content": "# Stage B Architecture",
                }
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ingested_docs"] == []
    assert body["short_term_updated"] is None


async def test_cognitive_orchestrator_granular_explicit_writes_completion_and_quota(tmp_path: Path) -> None:
    from xbrain.config import Settings
    from xbrain.orchestrator import CognitiveOrchestrator
    from xbrain.policy import PolicyConfig, parse_policy_dict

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
    fake_mem0.add = MagicMock(return_value=[{"memory": "Port changed"}])

    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": True,
                                "tags": ["ops"],
                                "visibility": "private",
                                "episodic_facts": ["Port changed to 8766"],
                                "state_change_candidates": ["Server port changed from 8765 to 8766"],
                                "active_work_context": {
                                    "should_update": True,
                                    "scope_key": "project.xbrain.ops",
                                    "status": "completed",
                                    "title": "Port migration",
                                    "summary": "Completed migration to 8766.",
                                    "anchors": [],
                                    "next_actions": [],
                                },
                                "approved_artifacts": [],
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
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(
        return_value=[{"id": "rev-1", "target_key": "project.xbrain.arch", "status": "pending"}]
    )

    mock_stm = MagicMock()
    mock_stm.save = AsyncMock()
    mock_stm.close = AsyncMock(return_value={"item": {"status": "promoted"}, "promoted": True})

    orch = CognitiveOrchestrator(
        mem_service=mem_svc,
        short_term_service=mock_stm,
        doc_service=None,
        settings=cfg,
        llm_router=fake_router,
    )

    # Even though already_wrote_kb=True (because memory_add was called earlier), explicit_writes has no truth_keys -> Truth Guard STILL runs!
    res = await orch.ingest_session(
        messages=[
            {"role": "user", "content": "Update server port to 8766"},
            {"role": "assistant", "content": "Done, port is now 8766."},
        ],
        session_id="sess-port-1",
        source_host="laptop",
        already_wrote_kb=True,
        explicit_writes={
            "truth_keys": ["other.unrelated.key"],
            "doc_paths": [],
            "short_term_scopes": [],
            "memory_count": 1,
        },
    )
    assert res["queued_reviews"] == 1
    mem_svc.check_and_queue_truth_conflicts.assert_awaited_once_with(
        [{"fact": "Server port changed from 8765 to 8766", "evidence": ""}],  # B-R4: {fact, evidence} contract
        source_session="laptop:sess-port-1",
        exclude_keys=["other.unrelated.key"],
    )
    mock_stm.close.assert_awaited_once_with(
        "project.xbrain.ops",
        promote_to_memory=False,
        promotion_note="Completed migration to 8766.",
    )

    # Second call hits orchestrator_daily_max_calls=1 -> skips LLM call cleanly
    res2 = await orch.ingest_session(
        messages=[
            {"role": "user", "content": "Another long enough message to pass min chars threshold"},
            {"role": "assistant", "content": "Sure, noted."},
        ],
        session_id="sess-port-2",
        source_host="laptop",
    )
    assert res2["skipped_by_triage"] is True
    assert res2["reason"] == "daily_quota_exceeded"
    assert fake_router.chat_completions.await_count == 1


async def test_doc_service_couples_roadmap_and_spec_to_short_term_l0(tmp_path: Path) -> None:
    from xbrain.doc_service import DocService

    def _make_conn():
        conn = MagicMock()
        cur = MagicMock()
        cur.fetchone = AsyncMock(return_value={"id": "doc-uuid-1"})
        conn.execute = AsyncMock(return_value=cur)
        tx = MagicMock()
        tx.__aenter__ = AsyncMock(return_value=None)
        tx.__aexit__ = AsyncMock(return_value=None)
        conn.transaction = MagicMock(return_value=tx)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=None)
        return cm

    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_db.connection = MagicMock(side_effect=_make_conn)

    fake_embedder = MagicMock()
    fake_embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(return_value=[])
    mock_stm.save = AsyncMock(return_value={"scope_key": "doc.docs.specs.roadmap", "status": "active"})

    svc = DocService(
        db=fake_db,
        embedder=fake_embedder,
        nas_root=str(tmp_path),
        owner="default",
        short_term_service=mock_stm,
    )

    # 1) Roadmap with pending phases -> creates L0 anchor
    res1 = await svc.ingest(
        title="xBrain Evolution Roadmap",
        content="# Roadmap\n\n### Phase 3: QuickBar 2.0\n- [ ] Dynamic height\n- [ ] Keyboard loop\n",
        source_path="docs/specs/roadmap.md",
        tags=["xbrain", "roadmap"],
        visibility="private",
        doc_kind="roadmap",
    )
    assert res1["status"] == "ingested"
    assert res1["coupled_short_term_scope"] == "doc.docs.specs.roadmap"
    mock_stm.save.assert_awaited_once()
    save_kw = mock_stm.save.call_args.kwargs
    assert "docs/specs/roadmap.md" in save_kw["anchors"]
    assert "Dynamic height" in save_kw["next_actions"]

    # 2) Existing active L0 already anchors source_path under a project scope -> refreshes that scope_key instead of duplicating
    mock_stm.save.reset_mock()
    mock_stm.get = AsyncMock(
        return_value=[
            {
                "scope_key": "project.xbrain.evolution",
                "title": "Existing Project L0",
                "summary": "In progress",
                "anchors": ["docs/specs/roadmap.md", "apps/macos/Package.swift"],
                "next_actions": ["Old action"],
                "tags": ["xbrain"],
                "visibility": "private",
            }
        ]
    )
    res2 = await svc.ingest(
        title="xBrain Evolution Roadmap",
        content="# Roadmap\n\n### Phase 4: Console\n- [ ] Three-column canvas\n",
        source_path="docs/specs/roadmap.md",
        tags=["xbrain", "roadmap"],
        visibility="private",
        doc_kind="roadmap",
    )
    assert res2["coupled_short_term_scope"] == "project.xbrain.evolution"
    assert mock_stm.save.call_args.kwargs["scope_key"] == "project.xbrain.evolution"
    assert "docs/specs/roadmap.md" in mock_stm.save.call_args.kwargs["anchors"]
    assert "apps/macos/Package.swift" in mock_stm.save.call_args.kwargs["anchors"]

    # 3) Regular doc or completed spec with no pending items -> does NOT create L0
    mock_stm.save.reset_mock()
    res3 = await svc.ingest(
        title="Static Notes",
        content="# Static Notes\n\nAll completed.\n- [x] Done item\n",
        source_path="docs/notes.md",
        tags=["notes"],
        visibility="private",
        doc_kind="doc",
    )
    assert "coupled_short_term_scope" not in res3
    mock_stm.save.assert_not_awaited()


def test_sanitize_scope_key_collapses_mixed_dot_hyphen() -> None:
    from xbrain.orchestrator import sanitize_scope_key

    assert sanitize_scope_key("home.network.topology - time capsule - nas") == "home.network.topology.time.capsule.nas"
    assert sanitize_scope_key("project.xbrain.-.c3--fix.") == "project.xbrain.c3-fix"


def test_resolve_canonical_l0_scope_prevents_splitting_and_nesting() -> None:
    from xbrain.orchestrator import resolve_canonical_l0_scope

    active = [
        {
            "scope_key": "home.network.topology",
            "source_session": "sess-1",
            "source_refs": [{"session_id": "sess-1"}],
        },
        {
            "scope_key": "project.xbrain.c3-mem0-fix",
            "source_session": "sess-2",
            "source_refs": [],
        },
    ]

    # Same-session sub-extension reuses parent
    assert (
        resolve_canonical_l0_scope(
            "home.network.topology.time.capsule.nas",
            active,
            session_id="sess-1",
        )
        == "home.network.topology"
    )
    # Same-session same top-level domain reuses existing session L0
    assert (
        resolve_canonical_l0_scope(
            "home.backup.rsync",
            active,
            session_id="sess-1",
        )
        == "home.network.topology"
    )
    # Cross-session strict sub-extension reuses existing parent
    assert (
        resolve_canonical_l0_scope(
            "project.xbrain.c3-mem0-fix.p2-4",
            active,
            session_id="sess-other",
        )
        == "project.xbrain.c3-mem0-fix"
    )
    # Unrelated topic in another session is allowed as a new scope
    assert (
        resolve_canonical_l0_scope(
            "me.macbook.disk-cleanup",
            active,
            session_id="sess-other",
        )
        == "me.macbook.disk-cleanup"
    )
    # Sanitized copy of a legacy active key containing `.-.` resolves back to the existing key
    legacy_active = [
        {
            "scope_key": "home.network.topology.-.time.capsule.-.nas.-.tc-nas.rsync",
            "source_session": "sess-legacy",
            "source_refs": [],
        }
    ]
    assert (
        resolve_canonical_l0_scope(
            "home.network.topology.time.capsule.nas.tc-nas.rsync",
            legacy_active,
            session_id="sess-other",
        )
        == "home.network.topology.-.time.capsule.-.nas.-.tc-nas.rsync"
    )


def test_orchestrator_prompt_places_summary_before_scope_key() -> None:
    from xbrain.orchestrator import _ORCHESTRATOR_SYSTEM_PROMPT

    template_section = _ORCHESTRATOR_SYSTEM_PROMPT.split('"active_work_context": {', 1)[1]
    assert template_section.index('"summary":') < template_section.index('"scope_key":')


async def test_ingest_session_closes_legacy_hyphen_dot_scope_via_close_scopes(tmp_path: Path) -> None:
    from xbrain.config import Settings
    from xbrain.mem_service import AddFactsResult
    from xbrain.orchestrator import CognitiveOrchestrator
    from xbrain.policy import PolicyConfig

    legacy_key = "home.network.topology.-.time.capsule.-.nas.-.tc-nas.rsync"
    settings = Settings(
        database_url="postgresql://x:y@127.0.0.1:5432/xbrain_test",
        nas_mount_point=str(tmp_path),
        orchestrator_daily_max_calls=10,
    )
    mem_svc = MagicMock()
    mem_svc.policy_config = PolicyConfig()
    mem_svc._get_mem0 = MagicMock(return_value=object())
    mem_svc.add_episodic_facts = AsyncMock(return_value=AddFactsResult())
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(
        return_value=[
            {
                "scope_key": legacy_key,
                "title": "TC->NAS rsync",
                "source_session": "sess-old",
                "source_refs": [],
            }
        ]
    )
    mock_stm.save = AsyncMock(return_value={"scope_key": legacy_key})
    mock_stm.close = AsyncMock(return_value={"item": {"status": "completed"}})

    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": True,
                                "tags": ["backup"],
                                "visibility": "private",
                                "reason": "close legacy rsync L0",
                                "episodic_facts": [],
                                "state_change_candidates": [],
                                "active_work_context": {
                                    "should_update": False,
                                    "close_scopes": [legacy_key],
                                },
                                "approved_artifacts": [],
                            }
                        )
                    }
                }
            ]
        }
    )

    orch = CognitiveOrchestrator(
        mem_service=mem_svc,
        settings=settings,
        llm_router=fake_router,
        short_term_service=mock_stm,
    )
    res = await orch.ingest_session(
        agent_type="claude",
        source_host="test-host",
        messages=[{"role": "user", "content": "rsync finished"}],
        session_id="sess-close",
    )
    assert res["short_term_closed"] == legacy_key
    mock_stm.close.assert_awaited_once_with(legacy_key, promote_to_memory=False)


async def test_ingest_session_honors_close_scopes_for_superseded_doc_l0(tmp_path: Path) -> None:
    from xbrain.config import Settings
    from xbrain.mem_service import AddFactsResult
    from xbrain.orchestrator import CognitiveOrchestrator
    from xbrain.policy import PolicyConfig

    settings = Settings(
        database_url="postgresql://x:y@127.0.0.1:5432/xbrain_test",
        nas_mount_point=str(tmp_path),
        orchestrator_daily_max_calls=10,
    )
    mem_svc = MagicMock()
    mem_svc.policy_config = PolicyConfig()
    mem_svc._get_mem0 = MagicMock(return_value=object())
    mem_svc.add_episodic_facts = AsyncMock(return_value=AddFactsResult())
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(
        return_value=[
            {
                "scope_key": "doc.docs.specs.c3-design",
                "title": "Old doc L0",
                "source_session": "sess-old",
                "source_refs": [],
            },
            {
                "scope_key": "project.xbrain.c3-mem0-fix",
                "title": "C3 P2-4",
                "source_session": "sess-cur",
                "source_refs": [],
            },
        ]
    )
    mock_stm.save = AsyncMock(return_value={"scope_key": "project.xbrain.c3-mem0-fix"})
    mock_stm.close = AsyncMock(return_value={"item": {"status": "completed"}})

    fake_router = MagicMock()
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
                                "reason": "update project L0 and close stale doc twin",
                                "episodic_facts": [],
                                "state_change_candidates": [],
                                "active_work_context": {
                                    "should_update": True,
                                    "scope_key": "project.xbrain.c3-mem0-fix",
                                    "status": "active",
                                    "title": "C3 P2-4 deployed",
                                    "summary": "Deployed to mini.",
                                    "anchors": ["scripts/consolidate_c3.py"],
                                    "next_actions": [],
                                    "close_scopes": ["doc.docs.specs.c3-design"],
                                },
                                "approved_artifacts": [],
                            }
                        )
                    }
                }
            ]
        }
    )

    orch = CognitiveOrchestrator(
        mem_service=mem_svc,
        settings=settings,
        llm_router=fake_router,
        short_term_service=mock_stm,
    )
    res = await orch.ingest_session(
        messages=[
            {"role": "user", "content": "We deployed C3 P2-4 to mini."},
            {"role": "assistant", "content": "Deployed and verified."},
        ],
        session_id="sess-cur",
        source_host="laptop",
    )
    assert res["short_term_updated"] == "project.xbrain.c3-mem0-fix"
    assert res["short_term_closed"] == "doc.docs.specs.c3-design"
    mock_stm.save.assert_awaited_once()
    mock_stm.close.assert_awaited_once_with("doc.docs.specs.c3-design", promote_to_memory=False)


async def test_doc_service_couples_to_existing_project_l0_via_tags(tmp_path: Path) -> None:
    from xbrain.doc_service import DocService

    def _make_conn():
        conn = MagicMock()
        cur = MagicMock()
        cur.fetchone = AsyncMock(return_value={"id": "doc-uuid-2"})
        conn.execute = AsyncMock(return_value=cur)
        tx = MagicMock()
        tx.__aenter__ = AsyncMock(return_value=None)
        tx.__aexit__ = AsyncMock(return_value=None)
        conn.transaction = MagicMock(return_value=tx)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=None)
        return cm

    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_db.connection = MagicMock(side_effect=_make_conn)

    fake_embedder = MagicMock()
    fake_embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(
        return_value=[
            {
                "scope_key": "project.xbrain.c3-mem0-fix",
                "title": "C3 Sleep Consolidation",
                "summary": "Ongoing",
                "anchors": ["scripts/consolidate_c3.py"],
                "next_actions": ["Test"],
                "tags": ["xbrain", "c3-sleep-consolidation", "claude"],
                "visibility": "private",
            }
        ]
    )
    mock_stm.save = AsyncMock(return_value={"scope_key": "project.xbrain.c3-mem0-fix", "status": "active"})

    svc = DocService(
        db=fake_db,
        embedder=fake_embedder,
        nas_root=str(tmp_path),
        owner="default",
        short_term_service=mock_stm,
    )
    res = await svc.ingest(
        title="C3 Sleep Consolidation Design",
        content="# Design\n\n### Phase 2: Queue\n- [ ] Implement queue\n",
        source_path="docs/superpowers/specs/2026-12-05-c3-sleep-consolidation-design.md",
        tags=["xbrain", "c3-sleep-consolidation", "spec"],
        visibility="private",
        doc_kind="spec",
    )
    assert res["coupled_short_term_scope"] == "project.xbrain.c3-mem0-fix"
    assert mock_stm.save.call_args.kwargs["scope_key"] == "project.xbrain.c3-mem0-fix"


async def test_doc_service_does_not_resurrect_closed_doc_l0(tmp_path: Path) -> None:
    from xbrain.doc_service import DocService

    def _make_conn():
        conn = MagicMock()
        cur = MagicMock()
        cur.fetchone = AsyncMock(return_value={"id": "doc-uuid-3"})
        conn.execute = AsyncMock(return_value=cur)
        tx = MagicMock()
        tx.__aenter__ = AsyncMock(return_value=None)
        tx.__aexit__ = AsyncMock(return_value=None)
        conn.transaction = MagicMock(return_value=tx)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=None)
        return cm

    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_db.connection = MagicMock(side_effect=_make_conn)

    fake_embedder = MagicMock()
    fake_embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(return_value=[])
    mock_stm.get_exact = AsyncMock(return_value={"scope_key": "doc.docs.specs.c3-design", "status": "completed"})
    mock_stm.save = AsyncMock()

    svc = DocService(
        db=fake_db,
        embedder=fake_embedder,
        nas_root=str(tmp_path),
        owner="default",
        short_term_service=mock_stm,
    )
    res = await svc.ingest(
        title="C3 Sleep Consolidation Design",
        content="# Design\n\n### Phase 2: Queue\n- [ ] Implement queue\n",
        source_path="docs/specs/c3-design.md",
        tags=["xbrain", "spec"],
        visibility="private",
        doc_kind="spec",
    )
    assert "coupled_short_term_scope" not in res
    mock_stm.save.assert_not_awaited()


async def test_ingest_session_episodic_inbox_stays_content_driven(tmp_path: Path) -> None:
    from xbrain.config import Settings
    from xbrain.mem_service import AddFactsResult
    from xbrain.orchestrator import CognitiveOrchestrator
    from xbrain.policy import PolicyConfig

    settings = Settings(
        database_url="postgresql://x:y@127.0.0.1:5432/xbrain_test",
        nas_mount_point=str(tmp_path),
        orchestrator_daily_max_calls=10,
    )
    mem_svc = MagicMock()
    mem_svc.db = None
    mem_svc.policy_config = PolicyConfig()
    mem_svc._get_mem0 = MagicMock(return_value=object())
    mem_svc.add_episodic_facts = AsyncMock(return_value=AddFactsResult(added=1, items=[{"memory": "fact"}]))
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(return_value=[])

    fake_router = MagicMock()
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
                                "reason": "save episodic fact",
                                "episodic_facts": [
                                    {"fact": "Fixed merge payload entity_path inheritance.", "entity_path": "inbox"},
                                    {"fact": "General macOS tip.", "entity_path": "dev/macos"},
                                ],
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

    orch = CognitiveOrchestrator(
        mem_service=mem_svc,
        settings=settings,
        llm_router=fake_router,
        short_term_service=mock_stm,
    )
    await orch.ingest_session(
        messages=[
            {"role": "user", "content": "Fix consolidation entity_path bug."},
            {"role": "assistant", "content": "Done and tested."},
        ],
        session_id="sess-inbox-content-driven",
        source_host="laptop",
        git_remote="git@github.com:org/xbrain.git",
    )

    mem_svc.add_episodic_facts.assert_awaited_once()
    sent_items = mem_svc.add_episodic_facts.call_args.args[0]
    assert sent_items == [
        {"fact": "Fixed merge payload entity_path inheritance.", "entity_path": "inbox"},
        {"fact": "General macOS tip.", "entity_path": "dev/macos"},
    ]


@pytest.mark.parametrize(
    ("is_final_batch", "idle_minutes", "interrupted", "expect_save"),
    [
        (False, 60, True, False),
        (True, 5, False, False),
        (True, 5, True, True),
        (True, 35, False, True),
    ],
)
async def test_ingest_session_l0_admission_gate(
    tmp_path: Path,
    is_final_batch: bool,
    idle_minutes: int,
    interrupted: bool,
    expect_save: bool,
) -> None:
    from xbrain.config import Settings
    from xbrain.mem_service import AddFactsResult
    from xbrain.orchestrator import CognitiveOrchestrator
    from xbrain.policy import PolicyConfig

    settings = Settings(
        database_url="postgresql://x:y@127.0.0.1:5432/xbrain_test",
        nas_mount_point=str(tmp_path),
        orchestrator_daily_max_calls=10,
    )
    mem_svc = MagicMock()
    mem_svc.db = None
    mem_svc.policy_config = PolicyConfig()
    mem_svc._get_mem0 = MagicMock(return_value=object())
    mem_svc.add_episodic_facts = AsyncMock(return_value=AddFactsResult())
    mem_svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[])

    mock_stm = MagicMock()
    mock_stm.get = AsyncMock(return_value=[])
    mock_stm.save = AsyncMock(return_value={"scope_key": "xbrain/l0-gate"})

    fake_router = MagicMock()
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
                                "reason": "test l0 gate",
                                "episodic_facts": [],
                                "state_change_candidates": [],
                                "active_work_context": {
                                    "should_update": True,
                                    "interrupted": interrupted,
                                    "scope_key": "xbrain/l0-gate",
                                    "status": "active",
                                    "title": "L0 Gate Test",
                                    "summary": "Mid-flight work context.",
                                    "anchors": [],
                                    "next_actions": ["Continue remaining step"],
                                },
                                "approved_artifacts": [],
                            }
                        )
                    }
                }
            ]
        }
    )

    orch = CognitiveOrchestrator(
        mem_service=mem_svc,
        settings=settings,
        llm_router=fake_router,
        short_term_service=mock_stm,
    )
    await orch.ingest_session(
        messages=[
            {"role": "user", "content": "Working on a multi-step task."},
            {"role": "assistant", "content": "Paused mid-way."},
        ],
        session_id="sess-l0-gate",
        source_host="laptop",
        is_final_batch=is_final_batch,
        idle_minutes=idle_minutes,
    )

    if expect_save:
        mock_stm.save.assert_awaited_once()
    else:
        mock_stm.save.assert_not_awaited()
