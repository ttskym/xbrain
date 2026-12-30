"""P2-1b: C3 sleep consolidation — candidate rules, queue, strict merge and the lossless gate.

Design: docs/superpowers/specs/2026-12-05-c3-sleep-consolidation-design.md (§3, §5, §6, §8).
The DB is faked at the SQL level (rows keyed by query shape); the real PG path is covered by
tests/test_consolidation_integration.py on a scratch database.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from xbrain.consolidation_service import (
    PROCESSING_TIMEOUT_HOURS,
    ConsolidationService,
    MergeResult,
    build_clusters,
    classify_merge,
    cluster_fingerprint,
    consolidation_daily_loop,
    consolidation_due,
    consolidation_slot,
    full_refresh_due,
    lossless_missing,
    pair_fingerprint,
    pair_priority,
    second_signals,
    source_sessions_of,
    tally_queue_outcomes,
    technical_tokens,
    watermark_since,
)
from xbrain.policy import ConsolidationPolicy, ConsolidationRetention

NOW = datetime(2026, 12, 5, 4, 17, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- pure helpers


def test_fingerprint_is_order_independent() -> None:
    assert pair_fingerprint("a", "b") == pair_fingerprint("b", "a") != pair_fingerprint("a", "c")
    assert len(pair_fingerprint("a", "b")) == 64


def test_priority_penalises_failed_attempts_and_rewards_recency() -> None:
    fresh = NOW - timedelta(days=1)
    old = NOW - timedelta(days=120)
    base = pair_priority(0.10, fresh, attempts=0, now=NOW)
    assert pair_priority(0.10, fresh, attempts=3, now=NOW) > base            # failed before → later
    assert pair_priority(0.10, old, attempts=0, now=NOW) > base              # older → later
    assert pair_priority(0.05, old, attempts=0, now=NOW) < pair_priority(0.20, fresh, attempts=0, now=NOW)  # distance dominates
    # attempts saturates at 5
    assert pair_priority(0.1, fresh, attempts=5, now=NOW) == pair_priority(0.1, fresh, attempts=9, now=NOW)


def test_technical_tokens_are_numbers_paths_commands_and_identifiers_not_words() -> None:
    toks = technical_tokens("rsync 同步多个 src 目录时必须加 -R（--relative），否则 /Users/x/.config/xbrain 会被拍平；版本 v1.2.3 和端口 8765")
    assert {"rsync", "8765", "1.2.3", "-r", "--relative", "/users/x/.config/xbrain", "v1.2.3"} <= toks
    assert "src" not in toks  # too short / ordinary word
    assert "xbrain" in toks
    assert "需要" not in technical_tokens("需要 可以 通过 rsync")


def test_source_sessions_and_merged_lineage() -> None:
    plain = {"source": "MacBook:claude:sess-1"}
    assert source_sessions_of(plain) == {"sess-1"}
    merged = {"source": "consolidation:run-9", "source_sessions": ["sess-1", "sess-2"]}
    assert source_sessions_of(merged) == {"sess-1", "sess-2"}
    assert source_sessions_of({"source": "antigravity"}) == set()  # no session part → no signal


def test_second_signals_need_two_shared_tokens_or_a_shared_session() -> None:
    pol = ConsolidationPolicy()
    same_event = ("2026-11-18 Artex 见面会：议程有 3 个分享", {"source": "MacBook:claude:s1"})
    restated = ("Artex 见面会 2026-11-18 北京站，要做分享 PPT", {"source": "MacBook:claude:s1"})
    sigs = second_signals(same_event[0], same_event[1], restated[0], restated[1], pol)
    assert any(s.startswith("shared_technical_tokens") for s in sigs) and "same_session" in sigs
    # one shared token only, different sessions → no second signal → not a candidate
    a = ("ARTEX 部署在 VPS 198.51.100.10", {"source": "MacBook:claude:s1"})
    b = ("ARTEX 概念解释：两张图", {"source": "MacBook:claude:s2"})
    assert second_signals(a[0], a[1], b[0], b[1], pol) == []
    # same session alone is enough when allowed
    c = ("小米 NAS 扩容：2T×2 换 6T", {"source": "MacBook:claude:s9"})
    d = ("书房新装群晖 DS224+", {"source": "MacBook:claude:s9"})
    assert second_signals(c[0], c[1], d[0], d[1], pol) == ["same_session"]
    strict = ConsolidationPolicy(allow_same_session=False, min_shared_technical_tokens=1)
    assert second_signals(c[0], c[1], d[0], d[1], strict) == []


def test_lossless_gate_requires_every_number_identifier_and_negation() -> None:
    originals = ["端口 8765 不能用，改用 rsync -R", "Never delete the archive"]
    ok = "端口 8765 不能用，改用 rsync -R。Never delete the archive."
    assert lossless_missing(originals, ok) == []
    missing = lossless_missing(originals, "端口 8765 改用 rsync。Never delete the archive.")
    assert "不" in missing and "-r" in missing  # the negation marker and the flag were dropped
    assert lossless_missing(["a"], "") == ["a"]


def test_classify_merge_pending_conflict_low_confidence_too_long_lineage() -> None:
    pol = ConsolidationPolicy()
    originals = ["2026-11-18 Artex 见面会议程 3 个分享", "要做分享 PPT"]
    good = {"merged_content": "2026-11-18 Artex 见面会议程 3 个分享；要做分享 PPT", "confidence": 0.95, "conflicts": [], "notes": ""}
    r = classify_merge(parsed=good, originals=originals, lineage=2, policy=pol)
    assert (r.status, r.reason, r.missing) == ("pending", "", [])
    conflict = {"merged_content": "", "confidence": 0.9, "conflicts": [{"slot": "port", "values": ["8765", "8766"]}], "notes": ""}
    r = classify_merge(parsed=conflict, originals=["port 8765", "port 8766"], lineage=2, policy=pol)
    assert r.status == "needs_decision" and r.content == "" and "conflict" in r.reason and r.conflicts
    low = {**good, "confidence": 0.4}
    r = classify_merge(parsed=low, originals=originals, lineage=2, policy=pol)
    assert r.status == "needs_decision" and r.content == good["merged_content"] and "low_confidence" in r.reason
    r = classify_merge(parsed=low, originals=originals, lineage=2, policy=pol, min_confidence=0.3)
    assert r.status == "pending"
    long = {**good, "merged_content": good["merged_content"] + "细节" * 1000}
    r = classify_merge(parsed=long, originals=originals, lineage=2, policy=pol)
    assert r.status == "needs_decision" and "too_long" in r.reason and r.content  # draft kept for editing
    r = classify_merge(parsed=good, originals=originals, lineage=9, policy=pol)
    assert r.status == "needs_decision" and "lineage_exceeded" in r.reason and r.content
    lossy = {"merged_content": "Artex 见面会议程；要做分享 PPT", "confidence": 0.95, "conflicts": [], "notes": ""}
    r = classify_merge(parsed=lossy, originals=originals, lineage=2, policy=pol)
    assert r.status == "pending" and r.missing  # distilled text is no longer rejected; missing is recorded
    empty = {"merged_content": "", "confidence": 0.95, "conflicts": [], "notes": ""}
    r = classify_merge(parsed=empty, originals=originals, lineage=2, policy=pol)
    assert r.status == "needs_decision" and "no_content" in r.reason


# ---------------------------------------------------------------- service with a SQL-level fake


class _FakeCursor:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row

    async def fetchone(self) -> dict[str, Any] | None:
        return self.row


class _FakeConn:
    def __init__(self, db: "FakeDB") -> None:
        self.db = db

    async def __aenter__(self) -> "_FakeConn":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute(self, sql: str, params: Any = ()) -> _FakeCursor:
        self.db.statements.append((sql, params))
        return _FakeCursor({"locked": self.db.lock_answer} if "pg_try_advisory_lock" in sql else None)


class FakeDB:
    """Routes on query shape; records every statement. State: queue rows + proposals + memories."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, Any]] = []
        self.knn_rows: list[dict[str, Any]] = []
        self.memories: dict[str, dict[str, Any]] = {}
        self.queue: list[dict[str, Any]] = []
        self.proposals: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {}  # consolidation_state
        self.runs: list[dict[str, Any]] = []  # consolidation_runs
        self.backlog = 0
        self.lock_answer = True

    def connection(self) -> "_FakeConn":
        return _FakeConn(self)  # the dedicated connection the worker holds its advisory lock on

    async def open(self) -> None:  # the CLI opens/closes the pool around a run
        return None

    async def close(self) -> None:
        return None

    async def fetchall(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.statements.append((sql, params))
        if "reclaimed_stale_processing" in sql:  # processing rows older than the timeout go back to queued
            timeout = timedelta(hours=int(params[0])) if params else timedelta(hours=2)
            stale = [r for r in self.queue if r["status"] == "processing" and NOW - r.get("processed_at", NOW) >= timeout]
            for r in stale:
                r["status"], r["last_error"], r["attempts"] = "queued", "reclaimed_stale_processing", r["attempts"] + 1
            return [{"id": r["id"]} for r in stale]
        if "GROUP BY status, signals" in sql:
            out: dict[tuple[str, str], dict[str, Any]] = {}
            for r in self.queue:
                sig = r.get("signals")
                sig = json.dumps(sig if isinstance(sig, list) else json.loads(sig or "[]"))
                row = out.setdefault((r["status"], sig), {"status": r["status"], "signals": sig, "cnt": 0, "lossless": 0})
                row["cnt"] += 1
                row["lossless"] += 1 if str(r.get("last_error") or "").startswith("lossless_check_failed") else 0
            return list(out.values())
        if "<=>" in sql and "LIMIT" in sql:
            return [dict(r) for r in self.knn_rows]
        if "FROM xbrain_mem0" in sql and "payload" in sql:
            ids = params[0] if isinstance(params, (list, tuple)) else params
            return [{"id": i, "payload": dict(self.memories[i])} for i in ids if i in self.memories]
        if "FROM c3_consolidation_queue" in sql and "status = 'queued'" in sql and sql.strip().upper().startswith("SELECT"):
            rows = [dict(r) for r in self.queue if r["status"] == "queued"]
            return rows[: int(params[0])] if params else rows  # honour LIMIT
        if "status = 'expired'" in sql:  # enqueued_at older than the TTL in params; rows without it count as fresh
            ttl = timedelta(days=int(params[0])) if params else timedelta(days=180)
            stale = [r for r in self.queue if r["status"] == "queued" and NOW - r.get("enqueued_at", NOW) >= ttl]
            for r in stale:
                r["status"] = "expired"
            return [dict(r) for r in stale]
        return []

    async def fetchone(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
        self.statements.append((sql, params))
        if "SELECT value FROM consolidation_state" in sql:
            return {"value": self.state.get(params[0])}
        if "INSERT INTO consolidation_state" in sql:
            self.state[params[0]] = json.loads(params[1])
            return {"id": "state"}
        if "INSERT INTO consolidation_runs" in sql:
            row = {"id": f"run-{len(self.runs) + 1}", "mode": params[0], "status": "running", "detail": {}}
            self.runs.append(row)
            return {"id": row["id"]}
        if "count(*)" in sql and "archived" in sql and "xbrain_mem0" in sql:
            archived = [m for m in self.memories.values() if str(m.get("archived") or "false") == "true"]
            return {"cnt": len(archived), "oldest": min((m.get("archived_at") or m.get("updated_at") for m in archived), default=None)}
        if "count(*)" in sql and "c3_consolidation_queue" in sql and "'processing'" in sql:
            timeout = timedelta(hours=int(params[0])) if params else timedelta(hours=2)
            return {"cnt": sum(1 for r in self.queue if r["status"] == "processing" and NOW - r.get("processed_at", NOW) >= timeout)}
        if "count(*)" in sql and "pending_memory_merges" in sql:
            return {"cnt": self.backlog}
        if "count(*)" in sql and "c3_consolidation_queue" in sql:
            return {"cnt": sum(1 for r in self.queue if r["status"] == "queued")}
        if "INSERT INTO pending_memory_merges" in sql:
            key, source_ids, content, reason, conflicts, status = params[0], params[1], params[2], params[3], params[4], params[5]
            if any(p["cluster_key"] == key for p in self.proposals if p["status"] in ("pending", "needs_decision")):
                return None
            row = {"id": f"prop-{len(self.proposals) + 1}", "cluster_key": key, "status": status, "content": content, "reason": reason}
            self.proposals.append(row)
            return row
        if "INSERT INTO c3_consolidation_queue" in sql:
            fp, left, right, dist, signals, priority = params[:6]
            members = list(params[6]) if len(params) > 6 and params[6] else sorted({left, right})
            if any(r["fingerprint"] == fp and r["status"] in ("queued", "processing") for r in self.queue):
                return None
            row = {"id": f"q{len(self.queue) + 1}", "fingerprint": fp, "left_id": left, "right_id": right, "distance": dist,
                   "signals": signals, "priority": priority, "member_ids": members, "status": "queued", "attempts": 0, "enqueued_at": NOW}
            self.queue.append(row)
            return {"id": row["id"]}
        if "INSERT INTO consolidation_state" in sql:
            return {"id": "state"}
        return None

    async def execute(self, sql: str, params: Any = ()) -> None:
        self.statements.append((sql, params))
        s = " ".join(sql.split())
        if s.startswith("UPDATE c3_consolidation_queue SET status = %s"):
            status, error, _bump, qid = params[0], params[1], params[2], params[3]
            for r in self.queue:
                if r["id"] == qid:
                    r["status"], r["last_error"] = status, error
        if s.startswith("INSERT INTO consolidation_state"):
            self.state[params[0]] = json.loads(params[1])
        if s.startswith("UPDATE consolidation_runs SET status"):
            for r in self.runs:
                if r["id"] == params[-1]:
                    r["status"], r["detail"] = params[0], json.loads(params[-2])


def _mem(data: str, source: str = "MacBook:claude:s1", **extra: Any) -> dict[str, Any]:
    return {"data": data, "source": source, "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z", **extra}


def _svc(db: FakeDB, llm=None, policy: ConsolidationPolicy | None = None) -> ConsolidationService:
    return ConsolidationService(db, policy or ConsolidationPolicy(), llm=llm, now=lambda: NOW)


async def test_build_candidates_applies_distance_second_signal_and_priority_order() -> None:
    db = FakeDB()
    db.memories = {
        "a1": _mem("2026-11-18 Artex 见面会议程 3 个分享"), "a2": _mem("Artex 2026-11-18 要做分享 PPT"),
        "b1": _mem("小米 NAS 扩容 2T×2 换 6T", source="MacBook:claude:s2"), "b2": _mem("书房新装群晖 DS224+", source="MacBook:claude:s2"),
        "c1": _mem("ARTEX 部署 VPS", source="MacBook:claude:s3"), "c2": _mem("ARTEX 概念 两张图", source="MacBook:claude:s4"),
    }
    db.knn_rows = [
        {"left_id": "a1", "right_id": "a2", "dist": 0.18},   # shared tokens → candidate
        {"left_id": "b1", "right_id": "b2", "dist": 0.20},   # same session only → candidate
        {"left_id": "c1", "right_id": "c2", "dist": 0.10},   # 1 shared token, different sessions → dropped
        {"left_id": "a2", "right_id": "b1", "dist": 0.24},   # nothing shared → dropped
    ]
    out = await _svc(db).build_candidates("full", limit=10)
    cands = out["candidates"]
    pairs = {tuple(sorted((c.left_id, c.right_id))) for c in cands}
    assert pairs == {("a1", "a2"), ("b1", "b2")}
    assert out["stats"]["pairs_scanned"] == 4 and out["stats"]["within_coarse"] == 4 and out["stats"]["with_signal"] == 2
    # closer pair first; the pair with both signals carries both names
    first = cands[0]
    assert tuple(sorted((first.left_id, first.right_id))) == ("a1", "a2")
    assert "same_session" in first.signals and any(s.startswith("shared_technical_tokens") for s in first.signals)
    # coarse distance is a gate, not a sorter
    db.knn_rows.append({"left_id": "c1", "right_id": "a1", "dist": 0.29})
    assert all(tuple(sorted((c.left_id, c.right_id))) != ("a1", "c1") for c in (await _svc(db).build_candidates("full"))["candidates"])


async def test_incremental_mode_queries_only_new_or_changed_memories() -> None:
    db = FakeDB()
    db.knn_rows = []
    await _svc(db).build_candidates("incremental", since="2026-12-04T00:00:00Z")
    knn_sql = next(s for s, _ in db.statements if "<=>" in s)
    assert "updated_at" in knn_sql and "since" in knn_sql.lower()
    params = next(p for s, p in db.statements if "<=>" in s)
    assert "2026-12-04T00:00:00Z" in params


async def test_enqueue_is_idempotent_and_records_signals_priority() -> None:
    db = FakeDB()
    cands = (await _svc(db).build_candidates("full"))["candidates"] if db.knn_rows else []
    db.knn_rows = [{"left_id": "a1", "right_id": "a2", "dist": 0.18}]
    db.memories = {"a1": _mem("rsync -R 多目录", source="MacBook:claude:s1"), "a2": _mem("rsync --relative 多目录", source="MacBook:claude:s1")}
    cands = (await _svc(db).build_candidates("full"))["candidates"]
    assert len(cands) == 1
    n = await _svc(db).enqueue(cands)
    assert n == 1 and db.queue[0]["fingerprint"] == cands[0].fingerprint
    assert db.queue[0]["priority"] == cands[0].priority and db.queue[0]["signals"]
    sql = next(s for s, _ in db.statements if "INSERT INTO c3_consolidation_queue" in s)
    assert "ON CONFLICT" in sql and "DO NOTHING" in sql  # live-row fingerprint uniqueness makes re-enqueue a no-op


async def test_worker_merges_skips_archived_and_respects_backlog_and_llm_cap() -> None:
    db = FakeDB()
    db.memories = {
        "a1": _mem("2026-11-18 Artex 见面会议程 3 个分享"), "a2": _mem("Artex 2026-11-18 要做分享 PPT"),
        "b1": _mem("端口 8765 服务"), "b2": _mem("端口 8766 服务", source="MacBook:claude:s1"),
        "c1": _mem("已被归档的 rsync -R 经验", archived="true"), "c2": _mem("rsync -R 新经验"),
    }
    db.queue = [
        {"id": "q1", "fingerprint": pair_fingerprint("a1", "a2"), "left_id": "a1", "right_id": "a2", "status": "queued", "priority": 0.1, "attempts": 0},
        {"id": "q2", "fingerprint": pair_fingerprint("b1", "b2"), "left_id": "b1", "right_id": "b2", "status": "queued", "priority": 0.2, "attempts": 0},
        {"id": "q3", "fingerprint": pair_fingerprint("c1", "c2"), "left_id": "c1", "right_id": "c2", "status": "queued", "priority": 0.3, "attempts": 0},
    ]

    async def llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        user = payload["messages"][-1]["content"]
        if "8765" in user and "8766" in user:
            content = {"merged_content": "", "confidence": 0.9, "conflicts": [{"slot": "port", "values": ["8765", "8766"]}], "notes": ""}
        else:
            content = {"merged_content": "2026-11-18 Artex 见面会议程 3 个分享；要做分享 PPT", "confidence": 0.95, "conflicts": [], "notes": ""}
        return {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]}

    calls: list[int] = []
    llm_mock = llm

    async def counting_llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        calls.append(1)
        return await llm_mock(payload, task_type)

    report = await _svc(db, llm=counting_llm).process_queue()
    assert report["processed"] == 2 and report["llm_calls"] == 2 and report["skipped"] == 1  # archived pair skipped without LLM
    assert [p["status"] for p in db.proposals] == ["pending", "needs_decision"]
    statuses = {r["id"]: r["status"] for r in db.queue}
    assert statuses == {"q1": "done", "q2": "done", "q3": "skipped"}
    assert any("pg_try_advisory_lock" in s for s, _ in db.statements) and any("pg_advisory_unlock" in s for s, _ in db.statements)

    # backlog pauses generation unless forced; llm cap limits calls
    db2 = FakeDB()
    db2.memories = dict(db.memories)
    db2.queue = [{"id": f"x{i}", "fingerprint": f"f{i}", "left_id": "a1", "right_id": "a2", "status": "queued", "priority": 0.1 * i, "attempts": 0} for i in range(5)]
    db2.backlog = 20
    r = await _svc(db2, llm=counting_llm).process_queue()
    assert r["processed"] == 0 and r["paused_reason"] == "inbox_backlog"
    r = await _svc(db2, llm=counting_llm, policy=ConsolidationPolicy(max_llm_calls_per_run=2)).process_queue(force=True)
    assert r["processed"] == 2 and r["llm_calls"] == 2


async def test_worker_accepts_distilled_merge_without_lossless_rejection() -> None:
    db = FakeDB()
    db.memories = {"a1": _mem("端口 8765 不能用，改用 rsync -R"), "a2": _mem("端口 8765 rsync -R 不能用，已验证")}
    db.queue = [{"id": "q1", "fingerprint": pair_fingerprint("a1", "a2"), "left_id": "a1", "right_id": "a2", "status": "queued", "priority": 0.1, "attempts": 0}]

    async def distilled(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        return {"choices": [{"message": {"content": json.dumps({"merged_content": "端口 8765 改用 rsync -R（已验证）", "confidence": 0.95, "conflicts": [], "notes": ""})}}]}

    report = await _svc(db, llm=distilled).process_queue()
    assert report["processed"] == 1 and report["rejected"] == 0 and len(db.proposals) == 1


async def test_expire_stale_uses_policy_ttl() -> None:
    db = FakeDB()
    db.queue = [
        {"id": "old", "fingerprint": "f", "status": "queued", "attempts": 0, "enqueued_at": NOW - timedelta(days=60)},
        {"id": "live", "fingerprint": "g", "status": "queued", "attempts": 0, "enqueued_at": NOW - timedelta(days=3)},
    ]
    n = await _svc(db, policy=ConsolidationPolicy(queue_ttl_days=30)).expire_stale()
    sql, params = next((s, p) for s, p in db.statements if "expired" in s)
    assert n == 1 and params == (30,) and "days')::interval" in sql and "status = 'queued'" in sql
    assert [r["status"] for r in db.queue] == ["expired", "queued"]


def test_service_accepts_the_block_or_the_whole_policy() -> None:
    from xbrain.policy import PolicyConfig

    assert ConsolidationService(MagicMock(), ConsolidationPolicy()).policy.max_lineage == 8
    assert ConsolidationService(MagicMock(), PolicyConfig.default()).policy.min_confidence == 0.7


# ---------------------------------------------------------------- CLI safety rails (no database needed)


def test_cli_refuses_to_write_without_apply_and_matching_db_name(tmp_path, monkeypatch) -> None:
    import importlib.util

    monkeypatch.delenv("DATABASE_URL", raising=False)  # a shell with the production DSN exported must not leak into the test

    spec = importlib.util.spec_from_file_location("consolidate_c3", ROOT / "scripts" / "consolidate_c3.py")
    cli = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(cli)
    env = tmp_path / ".env"
    env.write_text("DATABASE_URL=postgresql://xbrain:pw@127.0.0.1:5432/xbrain\n", encoding="utf-8")
    common = ["--env", str(env), "--policy", str(ROOT / "policy.yaml")]
    # writing requires --apply …
    assert cli.main(["--mode", "full", "--apply", *common]) == 2
    # … and the database name must be spelled out and match (no accidental production write)
    assert cli.main(["--mode", "full", "--apply", "--db-name", "xbrain_test", *common]) == 2
    assert cli.main(["--mode", "full", "--env", str(tmp_path / "missing.env")]) == 2  # no DATABASE_URL
    assert watermark_since({"at": "2026-12-04T00:00:00Z"}) == "2026-12-04T00:00:00Z" and watermark_since(None) is None  # the service owns the watermark shape


async def test_disabled_policy_pauses_the_worker_before_lock_or_llm() -> None:
    db = FakeDB()
    db.queue = [{"id": "q1", "fingerprint": "f1", "left_id": "a1", "right_id": "a2", "status": "queued", "priority": 0.1, "attempts": 0}]
    calls: list[int] = []

    async def llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        calls.append(1)
        return {}

    report = await _svc(db, llm=llm, policy=ConsolidationPolicy(enabled=False)).process_queue()
    assert report["paused_reason"] == "disabled" and report["processed"] == 0 and calls == []
    assert not any("advisory" in s for s, _ in db.statements)  # no lock taken while disabled
    assert db.queue[0]["status"] == "queued"
    # the enqueue side is not blocked by the switch (recall/queueing is cheap and harmless); the worker is


# ---------------------------------------------------------------- P2-4: scheduling — auto mode, backlog gate, stale reclaim, ledgers


ART = {"a1": _mem("2026-11-18 Artex 见面会议程 3 个分享"), "a2": _mem("Artex 2026-11-18 要做分享 PPT")}
ART_PAIR = [{"left_id": "a1", "right_id": "a2", "dist": 0.18}]


async def _good_llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
    body = {"merged_content": "2026-11-18 Artex 见面会议程 3 个分享；要做分享 PPT", "confidence": 0.95, "conflicts": [], "notes": ""}
    return {"choices": [{"message": {"content": json.dumps(body, ensure_ascii=False)}}]}


def _queued(db: FakeDB, qid: str = "q1") -> dict[str, Any]:
    row = {"id": qid, "fingerprint": pair_fingerprint("a1", "a2"), "left_id": "a1", "right_id": "a2", "status": "queued", "priority": 0.1,
           "attempts": 0, "enqueued_at": NOW, "signals": json.dumps(["same_session"])}
    db.queue.append(row)
    return row


def _knn_params(db: FakeDB) -> list[tuple[Any, ...]]:
    return [p for s, p in db.statements if "<=>" in s]


def test_full_refresh_is_due_when_never_run_or_older_than_the_window() -> None:
    assert full_refresh_due(None, NOW, 30) == (True, "never")
    assert full_refresh_due((NOW - timedelta(days=29)).isoformat(), NOW, 30) == (False, "")
    assert full_refresh_due((NOW - timedelta(days=30)).isoformat(), NOW, 30) == (False, "")  # exactly 30 days is still fresh
    assert full_refresh_due((NOW - timedelta(days=30, seconds=1)).isoformat(), NOW, 30) == (True, "older_than_30d")
    assert full_refresh_due((NOW - timedelta(days=3)).isoformat(), NOW, 2)[0] is True         # the window is the policy's, not a constant
    assert full_refresh_due("not a timestamp", NOW, 30) == (True, "unreadable")                # an unreadable watermark counts as never


async def test_run_auto_enqueues_incremental_then_full_and_moves_every_watermark() -> None:
    db = FakeDB()
    db.memories = dict(ART)
    db.knn_rows = [dict(ART_PAIR[0])]
    report = await _svc(db, llm=_good_llm).run("auto")
    assert report["paused_reason"] == "" and report["full_refresh"] is True and report["errors"] == 0
    assert report["scanned"] == 2 and report["enqueued"] == 1      # both scans see the pair; the second insert is a no-op
    assert report["scans"]["incremental"]["enqueued"] == 1 and report["scans"]["full"]["enqueued"] == 0
    assert report["processed"] == 1 and report["proposals"] == 1 and report["llm_calls"] == 1
    knn = _knn_params(db)
    assert len(knn) == 2 and knn[0][1:] == (None, None) and knn[1][1:] == (None, None)  # no watermark yet: the incremental scan is a full one
    assert set(db.state) == {"last_incremental_at", "last_full_at", "last_success_at"}
    assert db.state["last_full_at"]["enqueued"] == 0 and db.state["last_incremental_at"]["scanned"] == 1
    assert db.state["last_success_at"]["run_id"] == "run-1"
    run = db.runs[0]
    assert run["mode"] == "auto" and run["status"] == "done"
    assert run["detail"]["full_refresh"] is True and run["detail"]["archive"]["archived"] == 0
    assert run["detail"]["archive"]["purge_recommended"] is False and run["detail"]["paused_reason"] == ""
    assert db.queue[0]["status"] == "done"


async def test_run_auto_skips_the_full_scan_while_the_last_one_is_fresh() -> None:
    db = FakeDB()
    db.memories = dict(ART)
    db.knn_rows = [dict(ART_PAIR[0])]
    full_at = (NOW - timedelta(days=5)).isoformat()
    inc_at = (NOW - timedelta(days=1)).isoformat()
    db.state = {"last_full_at": {"at": full_at, "enqueued": 9}, "last_incremental_at": {"at": inc_at}}
    report = await _svc(db, llm=_good_llm).run("auto")
    assert report["full_refresh"] is False and set(report["scans"]) == {"incremental"}
    knn = _knn_params(db)
    assert len(knn) == 1 and knn[0][1:] == (inc_at, inc_at)       # only the incremental scan, from its watermark
    assert db.state["last_full_at"] == {"at": full_at, "enqueued": 9}  # untouched: no full scan ran
    assert db.state["last_incremental_at"]["at"] != inc_at and "last_success_at" in db.state
    assert db.runs[0]["detail"]["full_refresh"] is False


async def test_run_pauses_before_enqueueing_when_the_inbox_is_full_unless_forced() -> None:
    db = FakeDB()
    db.memories = dict(ART)
    db.knn_rows = [dict(ART_PAIR[0])]
    db.backlog = 20
    calls: list[int] = []

    async def llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        calls.append(1)
        return await _good_llm(payload, task_type)

    report = await _svc(db, llm=llm).run("auto")
    assert report["paused_reason"] == "inbox_backlog" and report["enqueued"] == 0 and report["processed"] == 0 and calls == []
    assert not any("INSERT INTO c3_consolidation_queue" in s for s, _ in db.statements)  # nothing enqueued …
    assert not any("<=>" in s for s, _ in db.statements)                                 # … and not even recalled
    assert db.state == {}                                                                # no watermark, no success
    assert db.runs[0]["detail"]["paused_reason"] == "inbox_backlog"                      # the pause is on the run row
    assert db.runs[0]["status"] == "done" and db.runs[0]["detail"]["archive"]["archived"] == 0
    forced = await _svc(db, llm=llm).run("auto", force=True)
    assert forced["paused_reason"] == "" and forced["enqueued"] == 1 and forced["processed"] == 1 and len(calls) == 1


async def test_run_with_no_new_memories_still_drains_the_queue_and_moves_the_watermark() -> None:
    db = FakeDB()
    db.memories = dict(ART)
    db.knn_rows = []  # nothing new to pair
    queued = _queued(db)
    fresh = (NOW - timedelta(hours=1)).isoformat()
    db.state = {"last_full_at": {"at": fresh}, "last_incremental_at": {"at": fresh}}
    report = await _svc(db, llm=_good_llm).run("auto")
    assert report["enqueued"] == 0 and report["processed"] == 1 and report["llm_calls"] == 1 and report["proposals"] == 1
    assert queued["status"] == "done"
    assert db.state["last_incremental_at"]["enqueued"] == 0 and db.state["last_incremental_at"]["at"] != fresh  # the scan did run
    assert db.state["last_full_at"] == {"at": fresh}


async def test_run_records_a_crash_on_the_run_row_and_leaves_the_success_watermark_alone() -> None:
    db = FakeDB()
    db.knn_rows = [{"left_id": "a1", "right_id": "a2", "dist": "not a number"}]
    with pytest.raises((TypeError, ValueError)):
        await _svc(db).run("auto")
    assert len(db.runs) == 1 and db.runs[0]["status"] == "failed" and "not a number" in db.runs[0]["detail"]["error"]
    assert db.state == {}  # nothing succeeded, so no watermark says otherwise
    with pytest.raises(Exception) as e:
        await _svc(db).run("weekly")
    assert getattr(e.value, "code", "") == "bad_mode" and db.runs == [db.runs[0]]  # refused before any run row opens


async def test_worker_reclaims_pairs_stuck_in_processing_for_too_long() -> None:
    db = FakeDB()
    db.memories = dict(ART)
    stuck = {"id": "stuck", "fingerprint": pair_fingerprint("a1", "a2"), "left_id": "a1", "right_id": "a2", "status": "processing", "priority": 0.1,
             "attempts": 1, "enqueued_at": NOW - timedelta(days=1), "processed_at": NOW - timedelta(hours=PROCESSING_TIMEOUT_HOURS, minutes=5), "last_error": ""}
    live = {**stuck, "id": "live", "fingerprint": pair_fingerprint("b1", "b2"), "left_id": "b1", "right_id": "b2", "processed_at": NOW - timedelta(minutes=30)}
    db.queue = [stuck, live]
    assert PROCESSING_TIMEOUT_HOURS == 2
    assert await _svc(db).reclaim_stale_processing() == 1
    assert stuck["status"] == "queued" and stuck["attempts"] == 2 and stuck["last_error"] == "reclaimed_stale_processing"
    assert live["status"] == "processing" and live["attempts"] == 1  # a row another worker may still own is left alone
    sql, params = next((s, p) for s, p in db.statements if "reclaimed_stale_processing" in s)
    assert params == (PROCESSING_TIMEOUT_HOURS,) and "status = 'processing'" in sql and "attempts = attempts + 1" in sql

    # the worker does it first thing under its lock, so a crashed run cannot clog the queue for good
    stuck.update(status="processing", attempts=1)
    report = await _svc(db, llm=_good_llm).process_queue()
    assert report["processed"] == 1 and stuck["status"] == "done"
    order = [s for s, _ in db.statements]
    lock_at = next(i for i, s in enumerate(order) if "pg_try_advisory_lock" in s)
    worker_order = order[lock_at:]  # statements of this worker pass only (the direct reclaim call above is still in the list)
    assert worker_order[0].find("pg_try_advisory_lock") >= 0 and "reclaimed_stale_processing" in worker_order[1]
    # … but never while disabled or while another worker holds the lock (those rows may be legitimately in flight)
    db.queue = [{**stuck, "status": "processing"}]
    db.lock_answer = False
    assert (await _svc(db).process_queue())["paused_reason"] == "worker_lock_held" and db.queue[0]["status"] == "processing"
    assert (await _svc(db, policy=ConsolidationPolicy(enabled=False)).process_queue())["paused_reason"] == "disabled"


def test_queue_outcomes_are_tallied_per_second_signal_kind() -> None:
    rows = [
        {"status": "done", "signals": '["shared_technical_tokens:2", "same_session"]', "cnt": 2, "lossless": 0},
        {"status": "skipped", "signals": '["shared_technical_tokens:3", "same_session"]', "cnt": 3, "lossless": 2},
        {"status": "skipped", "signals": '["same_session"]', "cnt": 1, "lossless": 1},
        {"status": "queued", "signals": '["shared_technical_tokens:2"]', "cnt": 5, "lossless": 0},
        {"status": "failed", "signals": "[]", "cnt": 1, "lossless": 0},
        {"status": "processing", "signals": None, "cnt": 1, "lossless": 0},
    ]
    out = {r["signal_kind"]: r for r in tally_queue_outcomes(rows)}
    assert set(out) == {"token_and_session", "token_only", "same_session_only", "other"}
    assert out["token_and_session"] == {"signal_kind": "token_and_session", "queued": 0, "processing": 0, "done": 2, "skipped": 3,
                                        "skipped_lossless": 2, "failed": 0, "expired": 0, "total": 5, "proposal_rate": 0.4}
    assert out["same_session_only"] == {"signal_kind": "same_session_only", "queued": 0, "processing": 0, "done": 0, "skipped": 1,
                                        "skipped_lossless": 1, "failed": 0, "expired": 0, "total": 1, "proposal_rate": 0.0}
    assert out["token_only"]["queued"] == 5 and out["token_only"]["total"] == 5 and out["token_only"]["proposal_rate"] is None  # nothing settled yet
    assert out["other"] == {"signal_kind": "other", "queued": 0, "processing": 1, "done": 0, "skipped": 0, "skipped_lossless": 0,
                            "failed": 1, "expired": 0, "total": 2, "proposal_rate": 0.0}


async def test_status_reports_queue_outcomes_and_the_live_archive_snapshot() -> None:
    db = FakeDB()
    _queued(db)
    db.queue.append({"id": "q2", "fingerprint": "f2", "left_id": "b1", "right_id": "b2", "status": "skipped", "attempts": 0,
                     "signals": json.dumps(["shared_technical_tokens:2", "same_session"]), "last_error": "lossless_check_failed: missing 8765"})
    db.memories = {"gone": _mem("已归档", archived="true", archived_at="2026-06-01T00:00:00Z")}
    st = await _svc(db, policy=ConsolidationPolicy(retention=ConsolidationRetention(archive_age_warn_days=90))).status()
    outcomes = {o["signal_kind"]: o for o in st["queue_outcomes"]}
    assert outcomes["same_session_only"]["queued"] == 1 and outcomes["token_and_session"]["skipped_lossless"] == 1
    sql = next(s for s, _ in db.statements if "GROUP BY status, signals" in s)
    assert "lossless_check_failed" in sql and "FROM c3_consolidation_queue" in sql  # the D2 gap: pairs turned down before the inbox
    assert st["archive"] == {"archived": 1, "oldest_age_days": 187, "purge_recommended": True, "warn_count": 5000, "warn_age_days": 90}
    assert st["state"] == {"last_incremental_at": None, "last_full_at": None, "last_success_at": None}


def test_cli_auto_dry_run_reports_the_plan_and_writes_nothing(tmp_path, monkeypatch) -> None:
    import importlib.util

    monkeypatch.delenv("DATABASE_URL", raising=False)
    spec = importlib.util.spec_from_file_location("consolidate_c3_auto", ROOT / "scripts" / "consolidate_c3.py")
    cli = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(cli)
    db = FakeDB()
    db.memories = dict(ART)
    db.knn_rows = [dict(ART_PAIR[0])]
    db.state = {"last_full_at": {"at": "2026-12-01T00:00:00Z"}, "last_incremental_at": {"at": "2026-12-05T00:00:00Z"}}
    monkeypatch.setattr(cli, "Database", lambda dsn: db)
    env = tmp_path / ".env"
    env.write_text("DATABASE_URL=postgresql://xbrain:pw@127.0.0.1:5432/xbrain\n", encoding="utf-8")
    out_path = tmp_path / "report.json"
    rc = cli.main(["--mode", "auto", "--dry-run", "--env", str(env), "--policy", str(ROOT / "policy.yaml"), "--out", str(out_path), "--sample", "1"])
    assert rc == 0
    assert db.runs == [] and not any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for s, _ in db.statements)
    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["mode"] == "auto" and report["dry_run"] is True and report["db"] == "xbrain"
    assert report["plan"] == {"incremental_since": "2026-12-05T00:00:00Z", "full_due": False, "full_refresh_reason": "", "last_full_at": "2026-12-01T00:00:00Z",
                              "backlog_open": 0, "backlog_limit": 20, "paused_by_backlog": False, "reclaimable_processing": 0}
    assert set(report["scans"]) == {"incremental"} and report["candidates_total"] == 1 and len(report["sample"]) == 1
    assert report["stats"] == {k: v for k, v in report["scans"]["incremental"].items() if k != "candidates_total"}  # the API's original top-level shape
    with pytest.raises(SystemExit) as e:
        cli.main(["--mode", "weekly"])
    assert e.value.code == 2  # argparse rejects unknown modes


def test_cli_policy_path_follows_policy_config_path_from_env(tmp_path, monkeypatch) -> None:
    """The server resolves POLICY_CONFIG_PATH from .env; the CLI must read the same file.

    Regression for the 2026-12-23→29 drift: the server (and the console's policy edits) used
    ~/.xbrain/policy.yaml while the nightly CLI silently read the repo's template copy, so
    auto_approve_clean never applied to the nightly run.
    """
    import importlib.util

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POLICY_CONFIG_PATH", raising=False)
    spec = importlib.util.spec_from_file_location("consolidate_c3_policy", ROOT / "scripts" / "consolidate_c3.py")
    cli = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(cli)

    live = tmp_path / "live-policy.yaml"
    live.write_text("consolidation:\n  enabled: true\n  auto_approve_clean: true\n", encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text(f"DATABASE_URL=postgresql://xbrain:pw@127.0.0.1:5432/xbrain\nPOLICY_CONFIG_PATH={live}\n", encoding="utf-8")

    assert cli._resolve_policy_path(None, cli._load_env(env)) == (live, "POLICY_CONFIG_PATH")
    explicit = tmp_path / "explicit.yaml"
    assert cli._resolve_policy_path(explicit, cli._load_env(env)) == (explicit, "--policy")  # an explicit flag still wins
    assert cli._resolve_policy_path(None, {})[0] == ROOT / "policy.yaml"  # no env var → the repo template, as before

    # end-to-end: the dry-run report carries the flag from the env-pointed file, not the template
    db = FakeDB()
    db.memories = dict(ART)
    db.knn_rows = [dict(ART_PAIR[0])]
    monkeypatch.setattr(cli, "Database", lambda dsn: db)
    out_path = tmp_path / "report.json"
    rc = cli.main(["--mode", "auto", "--dry-run", "--env", str(env), "--out", str(out_path), "--sample", "0"])
    assert rc == 0 and json.loads(out_path.read_text(encoding="utf-8"))["policy"]["auto_approve_clean"] is True


def test_classify_merge_preserves_recommended_draft_and_notes_on_conflict() -> None:
    pol = ConsolidationPolicy()
    parsed = {
        "merged_content": "C3 最终决定集成官方 mem0ai SDK，而非纯自研管线。",
        "confidence": 0.9,
        "conflicts": [{"slot": "通道③最终选型", "values": ["尚未拍板", "集成官方 mem0ai SDK"]}],
        "notes": "两条均来自 11 月 27 日讨论，后者为最终拍板结论，建议以 mem0ai 方案为准。",
    }
    r = classify_merge(parsed=parsed, originals=["a", "b"], lineage=2, policy=pol)
    assert r.status == "needs_decision"
    assert r.content == "C3 最终决定集成官方 mem0ai SDK，而非纯自研管线。"
    assert "conflict:通道③最终选型" in r.reason
    assert "后者为最终拍板结论" in r.reason


async def test_merge_pair_enriches_conflict_with_active_truths() -> None:
    db = MagicMock()
    db.fetchall = AsyncMock(
        return_value=[
            {
                "key": "project.xbrain.arch",
                "title": "xBrain 架构",
                "content": "C3 使用官方 mem0ai SDK + CognitiveOrchestrator 统一提取。",
                "dist": 0.18,
            }
        ]
    )
    embedder = MagicMock()
    embedder.embed_passages = AsyncMock(return_value=[[0.1] * 1024])

    seen_tasks: list[str] = []

    async def fake_llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        seen_tasks.append(task_type)
        if task_type == "bulk_ingest":
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "merged_content": "",
                                    "confidence": 0.85,
                                    "conflicts": [{"slot": "通道③方案", "values": ["未拍板", "mem0ai"]}],
                                    "notes": "存在演进差异",
                                }
                            )
                        }
                    }
                ]
            }
        # reasoning refinement pass receives current_authoritative_truths
        user_msg = json.loads(payload["messages"][1]["content"])
        assert len(user_msg["current_authoritative_truths"]) == 1
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "merged_content": "C3 已拍板集成官方 mem0ai SDK，并由 CognitiveOrchestrator 统一写入。",
                                "confidence": 0.95,
                                "conflicts": [{"slot": "通道③选型演进", "values": ["早期未拍板", "最终用 mem0ai"]}],
                                "notes": "结合当前真值，C3 已落地 mem0ai + CognitiveOrchestrator 方案。",
                            }
                        )
                    }
                }
            ]
        }

    svc = ConsolidationService(db, ConsolidationPolicy(), llm=fake_llm, embedder=embedder)
    res = await svc.merge_pair(
        {"data": "尚未最终拍板", "source": "MacBook:claude:s1", "created_at": "2026-11-27T09:00:00Z"},
        {"data": "最终决定用 mem0ai SDK", "source": "MacBook:claude:s1", "created_at": "2026-11-27T08:25:00Z"},
        left_id="11111111-1111-1111-1111-111111111111",
        right_id="22222222-2222-2222-2222-222222222222",
    )
    assert seen_tasks == ["bulk_ingest", "reasoning"]
    assert res.status == "needs_decision"
    assert "CognitiveOrchestrator" in res.content
    assert "结合当前真值" in res.reason


