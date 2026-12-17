"""P2-1c: the real SQL paths of C3 consolidation on a scratch PostgreSQL + pgvector database.

Skipped unless ``XBRAIN_TEST_DATABASE_URL`` points at a *scratch* database (never production):
the fixture applies ``sql/001_init.sql``, creates a mem0-shaped table and synthetic memories, and
truncates everything it owns. Run on prod-node:

    XBRAIN_TEST_DATABASE_URL=postgresql://xbrain:<pw>@127.0.0.1:5432/xbrain_p21_test .venv/bin/pytest tests/test_consolidation_integration.py -q
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import math
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from xbrain.consolidation_service import ConsolidationService, pair_fingerprint
from xbrain.mem_service import norm_hash
from xbrain.db import Database
from xbrain.policy import ConsolidationPolicy

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("XBRAIN_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="set XBRAIN_TEST_DATABASE_URL to a scratch pgvector database")


def _db_name(dsn: str) -> str:
    return dsn.rsplit("/", 1)[-1].split("?")[0] if "/" in dsn else dsn


# 2026-12-07: a mis-derived DSN once pointed this suite at the production database and the fixture below
# truncated six tables. The database *name* is the last gate, checked here at import time and again inside
# the fixture (against the server's own answer, not the string): anything not ending in _test is refused.
if DSN and not _db_name(DSN).endswith("_test"):
    pytest.exit(f"REFUSED: XBRAIN_TEST_DATABASE_URL points at database {_db_name(DSN)!r}; this suite truncates its tables and only runs on a scratch database named *_test", returncode=4)
DIM = 1024
NOW = datetime.now(timezone.utc)


def _vec(theta: float, axis: int = 0) -> list[float]:
    """Unit vector at angle theta in the (axis, axis+1) plane: cos distance to theta=0 is 1-cos(theta)."""
    v = [0.0] * DIM
    v[axis] = math.cos(theta)
    v[axis + 1] = math.sin(theta)
    return v


def _payload(data: str, session: str, **extra: Any) -> dict[str, Any]:
    # production-shaped: the unified C3 writer always stores hash + norm_hash (the exact-dup key)
    return {
        "data": data, "user_id": "owner", "visibility": "private", "role": "user",
        "source": f"MacBook:claude:{session}", "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z",
        "hash": hashlib.md5(data.encode("utf-8")).hexdigest(), "norm_hash": norm_hash(data), **extra,
    }


async def _insert_memory(db: Database, mid: uuid.UUID, vec: list[float], payload: dict[str, Any]) -> None:
    await db.execute(
        "INSERT INTO xbrain_mem0 (id, vector, payload) VALUES (%s, %s::vector, %s::jsonb)",
        (str(mid), json.dumps(vec), json.dumps(payload, ensure_ascii=False)),
    )


@pytest.fixture
async def scratch():
    # The pool registers the vector type on connect, so the extension must exist before `open()`.
    import psycopg

    raw = await psycopg.AsyncConnection.connect(DSN)
    try:
        await raw.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await raw.commit()  # DDL on a fresh connection is rolled back on close otherwise
    finally:
        await raw.close()
    db = Database(DSN)
    await db.open()
    actual = (await db.fetchone("SELECT current_database() AS name"))["name"]
    if not str(actual).endswith("_test"):  # what the server says we are connected to, not what the DSN claims
        await db.close()
        pytest.exit(f"REFUSED: connected to database {actual!r}; this suite truncates its tables and only runs on a scratch database named *_test", returncode=4)
    await db.ensure_schema(ROOT / "sql" / "001_init.sql")
    # mem0 creates this table on first use; the consolidation service only reads it, so a mem0-shaped stand-in is enough
    await db.execute(
        "CREATE TABLE IF NOT EXISTS xbrain_mem0 (id uuid PRIMARY KEY, vector vector(1024), payload jsonb)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS xbrain_mem0_hnsw_idx ON xbrain_mem0 USING hnsw (vector vector_cosine_ops)"
    )
    for t in TABLES:
        await db.execute(f"TRUNCATE {t}")
    ids = {k: uuid.uuid4() for k in ("a1", "a2", "b1", "b2", "c1", "c2", "d1", "d2")}
    rows = [
        # same event restated: 2 shared tokens + same session, distance 0.044
        ("a1", _vec(0.0), _payload("2026-11-18 Artex 见面会议程 3 个分享", "s-a")),
        ("a2", _vec(0.3), _payload("Artex 2026-11-18 北京站，要做分享 PPT", "s-a")),
        # same session only (no shared token), distance 0.02
        ("b1", _vec(0.5), _payload("小米 NAS 扩容：2T×2 换 6T", "s-b")),
        ("b2", _vec(0.7), _payload("书房新装群晖 DS224+", "s-b")),
        # close but no signal at all (different sessions, nothing shared), distance 0.02, other subspace
        ("c1", _vec(0.1, axis=100), _payload("周会纪要：下季度排期", "s-c1")),
        ("c2", _vec(0.3, axis=100), _payload("下午茶推荐：楼下的咖啡", "s-c2")),
        # an archived twin must never be recalled
        ("d1", _vec(0.2, axis=200), _payload("rsync -R 多目录 同步", "s-d", archived="true")),
        ("d2", _vec(0.4, axis=200), _payload("rsync -R 多目录 同步（复述）", "s-d")),
    ]
    for key, vec, payload in rows:
        await _insert_memory(db, ids[key], vec, payload)
    try:
        yield db, ids
    finally:
        for t in TABLES:
            await db.execute(f"TRUNCATE {t}")
        await db.close()


TABLES = ("c3_consolidation_queue", "pending_memory_merges", "consolidation_runs", "consolidation_state", "consolidation_audit", "xbrain_mem0")


async def _counts(db: Database) -> dict[str, int]:
    out = {}
    for t in TABLES:
        row = await db.fetchone(f"SELECT count(*) AS cnt FROM {t}")
        out[t] = int(row["cnt"])
    return out


def _stub_llm(log: list[str]):
    async def llm(payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        user = json.loads(payload["messages"][-1]["content"])
        log.append(task_type)
        if "NAS" in user["memory_a"]["text"] or "NAS" in user["memory_b"]["text"]:
            body = {"merged_content": "", "confidence": 0.9, "conflicts": [{"slot": "device", "values": ["小米 NAS 扩容", "群晖 DS224+"]}], "notes": ""}
        else:
            body = {"merged_content": "2026-11-18 Artex 见面会议程 3 个分享；北京站；要做分享 PPT", "confidence": 0.95, "conflicts": [], "notes": ""}
        return {"choices": [{"message": {"content": json.dumps(body, ensure_ascii=False)}}]}

    return llm


async def test_full_recall_enqueue_worker_and_idempotency(scratch) -> None:
    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy(), now=lambda: NOW)
    fp = lambda a, b: pair_fingerprint(str(ids[a]), str(ids[b]))  # noqa: E731

    # ---- recall (real lateral kNN + archived filter + second signal)
    out = await svc.build_candidates("full")
    got = {c.fingerprint for c in out["candidates"]}
    assert got == {fp("a1", "a2"), fp("b1", "b2")}, [ (c.left_id[:8], c.right_id[:8], round(c.distance, 3), c.signals) for c in out["candidates"]]
    assert out["stats"]["with_signal"] == 2 and out["stats"]["within_coarse"] >= 2
    # the archived twin never appears, the no-signal pair never appears even though it is closer (0.02)
    assert all(ids["d2"] not in (uuid.UUID(c.left_id), uuid.UUID(c.right_id)) for c in out["candidates"])
    assert fp("c1", "c2") not in got and fp("a2", "b1") not in got

    # ---- dry run writes nothing
    before = await _counts(db)
    await svc.sample_pairs(out["candidates"], 2)
    assert await _counts(db) == before

    # ---- enqueue + idempotent re-enqueue (partial unique index)
    assert await svc.enqueue(out["candidates"]) == 2
    assert await svc.enqueue(out["candidates"]) == 0
    assert await svc.queue_depth() == 2

    # ---- worker: a-pair merges, b-pair conflicts → proposal; LLM via the router shape, task_type bulk_ingest
    log: list[str] = []
    run_id = await svc.start_run("full")
    report = await ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm(log), now=lambda: NOW).process_queue(run_id=run_id)
    assert report["processed"] == 2 and report["llm_calls"] == 2 and report["proposals"] == 2 and report["paused_reason"] == ""
    assert log == ["bulk_ingest", "bulk_ingest"]
    rows = await db.fetchall("SELECT cluster_key, status, proposed_content, reason, source_ids, run_id::text AS run_id FROM pending_memory_merges ORDER BY created_at")
    by_key = {r["cluster_key"]: r for r in rows}
    assert by_key[fp("a1", "a2")]["status"] == "pending" and "Artex" in by_key[fp("a1", "a2")]["proposed_content"]
    assert by_key[fp("b1", "b2")]["status"] == "needs_decision" and by_key[fp("b1", "b2")]["reason"].startswith("conflict")
    assert sorted(str(x) for x in by_key[fp("a1", "a2")]["source_ids"]) == sorted([str(ids["a1"]), str(ids["a2"])])
    assert by_key[fp("a1", "a2")]["run_id"] == run_id
    assert await svc.queue_depth() == 0
    assert (await db.fetchall("SELECT status FROM c3_consolidation_queue")) and all(r["status"] == "done" for r in await db.fetchall("SELECT status FROM c3_consolidation_queue"))
    await svc.finish_run(run_id, report)
    run = await db.fetchone("SELECT status, processed, proposals, llm_calls FROM consolidation_runs WHERE id = %s::uuid", (run_id,))
    assert run["status"] == "done" and run["processed"] == 2 and run["proposals"] == 2 and run["llm_calls"] == 2

    # ---- re-running the worker is a no-op; memories untouched (approval is P2-2)
    again = await ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm(log)).process_queue()
    assert again["processed"] == 0 and len(await db.fetchall("SELECT id FROM pending_memory_merges")) == 2
    assert (await _counts(db))["xbrain_mem0"] == 8


async def test_incremental_recall_only_pairs_new_memories_and_reads_the_watermark(scratch) -> None:
    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy())
    fresh = str(uuid.uuid4())
    ts = (NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    await _insert_memory(db, uuid.UUID(fresh), _vec(0.15), _payload("Artex 2026-11-18 补充：口号与合影", "s-a", updated_at=ts, created_at=ts))
    out = await svc.build_candidates("incremental", since=(NOW - timedelta(hours=1)).isoformat())
    pairs = {tuple(sorted((c.left_id, c.right_id))) for c in out["candidates"]}
    assert all(fresh in p for p in pairs) and len(pairs) == 2  # pairs with a1 and a2, nothing among the old ones
    await svc.set_state("last_incremental_at", {"at": ts})
    assert (await svc.get_state("last_incremental_at"))["at"] == ts


async def test_expire_stale_and_worker_lock(scratch) -> None:
    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy(queue_ttl_days=30))
    cands = (await svc.build_candidates("full"))["candidates"]
    assert await svc.enqueue(cands) == 2
    assert await svc.expire_stale() == 0
    await db.execute("UPDATE c3_consolidation_queue SET enqueued_at = now() - interval '200 days'")
    assert await svc.expire_stale() == 2 and await svc.queue_depth() == 0
    # re-enqueue after expiry is allowed (the unique index only covers live rows)
    assert await svc.enqueue(cands) == 2

    other = Database(DSN)
    await other.open()
    try:
        async with other.connection() as conn:
            cur = await conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (7920251,))
            assert (await cur.fetchone())["locked"]
            report = await svc.process_queue()
            assert report["paused_reason"] == "worker_lock_held" and report["processed"] == 0
            await conn.execute("SELECT pg_advisory_unlock(%s)", (7920251,))
    finally:
        await other.close()
    assert (await svc.process_queue())["processed"] == 0  # queue was emptied by expiry above


async def test_backlog_pauses_generation_unless_forced(scratch) -> None:
    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy(inbox_backlog_limit=2))
    cands = (await svc.build_candidates("full"))["candidates"]
    await svc.enqueue(cands)
    for i in range(2):
        await db.execute(
            "INSERT INTO pending_memory_merges (cluster_key, source_ids, status) VALUES (%s, %s::uuid[], 'pending')",
            (f"open-{i}", [str(ids['c1'])],),
        )
    assert await svc.inbox_backlog() == 2
    paused = await ConsolidationService(db, ConsolidationPolicy(inbox_backlog_limit=2), llm=_stub_llm([])).process_queue()
    assert paused["paused_reason"] == "inbox_backlog" and paused["processed"] == 0
    forced = await ConsolidationService(db, ConsolidationPolicy(inbox_backlog_limit=2), llm=_stub_llm([])).process_queue(force=True)
    assert forced["paused_reason"] == "" and forced["processed"] == 2


# ---------------------------------------------------------------- P2-2: approval transaction


class _FakeEmbedder:
    async def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        return [_vec(0.02) for _ in texts]


async def _open_proposals(svc: ConsolidationService) -> list[dict[str, Any]]:
    return (await svc.list_proposals("open"))["items"]


async def _make_proposal(db: Database, key: str, source_ids: list[str], content: str, status: str = "pending", signal_kind: str = "other") -> str:
    row = await db.fetchone(
        "INSERT INTO pending_memory_merges (cluster_key, source_ids, proposed_content, status, signal_kind) "
        "VALUES (%s, %s::uuid[], %s, %s, %s) RETURNING id::text AS id",
        (key, source_ids, content, status, signal_kind),
    )
    return row["id"]


async def test_resolve_approve_reject_idempotency_and_guards(scratch) -> None:
    from xbrain.consolidation_service import ConsolidationError

    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm([]), embedder=_FakeEmbedder(), now=lambda: NOW)
    out = await svc.build_candidates("full")
    await svc.enqueue(out["candidates"])
    run_id = await svc.start_run("full")
    rep = await svc.process_queue(run_id=run_id)
    await svc.finish_run(run_id, rep)
    items = await _open_proposals(svc)
    a = next(i for i in items if i["status"] == "pending")
    b = next(i for i in items if i["status"] == "needs_decision")
    assert a["signal_kind"] == "token_and_session" and b["signal_kind"] == "same_session_only"   # D2 bookkeeping
    assert a["distance"] is not None and 0.0 < a["distance"] < 0.25 and a["sources"][0]["text"]
    assert b["reason"].startswith("conflict") and b["proposed_content"] == ""

    # ---- approve: one transaction writes the merged row, archives the originals, marks the proposal, audits
    res = await svc.resolve_proposal(a["id"], action="approve", resolved_by="owner")
    assert res["status"] == "approved" and res["idempotent"] is False
    mid = res["merged_memory_id"]
    merged = (await db.fetchone("SELECT vector IS NOT NULL AS has_vec, payload FROM xbrain_mem0 WHERE id = %s::uuid", (mid,)))
    assert merged["has_vec"]
    p = merged["payload"]
    assert p["data"] == a["proposed_content"] and p["role"] == "user" and p["user_id"] == "owner"
    assert sorted(p["merged_from"]) == sorted([str(ids["a1"]), str(ids["a2"])])
    assert p["source_sessions"] == ["s-a"] and p["visibility"] == "private" and p["source"] == f"consolidation:{run_id}"
    assert len(p["hash"]) == 32 and len(p["norm_hash"]) == 64 and p["text_lemmatized"]
    for key in ("a1", "a2"):
        src = (await db.fetchone("SELECT payload FROM xbrain_mem0 WHERE id = %s::uuid", (str(ids[key]),)))["payload"]
        assert src["archived"] == "true" and src["merged_into"] == mid and src["consolidation_run_id"] == run_id
    prop = await db.fetchone("SELECT status, merged_memory_id::text AS mid, resolved_by FROM pending_memory_merges WHERE id = %s::uuid", (a["id"],))
    assert prop["status"] == "approved" and prop["mid"] == mid and prop["resolved_by"] == "owner"
    audit = await db.fetchall("SELECT action, merged_memory_id::text AS mid, operator FROM consolidation_audit WHERE proposal_id = %s::uuid", (a["id"],))
    assert [x["action"] for x in audit] == ["approve"] and audit[0]["mid"] == mid and audit[0]["operator"] == "owner"
    # merged row is searchable with the store's own SQL and the originals are gone from recall
    hits = await db.fetchall(
        "SELECT id::text AS id FROM xbrain_mem0 WHERE COALESCE(payload->>'archived','false') <> 'true' AND payload->>'source' = %s", (p["source"],))
    assert [h["id"] for h in hits] == [mid]

    # ---- idempotent approve; a different action afterwards is refused
    again = await svc.resolve_proposal(a["id"], action="approve")
    assert again == {"status": "approved", "merged_memory_id": mid, "idempotent": True}
    with pytest.raises(ConsolidationError) as e1:
        await svc.resolve_proposal(a["id"], action="reject")
    assert e1.value.status == 409 and e1.value.code == "already_resolved"

    # ---- needs_decision without a draft cannot be approved blank; rejecting touches no memory
    with pytest.raises(ConsolidationError) as e2:
        await svc.resolve_proposal(b["id"], action="approve")
    assert e2.value.status == 422 and e2.value.code == "content_required"
    assert (await svc.resolve_proposal(b["id"], action="reject", resolved_by="owner"))["status"] == "rejected"
    for key in ("b1", "b2"):
        src = (await db.fetchone("SELECT payload FROM xbrain_mem0 WHERE id = %s::uuid", (str(ids[key]),)))["payload"]
        assert "archived" not in src
    assert (await db.fetchone("SELECT count(*) AS cnt FROM consolidation_audit WHERE proposal_id = %s::uuid AND action = 'reject'", (b["id"],)))["cnt"] == 1

    # ---- an edited approve must still be lossless: dropping a number/flag/path is refused and audited
    #      (the gate is deterministic over technical tokens; Chinese prose is the human's job, by design)
    e1_id, e2_id = str(uuid.uuid4()), str(uuid.uuid4())
    await _insert_memory(db, uuid.UUID(e1_id), _vec(0.0, axis=400), _payload("rsync 多目录同步要加 -R（--relative），否则被拍平", "s-e"))
    await _insert_memory(db, uuid.UUID(e2_id), _vec(0.25, axis=400), _payload("NAS 已固定为 192.0.2.2，SMB 走 445 端口", "s-e"))
    t1 = "rsync 多目录同步要加 -R（--relative），否则被拍平"
    t2 = "NAS 已固定为 192.0.2.2，SMB 走 445 端口"
    lossy = await _make_proposal(db, "lossy", [e1_id, e2_id], "", status="needs_decision")
    with pytest.raises(ConsolidationError) as e3:
        await svc.resolve_proposal(lossy, action="approve", override_content=f"{t1}；NAS 已固定，SMB 走 445 端口")  # the IP is gone
    assert e3.value.status == 422 and e3.value.code == "validation_failed" and "192.0.2.2" in e3.value.detail
    assert (await db.fetchone("SELECT count(*) AS cnt FROM consolidation_audit WHERE proposal_id = %s::uuid AND action = 'validation_failed'", (lossy,)))["cnt"] == 1
    with pytest.raises(ConsolidationError) as e3b:
        await svc.resolve_proposal(lossy, action="approve", override_content="rsync 多目录同步要加参数，否则被拍平；NAS 已固定为 192.0.2.2，SMB 走 445 端口")  # the flag is gone
    assert e3b.value.code == "validation_failed" and "-r" in e3b.value.detail
    # the edited text that keeps everything is accepted verbatim and recomputes hash / norm_hash
    edited = f"{t1}；{t2}（补充：已确认）"
    res_edit = await svc.resolve_proposal(lossy, action="approve", override_content=edited, resolved_by="owner")
    p_edit = (await db.fetchone("SELECT payload FROM xbrain_mem0 WHERE id = %s::uuid", (res_edit["merged_memory_id"],)))["payload"]
    assert p_edit["data"] == edited and p_edit["hash"] == hashlib.md5(edited.encode()).hexdigest() and p_edit["norm_hash"] == norm_hash(edited)
    assert p_edit["source_sessions"] == ["s-e"]

    # ---- exact duplicate of an active memory → proposal parked as needs_decision, nothing inserted
    twin_text = "周会纪要：下季度排期；下午茶推荐：楼下的咖啡（补充：已确认）"
    source_x, twin_y = str(uuid.uuid4()), str(uuid.uuid4())
    await _insert_memory(db, uuid.UUID(source_x), _vec(0.3, axis=300), _payload("周会纪要：下季度排期；下午茶推荐：楼下的咖啡", "s-x"))
    await _insert_memory(db, uuid.UUID(twin_y), _vec(0.31, axis=300), _payload(twin_text, "s-x"))  # already-active twin of the merge result
    dup = await _make_proposal(db, "dup", [source_x], twin_text)
    with pytest.raises(ConsolidationError) as e4:
        await svc.resolve_proposal(dup, action="approve")
    assert e4.value.status == 409 and e4.value.code == "duplicate_exists"
    row = await db.fetchone("SELECT status, reason FROM pending_memory_merges WHERE id = %s::uuid", (dup,))
    assert row["status"] == "needs_decision" and row["reason"].startswith("duplicate_exists:")
    assert (await db.fetchone("SELECT count(*) AS cnt FROM xbrain_mem0 WHERE payload->>'norm_hash' = %s", (norm_hash("周会纪要：下季度排期；下午茶推荐：楼下的咖啡（补充：已确认）"),)))["cnt"] == 1

    # ---- a source archived by an earlier merge cannot be merged again
    stale = await _make_proposal(db, "stale", [str(ids["a1"]), str(ids["c1"])], "2026-11-18 Artex 见面会议程 3 个分享；周会纪要：下季度排期")
    with pytest.raises(ConsolidationError) as e5:
        await svc.resolve_proposal(stale, action="approve")
    assert e5.value.status == 409 and e5.value.code == "source_archived"
    with pytest.raises(ConsolidationError) as e6:
        await svc.resolve_proposal("00000000-0000-0000-0000-000000000000", action="approve")
    assert e6.value.status == 404

    # ---- re-merge: a leftover from the same session pairs with the merged row; lineage flattens to the originals
    left = str(uuid.uuid4())
    await _insert_memory(db, uuid.UUID(left), _vec(0.6), _payload("Artex 2026-11-18 补充：口号与合影", "s-a"))
    out2 = await svc.build_candidates("full")
    pairs2 = {tuple(sorted((c.left_id, c.right_id))): c for c in out2["candidates"]}
    assert (mid, left) in pairs2 or (left, mid) in pairs2
    await svc.enqueue(list(pairs2.values()))
    run2 = await svc.start_run("full")
    rep2 = await svc.process_queue(run_id=run2)
    assert rep2["processed"] >= 1
    await svc.finish_run(run2, rep2)
    open_items = [i for i in await _open_proposals(svc) if {s["id"] for s in i["sources"]} == {mid, left}]
    assert len(open_items) == 1 and open_items[0]["status"] == "pending"
    res2 = await svc.resolve_proposal(open_items[0]["id"], action="approve")
    p2 = (await db.fetchone("SELECT payload FROM xbrain_mem0 WHERE id = %s::uuid", (res2["merged_memory_id"],)))["payload"]
    assert sorted(p2["merged_from"]) == sorted([str(ids["a1"]), str(ids["a2"]), left])   # flattened, not the intermediate row
    assert p2["source_sessions"] == ["s-a"] and p2["visibility"] == "private"
    assert (await db.fetchone("SELECT payload->>'merged_into' AS m FROM xbrain_mem0 WHERE id = %s::uuid", (mid,)))["m"] == res2["merged_memory_id"]

    # ---- status: queue drained, archive counted, calibration per signal kind
    st = await svc.status()
    assert st["queue"].get("done", 0) >= 2 and st["queue"].get("queued", 0) == 0 and st["backlog_open"] == 0
    assert st["archive"]["archived"] >= 4 and st["archive"]["purge_recommended"] is False
    cal = {c["signal_kind"]: c for c in st["calibration"]}
    assert cal["token_and_session"]["approved"] == 2 and cal["same_session_only"]["rejected"] == 1
    assert st["last_run"]["id"] in (run_id, run2) and st["policy"]["max_lineage"] == 8
    everything = (await svc.list_proposals("all"))["items"]
    assert {i["status"] for i in everything} >= {"approved", "rejected", "needs_decision"}
    assert (await svc.list_proposals("approved"))["total"] == 3  # a-pair, the edited lossy proposal, the re-merge


# ---------------------------------------------------------------- P2-3 rework: overlapping proposals + D7 remove-source


class _MemWithDelete:
    """Stands in for MemService: physical delete through mem0 (history kept), nothing else."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.deleted: list[str] = []

    async def delete_memory(self, memory_id: str) -> bool:
        row = await self.db.fetchone("DELETE FROM xbrain_mem0 WHERE id = %s::uuid RETURNING id", (memory_id,))
        if row:
            self.deleted.append(memory_id)
        return bool(row)


