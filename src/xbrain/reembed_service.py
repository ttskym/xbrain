from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

from xbrain.config import MEM0_COLLECTION_NAME
from xbrain.embedder import BaseEmbedder, HotSwappableEmbedder

logger = logging.getLogger(__name__)

EMBEDDING_META_KEY = "embedding_fingerprint"
VECTOR_TABLES = (
    "truth_facts",
    "doc_chunks",
    "short_term_memories",
    "backlog_items",
    MEM0_COLLECTION_NAME,
)


def _normalize_fp(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "provider": str(raw.get("provider") or "ollama").strip().lower(),
        "model": str(raw.get("model") or "").strip(),
        "dims": int(raw.get("dims") or 1024),
    }


async def get_db_embedding_fingerprint(db: Any) -> dict[str, Any] | None:
    """Read the persisted embedding fingerprint from ``system_meta``."""
    try:
        row = await db.fetchone(
            "SELECT value FROM system_meta WHERE key = %s",
            (EMBEDDING_META_KEY,),
        )
    except Exception:
        return None
    if not row:
        return None
    val = row.get("value")
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except Exception:
            return None
    if not isinstance(val, dict) or not val.get("model"):
        return None
    return _normalize_fp(val)


async def set_db_embedding_fingerprint(db: Any, fp: dict[str, Any]) -> None:
    """Upsert the active embedding fingerprint into ``system_meta``."""
    clean = _normalize_fp(fp)
    await db.execute(
        """
        INSERT INTO system_meta (key, value, updated_at)
        VALUES (%s, %s::jsonb, NOW())
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
        """,
        (EMBEDDING_META_KEY, json.dumps(clean, ensure_ascii=False)),
    )


async def count_vector_rows(db: Any) -> dict[str, int]:
    """Return row counts across all 5 vector tables (missing tables report 0)."""
    counts: dict[str, int] = {}
    for tbl in VECTOR_TABLES:
        try:
            row = await db.fetchone(f"SELECT COUNT(*) AS cnt FROM {tbl}")
            counts[tbl] = int((row or {}).get("cnt") or 0)
        except Exception:
            counts[tbl] = 0
    return counts


async def verify_or_init_fingerprint(db: Any, embedder: BaseEmbedder) -> dict[str, Any]:
    """Verify configured embedder matches ``system_meta``, initializing on first run."""
    cur_fp = _normalize_fp(embedder.fingerprint())
    db_fp = await get_db_embedding_fingerprint(db)
    if db_fp is None:
        try:
            await set_db_embedding_fingerprint(db, cur_fp)
        except Exception as exc:
            logger.warning("Failed to initialize embedding fingerprint in system_meta: %s", exc)
        if isinstance(embedder, HotSwappableEmbedder):
            embedder.set_write_blocked(None)
        return {
            "status": "initialized",
            "matched": True,
            "db_fingerprint": cur_fp,
            "configured_fingerprint": cur_fp,
        }

    matched = (
        db_fp["provider"] == cur_fp["provider"]
        and db_fp["model"] == cur_fp["model"]
        and int(db_fp["dims"]) == int(cur_fp["dims"])
    )
    if matched:
        if isinstance(embedder, HotSwappableEmbedder):
            embedder.set_write_blocked(None)
        return {
            "status": "matched",
            "matched": True,
            "db_fingerprint": db_fp,
            "configured_fingerprint": cur_fp,
        }

    msg = (
        f"Embedding fingerprint mismatch: DB uses {db_fp['provider']}/{db_fp['model']} "
        f"({db_fp['dims']}d), configured {cur_fp['provider']}/{cur_fp['model']} ({cur_fp['dims']}d). "
        "Run re-embed migration before writing new vectors."
    )
    if isinstance(embedder, HotSwappableEmbedder):
        embedder.set_write_blocked(msg)
    return {
        "status": "mismatch",
        "matched": False,
        "db_fingerprint": db_fp,
        "configured_fingerprint": cur_fp,
        "message": msg,
    }


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return []


