"""B-R2 (spec §3.5): scanner advances the watermark per batch and never lets one 503 batch
block the other sessions."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scan_sessions_wm", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_claude_session(path: Path, n_msgs: int) -> None:
    lines = []
    for i in range(n_msgs):
        role = "user" if i % 2 == 0 else "assistant"
        lines.append(json.dumps({"type": role, "message": {"content": f"message number {i} with enough text to be substantive"}}))
        if i == 0:
            lines.append(json.dumps({"type": "summary", "summary": "skipped line"}))  # non-message line
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))


def _write_agy_session(path: Path, n_msgs: int) -> None:
    lines = []
    for i in range(n_msgs):
        if i % 2 == 0:
            lines.append(json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": f"<USER_REQUEST>agy question {i} substantive</USER_REQUEST>"}))
        else:
            lines.append(json.dumps({"type": "PLANNER_RESPONSE", "content": f"agy answer {i} substantive", "tool_calls": []}))
        if i == 0:
            lines.append(json.dumps({"type": "GENERIC"}))  # skipped line
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))


def test_parsers_report_absolute_offset_after_each_message(tmp_path: Path) -> None:
    mod = _load_mod()
    f = tmp_path / "sess.jsonl"
    _write_claude_session(f, 3)  # lines: msg0, summary, msg1, msg2
    rich = mod.parse_claude_file(f, start_offset=0)
    assert len(rich["messages"]) == 3
    assert rich["message_offsets"] == [1, 3, 4]
    assert rich["new_offset"] == 4

    g = tmp_path / "transcript.jsonl"
    _write_agy_session(g, 3)  # lines: user0, GENERIC, planner1, user2
    rich_agy = mod.parse_antigravity_file(g, start_offset=0)
    assert len(rich_agy["messages"]) == 3
    assert rich_agy["message_offsets"] == [1, 3, 4]


def test_scan_advances_watermark_after_each_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_mod()
    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    _write_claude_session(claude_dir / "sess-a.jsonl", 30)  # 2 batches: 24 + 6

    wm_posts: list[int] = []
    ingests: list[int] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": []}
        if method == "POST" and "/api/v1/ingest/session" in url and payload is not None:
            ingests.append(len(payload["messages"]))
            return {"added": 0, "skipped_by_triage": False}
        if method == "POST" and "/api/v1/watermarks" in url and payload is not None:
            wm_posts.append(int(payload["last_line_offset"]))
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    stats = mod.scan(mode="live", limit_sessions=10, base_url="http://127.0.0.1:18765", host_id="h", min_idle_minutes=20.0, claude_root=tmp_path / "claude", agy_root=tmp_path / "agy")
    assert ingests == [24, 6]
    # first batch committed at the line after message 24 (= line 25: msg0, summary, msg1..msg24), then the final offset (31 lines)
    assert wm_posts == [25, 31]
    assert stats["scanned"] == 1 and stats["transient"] == 0


def test_intermediate_watermark_carries_empty_sha_so_a_503_batch_is_retried_next_round(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B-R2 review bug 1: an intermediate post must never stamp the whole-file sha, otherwise the
    next round's `last_sha256 == sha` short-circuit skips the file and the held batch is lost."""
    mod = _load_mod()
    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    sess = claude_dir / "sess-a.jsonl"
    _write_claude_session(sess, 30)  # 2 batches: 24 + 6
    real_sha = hashlib.sha256(sess.read_bytes()).hexdigest()

    wm_store: dict[str, dict] = {}
    wm_posts: list[dict] = []
    ingests: list[tuple[str, int]] = []
    fail_batch_2 = True

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        nonlocal fail_batch_2
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": list(wm_store.values())}
        if method == "POST" and "/api/v1/ingest/session" in url and payload is not None:
            ingests.append((payload["session_id"], len(payload["messages"])))
            if fail_batch_2 and len(payload["messages"]) == 6:
                raise urllib.error.HTTPError(url, 503, "Service Unavailable", None, None)
            return {"added": 0, "skipped_by_triage": False}
        if method == "POST" and "/api/v1/watermarks" in url and payload is not None:
            row = {k: payload[k] for k in ("agent_type", "session_id", "file_path", "last_line_offset", "last_sha256")}
            wm_store[payload["session_id"]] = row
            wm_posts.append(dict(row))
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    kwargs = dict(mode="live", limit_sessions=10, base_url="http://127.0.0.1:18765", host_id="h", min_idle_minutes=20.0, claude_root=tmp_path / "claude", agy_root=tmp_path / "agy")

    stats1 = mod.scan(**kwargs)
    assert stats1["transient"] == 1
    assert wm_posts == [{"agent_type": "claude", "session_id": "sess-a", "file_path": str(sess), "last_line_offset": 25, "last_sha256": ""}]
    assert ingests == [("sess-a", 24), ("sess-a", 6)]

    # Round 2: the file is unchanged (closed session) — the stored watermark must NOT short-circuit it.
    fail_batch_2 = False
    ingests.clear()
    wm_posts.clear()
    stats2 = mod.scan(**kwargs)
    assert ingests == [("sess-a", 6)]  # batch 1 not re-sent, held batch 2 recovered
    assert wm_posts[-1]["last_line_offset"] == 31 and wm_posts[-1]["last_sha256"] == real_sha
    assert stats2["scanned"] == 1 and stats2["transient"] == 0