def test_technical_tokens_ignores_slash_pairs_but_keeps_real_paths() -> None:
    from xbrain.consolidation_service import technical_tokens

    tokens = technical_tokens("配 custom_fact_extraction_prompt/custom_update_memory_prompt 与 /tmp/foo.log 和 ~/project/xbrain")
    assert "/custom_update_memory_prompt" not in tokens
    assert "custom_fact_extraction_prompt" in tokens
    assert "custom_update_memory_prompt" in tokens
    assert "/tmp/foo.log" in tokens
    assert "~/project/xbrain" in tokens


def test_build_merged_payload_inherits_entity_path_and_kind() -> None:
    from xbrain.consolidation_service import build_merged_payload

    payload = build_merged_payload(
        "merged fact",
        sources=[
            {"user_id": "default", "entity_path": "inbox", "kind": "cases", "tags": ["a"]},
            {"user_id": "default", "entity_path": "project/xbrain", "kind": "patterns", "tags": ["b"]},
            {"user_id": "default", "entity_path": "project/xbrain", "kind": "cases", "tags": []},
        ],
        source_ids=["id-1", "id-2", "id-3"],
        run_id="run-123",
    )
    assert payload["entity_path"] == "project/xbrain"
    assert payload["kind"] == "patterns"
    assert payload["source"] == "consolidation:run-123"

    fallback_payload = build_merged_payload(
        "merged inbox only",
        sources=[
            {"user_id": "default", "entity_path": "", "kind": "cases"},
            {"user_id": "default", "entity_path": "inbox"},
        ],
        source_ids=["id-4", "id-5"],
    )
    assert fallback_payload["entity_path"] == ""
    assert fallback_payload["kind"] == "cases"
    assert fallback_payload["source"] == "consolidation:manual"


