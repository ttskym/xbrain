"""P2-2b: proposal resolution — signal bookkeeping and the merged-memory payload rules.

The transaction itself (FOR UPDATE, archival, audit) is exercised on a scratch database in
tests/test_consolidation_integration.py; here we pin the pure rules it relies on.
"""

from __future__ import annotations

from pathlib import Path

from xbrain.consolidation_service import (
    ConsolidationError,
    ConsolidationService,
    build_merged_payload,
    signal_kind_of,
)
from xbrain.policy import ConsolidationPolicy

ROOT = Path(__file__).resolve().parents[1]


def test_signal_kind_classifies_the_second_signal() -> None:
    assert signal_kind_of(["shared_technical_tokens:3", "same_session"]) == "token_and_session"
    assert signal_kind_of(["shared_technical_tokens:2"]) == "token_only"
    assert signal_kind_of(["same_session"]) == "same_session_only"
    assert signal_kind_of([]) == "other"


def test_merged_payload_unions_lineage_sessions_tags_and_takes_the_strictest_visibility() -> None:
    a = {"data": "A", "user_id": "owner", "visibility": "family", "tags": ["home", "net"], "source": "MacBook:claude:s1",
         "merged_from": ["m0", "m1"], "source_sessions": ["s0", "s1"]}
    b = {"data": "B", "user_id": "owner", "visibility": "family", "tags": ["net", "work"], "source": "MacBook:claude:s2", "id": "b-id"}
    p = build_merged_payload("A + B", [a, b], ["a-id", "b-id"], run_id="run-7")
    assert p["data"] == "A + B" and p["role"] == "user" and p["user_id"] == "owner"
    assert p["source"] == "consolidation:run-7"
    assert sorted(p["merged_from"]) == ["b-id", "m0", "m1"]          # flattened to original ids, not the merged row
    assert sorted(p["source_sessions"]) == ["s0", "s1", "s2"]        # inherited so the same-session signal survives
    assert sorted(p["tags"]) == ["home", "net", "work"]
    assert p["visibility"] == "private"                              # a `work` tag forces private
    assert p["hash"] and len(p["hash"]) == 32 and p["norm_hash"] and len(p["norm_hash"]) == 64
    assert "text_lemmatized" in p and p["created_at"] == p["updated_at"]
    fam = build_merged_payload("x", [{**a, "tags": ["home"], "merged_from": []}], ["a-id"], run_id="r")
    assert fam["visibility"] == "family" and fam["merged_from"] == ["a-id"]


def test_service_rejects_mixed_owners_before_touching_the_db() -> None:
    svc = ConsolidationService(None, ConsolidationPolicy())
    try:
        build_merged_payload("x", [{"user_id": "a", "visibility": "private", "tags": []}, {"user_id": "b", "visibility": "private", "tags": []}], ["1", "2"])
    except ConsolidationError as exc:
        assert exc.status == 422 and exc.code == "user_mismatch"
    else:
        raise AssertionError("mixed owners must be refused")


def test_error_object_carries_http_status_and_code() -> None:
    err = ConsolidationError(409, "source_archived", "gone")
    assert (err.status, err.code, err.detail) == (409, "source_archived", "gone")
    assert "source_archived" in str(err)


async def test_resolve_proposal_allows_conflict_resolution_to_drop_losing_tokens() -> None:
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock, MagicMock

    import pytest

    def make_db(status: str, reason: str, proposed_content: str):
        s1, s2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
        row_proposal = {
            "id": "pppppppp-pppp-pppp-pppp-pppppppppppp",
            "status": status,
            "proposed_content": proposed_content,
            "reason": reason,
            "source_ids": [s1, s2],
            "run_id": None,
            "signal_kind": "token_and_session",
        }
        sources = [
            {"id": s1, "payload": {"data": "端口 8765，而非自研", "user_id": "owner", "visibility": "private", "tags": []}},
            {"id": s2, "payload": {"data": "端口 8766，使用官方方案", "user_id": "owner", "visibility": "private", "tags": []}},
        ]

        class FakeConn:
            async def execute(self, sql, params=()):
                cur = MagicMock()
                if "FROM pending_memory_merges WHERE id" in sql and "FOR UPDATE" in sql:
                    cur.fetchone = AsyncMock(return_value=row_proposal)
                elif "SELECT id::text AS id, payload FROM" in sql and "ANY" in sql:
                    cur.fetchall = AsyncMock(return_value=sources)
                elif "payload->>'data'" in sql:
                    cur.fetchall = AsyncMock(return_value=[{"data": s["payload"]["data"]} for s in sources])
                elif "payload->>'norm_hash'" in sql:
                    cur.fetchone = AsyncMock(return_value=None)
                elif "SET payload = payload || jsonb_build_object" in sql:
                    cur.fetchall = AsyncMock(return_value=[{"id": s1}, {"id": s2}])
                else:
                    cur.fetchone = AsyncMock(return_value={"id": "new-mid"})
                    cur.fetchall = AsyncMock(return_value=[])
                return cur

            @asynccontextmanager
            async def transaction(self):
                yield

        class FakeDB:
            @asynccontextmanager
            async def connection(self):
                yield FakeConn()

        return FakeDB()

    embedder = MagicMock()
    embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])

    # 1) Conflict resolution intentionally drops "非" and "8765" -> allowed
    svc_conflict = ConsolidationService(
        make_db("needs_decision", "conflict:端口 — 8766 为最新值", "端口 8766，使用官方方案"),
        ConsolidationPolicy(),
        embedder=embedder,
    )
    res = await svc_conflict.resolve_proposal(
        "pppppppp-pppp-pppp-pppp-pppppppppppp",
        action="approve",
        resolved_by="owner",
    )
    assert res["status"] == "approved" and res["merged_memory_id"]

    # 2) Non-conflict needs_decision (e.g. low_confidence) still enforces lossless_missing
    svc_non_conflict = ConsolidationService(
        make_db("needs_decision", "low_confidence:0.40", "端口 8766"),
        ConsolidationPolicy(),
        embedder=embedder,
    )
    with pytest.raises(ConsolidationError) as exc_info:
        await svc_non_conflict.resolve_proposal(
            "pppppppp-pppp-pppp-pppp-pppppppppppp",
            action="approve",
            resolved_by="owner",
        )
    assert exc_info.value.status == 422 and exc_info.value.code == "validation_failed"
