"""P1.6 §3: rescan observation. A session that has watermarks under *another* host but none under
this one is reported as `rescan_suspected` — by the server (GET list + POST response) and by the
scanner (stderr + one local notification). It is a warning, never a block.
"""

from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.mem_service import MemService
from xbrain.server import create_app

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"


# ---------------------------------------------------------------- server: MemService


def _svc(precheck_rows: list[dict[str, Any]]) -> tuple[MemService, MagicMock]:
    db = MagicMock()
    db.fetchall = AsyncMock(side_effect=lambda sql, params=(): [dict(r) for r in precheck_rows])
    db.execute = AsyncMock()
    svc = MemService(db=db, settings=MagicMock(), truth_service=MagicMock(), enable_mem0=False)
    return svc, db


async def test_find_rescan_suspects_only_reports_sessions_absent_under_this_host() -> None:
    rows = [{"agent_type": "claude", "session_id": "s1", "source_host": "OldMac", "last_line_offset": 540, "updated_at": "x"}]
    svc, db = _svc(rows)
    assert await svc.find_rescan_suspects("MacBook") == rows
    sql, params = db.fetchall.call_args.args
    assert "source_host <> %s" in sql and "NOT EXISTS" in sql
    assert params[:2] == ("MacBook", "MacBook") and params[0] == "MacBook"


async def test_upsert_watermark_flags_the_first_post_for_a_session_known_elsewhere() -> None:
    svc, db = _svc([{"source_host": "OldMac", "last_line_offset": 540}])
    out = await svc.upsert_watermark("MacBook", "claude", "s1", "/p.jsonl", 24, "")
    assert out["status"] == "ok" and out["last_line_offset"] == 24
    assert out["rescan_suspected"] is True and out["other_hosts"] == ["OldMac"]
    assert db.execute.await_count == 1  # the watermark is still written — observation never blocks


@pytest.mark.parametrize(
    "precheck",
    [
        [{"source_host": "MacBook", "last_line_offset": 3}, {"source_host": "OldMac", "last_line_offset": 9}],  # already ours
        [],  # brand-new session
    ],
    ids=["already-ours", "brand-new"],
)
async def test_upsert_watermark_does_not_flag_normal_sessions(precheck: list[dict[str, Any]]) -> None:
    svc, _ = _svc(precheck)
    out = await svc.upsert_watermark("MacBook", "claude", "s1", "/p.jsonl", 24, "")
    assert "rescan_suspected" not in out


# ---------------------------------------------------------------- server: API


def test_get_watermarks_carries_other_host_sessions() -> None:
    mem = MagicMock()
    mem.get_watermarks = AsyncMock(return_value=[])
    mem.find_rescan_suspects = AsyncMock(return_value=[{"agent_type": "claude", "session_id": "s1", "source_host": "OldMac", "last_line_offset": 540}])
    app = create_app(
        override_deps={
            "db": MagicMock(), "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
            "truth": MagicMock(), "doc": MagicMock(), "mem": mem, "nas_root": "/tmp",
        },
        manage_lifespan=False,
    )
    r = TestClient(app).get("/api/v1/watermarks?source_host=MacBook")
    assert r.status_code == 200
    body = r.json()
    assert body["watermarks"] == []
    assert body["other_host_sessions"][0]["source_host"] == "OldMac"  # incremental field; old scanners ignore it
    mem.find_rescan_suspects.assert_awaited_once_with("MacBook")


# ---------------------------------------------------------------- scanner


def _load_mod():
    spec = importlib.util.spec_from_file_location("scan_sessions_rescan", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_idle_claude_session(path: Path, n_msgs: int) -> None:
    lines = []
    for i in range(n_msgs):
        lines.append(json.dumps({"type": "summary", "summary": f"s{i}", "leafUuid": f"u{i}"}))
        role = "user" if i % 2 == 0 else "assistant"
        lines.append(json.dumps({"type": role, "message": {"content": f"message number {i} with enough text to be substantive"}}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))


def test_scan_reports_rescan_suspects_and_keeps_scanning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    mod = _load_mod()
    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    _write_idle_claude_session(claude_dir / "sess-a.jsonl", 3)

    notices: list[tuple[str, str]] = []
    ingests: list[int] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {
                "watermarks": [],
                "other_host_sessions": [{"agent_type": "claude", "session_id": "sess-a", "source_host": "OldMac", "last_line_offset": 540}],
            }
        if method == "POST" and "/api/v1/ingest/session" in url and payload is not None:
            ingests.append(len(payload["messages"]))
            return {"added": 0, "skipped_by_triage": True}
        if method == "POST" and "/api/v1/watermarks" in url and payload is not None:
            return {"status": "ok", "rescan_suspected": True, "other_hosts": ["OldMac"]}
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    stats = mod.scan(
        mode="live", limit_sessions=10, base_url="http://127.0.0.1:18765", host_id="MacBook", min_idle_minutes=20.0,
        claude_root=tmp_path / "claude", agy_root=tmp_path / "agy",
        notify_state_path=tmp_path / "notify.json", notify_fn=lambda title, msg: notices.append((title, msg)),
    )
    assert ingests == [3]  # the suspect did not block the scan
    assert stats["scanned"] == 1 and stats["rescan_suspected"] == 1
    captured = capsys.readouterr()
    assert "rescan_suspected: session=sess-a agent=claude other_host=OldMac other_offset=540" in captured.err
    assert "rescan_suspected=1" in captured.out  # the summary line (stdout) carries the counter
    assert len(notices) == 1 and "疑似" in notices[0][1] and "OldMac" in notices[0][1]


def test_scan_is_silent_when_no_session_is_known_elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    mod = _load_mod()
    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    _write_idle_claude_session(claude_dir / "sess-b.jsonl", 2)
    notices: list[tuple[str, str]] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": [], "other_host_sessions": []}
        if method == "POST" and "/api/v1/ingest/session" in url:
            return {"added": 0, "skipped_by_triage": True}
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    stats = mod.scan(
        mode="live", limit_sessions=10, base_url="http://127.0.0.1:18765", host_id="MacBook", min_idle_minutes=20.0,
        claude_root=tmp_path / "claude", agy_root=tmp_path / "agy",
        notify_state_path=tmp_path / "notify.json", notify_fn=lambda title, msg: notices.append((title, msg)),
    )
    assert stats["rescan_suspected"] == 0 and notices == []
    assert "rescan_suspected" not in capsys.readouterr().err.replace("rescan_suspected=0", "")


def test_scan_ignores_other_devices_own_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """prod-node's sessions show up as 'other host' for the MacBook and vice versa — that is two devices,
    not a rescan. Only a session this machine has on disk may be reported."""
    mod = _load_mod()
    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    _write_idle_claude_session(claude_dir / "mine.jsonl", 2)
    notices: list[tuple[str, str]] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {
                "watermarks": [{"agent_type": "claude", "session_id": "mine", "file_path": "x", "last_line_offset": 999, "last_sha256": "same"}],
                "other_host_sessions": [{"agent_type": "claude", "session_id": "other-device-sess", "source_host": "prod-node", "last_line_offset": 40}],
            }
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    stats = mod.scan(
        mode="live", limit_sessions=10, base_url="http://127.0.0.1:18765", host_id="MacBook", min_idle_minutes=20.0,
        claude_root=tmp_path / "claude", agy_root=tmp_path / "agy",
        notify_state_path=tmp_path / "notify.json", notify_fn=lambda title, msg: notices.append((title, msg)),
    )
    assert stats["rescan_suspected"] == 0 and notices == []
    assert "rescan_suspected: " not in capsys.readouterr().err
