"""B-R5 (spec §7, §10.1 D1): legacy protocol rejection."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import yaml
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- §10.1 legacy protocol -> 400


def _client(tmp_path, with_mem=None):
    from xbrain.server import create_app

    mem = with_mem or MagicMock()
    mem.record_legacy_client_hit = AsyncMock(return_value={"hits": 1})
    if with_mem is None:
        mem.ingest_session = AsyncMock()  # must never be reached on the legacy path
    app = create_app(
        override_deps={
            "db": MagicMock(), "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
            "truth": MagicMock(), "doc": MagicMock(), "mem": mem, "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    return TestClient(app), mem


def test_ingest_without_explicit_writes_is_rejected_and_counted(tmp_path) -> None:
    client, mem = _client(tmp_path)
    r = client.post("/api/v1/ingest/session", json={
        "messages": [{"role": "user", "content": "hi"}], "session_id": "sess-old", "source_host": "old-mac", "agent_type": "claude",
        "already_wrote_kb": True,  # v1 scanner shape: no explicit_writes
    })
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "legacy_protocol_rejected"
    mem.record_legacy_client_hit.assert_awaited_once_with("old-mac", "claude", "sess-old")
    mem.ingest_session.assert_not_awaited()  # rejected before any routing


def test_ingest_with_explicit_writes_still_accepted(tmp_path) -> None:
    mem = MagicMock()
    mem.record_legacy_client_hit = AsyncMock()
    mem.ingest_session = AsyncMock(return_value={"added": 0, "queued_reviews": 0, "memories": [], "skipped_by_triage": True})
    client, _ = _client(tmp_path, with_mem=mem)
    r = client.post("/api/v1/ingest/session", json={
        "messages": [{"role": "user", "content": "hi"}], "session_id": "sess-v2", "source_host": "mac", "agent_type": "claude",
        "already_wrote_kb": True, "explicit_writes": {"truth_keys": [], "doc_paths": [], "short_term_scopes": [], "memory_count": 0},
    })
    assert r.status_code == 200
    mem.record_legacy_client_hit.assert_not_awaited()


def test_scanner_always_sends_explicit_writes() -> None:
    src = (REPO / "scripts" / "scan_sessions.py").read_text(encoding="utf-8")
    assert '"explicit_writes": rich.get("explicit_writes")' in src


def test_policy_yaml_dropped_the_expired_legacy_scanner_exception() -> None:
    policy = yaml.safe_load((REPO / "policy.yaml").read_text(encoding="utf-8"))
    ids = [x["id"] for x in policy["compat_exceptions"]]
    assert "legacy-scanner-bool" not in ids
    assert ids == []  # end of B-R6: rrf-score-alias removed (D5), oversized-truth-allowlist removed after the split (D6-A closed)
