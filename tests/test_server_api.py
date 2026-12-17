from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.server import create_app, mcp


async def test_mcp_registers_all_8_required_tools() -> None:
    tool_names = {t.name for t in await mcp.list_tools()}
    expected = {
        "kb_search",
        "truth_upsert",
        "truth_get",
        "memory_add",
        "doc_ingest",
        "pending_truth_manage",
        "kb_usage_report",
        "session_sync",
        "short_memory_save",
        "short_memory_get",
        "short_memory_close",
    }
    assert expected.issubset(tool_names)


def test_internal_embeddings_and_rest_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    (media_dir / "diagram.txt").write_text("vlan10-diagram", encoding="utf-8")

    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(side_effect=[{"ok": 1}, {"ok": 1}, {"file_rel_path": "diagram.txt"}, None])
    mock_db.fetchall = AsyncMock(return_value=[])
    mock_embedder = MagicMock()
    mock_embedder.embed_passages = AsyncMock(return_value=[[0.01] * 1024])
    mock_router = MagicMock()
    mock_router.chat_completions = AsyncMock(
        return_value={"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
    )
    mock_search = MagicMock()
    mock_search.kb_search = AsyncMock(
        return_value={"truths": [], "results": [], "pending_review_count": 0}
    )
    mock_truth = MagicMock()
    mock_truth.upsert = AsyncMock(return_value={"key": "k1", "version": 1})
    mock_doc = MagicMock()
    mock_doc.ingest = AsyncMock(return_value={"status": "ingested", "chunk_count": 1})
    mock_mem = MagicMock()
    mock_mem.ingest_session = AsyncMock(return_value={"added": 1, "queued_reviews": 0, "skipped_by_triage": False})
    mock_mem.get_watermarks = AsyncMock(
        return_value=[
            {
                "agent_type": "claude",
                "session_id": "s1",
                "file_path": "/tmp/s1.jsonl",
                "last_line_offset": 12,
                "last_sha256": "abc",
            }
        ]
    )
    mock_mem.upsert_watermark = AsyncMock(return_value={"status": "ok"})
    mock_mem.find_rescan_suspects = AsyncMock(return_value=[])

    app = create_app(
        override_deps={
            "db": mock_db,
            "embedder": mock_embedder,
            "router": mock_router,
            "search": mock_search,
            "truth": mock_truth,
            "doc": mock_doc,
            "mem": mock_mem,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    h_unmounted = client.get("/health")
    assert h_unmounted.status_code == 200
    assert h_unmounted.json()["postgres"] == "ok"
    assert h_unmounted.json()["nas_mounted"] is False

    monkeypatch.setattr("xbrain.server.os.path.ismount", lambda p: True)
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["postgres"] == "ok"
    assert h.json()["nas_mounted"] is True

    emb = client.post("/internal/llm/v1/embeddings", json={"input": "hello", "model": "qwen3-embedding:4b"})
    assert emb.status_code == 200
    assert len(emb.json()["data"][0]["embedding"]) == 1024

    chat = client.post(
        "/internal/llm/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hi"}], "task_type": "mem0_extract"},
    )
    assert chat.status_code == 200
    assert chat.json()["choices"][0]["message"]["content"] == "ok"
    mock_router.chat_completions.assert_awaited_once()

    sr = client.post("/api/v1/search", json={"query": "vlan"})
    assert sr.status_code == 200
    assert sr.json()["pending_review_count"] == 0

    tr = client.post(
        "/api/v1/truth",
        json={"key": "k1", "title": "Title", "content": "Body"},
    )
    assert tr.status_code == 200
    assert tr.json()["key"] == "k1"

    dr = client.post("/api/v1/ingest/doc", json={"title": "Doc", "content": "Hello"})
    assert dr.status_code == 200
    assert dr.json()["status"] == "ingested"

    ss = client.post(
        "/api/v1/ingest/session",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "session_id": "s1",
            "source_host": "macbook",
            "cwd": "/Users/alice/Project/acme-collector",
            "already_wrote_kb": True,
            "explicit_writes": {"truth_keys": [], "doc_paths": [], "short_term_scopes": [], "memory_count": 0},  # v2 protocol (B-R5)
        },
    )
    assert ss.status_code == 200
    assert ss.json()["added"] == 1
    mock_mem.ingest_session.assert_awaited_once_with(
        messages=[{"role": "user", "content": "hello"}],
        session_id="s1",
        source_host="macbook",
        agent_type="claude",
        tags=None,
        cwd="/Users/alice/Project/acme-collector",
        already_wrote_kb=True,
        git_remote=None,
        is_final_batch=True,
        idle_minutes=None,
        explicit_writes={"truth_keys": [], "doc_paths": [], "short_term_scopes": [], "memory_count": 0},
    )

    wm_get = client.get("/api/v1/watermarks", params={"source_host": "macbook"})
    assert wm_get.status_code == 200
    assert wm_get.json()["watermarks"][0]["session_id"] == "s1"

    wm_post = client.post(
        "/api/v1/watermarks",
        json={
            "source_host": "macbook",
            "agent_type": "antigravity",
            "session_id": "ag-1",
            "file_path": "/tmp/transcript.jsonl",
            "last_line_offset": 42,
            "last_sha256": "deadbeef",
        },
    )
    assert wm_post.status_code == 200
    assert wm_post.json()["status"] == "ok"
    mock_mem.upsert_watermark.assert_awaited_once()

    mf = client.get("/media/asset-1")
    assert mf.status_code == 200
    assert mf.text == "vlan10-diagram"

    missing = client.get("/media/asset-missing")
    assert missing.status_code == 404

    gw = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "vlan gateway?"}]},
    )
    assert gw.status_code == 200
    assert gw.json()["choices"][0]["message"]["content"] == "ok"


def test_mcp_streamable_http_initialize(tmp_path: Path) -> None:
    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(return_value={"ok": 1})
    mock_db.fetchall = AsyncMock(return_value=[])
    mock_search = MagicMock()
    mock_search.kb_search = AsyncMock(
        return_value={"truths": [], "results": [], "pending_review_count": 0}
    )

    app = create_app(
        override_deps={
            "db": mock_db,
            "search": mock_search,
            "nas_root": str(tmp_path),
        },
    )

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        resp = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0.0"},
                },
            },
        )
        assert resp.status_code == 200
        assert "xBrain" in resp.text