class ReembedService:
    """Background & synchronous re-embedding across all vector tables with write-lock safety."""

    def __init__(self, db: Any, embedder_proxy: HotSwappableEmbedder, *, batch_size: int = 16) -> None:
        self.db = db
        self.embedder_proxy = embedder_proxy
        self.batch_size = max(1, int(batch_size))
        self._task: asyncio.Task[dict[str, Any]] | None = None
        self._state: dict[str, Any] = {
            "status": "idle",
            "target": None,
            "total": 0,
            "processed": 0,
            "by_table": {},
            "error": None,
            "started_at": None,
            "finished_at": None,
        }

    def get_status(self) -> dict[str, Any]:
        return {
            "status": self._state["status"],
            "target": dict(self._state["target"]) if self._state["target"] else None,
            "total": int(self._state["total"]),
            "processed": int(self._state["processed"]),
            "by_table": dict(self._state["by_table"]),
            "error": self._state["error"],
            "started_at": self._state["started_at"],
            "finished_at": self._state["finished_at"],
        }

    @staticmethod
    async def probe_target(target_embedder: BaseEmbedder) -> dict[str, Any]:
        t0 = time.monotonic()
        vecs = await target_embedder.embed_passages(["xbrain embedding probe"])
        if not vecs or len(vecs[0]) != int(target_embedder.dims):
            got = len(vecs[0]) if vecs else 0
            raise RuntimeError(f"Expected {target_embedder.dims} dimensions, got {got}")
        return {
            "ok": True,
            "dims": len(vecs[0]),
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "fingerprint": target_embedder.fingerprint(),
        }

    async def _reembed_table(
        self,
        table: str,
        select_sql: str,
        update_sql: str,
        text_fn: Callable[[dict[str, Any]], str],
        target_embedder: BaseEmbedder,
        *,
        optional: bool = False,
    ) -> int:
        try:
            rows = await self.db.fetchall(select_sql)
        except Exception:
            if optional:
                return 0
            raise
        if not rows:
            self._state["by_table"][table] = {"total": 0, "processed": 0}
            return 0

        self._state["by_table"][table] = {"total": len(rows), "processed": 0}
        done = 0
        for i in range(0, len(rows), self.batch_size):
            batch = rows[i : i + self.batch_size]
            texts = [text_fn(r) or " " for r in batch]
            vecs = await target_embedder.embed_passages(texts, batch_size=self.batch_size)
            for row, vec in zip(batch, vecs):
                await self.db.execute(update_sql, (vec, str(row["id"])))
            done += len(batch)
            self._state["by_table"][table]["processed"] = done
            self._state["processed"] += len(batch)
        return done

    async def run_reembed(
        self,
        target_embedder: BaseEmbedder,
        *,
        on_success: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """Probe target embedder, re-embed all 5 vector tables under write lock, and commit fingerprint."""
        await self.probe_target(target_embedder)
        counts = await count_vector_rows(self.db)
        total_rows = sum(counts.values())

        prev_block = self.embedder_proxy.write_blocked_reason
        self._state = {
            "status": "running",
            "target": target_embedder.fingerprint(),
            "total": total_rows,
            "processed": 0,
            "by_table": {tbl: {"total": counts.get(tbl, 0), "processed": 0} for tbl in VECTOR_TABLES},
            "error": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
        }
        self.embedder_proxy.set_write_blocked("Embedding migration in progress")
        try:
            await self._reembed_table(
                "truth_facts",
                "SELECT id::text AS id, title, content FROM truth_facts",
                "UPDATE truth_facts SET embedding = %s WHERE id = %s::uuid",
                lambda r: f"{r.get('title', '')}\n{r.get('content', '')}".strip(),
                target_embedder,
            )
            await self._reembed_table(
                "doc_chunks",
                "SELECT id::text AS id, content FROM doc_chunks",
                "UPDATE doc_chunks SET embedding = %s WHERE id = %s::uuid",
                lambda r: str(r.get("content") or ""),
                target_embedder,
            )
            await self._reembed_table(
                "short_term_memories",
                "SELECT id::text AS id, title, summary, anchors, next_actions FROM short_term_memories",
                "UPDATE short_term_memories SET embedding = %s WHERE id = %s::uuid",
                lambda r: "\n".join(
                    [
                        str(r.get("title") or ""),
                        str(r.get("summary") or ""),
                        *(f"- {a}" for a in _parse_json_list(r.get("anchors"))),
                        *(f"- {n}" for n in _parse_json_list(r.get("next_actions"))),
                    ]
                ).strip(),
                target_embedder,
            )
            await self._reembed_table(
                "backlog_items",
                "SELECT id::text AS id, title, summary FROM backlog_items",
                "UPDATE backlog_items SET embedding = %s WHERE id = %s::uuid",
                lambda r: f"{r.get('title', '')}\n{r.get('summary', '')}".strip(),
                target_embedder,
            )
            await self._reembed_table(
                MEM0_COLLECTION_NAME,
                f"SELECT id::text AS id, payload->>'data' AS data FROM {MEM0_COLLECTION_NAME}",
                f"UPDATE {MEM0_COLLECTION_NAME} SET vector = %s WHERE id = %s::uuid",
                lambda r: str(r.get("data") or ""),
                target_embedder,
                optional=True,
            )

            fp = target_embedder.fingerprint()
            await set_db_embedding_fingerprint(self.db, fp)
            self.embedder_proxy.swap(target_embedder)
            self.embedder_proxy.set_write_blocked(None)
            self._state["status"] = "completed"
            self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
            if on_success is not None:
                res = on_success(fp)
                if asyncio.iscoroutine(res):
                    await res
            return self.get_status()
        except Exception as exc:
            self.embedder_proxy.set_write_blocked(prev_block)
            self._state["status"] = "failed"
            self._state["error"] = str(exc)
            self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
            raise

    async def start_background_reembed(
        self,
        target_embedder: BaseEmbedder,
        *,
        on_success: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """Probe target embedder synchronously, then launch background re-embed task."""
        if self._task is not None and not self._task.done():
            raise RuntimeError("Re-embed job already running")
        await self.probe_target(target_embedder)
        counts = await count_vector_rows(self.db)
        self._state = {
            "status": "running",
            "target": target_embedder.fingerprint(),
            "total": sum(counts.values()),
            "processed": 0,
            "by_table": {tbl: {"total": counts.get(tbl, 0), "processed": 0} for tbl in VECTOR_TABLES},
            "error": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
        }
        self._task = asyncio.create_task(self.run_reembed(target_embedder, on_success=on_success))
        return self.get_status()