def test_process_queue_auto_approves_clean_when_enabled() -> None:
    async def _run() -> None:
        conn = MagicMock()
        conn.execute = AsyncMock(return_value=None)
        lock_cur = MagicMock()
        lock_cur.fetchone = AsyncMock(return_value={"locked": True})

        async def _conn_exec(sql: str, *_args: Any) -> Any:
            if "pg_try_advisory_lock" in sql:
                return lock_cur
            return None

        conn.execute = AsyncMock(side_effect=_conn_exec)
        conn_ctx = MagicMock()
        conn_ctx.__aenter__ = AsyncMock(return_value=conn)
        conn_ctx.__aexit__ = AsyncMock(return_value=False)

        db = MagicMock()
        db.connection = MagicMock(return_value=conn_ctx)

        async def _fetchone(sql: str, *_args: Any) -> Any:
            if "COUNT(*)" in sql:
                return {"cnt": 0}
            if "INSERT INTO pending_memory_merges" in sql:
                return {"id": "prop-1"}
            return None

        async def _fetchall(sql: str, *_args: Any) -> Any:
            if "FROM c3_consolidation_queue" in sql and "status = 'queued'" in sql:
                return [
                    {
                        "id": "q-1",
                        "left_id": "id-1",
                        "right_id": "id-2",
                        "attempts": 0,
                        "fingerprint": "fp-1",
                        "distance": 0.08,
                        "signals": "[]",
                    },
                    {
                        "id": "q-2",
                        "left_id": "id-3",
                        "right_id": "id-4",
                        "attempts": 0,
                        "fingerprint": "fp-2",
                        "distance": 0.12,
                        "signals": "[]",
                    },
                ]
            return []

        db.fetchone = AsyncMock(side_effect=_fetchone)
        db.fetchall = AsyncMock(side_effect=_fetchall)
        db.execute = AsyncMock(return_value=None)

        svc = ConsolidationService(db, ConsolidationPolicy(auto_approve_clean=True))
        svc.reclaim_stale_processing = AsyncMock(return_value=0)  # type: ignore[method-assign]
        svc.expire_stale = AsyncMock(return_value=0)  # type: ignore[method-assign]
        svc.load_payloads = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "id-1": {"data": "fact a", "archived": "false"},
                "id-2": {"data": "fact b", "archived": "false"},
                "id-3": {"data": "fact c", "archived": "false"},
                "id-4": {"data": "fact d", "archived": "false"},
            }
        )
        svc.merge_group = AsyncMock(  # type: ignore[method-assign]
            side_effect=[
                MergeResult(status="pending", content="clean merge", reason="same", conflicts=[]),
                MergeResult(status="needs_decision", content="conflict merge", reason="diff", conflicts=["port"]),
            ]
        )
        svc.resolve_proposal = AsyncMock(return_value={"status": "approved"})  # type: ignore[method-assign]

        report = await svc.process_queue()
        assert report["auto_approved"] == 1
        assert report["proposals"] == 1
        svc.resolve_proposal.assert_awaited_once_with("prop-1", action="approve", resolved_by="auto_consolidation")

    asyncio.run(_run())


