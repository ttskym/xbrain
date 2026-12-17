from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.config import Settings
from xbrain.server import create_app


def _load_scanner_module():
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"
    spec = importlib.util.spec_from_file_location("scan_sessions_stagec", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_artifact_sync_endpoint_ingests_skips_unchanged_and_rejects_abs_paths(tmp_path: Path) -> None:
    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(tmp_path / "policy.yaml"),
    )
    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(return_value={"ok": 1})
    mock_db.fetchall = AsyncMock(return_value=[])
    mock_doc = MagicMock()
    mock_doc.ingest = AsyncMock(
        side_effect=[
            {"status": "ingested", "document_id": "d1", "source_path": "docs/specs/arch.md", "doc_kind": "spec", "chunk_count": 3},
            {"status": "unchanged", "document_id": "d1", "source_path": "docs/specs/arch.md", "doc_kind": "spec", "chunk_count": 3},
        ]
    )

    app = create_app(
        settings=cfg,
        override_deps={"db": mock_db, "doc": mock_doc, "nas_root": str(tmp_path)},
        manage_lifespan=False,
    )
    client = TestClient(app)

    # Rejects absolute, tilde, or traversal paths
    for bad_path in ("/Users/alice/spec.md", "~/spec.md", "../secret.md", "docs/../../etc/passwd"):
        bad_resp = client.post(
            "/api/v1/ingest/artifact-sync",
            json={"source_path": bad_path, "title": "Bad", "content": "# Bad"},
        )
        assert bad_resp.status_code == 400, f"Expected 400 for {bad_path}"

    # Valid repo-relative path ingests cleanly, and second identical call returns unchanged
    r1 = client.post(
        "/api/v1/ingest/artifact-sync",
        json={
            "source_path": "docs/specs/arch.md",
            "title": "Architecture",
            "content": "# Architecture\n\n## Overview\nDetails.",
            "tags": ["arch"],
            "visibility": "private",
            "doc_kind": "spec",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "ingested"

    r2 = client.post(
        "/api/v1/ingest/artifact-sync",
        json={
            "source_path": "docs/specs/arch.md",
            "title": "Architecture",
            "content": "# Architecture\n\n## Overview\nDetails.",
            "tags": ["arch"],
            "visibility": "private",
            "doc_kind": "spec",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "unchanged"


def test_scanner_extracts_touched_markdown_artifacts_and_filters_noise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_scanner_module()

    ws = tmp_path / "repo"
    (ws / "docs" / "specs").mkdir(parents=True)
    (ws / "node_modules" / "pkg").mkdir(parents=True)

    design_md = ws / "docs" / "specs" / "design.md"
    design_md.write_text(
        "# Design Spec\n\n## Overview\n" + ("Detailed architecture notes. " * 25) + "\n\n## Details\nMore content.\n",
        encoding="utf-8",
    )
    already_md = ws / "docs" / "specs" / "already_ingested.md"
    already_md.write_text(
        "# Already Ingested\n\n## Section 1\n" + ("Existing specification body. " * 25) + "\n\n## Section 2\nEnd.\n",
        encoding="utf-8",
    )
    noise_nm = ws / "node_modules" / "pkg" / "README.md"
    noise_nm.write_text("# Package\n\n## Install\n" + ("npm install pkg. " * 40), encoding="utf-8")
    noise_changelog = ws / "CHANGELOG.md"
    noise_changelog.write_text("# Changelog\n\n## 1.0.0\n" + ("Fixed bug. " * 60), encoding="utf-8")
    tiny_md = ws / "docs" / "notes.md"
    tiny_md.write_text("# Notes\nToo short.", encoding="utf-8")

    claude_dir = tmp_path / "claude" / "proj"
    claude_dir.mkdir(parents=True)
    sess = claude_dir / "sess-art.jsonl"
    sess.write_text(
        json.dumps({"type": "user", "cwd": str(ws), "message": {"content": "Write the design spec and update already_ingested."}}) + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "cwd": str(ws),
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Write", "input": {"file_path": str(design_md)}},
                        {"type": "tool_use", "name": "Edit", "input": {"file_path": str(already_md)}},
                        {"type": "tool_use", "name": "Write", "input": {"file_path": str(noise_nm)}},
                        {"type": "tool_use", "name": "Write", "input": {"file_path": str(noise_changelog)}},
                        {"type": "tool_use", "name": "Write", "input": {"file_path": str(tiny_md)}},
                        {
                            "type": "tool_use",
                            "name": "mcp__homebrain__doc_ingest",
                            "input": {
                                "source_path": "docs/specs/already_ingested.md",
                                "title": "Already Ingested",
                                "tags": ["spec"],
                                "visibility": "private",
                            },
                        },
                        {"type": "text", "text": "Finished writing docs/specs/design.md and updating already_ingested.md."},
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    old_ts = time.time() - 3600
    os.utime(sess, (old_ts, old_ts))

    tracked_path = tmp_path / "tracked_docs.json"
    captured_payloads: list[dict] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": []}
        if method == "POST" and "/api/v1/ingest/session" in url and payload is not None:
            captured_payloads.append(payload)
            return {"added": 1, "skipped_by_triage": False, "ingested_docs": ["docs/specs/design.md"]}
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
        tracked_docs_path=tracked_path,
    )
    assert stats["scanned"] == 1
    assert len(captured_payloads) == 1
    cands = captured_payloads[0]["artifact_candidates"]
    assert [c["rel_path"] for c in cands] == ["docs/specs/design.md"]
    assert "local_path" not in cands[0]

    # Both explicitly ingested and orchestrator-ingested docs are registered locally in tracked_docs.json
    tracked = mod.load_tracked_docs(tracked_path)
    tracked_sources = {item["source_path"] for item in tracked["items"]}
    assert tracked_sources == {"docs/specs/already_ingested.md", "docs/specs/design.md"}


def test_tracked_docs_drift_sync_zero_overhead_when_unchanged_and_updates_on_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_scanner_module()

    doc_file = tmp_path / "roadmap.md"
    doc_file.write_text("# Roadmap\n\n## Phase 1\n- [ ] Initial step\n", encoding="utf-8")
    tracked_path = tmp_path / "tracked_docs.json"

    mod.register_tracked_doc(
        tracked_path,
        local_path=str(doc_file),
        source_path="docs/roadmap.md",
        title="Roadmap",
        tags=["roadmap"],
        visibility="private",
        doc_kind="roadmap",
    )

    sync_calls: list[dict] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "POST" and "/api/v1/ingest/artifact-sync" in url and payload is not None:
            sync_calls.append(payload)
            return {"status": "ingested", "source_path": payload["source_path"]}
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)

    # 1) Unchanged -> 0 HTTP calls
    res1 = mod.sync_tracked_docs("http://127.0.0.1:18765", tracked_docs_path=tracked_path)
    assert res1 == {"synced": 0, "unchanged": 1, "offline": 0, "failed": 0}
    assert sync_calls == []

    # 2) Edit 1 line locally -> syncs once and updates last_sha256
    doc_file.write_text("# Roadmap\n\n## Phase 1\n- [x] Initial step\n", encoding="utf-8")
    res2 = mod.sync_tracked_docs("http://127.0.0.1:18765", tracked_docs_path=tracked_path)
    assert res2 == {"synced": 1, "unchanged": 0, "offline": 0, "failed": 0}
    assert len(sync_calls) == 1
    assert sync_calls[0]["source_path"] == "docs/roadmap.md"
    assert "- [x] Initial step" in sync_calls[0]["content"]
    assert "local_path" not in sync_calls[0]

    # 3) Immediate re-run -> 0 HTTP calls again
    res3 = mod.sync_tracked_docs("http://127.0.0.1:18765", tracked_docs_path=tracked_path)
    assert res3 == {"synced": 0, "unchanged": 1, "offline": 0, "failed": 0}

    # 4) Delete local file -> marks offline=True without deleting remote archive
    doc_file.unlink()
    res4 = mod.sync_tracked_docs("http://127.0.0.1:18765", tracked_docs_path=tracked_path)
    assert res4 == {"synced": 0, "unchanged": 0, "offline": 1, "failed": 0}
    tracked_after = mod.load_tracked_docs(tracked_path)
    assert tracked_after["items"][0]["offline"] is True