async def _tokens_mem(db: Database, key: str, text: str, session: str, axis: int = 500) -> str:
    mid = str(uuid.uuid4())
    await _insert_memory(db, uuid.UUID(mid), _vec(0.1 * (len(key) % 5), axis=axis), _payload(text, session))
    return mid


async def test_overlapping_proposals_supersede_and_remove_source_deletes(scratch) -> None:
    from xbrain.consolidation_service import ConsolidationError

    db, _ = scratch
    mem = _MemWithDelete(db)
    svc = ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm([]), embedder=_FakeEmbedder(), mem=mem)
    A = await _tokens_mem(db, "A", "VLAN 规划 2026-11-27：交换机 A 台管理 IP 192.0.2.2", "s-a", axis=500)
    B = await _tokens_mem(db, "B", "VLAN 规划：B 台腾达 192.0.2.3，接客厅墙线", "s-a", axis=502)
    C = await _tokens_mem(db, "C", "VLAN 规划补充：trunk 两端 192.0.2.2 与 192.0.2.3 双勾 tagged", "s-a", axis=504)
    D = await _tokens_mem(db, "D", "VLAN 规划备注：2026-11-27 定稿", "s-a", axis=506)
    t = {k: (await db.fetchone("SELECT payload->>'data' AS d FROM xbrain_mem0 WHERE id = %s::uuid", (v,)))["d"] for k, v in (("A", A), ("B", B), ("C", C), ("D", D))}

    # P1(A,B) and P2(A,C) share A; P2 also shares C with P3(C,D) later
    p1 = await _make_proposal(db, "p1", [A, B], f"{t['A']}；{t['B']}")
    p2 = await _make_proposal(db, "p2", [A, C], f"{t['A']}；{t['C']}")
    p3 = await _make_proposal(db, "p3", [C, D], f"{t['C']}；{t['D']}")

    # ---- approving P1 archives A and B; every other open proposal that used one of them is superseded
    res = await svc.resolve_proposal(p1, action="approve")
    assert res["status"] == "approved"
    rows = {r["id"]: r for r in await db.fetchall("SELECT id::text AS id, status, reason FROM pending_memory_merges")}
    assert rows[p1]["status"] == "approved"
    assert rows[p2]["status"] == "superseded" and rows[p2]["reason"].startswith("source_archived:")
    assert rows[p3]["status"] == "pending"                                   # C is still active, D untouched
    audit = await db.fetchall("SELECT action FROM consolidation_audit WHERE proposal_id = %s::uuid", (p2,))
    assert [a["action"] for a in audit] == ["superseded"]
    open_ids = {i["id"] for i in (await svc.list_proposals("open"))["items"]}
    assert p2 not in open_ids and p3 in open_ids
    assert p2 in {i["id"] for i in (await svc.list_proposals("superseded"))["items"]}
    st = await svc.status()
    cal = {c["signal_kind"]: c for c in st["calibration"]}
    assert cal["other"]["superseded"] == 1

    # ---- a stale proposal whose source is already archived: refused AND parked, no zombie left behind
    p4 = await _make_proposal(db, "p4", [A, D], f"{t['A']}；{t['D']}")
    with pytest.raises(ConsolidationError) as e1:
        await svc.resolve_proposal(p4, action="approve")
    assert e1.value.status == 409 and e1.value.code == "source_archived"
    row4 = await db.fetchone("SELECT status, reason FROM pending_memory_merges WHERE id = %s::uuid", (p4,))
    assert row4["status"] == "superseded" and row4["reason"].startswith("source_archived:")
    assert (await db.fetchone("SELECT count(*) AS cnt FROM consolidation_audit WHERE proposal_id = %s::uuid AND action = 'superseded'", (p4,)))["cnt"] == 1

    # ---- D7 (proposal-level): the user deletes ALL source memories of an open proposal for good
    E = await _tokens_mem(db, "E", "E 建议：卧室走 VLAN20 untagged 2026-11-27", "s-b", axis=508)
    F = await _tokens_mem(db, "F", "F 备注：VLAN20 PVID 20 2026-11-27", "s-b", axis=510)
    tE = (await db.fetchone("SELECT payload->>'data' AS d FROM xbrain_mem0 WHERE id = %s::uuid", (E,)))["d"]
    tF = (await db.fetchone("SELECT payload->>'data' AS d FROM xbrain_mem0 WHERE id = %s::uuid", (F,)))["d"]
    p5 = await _make_proposal(db, "p5", [C, E], f"{t['C']}；{tE}")
    p6 = await _make_proposal(db, "p6", [C, F], f"{t['C']}；{tF}")
    with pytest.raises(ConsolidationError) as e2:
        await svc.delete_sources(p5, confirm="yes")
    assert e2.value.status == 400 and e2.value.code == "confirm_required"
    out = await svc.delete_sources(p5, confirm="delete", resolved_by="owner")
    assert out["status"] == "superseded" and sorted(out["deleted_source_ids"]) == sorted([C, E]) and out["missing_source_ids"] == []
    assert sorted(out["superseded_proposal_ids"]) == sorted([p3, p5, p6])   # p3 and p6 also used C
    for mid in (C, E):
        assert (await db.fetchone("SELECT count(*) AS cnt FROM xbrain_mem0 WHERE id = %s::uuid", (mid,)))["cnt"] == 0   # physically gone
    assert sorted(mem.deleted) == sorted([C, E])
    r5 = await db.fetchone("SELECT status, reason FROM pending_memory_merges WHERE id = %s::uuid", (p5,))
    assert r5["status"] == "superseded" and r5["reason"] == "sources_deleted:2"      # the proposal itself: count of deleted sources
    for pid in (p3, p6):                                                            # overlapping proposals: source_deleted:<id8>
        r = await db.fetchone("SELECT status, reason FROM pending_memory_merges WHERE id = %s::uuid", (pid,))
        assert r["status"] == "superseded" and r["reason"].startswith("source_deleted:")
    audit = await db.fetchone("SELECT detail FROM consolidation_audit WHERE proposal_id = %s::uuid AND action = 'source_deleted'", (p5,))
    assert sorted(audit["detail"]["deleted_source_ids"]) == sorted([C, E]) and audit["detail"]["missing_source_ids"] == []
    for mid in (F, D):                                                      # the other sources stay
        assert (await db.fetchone("SELECT count(*) AS cnt FROM xbrain_mem0 WHERE id = %s::uuid", (mid,)))["cnt"] == 1

    # ---- partly missing sources: the proposal still closes, the audit names both groups
    G = await _tokens_mem(db, "G", "G 备注：客厅 Apple 5GHz ch157 2026-11-27", "s-c", axis=512)
    p7 = await _make_proposal(db, "p7", [G, E], "x")                            # E was deleted above
    out2 = await svc.delete_sources(p7, confirm="delete")
    assert sorted(out2["deleted_source_ids"]) == [G] and out2["missing_source_ids"] == [E]
    assert (await db.fetchone("SELECT status FROM pending_memory_merges WHERE id = %s::uuid", (p7,)))["status"] == "superseded"
    audit2 = await db.fetchone("SELECT detail FROM consolidation_audit WHERE proposal_id = %s::uuid AND action = 'source_deleted'", (p7,))
    assert audit2["detail"]["deleted_source_ids"] == [G] and audit2["detail"]["missing_source_ids"] == [E]

    # ---- all sources already gone: refused, the proposal stays open
    H = await _tokens_mem(db, "H", "H 备注：宅测 ch1 2026-11-27", "s-c", axis=514)
    p8 = await _make_proposal(db, "p8", [H, E], "x")
    await db.execute("DELETE FROM xbrain_mem0 WHERE id = %s::uuid", (H,))
    with pytest.raises(ConsolidationError) as e5:
        await svc.delete_sources(p8, confirm="delete")
    assert e5.value.status == 404 and e5.value.code == "sources_not_found"
    assert (await db.fetchone("SELECT status FROM pending_memory_merges WHERE id = %s::uuid", (p8,)))["status"] == "pending"

    # an already-superseded proposal cannot be resolved or deleted any more
    with pytest.raises(ConsolidationError) as e4:
        await svc.resolve_proposal(p5, action="approve")
    assert e4.value.status == 409 and e4.value.code == "already_resolved"