# ---------------------------------------------------------------- 2026-12-30: daily in-server scheduler


def _local(y: int, mo: int, d: int, h: int, mi: int) -> datetime:
    """A wall-clock time in the machine's local zone (what daily_at is compared against)."""
    return datetime(y, mo, d, h, mi).astimezone()


def test_consolidation_slot_and_due_table() -> None:
    before = _local(2026, 12, 30, 4, 16)   # today's 04:17 has not happened yet
    at = _local(2026, 12, 30, 4, 17)       # exactly the slot
    assert consolidation_slot(before, "04:17") == _local(2026, 12, 29, 4, 17)
    assert consolidation_slot(at, "04:17") == _local(2026, 12, 30, 4, 17)
    assert consolidation_slot(_local(2026, 12, 30, 23, 59), "00:00") == _local(2026, 12, 30, 0, 0)
    assert consolidation_slot(_local(2026, 12, 30, 0, 0), "23:59") == _local(2026, 12, 29, 23, 59)

    assert consolidation_due(at, "04:17", None) is True                             # never ran → due
    assert consolidation_due(at, "04:17", _local(2026, 12, 29, 4, 17)) is True      # only yesterday's run → today's slot is due
    assert consolidation_due(at, "04:17", _local(2026, 12, 30, 4, 17)) is False     # a run at the slot satisfies it
    assert consolidation_due(at, "04:17", _local(2026, 12, 30, 4, 18)) is False     # a later run satisfies it
    assert consolidation_due(at, "04:17", _local(2026, 12, 30, 1, 0)) is True       # a run before the slot belongs to the previous window
    assert consolidation_due(before, "04:17", _local(2026, 12, 29, 4, 17)) is False # before the slot, yesterday's ran
    assert consolidation_due(before, "04:17", _local(2026, 12, 29, 3, 0)) is True   # yesterday's run predates yesterday's slot → catch up