def test_scan_503_holds_failed_batch_watermark_but_does_not_block_other_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_mod()
    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    _write_claude_session(claude_dir / "sess-a.jsonl", 30)  # batch 2 will 503
    _write_claude_session(claude_dir / "sess-b.jsonl", 3)  # must still be scanned

    wm_posts: dict[str, list[int]] = {}
    ingested_sessions: list[str] = []
    notified: list[str] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET" and "/api/v1/watermarks" in url:
            return {"watermarks": []}
        if method == "POST" and "/api/v1/ingest/session" in url and payload is not None:
            ingested_sessions.append(payload["session_id"])
            if payload["session_id"] == "sess-a" and len(payload["messages"]) == 6:
                raise urllib.error.HTTPError(url, 503, "Service Unavailable", None, None)
            return {"added": 0, "skipped_by_triage": False}
        if method == "POST" and "/api/v1/watermarks" in url and payload is not None:
            wm_posts.setdefault(payload["session_id"], []).append(int(payload["last_line_offset"]))
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    monkeypatch.setattr(mod, "notify_with_cooldown", lambda **kw: notified.append(kw.get("key", "")))
    stats = mod.scan(mode="live", limit_sessions=10, base_url="http://127.0.0.1:18765", host_id="h", min_idle_minutes=20.0, claude_root=tmp_path / "claude", agy_root=tmp_path / "agy")
    # sess-a: first batch committed (line 25), second batch held -> no advance to 31, no global break
    assert wm_posts.get("sess-a") == [25]
    assert wm_posts.get("sess-b") == [4]
    assert "sess-b" in ingested_sessions
    assert stats["transient"] == 1 and stats["failed"] == 0
    assert notified == []  # a transient 503 is not an ingest failure


def test_scan_connection_error_still_stops_global_and_notifies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_mod()
    claude_dir = tmp_path / "claude" / "proj1"
    claude_dir.mkdir(parents=True)
    _write_claude_session(claude_dir / "sess-a.jsonl", 3)
    _write_claude_session(claude_dir / "sess-b.jsonl", 3)
    notified: list[str] = []
    wm_posts: list[int] = []

    def fake_http_json(method: str, url: str, payload: dict | None = None, timeout: float = 120.0) -> dict:
        if method == "GET":
            return {"watermarks": []}
        if method == "POST" and "/api/v1/ingest/session" in url:
            raise urllib.error.URLError("connection refused")
        if method == "POST" and "/api/v1/watermarks" in url and payload is not None:
            wm_posts.append(int(payload["last_line_offset"]))
        return {"status": "ok"}

    monkeypatch.setattr(mod, "_http_json", fake_http_json)
    monkeypatch.setattr(mod, "notify_with_cooldown", lambda **kw: notified.append(kw.get("key", "")))
    stats = mod.scan(mode="live", limit_sessions=10, base_url="http://127.0.0.1:18765", host_id="h", min_idle_minutes=20.0, claude_root=tmp_path / "claude", agy_root=tmp_path / "agy")
    assert stats["failed"] == 1 and stats["scanned"] == 0
    assert wm_posts == []  # nothing advanced
    assert "scan_ingest_failed" in notified