# ---------------------------------------------------------------- P2-4: scheduling — stale reclaim, run ledger, queue outcomes


async def test_stale_processing_rows_are_reclaimed_at_worker_start(scratch) -> None:
    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy())
    assert await svc.enqueue((await svc.build_candidates("full"))["candidates"]) == 2
    a_pair, b_pair = str(ids["a1"]), str(ids["b1"])
    await db.execute(  # a worker crashed here three hours ago
        "UPDATE c3_consolidation_queue SET status = 'processing', attempts = 1, processed_at = now() - interval '3 hours' "
        "WHERE %s::uuid IN (left_id, right_id)", (a_pair,))
    await db.execute(  # a worker that is still busy (well inside the timeout)
        "UPDATE c3_consolidation_queue SET status = 'processing', attempts = 1, processed_at = now() - interval '5 minutes' "
        "WHERE %s::uuid IN (left_id, right_id)", (b_pair,))
    assert await svc.stale_processing_count() == 1 and (await svc.plan())["reclaimable_processing"] == 1
    assert await svc.reclaim_stale_processing() == 1
    rows = await db.fetchall("SELECT left_id::text AS l, right_id::text AS r, status, attempts, last_error FROM c3_consolidation_queue")
    stale = next(r for r in rows if a_pair in (r["l"], r["r"]))
    fresh = next(r for r in rows if b_pair in (r["l"], r["r"]))
    assert stale["status"] == "queued" and stale["attempts"] == 2 and stale["last_error"] == "reclaimed_stale_processing"
    assert fresh["status"] == "processing" and fresh["attempts"] == 1

    # the worker does it itself on start, under its lock, before it picks its pairs
    await db.execute("UPDATE c3_consolidation_queue SET status = 'processing', attempts = 1 WHERE %s::uuid IN (left_id, right_id)", (a_pair,))
    report = await ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm([])).process_queue()
    assert report["reclaimed"] == 1 and report["processed"] == 1 and report["proposals"] == 1 and report["paused_reason"] == ""
    assert await svc.queue_depth() == 0 and (await svc.status())["queue"].get("processing", 0) == 1  # the fresh row is nobody's to touch