class _StubDB:
    def __init__(self, last: datetime | None) -> None:
        self.last = last

    async def fetchone(self, sql: str, params: Any = ()) -> dict[str, Any]:
        return {"last": self.last}


class _StubSvc:
    """Duck-typed stand-in for ConsolidationService: only policy / db / run are touched."""

    def __init__(self, policy: ConsolidationPolicy, last_run_at: datetime | None, now, *, fail_times: int = 0) -> None:
        self.policy = policy
        self.db = _StubDB(last_run_at)
        self.runs: list[tuple[str, bool]] = []
        self._now = now
        self._fail_times = fail_times

    async def run(self, mode: str, force: bool = False) -> dict[str, Any]:
        self.runs.append((mode, force))
        if self._fail_times > 0:
            self._fail_times -= 1
            raise RuntimeError("llm down")
        self.db.last = self._now()
        return {"run_id": "r1", "processed": 1, "proposals": 0, "auto_approved": 1, "paused_reason": ""}


async def _spin(task: asyncio.Task, ticks: int = 20) -> None:
    for _ in range(ticks):
        await asyncio.sleep(0.01)


async def test_daily_loop_runs_auto_once_per_slot() -> None:
    now = _local(2026, 12, 30, 5, 0)  # today's 04:17 slot passed; only yesterday ran
    svc = _StubSvc(ConsolidationPolicy(daily_at="04:17"), _local(2026, 12, 29, 4, 18), lambda: now)
    task = asyncio.create_task(consolidation_daily_loop(
        svc, startup_delay_seconds=0, interval_seconds=0.01, now=lambda: now, is_busy=lambda: False))
    try:
        await _spin(task)
        assert svc.runs == [("auto", False)]  # ran once, second ticks saw the slot satisfied
        assert not task.done()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_daily_loop_skips_when_disabled_or_busy() -> None:
    now = _local(2026, 12, 30, 5, 0)
    disabled = _StubSvc(ConsolidationPolicy(daily_at="04:17", enabled=False), None, lambda: now)
    busy = _StubSvc(ConsolidationPolicy(daily_at="04:17"), None, lambda: now)
    for svc, is_busy in ((disabled, False), (busy, True)):
        task = asyncio.create_task(consolidation_daily_loop(
            svc, startup_delay_seconds=0, interval_seconds=0.01, now=lambda: now, is_busy=lambda v=is_busy: v))
        try:
            await _spin(task)
            assert svc.runs == []
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_daily_loop_survives_a_failing_run_and_retries_next_tick() -> None:
    now = _local(2026, 12, 30, 5, 0)
    svc = _StubSvc(ConsolidationPolicy(daily_at="04:17"), None, lambda: now, fail_times=1)
    task = asyncio.create_task(consolidation_daily_loop(
        svc, startup_delay_seconds=0, interval_seconds=0.01, now=lambda: now, is_busy=lambda: False))
    try:
        await _spin(task)
        assert svc.runs == [("auto", False), ("auto", False)]  # failed once, retried, then satisfied
        assert not task.done()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


# ---------------------------------------------------------------- 2026-12-30: group merge (clusters)


def test_build_clusters_groups_connected_members_and_respects_size_cap() -> None:
    edges = [("a", "b", 0.18), ("b", "c", 0.2), ("c", "a", 0.22), ("d", "e", 0.24)]
    clusters = build_clusters(edges, max_cluster_size=6)
    by_members = {tuple(sorted(c["member_ids"])) for c in clusters}
    assert by_members == {("a", "b", "c"), ("d", "e")}

    # over the cap: keep the core around the most central member
    edges2 = [("a", "b", 0.10), ("b", "c", 0.11), ("c", "d", 0.12), ("d", "e", 0.30), ("e", "a", 0.31)]
    capped = build_clusters(edges2, max_cluster_size=3)
    assert len(capped) == 1
    assert len(capped[0]["member_ids"]) == 3
    assert set(capped[0]["member_ids"]) <= {"a", "b", "c", "d", "e"}


def test_cluster_fingerprint_is_order_insensitive() -> None:
    assert cluster_fingerprint(["b", "a", "c"]) == cluster_fingerprint(["a", "c", "b"])
    assert cluster_fingerprint(["a", "b"]) != cluster_fingerprint(["a", "c"])
    assert len(cluster_fingerprint(["a", "b"])) == 64