async def test_run_auto_writes_the_ledger_archive_snapshot_and_watermarks(scratch, caplog) -> None:
    from xbrain.policy import ConsolidationRetention

    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm([]))
    plan = await svc.plan()
    assert plan["full_due"] is True and plan["full_refresh_reason"] == "never" and plan["incremental_since"] is None
    assert plan["paused_by_backlog"] is False and plan["backlog_limit"] == 20 and plan["backlog_open"] == 0
    report = await svc.run("auto")
    assert report["paused_reason"] == "" and report["full_refresh"] is True and report["errors"] == 0
    # `scanned` is the sum of both passes' kNN pair counts (every neighbour pair, before the distance gate)
    assert report["scanned"] == sum(s["pairs_scanned"] for s in report["scans"].values()) and report["scanned"] >= 4
    assert report["enqueued"] == 2 and report["processed"] == 2 and report["proposals"] == 2
    assert report["scans"]["incremental"]["enqueued"] == 2 and report["scans"]["full"]["enqueued"] == 0  # the full scan re-finds the same live pairs
    run = await db.fetchone("SELECT id::text AS id, mode, status, enqueued, processed, proposals, llm_calls, errors, detail FROM consolidation_runs")
    assert run["id"] == report["run_id"] and run["mode"] == "auto" and run["status"] == "done"
    assert (run["enqueued"], run["processed"], run["proposals"], run["llm_calls"], run["errors"]) == (2, 2, 2, 2, 0)
    assert run["detail"]["full_refresh"] is True and run["detail"]["paused_reason"] == "" and set(run["detail"]["scans"]) == {"incremental", "full"}
    # the fixture's own archived twin is counted, with its age; far from both warn thresholds
    assert run["detail"]["archive"] == {"archived": 1, "oldest_age_days": run["detail"]["archive"]["oldest_age_days"], "purge_recommended": False, "warn_count": 5000, "warn_age_days": 180}
    assert run["detail"]["archive"]["oldest_age_days"] >= 5
    state = {k: await svc.get_state(k) for k in ("last_incremental_at", "last_full_at", "last_success_at")}
    assert all(v and v.get("at") for v in state.values()) and state["last_success_at"]["run_id"] == run["id"]
    assert state["last_full_at"]["enqueued"] == 0 and state["last_incremental_at"]["enqueued"] == 2

    # second auto pass: the full scan is fresh → incremental only; nothing new and the queue is drained → zero LLM
    report2 = await svc.run("auto")
    assert report2["full_refresh"] is False and set(report2["scans"]) == {"incremental"} and report2["enqueued"] == 0
    assert report2["processed"] == 0 and report2["llm_calls"] == 0 and report2["errors"] == 0
    assert (await svc.get_state("last_full_at"))["at"] == state["last_full_at"]["at"]            # untouched: no full scan ran
    assert (await svc.get_state("last_incremental_at"))["at"] != state["last_incremental_at"]["at"]  # the incremental scan did

    # backlog: two open proposals and a limit of 2 → paused before any recall; every watermark stays where it was
    before = {k: await svc.get_state(k) for k in ("last_incremental_at", "last_full_at", "last_success_at")}
    tight = ConsolidationService(db, ConsolidationPolicy(inbox_backlog_limit=2), llm=_stub_llm([]))
    paused = await tight.run("auto")
    assert paused["paused_reason"] == "inbox_backlog" and paused["enqueued"] == 0 and paused["processed"] == 0 and paused["full_refresh"] is False
    assert {k: await svc.get_state(k) for k in before} == before
    row = await db.fetchone("SELECT status, detail FROM consolidation_runs WHERE id = %s::uuid", (paused["run_id"],))
    assert row["status"] == "done" and row["detail"]["paused_reason"] == "inbox_backlog" and row["detail"]["archive"]["archived"] == 1
    forced = await tight.run("auto", force=True)  # --force gets past the gate; the queue is simply empty by now
    assert forced["paused_reason"] == "" and forced["enqueued"] == 0 and forced["processed"] == 0
    assert (await svc.get_state("last_success_at"))["run_id"] == forced["run_id"]

    # after an approval the snapshot counts the soft-archived originals; a crossed warn threshold flags and logs, never deletes
    a = next(i for i in (await svc.list_proposals("open"))["items"] if i["status"] == "pending")
    await ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm([]), embedder=_FakeEmbedder()).resolve_proposal(a["id"], action="approve")
    with caplog.at_level(logging.WARNING, logger="xbrain.consolidation_service"):
        flagged = await ConsolidationService(
            db, ConsolidationPolicy(retention=ConsolidationRetention(archive_count_warn=1)), llm=_stub_llm([])
        ).run("incremental")
    assert flagged["archive"] == {"archived": 3, "oldest_age_days": 5, "purge_recommended": True, "warn_count": 1, "warn_age_days": 180}  # the twin + 2 merged originals
    assert any("purge_recommended" in r.getMessage() for r in caplog.records)
    archived = await db.fetchone("SELECT count(*) AS cnt FROM xbrain_mem0 WHERE COALESCE(payload->>'archived','false') = 'true'")
    assert archived["cnt"] == 3 and (await _counts(db))["xbrain_mem0"] == 9  # the twin + 2 merged originals archived; 8 originals + 1 merged, nothing deleted
    flagged_row = await db.fetchone("SELECT detail FROM consolidation_runs WHERE id = %s::uuid", (flagged["run_id"],))
    assert flagged_row["detail"]["archive"]["purge_recommended"] is True