async def test_build_candidates_returns_clusters_and_enqueue_stores_members() -> None:
    db = FakeDB()
    db.memories = {
        "a1": _mem("2026-11-18 Artex 见面会议程 3 个分享"), "a2": _mem("Artex 2026-11-18 要做分享 PPT"),
        "a3": _mem("Artex 2026-11-18 分享 PPT 议程"),
    }
    db.knn_rows = [
        {"left_id": "a1", "right_id": "a2", "dist": 0.18},
        {"left_id": "a2", "right_id": "a3", "dist": 0.19},
        {"left_id": "a1", "right_id": "a3", "dist": 0.2},
    ]
    out = await _svc(db).build_candidates("full", limit=10)
    cands = out["candidates"]
    assert len(cands) == 1  # one cluster, not three pairs
    assert cands[0].member_ids == ["a1", "a2", "a3"]
    assert cands[0].fingerprint == cluster_fingerprint(["a1", "a2", "a3"])
    n = await _svc(db).enqueue(cands)
    assert n == 1
    assert db.queue[0]["member_ids"] == ["a1", "a2", "a3"]
    assert "member_ids" in next(s for s, _ in db.statements if "INSERT INTO c3_consolidation_queue" in s)


def test_classify_merge_no_longer_rejects_lossy_and_group_merge_accepts_many() -> None:
    pol = ConsolidationPolicy()
    parsed = {"merged_content": "Artex 见面会：3 个分享 + 分享 PPT 议程", "confidence": 0.95, "conflicts": [], "notes": ""}
    r = classify_merge(parsed=parsed, originals=["2026-11-18 Artex 见面会议程 3 个分享", "要做分享 PPT"], lineage=2, policy=pol)
    assert r.status == "pending"  # no lossless rejection anymore
    long_parsed = {**parsed, "merged_content": parsed["merged_content"] + "细节" * 500}
    assert classify_merge(parsed=long_parsed, originals=["a"], lineage=2, policy=pol).status == "needs_decision"


async def test_merge_group_sends_all_members_to_llm_and_distills() -> None:
    captured: list[dict[str, Any]] = []

    async def llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        captured.append(payload)
        body = {"merged_content": "合并结论：Artex 见面会 3 个分享，要做 PPT 议程", "confidence": 0.95, "conflicts": [], "notes": ""}
        return {"choices": [{"message": {"content": json.dumps(body, ensure_ascii=False)}}]}

    members = [
        ("a1", {"data": "2026-11-18 Artex 见面会议程 3 个分享", "created_at": "2026-12-01T00:00:00Z"}),
        ("a2", {"data": "Artex 2026-11-18 要做分享 PPT", "created_at": "2026-12-01T00:00:00Z"}),
        ("a3", {"data": "Artex 见面会 PPT 议程", "created_at": "2026-12-01T00:00:00Z"}),
    ]
    svc = ConsolidationService(FakeDB(), ConsolidationPolicy(), llm=llm, now=lambda: NOW)
    res = await svc.merge_group(members)
    assert res.status == "pending"
    user = json.loads(captured[0]["messages"][1]["content"])
    assert "memories" in user and len(user["memories"]) == 3
    assert "distill" in captured[0]["messages"][0]["content"].lower() or "提炼" in captured[0]["messages"][0]["content"]