async def test_queue_outcomes_count_every_pair_by_signal_kind(scratch) -> None:
    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy(), llm=_stub_llm([]))
    assert await svc.enqueue((await svc.build_candidates("full"))["candidates"]) == 2
    assert (await svc.process_queue())["proposals"] == 2  # a-pair (token_and_session) and b-pair (same_session_only) → done

    async def _row(key: str, status: str, signals: str, error: str = "") -> None:
        await db.execute(
            "INSERT INTO c3_consolidation_queue (fingerprint, left_id, right_id, distance, signals, priority, status, last_error) "
            "VALUES (%s, %s::uuid, %s::uuid, 0.1, %s::jsonb, 0.1, %s, %s)",
            (key, str(ids["c1"]), str(ids["c2"]), signals, status, error),
        )

    await _row("lossless", "skipped", '["shared_technical_tokens:3", "same_session"]', "lossless_check_failed: missing 8765")
    await _row("errored", "failed", '["same_session"]', "merge_error: timeout")
    await _row("gone", "expired", "[]")
    await _row("waiting", "queued", '["shared_technical_tokens:2"]')
    st = await svc.status()
    outcomes = {o["signal_kind"]: o for o in st["queue_outcomes"]}
    assert outcomes["token_and_session"] == {"signal_kind": "token_and_session", "queued": 0, "processing": 0, "done": 1, "skipped": 1,
                                             "skipped_lossless": 1, "failed": 0, "expired": 0, "total": 2, "proposal_rate": 0.5}
    assert outcomes["same_session_only"] == {"signal_kind": "same_session_only", "queued": 0, "processing": 0, "done": 1, "skipped": 0,
                                             "skipped_lossless": 0, "failed": 1, "expired": 0, "total": 2, "proposal_rate": 0.5}
    assert outcomes["token_only"]["queued"] == 1 and outcomes["token_only"]["total"] == 1 and outcomes["token_only"]["proposal_rate"] is None
    assert outcomes["other"]["expired"] == 1 and outcomes["other"]["total"] == 1 and outcomes["other"]["proposal_rate"] is None
    # the proposal calibration only ever sees what reached the inbox; the queue outcomes are the missing denominator (design §11.1)
    assert sum(c["total"] for c in st["calibration"]) == 2 and sum(o["done"] for o in st["queue_outcomes"]) == 2
    assert st["last_run"] is None  # no run row was opened by process_queue alone
    run_id = await svc.start_run("incremental")
    await svc.finish_run(run_id, {"errors": 0, "paused_reason": "", "scans": {}})
    assert (await svc.status())["last_run"]["detail"]["paused_reason"] == ""  # the run detail rides along on the status view


async def test_auto_dry_run_writes_nothing(scratch) -> None:
    db, ids = scratch
    svc = ConsolidationService(db, ConsolidationPolicy())
    before = await _counts(db)
    report = await svc.dry_run_report("auto", sample=2)
    assert report["dry_run"] is True and report["mode"] == "auto" and report["plan"]["full_due"] is True
    assert set(report["scans"]) == {"incremental", "full"} and report["candidates_total"] == 2 and len(report["sample"]) == 2
    assert report["stats"] == {k: v for k, v in report["scans"]["full"].items() if k != "candidates_total"}
    assert await _counts(db) == before and await svc.get_state("last_incremental_at") is None
    await svc.enqueue((await svc.build_candidates("full"))["candidates"])
    queued = await _counts(db)
    incremental = await svc.dry_run_report("incremental")
    assert set(incremental["scans"]) == {"incremental"} and incremental["candidates_total"] == 2  # it previews, it never drains
    assert await _counts(db) == queued
