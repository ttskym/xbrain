from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from xbrain import API_VERSION, __version__
from xbrain.config import probe_storage_health, resolve_config_path
from xbrain.config_service import (
    build_sanitized_diagnostics,
    delete_llm_provider,
    fetch_provider_models,
    get_llm_config_summary,
    save_embedding_env,
    save_llm_config,
    save_llm_routes,
    test_llm_provider,
    upsert_llm_provider,
)
from xbrain.text_utils import scrub_secrets
from xbrain.consolidation_service import ConsolidationError, ConsolidationService
from xbrain.embedder import HotSwappableEmbedder, build_embedder
from xbrain.policy import deep_merge_policy, detect_git_remote, parse_policy_dict, save_policy_config
from xbrain.reembed_service import ReembedService, count_vector_rows, get_db_embedding_fingerprint
from xbrain.short_term_service import validate_scope_key
from xbrain.truth_service import TruthTooLongError, truth_too_long_payload

logger = logging.getLogger(__name__)

# Background consolidation runs started through the admin API (one at a time; the worker also holds
# a PG advisory lock, this just keeps the API from spawning a second task).
_RUNTIME_TASKS: dict[str, asyncio.Task] = {}

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


_VALID_TRUTH_KINDS = ("profile", "entities", "preferences")


def _validate_truth_key(key: str) -> str:
    clean = (key or "").strip()
    if (
        not clean
        or clean.startswith("/")
        or clean.endswith("/")
        or "//" in clean
        or "\\" in clean
        or ".." in clean
    ):
        raise HTTPException(status_code=400, detail="Invalid truth key")
    return clean


def _parse_truth_key_and_kind(raw_key: str, query_kind: str | None = None, body_kind: str | None = None) -> tuple[str, str]:
    clean = _validate_truth_key(raw_key)
    resolved_kind = (body_kind or query_kind or "").strip().lower()
    if not resolved_kind and ":" in clean:
        prefix, rest = clean.split(":", 1)
        if prefix.strip().lower() in _VALID_TRUTH_KINDS and rest.strip():
            resolved_kind = prefix.strip().lower()
            clean = _validate_truth_key(rest)
    if not resolved_kind:
        resolved_kind = "entities"
    if resolved_kind not in _VALID_TRUTH_KINDS:
        raise HTTPException(status_code=400, detail=f"Invalid truth kind: {resolved_kind}")
    return clean, resolved_kind


class AdminTruthUpsertReq(BaseModel):
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    visibility: str = "private"
    reason: str = ""
    kind: str | None = None


class AdminRollbackReq(BaseModel):
    version: int


class AdminReviewResolveReq(BaseModel):
    action: str
    override_content: str | None = None


class AdminBulkRejectReq(BaseModel):
    review_ids: list[str] | None = None
    target_key: str | None = None
    legacy_empty_reason_only: bool = False


class AdminMemoryCreateReq(BaseModel):
    content: str
    tags: list[str] = Field(default_factory=list)
    visibility: str = "private"
    source: str = "console"
    kind: str = "cases"
    entity_path: str | None = None


class AdminHostRenameReq(BaseModel):
    new_host: str
    confirm: bool = False


_WM_SELECT = (
    "SELECT agent_type, session_id, file_path, last_line_offset, last_sha256, fail_count, fail_key, fail_reason "
    "FROM session_watermarks WHERE source_host = %s"
)
_WM_UPSERT = (
    "INSERT INTO session_watermarks (source_host, agent_type, session_id, file_path, last_line_offset, last_sha256, "
    "fail_count, fail_key, fail_reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (source_host, agent_type, session_id) DO UPDATE SET file_path = EXCLUDED.file_path, "
    "last_line_offset = EXCLUDED.last_line_offset, last_sha256 = EXCLUDED.last_sha256, fail_count = EXCLUDED.fail_count, "
    "fail_key = EXCLUDED.fail_key, fail_reason = EXCLUDED.fail_reason, updated_at = NOW()"
)


def merge_watermark_rows(old_rows: list[dict[str, Any]], new_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows to write under the new host when a device is renamed (P1.6).

    Per ``(agent_type, session_id)``: the row that read furthest keeps its ``file_path`` /
    ``last_sha256`` / offset (never move a host backwards), ``fail_count`` is the max of both, and
    ``fail_key`` / ``fail_reason`` come from the winner or, if it has none, from the other row.
    """
    existing = {(r["agent_type"], r["session_id"]): r for r in new_rows}
    out: list[dict[str, Any]] = []
    for old in old_rows:
        key = (old["agent_type"], old["session_id"])
        other = existing.get(key)
        if other is None:
            out.append(dict(old))
            continue
        winner, loser = (old, other) if int(old.get("last_line_offset") or 0) >= int(other.get("last_line_offset") or 0) else (other, old)
        out.append(
            {
                "agent_type": key[0],
                "session_id": key[1],
                "file_path": winner.get("file_path") or loser.get("file_path") or "",
                "last_line_offset": int(winner.get("last_line_offset") or 0),
                "last_sha256": winner.get("last_sha256") or "",
                "fail_count": max(int(old.get("fail_count") or 0), int(other.get("fail_count") or 0)),
                "fail_key": winner.get("fail_key") or loser.get("fail_key") or "",
                "fail_reason": winner.get("fail_reason") or loser.get("fail_reason") or "",
            }
        )
    return out


class AdminMemoryMergeResolveReq(BaseModel):
    action: str  # approve | reject
    override_content: str | None = None
    resolved_by: str = "console"


class AdminMemoryMergeDeleteSourcesReq(BaseModel):
    confirm: str = ""  # must be "delete" (D7: the only place memories are physically deleted, by hand)
    resolved_by: str = "console"


class AdminConsolidationRunReq(BaseModel):
    mode: str = "incremental"  # incremental | full | auto (the launchd shape: incremental + a full scan when due)
    dry_run: bool = True       # the default is read-only; writing must be spelled out
    confirm: str = ""          # must be "apply" when dry_run is false
    force: bool = False        # ignore the inbox backlog pause
    sample: int = 30


class AdminPolicyEvaluateReq(BaseModel):
    cwd: str | None = None
    git_remote: str | None = None


class AdminShortTermUpsertReq(BaseModel):
    title: str
    summary: str
    anchors: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    visibility: str = "private"
    ttl_hours: int | None = None
    source_agent: str = "console"
    source_session: str = ""
    source_locator: str = ""


class AdminShortTermCloseReq(BaseModel):
    promote_to_memory: bool = False
    promotion_note: str = ""
    check_truth_conflicts: bool = True


class AdminShortTermExtendReq(BaseModel):
    ttl_hours: int = 72


class AdminModelProbeReq(BaseModel):
    provider: str | None = None
    model: str | None = None


class AdminEmbeddingConfigReq(BaseModel):
    provider: str = "ollama"
    model: str
    base_url: str = ""
    api_key: str = ""
    dims: int = 1024
    keep_alive: str = "30m"


class AdminLLMConfigUpdateReq(BaseModel):
    provider: str
    base_url: str
    api_key: str = ""
    default_model: str
    ingest_model: str = ""
    api_key_env: str = ""
    as_fallback: bool = False


class AdminLLMRoutesUpdateReq(BaseModel):
    default: list[dict[str, str]]
    bulk_ingest: list[dict[str, str]] | None = None
    sync_bulk_ingest: bool = False


class AdminLLMProviderUpsertReq(BaseModel):
    base_url: str
    api_key: str = ""
    api_key_env: str = ""
    currency: str = "USD"
    proxy: str | None = None


class AdminProviderModelsReq(BaseModel):
    provider: str = ""
    base_url: str = ""
    api_key: str = ""


class AdminLLMTestReq(BaseModel):
    provider: str = ""
    base_url: str
    api_key: str = ""
    model: str


class AdminAliasCreateReq(BaseModel):
    alias_path: str
    canonical_path: str


class AdminNodeMergeDiscoverReq(BaseModel):
    min_similarity: float = 0.68
    limit: int = 30
    dry_run: bool = False


class AdminNodeMergeResolveReq(BaseModel):
    action: str
    resolved_by: str = "console"


class AdminBacklogCreateReq(BaseModel):
    title: str
    summary: str = ""
    entity_path: str = "inbox"
    anchors: list[str] = Field(default_factory=list)
    remind_after: str | None = None
    visibility: str = "private"


class AdminEventsRollupReq(BaseModel):
    days: int = 7
    dry_run: bool = False


class AdminMoveItemReq(BaseModel):
    item_type: str
    item_id: str
    target_entity_path: str


class AdminRenameScopeReq(BaseModel):
    source_path: str
    target_path: str
    record_alias: bool = True


class AdminDeleteScopeReq(BaseModel):
    entity_path: str
    mode: str = "dissolve"


class AdminTidySubtreeMerge(BaseModel):
    source_path: str
    target_path: str


class AdminTidyItemMove(BaseModel):
    item_type: str
    item_id: str
    target_path: str


class AdminTidyApplyReq(BaseModel):
    subtree_merges: list[AdminTidySubtreeMerge] = Field(default_factory=list)
    item_moves: list[AdminTidyItemMove] = Field(default_factory=list)


def create_admin_router(get_rt: Callable[[str], Any]) -> APIRouter:
    """Create `/api/v1/admin` router with loopback/token security guard."""

    async def verify_admin_access(request: Request) -> None:
        try:
            cfg = get_rt("cfg")
        except RuntimeError:
            cfg = None
        token = (getattr(cfg, "admin_api_token", "") or "").strip()
        if token:
            auth = request.headers.get("authorization", "")
            if not auth.lower().startswith("bearer "):
                raise HTTPException(status_code=401, detail="Missing bearer token")
            supplied = auth[7:].strip()
            if not hmac.compare_digest(supplied, token):
                raise HTTPException(status_code=401, detail="Invalid bearer token")
            return

        client_host = request.client.host if request.client else ""
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if client_host not in _LOOPBACK_HOSTS or forwarded:
            raise HTTPException(status_code=403, detail="Admin API restricted to loopback requests")

    router = APIRouter(prefix="/api/v1/admin", dependencies=[Depends(verify_admin_access)])

    @router.get("/overview")
    async def admin_overview() -> dict[str, Any]:
        db = get_rt("db")
        pg_ok = "error"
        try:
            row = await db.fetchone("SELECT 1 AS ok")
            if row and row.get("ok") == 1:
                pg_ok = "ok"
        except Exception:
            pg_ok = "error"

        try:
            cfg = get_rt("cfg")
        except RuntimeError:
            cfg = None

        try:
            nas_root_val = get_rt("nas_root")
        except RuntimeError:
            nas_root_val = None
        storage_info = await probe_storage_health(cfg, nas_root_val)
        nas_ok = bool(storage_info["nas_mounted"])

        try:
            alert_status = get_rt("alerts").status()
        except RuntimeError:
            alert_status = {"active": False, "active_alerts": []}

        truths_cnt_row = await db.fetchone("SELECT COUNT(*) AS cnt FROM truth_facts")
        docs_cnt_row = await db.fetchone("SELECT COUNT(*) AS cnt FROM documents")
        pending_cnt_row = await db.fetchone(
            "SELECT COUNT(*) AS cnt FROM pending_truth_reviews WHERE status = 'pending'"
        )
        try:
            stm_cnt_row = await db.fetchone(
                "SELECT COUNT(*) AS cnt FROM short_term_memories WHERE status = 'active' AND expires_at > NOW()"
            )
        except Exception:
            stm_cnt_row = None
        cost_7d_row = await db.fetchone(
            "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM llm_usage_ledger WHERE created_at >= NOW() - INTERVAL '7 days'"
        )
        cost_30d_row = await db.fetchone(
            "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM llm_usage_ledger WHERE created_at >= NOW() - INTERVAL '30 days'"
        )
        try:
            cost_7d_cur_rows = await db.fetchall(
                """
                SELECT COALESCE(currency, 'USD') AS currency,
                       COALESCE(SUM(COALESCE(cost_local, cost_usd)), 0) AS total
                FROM llm_usage_ledger
                WHERE created_at >= NOW() - INTERVAL '7 days'
                GROUP BY COALESCE(currency, 'USD')
                """
            )
            cost_30d_cur_rows = await db.fetchall(
                """
                SELECT COALESCE(currency, 'USD') AS currency,
                       COALESCE(SUM(COALESCE(cost_local, cost_usd)), 0) AS total
                FROM llm_usage_ledger
                WHERE created_at >= NOW() - INTERVAL '30 days'
                GROUP BY COALESCE(currency, 'USD')
                """
            )
        except Exception:
            cost_7d_cur_rows = []
            cost_30d_cur_rows = []

        cost_7d_by_currency = {
            str(r["currency"]).upper(): float(r.get("total") or 0.0)
            for r in cost_7d_cur_rows
            if r.get("currency")
        }
        cost_30d_by_currency = {
            str(r["currency"]).upper(): float(r.get("total") or 0.0)
            for r in cost_30d_cur_rows
            if r.get("currency")
        }

        active_alerts = alert_status.get("active_alerts") or []
        first_alert_msg = ""
        if active_alerts and isinstance(active_alerts[0], dict):
            first_alert_msg = str(active_alerts[0].get("message") or active_alerts[0].get("kind") or "")
        if not first_alert_msg:
            first_alert_msg = str(alert_status.get("message") or alert_status.get("kind") or "LLM alert active")

        components = [
            {
                "key": "postgres",
                "label": "PostgreSQL + pgvector",
                "kind": "database",
                "status": "ok" if pg_ok == "ok" else "error",
                "required": True,
                "detail": "Connected" if pg_ok == "ok" else "Database unreachable",
            },
            {
                "key": "storage",
                "label": storage_info["label"],
                "kind": storage_info["storage_backend"],
                "status": "ok" if storage_info["storage_ok"] else "degraded",
                "required": False,
                "detail": storage_info["detail"],
            },
            {
                "key": "llm_router",
                "label": "LLM Router",
                "kind": "llm",
                "status": "degraded" if alert_status.get("active") else "ok",
                "required": True,
                "detail": first_alert_msg if alert_status.get("active") else "All active routes healthy",
            },
        ]

        try:
            orch_metrics = get_rt("orchestrator").get_metrics()
        except (RuntimeError, AttributeError):
            orch_metrics = {
                "daily_date": "",
                "daily_calls": 0,
                "daily_max_calls": int(getattr(cfg, "orchestrator_daily_max_calls", 120) or 120),
                "quota_skipped_calls": 0,
                "channel_hits": {},
            }

        data_version = ""
        try:
            ver_row = await db.fetchone(
                """
                SELECT
                    (SELECT COALESCE(MAX(updated_at)::text, '') FROM truth_facts) AS t_ts,
                    (SELECT COALESCE(MAX(updated_at)::text, '') FROM documents) AS d_ts,
                    (SELECT COALESCE(MAX(updated_at)::text, '') FROM short_term_memories) AS s_ts,
                    (SELECT COALESCE(MAX(created_at)::text, '') FROM pending_truth_reviews) AS r_ts,
                    (SELECT COUNT(*)::text || ':' || COALESCE(MAX(payload->>'updated_at'), MAX(payload->>'created_at'), '')
                     FROM xbrain_mem0 WHERE payload->>'archived_at' IS NULL) AS m_ts
                """
            )
            if isinstance(ver_row, dict):
                parts = [
                    str(int((truths_cnt_row or {}).get("cnt") or 0)),
                    str(int((docs_cnt_row or {}).get("cnt") or 0)),
                    str(int((pending_cnt_row or {}).get("cnt") or 0)),
                    str(int((stm_cnt_row or {}).get("cnt") or 0)),
                    str(ver_row.get("t_ts") or ""),
                    str(ver_row.get("d_ts") or ""),
                    str(ver_row.get("s_ts") or ""),
                    str(ver_row.get("r_ts") or ""),
                    str(ver_row.get("m_ts") or ""),
                ]
                data_version = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
        except Exception:
            data_version = ""

        try:
            fp_status = get_rt("embedding_fingerprint_status")
            embedding_mismatch = not bool(fp_status.get("matched", True))
        except RuntimeError:
            embedding_mismatch = False

        return {
            "status": "ok" if (pg_ok == "ok" and storage_info["storage_ok"]) else "degraded",
            "server_version": __version__,
            "api_version": API_VERSION,
            "postgres": pg_ok,
            "embedding_mismatch": embedding_mismatch,
            "nas_mounted": nas_ok,
            "storage_backend": storage_info["storage_backend"],
            "storage_ok": storage_info["storage_ok"],
            "components": components,
            "alert": alert_status,
            "counts": {
                "truths": int((truths_cnt_row or {}).get("cnt") or 0),
                "documents": int((docs_cnt_row or {}).get("cnt") or 0),
                "pending_reviews": int((pending_cnt_row or {}).get("cnt") or 0),
                "active_short_term_memories": int((stm_cnt_row or {}).get("cnt") or 0),
            },
            "cost_7d_usd": float((cost_7d_row or {}).get("total") or 0.0),
            "cost_30d_usd": float((cost_30d_row or {}).get("total") or 0.0),
            "cost_7d_by_currency": cost_7d_by_currency,
            "cost_30d_by_currency": cost_30d_by_currency,
            "orchestrator": orch_metrics,
            "owner_id": getattr(cfg, "owner_id", "default"),
            "data_version": data_version,
        }

    @router.get("/truths")
    async def admin_list_truths(
        prefix: str | None = None,
        tag: str | None = None,
        visibility: str | None = None,
        q: str | None = None,
        kind: str | None = None,
        scope: str | None = None,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "prefix": prefix,
            "tag": tag,
            "visibility": visibility,
            "query": q,
            "limit": limit,
        }
        if kind is not None:
            kwargs["kind"] = kind
        if scope is not None:
            kwargs["scope"] = scope
        items = await get_rt("truth").list_all(**kwargs)
        return {"truths": items}

    @router.get("/truths/by-id/{truth_id}")
    async def admin_get_truth_by_id(truth_id: str) -> dict[str, Any]:
        item = await get_rt("truth").get_by_id(truth_id)
        if not item:
            raise HTTPException(status_code=404, detail=f"Truth '{truth_id}' not found")
        return {"truth": item}

    @router.put("/truths/by-id/{truth_id}")
    async def admin_update_truth_by_id(truth_id: str, req: AdminTruthUpsertReq) -> dict[str, Any]:
        norm_tags = [str(t).strip().lower() for t in req.tags if str(t).strip()]
        vis = "private" if ("work" in norm_tags or req.visibility not in ("private", "family")) else req.visibility
        try:
            saved = await get_rt("truth").update_by_id(
                truth_id,
                title=req.title,
                content=req.content,
                tags=norm_tags,
                visibility=vis,
                reason=req.reason or "updated_via_console",
                source="console",
            )
            return {"truth": saved}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TruthTooLongError as exc:
            raise HTTPException(status_code=422, detail=truth_too_long_payload(exc)) from exc

    @router.delete("/truths/by-id/{truth_id}")
    async def admin_delete_truth_by_id(truth_id: str, reason: str = "deleted_via_console") -> dict[str, Any]:
        deleted = await get_rt("truth").delete_by_id(truth_id, reason=reason)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Truth '{truth_id}' not found")
        return {"status": "deleted", "id": truth_id}

    @router.get("/truths/{key:path}/history")
    async def admin_truth_history(key: str, kind: str | None = None) -> dict[str, Any]:
        clean_key, resolved_kind = _parse_truth_key_and_kind(key, query_kind=kind)
        kwargs: dict[str, Any] = {}
        if resolved_kind != "entities":
            kwargs["kind"] = resolved_kind
        history = await get_rt("truth").get_history(clean_key, **kwargs)
        return {"key": clean_key, "kind": resolved_kind, "history": history}

    @router.post("/truths/{key:path}/rollback")
    async def admin_truth_rollback(key: str, req: AdminRollbackReq, kind: str | None = None) -> dict[str, Any]:
        clean_key, resolved_kind = _parse_truth_key_and_kind(key, query_kind=kind)
        kwargs: dict[str, Any] = {"version": req.version}
        if resolved_kind != "entities":
            kwargs["kind"] = resolved_kind
        try:
            saved = await get_rt("truth").rollback(clean_key, **kwargs)
            return {"truth": saved}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.put("/truths/{key:path}")
    async def admin_upsert_truth(key: str, req: AdminTruthUpsertReq, kind: str | None = None) -> dict[str, Any]:
        clean_key, resolved_kind = _parse_truth_key_and_kind(key, query_kind=kind, body_kind=req.kind)
        norm_tags = [str(t).strip().lower() for t in req.tags if str(t).strip()]
        vis = "private" if ("work" in norm_tags or req.visibility not in ("private", "family")) else req.visibility
        kwargs: dict[str, Any] = {}
        if resolved_kind != "entities":
            kwargs["kind"] = resolved_kind
        try:
            saved = await get_rt("truth").upsert(
                key=clean_key,
                title=req.title,
                content=req.content,
                tags=norm_tags,
                visibility=vis,
                reason=req.reason or "updated_via_console",
                source="console",
                **kwargs,
            )
        except TruthTooLongError as exc:
            raise HTTPException(status_code=422, detail=truth_too_long_payload(exc)) from exc
        return {"truth": saved}

    @router.delete("/truths/{key:path}")
    async def admin_delete_truth(key: str, reason: str = "deleted_via_console", kind: str | None = None) -> dict[str, Any]:
        clean_key, resolved_kind = _parse_truth_key_and_kind(key, query_kind=kind)
        kwargs: dict[str, Any] = {"reason": reason}
        if resolved_kind != "entities":
            kwargs["kind"] = resolved_kind
        deleted = await get_rt("truth").delete(clean_key, **kwargs)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Truth '{clean_key}' not found")
        return {"status": "deleted", "key": clean_key, "kind": resolved_kind}

    @router.get("/reviews")
    async def admin_list_reviews(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        target_key: str | None = None,
    ) -> dict[str, Any]:
        res = await get_rt("mem").manage_pending_truth(
            action="list",
            limit=limit,
            offset=offset,
            target_key=target_key,
        )
        pending = res.get("pending", [])
        return {"pending": pending, "total": res.get("total", len(pending))}

    @router.post("/reviews/bulk-reject")
    async def admin_bulk_reject_reviews(req: AdminBulkRejectReq) -> dict[str, Any]:
        try:
            count = await get_rt("mem").bulk_reject_reviews(
                review_ids=req.review_ids,
                target_key=req.target_key,
                legacy_empty_reason_only=req.legacy_empty_reason_only,
            )
            return {"status": "rejected", "rejected_count": count}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/reviews/{review_id}/resolve")
    async def admin_resolve_review(review_id: str, req: AdminReviewResolveReq) -> dict[str, Any]:
        action = (req.action or "").strip().lower()
        if action not in ("approve", "reject"):
            raise HTTPException(status_code=400, detail="action must be 'approve' or 'reject'")
        try:
            return await get_rt("mem").manage_pending_truth(
                action=action,
                review_id=review_id,
                override_content=req.override_content,
            )
        except TruthTooLongError as exc:
            raise HTTPException(status_code=422, detail=truth_too_long_payload(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/memories")
    async def admin_list_memories(
        q: str | None = None,
        tag: str | None = None,
        kind: str | None = None,
        scope: str | None = None,
        id: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        # Own SQL + real total (spec §10.1): archived rows are hidden, `offset` paginates, and
        # `total` is additive so older clients keep decoding the `memories` list unchanged.
        kwargs: dict[str, Any] = {"query": q, "tag": tag, "limit": limit, "offset": offset}
        if kind is not None:
            kwargs["kind"] = kind
        if scope is not None:
            kwargs["scope"] = scope
        if id is not None:
            kwargs["memory_id"] = id
        return await get_rt("mem").list_memories(**kwargs)

    @router.post("/memories")
    async def admin_create_memory(req: AdminMemoryCreateReq) -> dict[str, Any]:
        if not req.content.strip():
            raise HTTPException(status_code=400, detail="content is required")
        kwargs: dict[str, Any] = {}
        if req.kind and req.kind != "cases":
            kwargs["kind"] = req.kind
        if req.entity_path is not None:
            kwargs["entity_path"] = req.entity_path
        return await get_rt("mem").add_memory(
            content=req.content,
            tags=req.tags,
            visibility=req.visibility,
            source=req.source or "console",
            **kwargs,
        )

    @router.post("/hosts/{old_host}/rename")
    async def admin_rename_host(old_host: str, req: AdminHostRenameReq, request: Request) -> dict[str, Any]:
        """Move every session watermark of ``old_host`` to ``new_host`` — explicit, confirmed, audited.

        The scanner refuses to run under a changed identity (P1.6); this is the sanctioned way to finish a
        real rename: the reading position travels with the device instead of being rebuilt by a full rescan.
        """
        if req.confirm is not True:
            raise HTTPException(status_code=400, detail="confirm must be true: this re-keys every session watermark of the host")
        new_host = req.new_host.strip()
        if not new_host:
            raise HTTPException(status_code=400, detail="new_host must not be empty")
        if new_host == old_host:
            raise HTTPException(status_code=400, detail="new_host equals old_host")
        db = get_rt("db")
        async with db.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(_WM_SELECT, (old_host,))
                old_rows = [dict(r) for r in await cur.fetchall()]
                new_rows: list[dict[str, Any]] = []
                if old_rows:
                    cur = await conn.execute(_WM_SELECT, (new_host,))
                    new_rows = [dict(r) for r in await cur.fetchall()]
                merged = merge_watermark_rows(old_rows, new_rows)
                existing = {(r["agent_type"], r["session_id"]) for r in new_rows}
                for row in merged:
                    await conn.execute(
                        _WM_UPSERT,
                        (new_host, row["agent_type"], row["session_id"], row["file_path"], int(row["last_line_offset"]),
                         row.get("last_sha256") or "", int(row.get("fail_count") or 0), row.get("fail_key") or "", row.get("fail_reason") or ""),
                    )
                if old_rows:
                    await conn.execute("DELETE FROM session_watermarks WHERE source_host = %s", (old_host,))
        merged_into_existing = sum(1 for r in merged if (r["agent_type"], r["session_id"]) in existing)
        logger.warning(
            "host_rename: old=%s new=%s migrated=%d merged_into_existing=%d by=%s",
            old_host, new_host, len(merged), merged_into_existing, request.client.host if request.client else "?",
        )
        return {"old_host": old_host, "new_host": new_host, "migrated": len(merged), "merged_into_existing": merged_into_existing}

    @router.get("/memory-merges")
    async def admin_list_memory_merges(status: str = "open", limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
        """Inbox «记忆合并»: open proposals (pending + needs_decision) with their source excerpts."""
        try:
            return await get_rt("consolidation").list_proposals(status, limit=limit, offset=offset)
        except ConsolidationError as exc:
            raise HTTPException(status_code=exc.status, detail={"error": exc.code, "hint": exc.detail}) from exc

    @router.post("/memory-merges/{proposal_id}/resolve")
    async def admin_resolve_memory_merge(proposal_id: str, req: AdminMemoryMergeResolveReq) -> dict[str, Any]:
        """Approve (optionally with an edited text) or reject a merge proposal — one transaction (design §6)."""
        try:
            return await get_rt("consolidation").resolve_proposal(
                proposal_id, action=req.action, override_content=req.override_content, resolved_by=req.resolved_by or "console"
            )
        except ConsolidationError as exc:
            raise HTTPException(status_code=exc.status, detail={"error": exc.code, "hint": exc.detail}) from exc

    @router.post("/memory-merges/{proposal_id}/delete-sources")
    async def admin_delete_merge_sources(proposal_id: str, req: AdminMemoryMergeDeleteSourcesReq) -> dict[str, Any]:
        """D7: delete ALL source memories of an open proposal for good (confirm must be "delete");
        the proposal and any other open proposal that used one of them becomes `superseded`."""
        try:
            return await get_rt("consolidation").delete_sources(proposal_id, confirm=req.confirm, resolved_by=req.resolved_by or "console")
        except ConsolidationError as exc:
            raise HTTPException(status_code=exc.status, detail={"error": exc.code, "hint": exc.detail}) from exc

    @router.get("/consolidation/status")
    async def admin_consolidation_status() -> dict[str, Any]:
        return await get_rt("consolidation").status()

    @router.post("/consolidation/run")
    async def admin_consolidation_run(req: AdminConsolidationRunReq) -> dict[str, Any]:
        """Trigger a consolidation run. dry_run (default) answers with the read-only report; a real run
        needs `confirm: "apply"`, runs in the background and returns its run_id; 409 if one is active.

        The pass itself (`ConsolidationService.run`) is the same one the CLI and the launchd job use:
        backlog gate, incremental/full watermarks, worker lock and limits, run ledger.
        """
        if req.mode not in ("auto", "incremental", "full"):
            raise HTTPException(status_code=422, detail={"error": "bad_mode", "hint": "mode must be auto, incremental or full"})
        svc: ConsolidationService = get_rt("consolidation")
        if req.dry_run:
            return await svc.dry_run_report(req.mode, sample=max(0, min(int(req.sample), 100)))
        if not svc.policy.enabled:  # the documented rollback switch must hold for API-triggered runs too
            raise HTTPException(status_code=409, detail={"error": "disabled", "hint": "consolidation.enabled is false in policy"})
        if req.confirm != "apply":
            raise HTTPException(status_code=400, detail={"error": "confirm_required", "hint": "a real run needs confirm: apply"})
        task = _RUNTIME_TASKS.get("consolidation") if isinstance(_RUNTIME_TASKS, dict) else None
        if task is not None and not task.done():
            raise HTTPException(status_code=409, detail={"error": "already_running", "hint": "a consolidation run is still active"})
        run_id = await svc.start_run(req.mode)  # opened here so the response can carry it before the task starts
        loop = asyncio.get_running_loop()

        async def _body() -> None:
            try:
                await svc.run(req.mode, force=req.force, run_id=run_id)
            except Exception:  # noqa: BLE001 - `run` already recorded `failed` on the run row; the task must still end quietly
                logger.exception("consolidation run %s (%s) failed", run_id, req.mode)

        _RUNTIME_TASKS["consolidation"] = loop.create_task(_body())
        return {"dry_run": False, "mode": req.mode, "run_id": run_id, "status": "started"}

    @router.get("/rules-block")
    async def admin_rules_block() -> dict[str, str]:
        """The canonical client rules block (`scripts/xbrain_rules_block.md`) with its sha256.

        Clients fetch this at runtime instead of embedding a copy, so "服务端改一处、所有客户端生效"
        holds for the front-door contract too; a client that cannot reach the server falls back to the
        copy bundled at build time (same file, hash-checked by `build_app.sh`).
        """
        path = Path(__file__).resolve().parents[2] / "scripts" / "xbrain_rules_block.md"
        content = path.read_text(encoding="utf-8")
        return {"content": content, "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest()}

    @router.delete("/memories/{memory_id}")
    async def admin_delete_memory(memory_id: str) -> dict[str, Any]:
        deleted = await get_rt("mem").delete_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Memory '{memory_id}' not found")
        return {"status": "deleted", "id": memory_id}

    @router.get("/documents")
    async def admin_list_documents(
        tag: str | None = None,
        q: str | None = None,
        scope: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"tag": tag, "query": q, "limit": limit}
        if scope is not None:
            kwargs["scope"] = scope
        items = await get_rt("doc").list_documents(**kwargs)
        return {"documents": items}

    @router.get("/documents/{doc_id}")
    async def admin_get_document(doc_id: str) -> dict[str, Any]:
        detail = await get_rt("doc").get_document(doc_id)
        if not detail:
            raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
        return detail

    @router.delete("/documents/{doc_id}")
    async def admin_delete_document(doc_id: str) -> dict[str, Any]:
        deleted = await get_rt("doc").delete_document(doc_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
        return {"status": "deleted", "id": doc_id}

    @router.get("/policy")
    async def admin_get_policy() -> dict[str, Any]:
        return get_rt("mem").policy_config.to_dict()

    @router.put("/policy")
    async def admin_update_policy(body: dict[str, Any]) -> dict[str, Any]:
        """Deep-merge the request into the live policy (spec §6).

        An older macOS client only knows `workspace_policy` and part of `truth_guard`; replacing
        the whole file with its body would wipe `search`, `compat_exceptions` and any nested key
        it does not send. Dicts merge recursively, lists are replaced wholesale.
        """
        current = get_rt("mem").policy_config.to_dict()
        new_cfg = parse_policy_dict(deep_merge_policy(current, body if isinstance(body, dict) else {}))
        cfg = get_rt("cfg")
        policy_path = getattr(cfg, "policy_config_path", "policy.yaml")
        await asyncio.to_thread(save_policy_config, policy_path, new_cfg)
        for name in ("mem", "short_term", "search", "truth", "consolidation"):
            try:
                get_rt(name).policy_config = new_cfg
            except (KeyError, RuntimeError):  # not wired in this process (e.g. a test's override_deps)
                pass
        return new_cfg.to_dict()

    @router.post("/policy/evaluate")
    async def admin_evaluate_policy(req: AdminPolicyEvaluateReq) -> dict[str, Any]:
        effective_remote = (req.git_remote or "").strip() or (detect_git_remote(req.cwd) if req.cwd else None)
        decision = get_rt("mem").policy_config.workspace_policy.evaluate(
            cwd=req.cwd,
            git_remote=effective_remote,
        )
        return {
            "effective_git_remote": effective_remote or "",
            "force_tags": decision.force_tags,
            "force_visibility": decision.force_visibility or "",
            "matched_reasons": decision.matched_reasons,
        }

    @router.get("/ledger")
    async def admin_get_ledger(days: int = Query(default=30, ge=1, le=365)) -> dict[str, Any]:
        db = get_rt("db")
        summary_rows = await db.fetchall(
            """
            SELECT provider, model,
                   COALESCE(currency, 'USD') AS currency,
                   COUNT(*) AS calls,
                   COUNT(*) FILTER (WHERE status = 'ok') AS ok_calls,
                   COUNT(*) FILTER (WHERE status <> 'ok') AS error_calls,
                   COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                   COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                   COALESCE(SUM(cost_usd), 0) AS total_cost_usd,
                   COALESCE(SUM(COALESCE(cost_local, cost_usd)), 0) AS total_cost_local,
                   COUNT(*) FILTER (WHERE task_type = 'cognitive_orchestrator') AS orch_calls,
                   COUNT(*) FILTER (WHERE task_type = 'cognitive_orchestrator' AND status = 'ok') AS orch_ok_calls,
                   COUNT(*) FILTER (WHERE task_type = 'cognitive_orchestrator' AND status <> 'ok') AS orch_error_calls,
                   COALESCE(SUM(prompt_tokens) FILTER (WHERE task_type = 'cognitive_orchestrator'), 0) AS orch_prompt_tokens,
                   COALESCE(SUM(completion_tokens) FILTER (WHERE task_type = 'cognitive_orchestrator'), 0) AS orch_completion_tokens,
                   COALESCE(SUM(cost_usd) FILTER (WHERE task_type = 'cognitive_orchestrator'), 0) AS orch_cost_usd
            FROM llm_usage_ledger
            WHERE created_at >= NOW() - (%s || ' days')::interval
              AND COALESCE(task_type, '') <> 'health_probe'
            GROUP BY provider, model, COALESCE(currency, 'USD')
            ORDER BY total_cost_usd DESC, calls DESC
            """,
            (days,),
        )
        failure_rows = await db.fetchall(
            """
            SELECT provider, model, task_type, status, fallback_from, latency_ms,
                   COALESCE(error_message, '') AS error_message, created_at
            FROM llm_usage_ledger
            WHERE status <> 'ok'
              AND created_at >= NOW() - (%s || ' days')::interval
            ORDER BY created_at DESC
            LIMIT 20
            """,
            (days,),
        )
        try:
            latest_rows = await db.fetchall(
                """
                SELECT DISTINCT ON (provider, model)
                       provider, model, status,
                       COALESCE(error_message, '') AS error_message,
                       created_at
                FROM llm_usage_ledger
                ORDER BY provider, model, created_at DESC
                """
            )
        except Exception:
            latest_rows = []

        latest_map: dict[tuple[str, str], dict[str, Any]] = {}
        for r in latest_rows or []:
            key = (str(r.get("provider") or ""), str(r.get("model") or ""))
            if key[0] and key[1]:
                latest_map[key] = dict(r)

        try:
            alert_snap = get_rt("alerts").status()
        except RuntimeError:
            alert_snap = {"active": False, "active_alerts": []}
        active_alert_by_kind: dict[str, str] = {}
        for a in alert_snap.get("active_alerts") or []:
            kind = str(a.get("kind") or "")
            if kind:
                active_alert_by_kind[kind] = str(a.get("message") or kind)
        if alert_snap.get("active") and not active_alert_by_kind and alert_snap.get("kind"):
            active_alert_by_kind[str(alert_snap["kind"])] = str(alert_snap.get("message") or alert_snap["kind"])
        all_failed_msg = active_alert_by_kind.get("llm_all_failed")

        active_routes: dict[str, list[str]] = {}
        active_providers: list[str] = []
        try:
            llm_router = get_rt("router")
        except RuntimeError:
            llm_router = None
        if llm_router is not None and hasattr(llm_router, "_resolve_chain"):
            route_names = list(getattr(llm_router, "routes", {}).keys()) or ["default", "bulk_ingest"]
            seen_prov: set[str] = set()
            for rname in route_names:
                chain = llm_router._resolve_chain(rname)
                active_routes[rname] = [f"{e['name']}/{e['model']}" for e in chain]
                for e in chain:
                    pname = str(e["name"])
                    if pname not in seen_prov:
                        seen_prov.add(pname)
                        active_providers.append(pname)

        def _resolve_live_status(
            prov: str,
            mdl: str,
            is_act: bool,
            fallback_row_status: str | None = None,
        ) -> tuple[str, Any, str]:
            latest = latest_map.get((prov, mdl))
            last_at = latest.get("created_at") if latest else None
            if not is_act:
                return "retired", last_at, ""
            deg_key = f"provider_degraded:{prov}"
            if deg_key in active_alert_by_kind:
                return "alert", last_at, active_alert_by_kind[deg_key]
            if all_failed_msg:
                return "alert", last_at, all_failed_msg
            if latest is None:
                if fallback_row_status:
                    return fallback_row_status, None, ""
                return "idle", None, ""
            st = str(latest.get("status") or "ok")
            err = str(latest.get("error_message") or "")
            if st == "ok":
                return "ok", last_at, ""
            if st == "budget_skipped":
                return "budget_skipped", last_at, err
            return "degraded", last_at, err

        model_statuses: dict[str, dict[str, Any]] = {}
        for chain_list in active_routes.values():
            for hop in chain_list:
                if "/" not in hop or hop in model_statuses:
                    continue
                hp, hm = hop.split("/", 1)
                cur_st, last_at, last_err = _resolve_live_status(hp, hm, True)
                model_statuses[hop] = {
                    "status": cur_st,
                    "last_status_at": last_at,
                    "last_error": last_err,
                }

        summary = []
        for r in summary_rows:
            item = dict(r)
            prov = str(item.get("provider") or "")
            mdl = str(item.get("model") or "")
            item["currency"] = str(item.get("currency") or "USD").upper()
            item["total_cost_usd"] = float(item.get("total_cost_usd") or 0.0)
            raw_local = item.get("total_cost_local")
            item["total_cost_local"] = float(raw_local) if raw_local is not None else item["total_cost_usd"]
            is_act = (not active_providers) or (prov in active_providers)
            cur_st, last_at, last_err = _resolve_live_status(prov, mdl, is_act, item.get("status"))
            item["status"] = cur_st
            item["current_status"] = cur_st
            item["ok_calls"] = int(item.get("ok_calls") if item.get("ok_calls") is not None else (item.get("calls") or 0))
            item["error_calls"] = int(item.get("error_calls") or 0)
            item["last_status_at"] = last_at
            item["last_error"] = last_err
            item["is_active"] = is_act
            summary.append(item)
            model_statuses.setdefault(
                f"{prov}/{mdl}",
                {"status": cur_st, "last_status_at": last_at, "last_error": last_err},
            )

        failures = []
        for r in failure_rows:
            item = dict(r)
            item["error_message"] = str(item.get("error_message") or "")
            failures.append(item)

        try:
            orch_runtime = get_rt("orchestrator").get_metrics()
        except (RuntimeError, AttributeError):
            orch_runtime = {
                "daily_date": "",
                "daily_calls": 0,
                "daily_max_calls": 120,
                "quota_skipped_calls": 0,
                "channel_hits": {},
            }

        orch_summary = {
            **orch_runtime,
            "window_calls": sum(int(r.get("orch_calls") or 0) for r in summary_rows),
            "ok_calls": sum(int(r.get("orch_ok_calls") or 0) for r in summary_rows),
            "error_calls": sum(int(r.get("orch_error_calls") or 0) for r in summary_rows),
            "prompt_tokens": sum(int(r.get("orch_prompt_tokens") or 0) for r in summary_rows),
            "completion_tokens": sum(int(r.get("orch_completion_tokens") or 0) for r in summary_rows),
            "total_cost_usd": sum(float(r.get("orch_cost_usd") or 0.0) for r in summary_rows),
        }

        return {
            "days": days,
            "summary": summary,
            "recent_failures": failures,
            "active_providers": active_providers,
            "active_routes": active_routes,
            "model_statuses": model_statuses,
            "orchestrator": orch_summary,
        }

    @router.post("/models/probe")
    async def admin_probe_models(req: AdminModelProbeReq | None = None) -> dict[str, Any]:
        try:
            llm_router = get_rt("router")
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="LLM router unavailable") from exc

        prov = (req.provider or "").strip() if req else ""
        mdl = (req.model or "").strip() if req else ""
        if prov or mdl:
            if not (prov and mdl):
                raise HTTPException(status_code=400, detail="Both provider and model are required for single-node probe")
            try:
                res = await llm_router.probe_model(prov, mdl)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"results": [res]}

        hops = llm_router.active_route_hops()
        results = await asyncio.gather(*(llm_router.probe_model(p, m) for p, m in hops))
        return {"results": list(results)}

    @router.get("/tree")
    async def admin_tree(
        scope: str | None = None,
        depth: int = Query(default=2, ge=1, le=6),
        include_active_sessions: bool = True,
        recent_days: int | None = Query(default=None, ge=1, le=365),
    ) -> dict[str, Any]:
        return await get_rt("search").kb_tree(
            scope=scope,
            depth=depth,
            include_active_sessions=include_active_sessions,
            recent_days=recent_days,
        )

    @router.get("/scope/{entity_path:path}")
    async def admin_scope_detail(
        entity_path: str,
        kind: str | None = None,
        memories_limit: int = Query(default=50, ge=1, le=200),
        memories_offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        try:
            return await get_rt("search").kb_get(
                entity_path=entity_path,
                kind=kind,
                memories_limit=memories_limit,
                memories_offset=memories_offset,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/short-term")
    async def admin_list_short_term(
        scope_key: str | None = None,
        scope: str | None = None,
        tag: str | None = None,
        status: str | None = None,
        include_inactive: bool = True,
        limit: int = Query(default=100, ge=1, le=200),
    ) -> dict[str, Any]:
        tags = [tag.strip().lower()] if tag and tag.strip() else None
        kwargs: dict[str, Any] = {
            "scope_key": scope_key,
            "tags": tags,
            "status": status,
            "include_inactive": include_inactive,
            "limit": limit,
        }
        if scope is not None:
            kwargs["scope"] = scope
        items = await get_rt("short_term").get(**kwargs)
        return {"short_term_memories": items}

    @router.post("/short-term/gc")
    async def admin_gc_short_term() -> dict[str, int]:
        return await get_rt("short_term").run_gc()

    # ---- Phase 2: Aliases & Node Merges ----

    @router.get("/aliases")
    async def admin_list_aliases(canonical_path: str | None = None) -> dict[str, Any]:
        items = await get_rt("node_merge").list_aliases(canonical_path=canonical_path)
        return {"aliases": items}

    @router.post("/aliases")
    async def admin_add_alias(req: AdminAliasCreateReq) -> dict[str, Any]:
        try:
            saved = await get_rt("node_merge").add_alias(req.alias_path, req.canonical_path)
            return {"alias": saved}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/aliases/{alias_path:path}")
    async def admin_delete_alias(alias_path: str) -> dict[str, Any]:
        try:
            deleted = await get_rt("node_merge").delete_alias(alias_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Alias '{alias_path}' not found")
        return {"status": "deleted", "alias_path": alias_path}

    @router.get("/node-merges")
    async def admin_list_node_merges(
        status: str = "pending",
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        return await get_rt("node_merge").list_proposals(status=status, limit=limit)

    @router.post("/node-merges/discover")
    async def admin_discover_node_merges(req: AdminNodeMergeDiscoverReq | None = None) -> dict[str, Any]:
        body = req or AdminNodeMergeDiscoverReq()
        return await get_rt("node_merge").discover_candidates(
            min_similarity=body.min_similarity,
            limit=body.limit,
            dry_run=body.dry_run,
        )

    @router.post("/node-merges/{proposal_id}/resolve")
    async def admin_resolve_node_merge(proposal_id: str, req: AdminNodeMergeResolveReq) -> dict[str, Any]:
        try:
            return await get_rt("node_merge").resolve_proposal(
                proposal_id,
                action=req.action,
                resolved_by=req.resolved_by or "console",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/items/move")
    async def admin_move_item(req: AdminMoveItemReq) -> dict[str, Any]:
        try:
            return await get_rt("node_merge").move_item(
                item_type=req.item_type,
                item_id=req.item_id,
                target_entity_path=req.target_entity_path,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/scope/rename")
    async def admin_rename_scope(req: AdminRenameScopeReq) -> dict[str, Any]:
        try:
            return await get_rt("node_merge").rename_subtree(
                source_path=req.source_path,
                target_path=req.target_path,
                record_alias=req.record_alias,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/scope/delete")
    async def admin_delete_scope(req: AdminDeleteScopeReq) -> dict[str, Any]:
        try:
            return await get_rt("node_merge").delete_subtree(
                entity_path=req.entity_path,
                mode=req.mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/scope/tidy-plan")
    async def admin_tidy_plan() -> dict[str, Any]:
        return await get_rt("node_merge").plan_tidy()

    @router.post("/scope/tidy-apply")
    async def admin_tidy_apply(req: AdminTidyApplyReq) -> dict[str, Any]:
        return await get_rt("node_merge").apply_tidy(
            subtree_merges=[m.model_dump() for m in req.subtree_merges],
            item_moves=[m.model_dump() for m in req.item_moves],
        )

    # ---- Phase 2: Backlog Items ----

    @router.get("/backlog")
    async def admin_list_backlog(
        status: str | None = None,
        scope: str | None = None,
        limit: int = Query(default=100, ge=1, le=200),
    ) -> dict[str, Any]:
        items = await get_rt("backlog").list_items(status=status, scope=scope, limit=limit)
        return {"backlog_items": items}

    @router.post("/backlog")
    async def admin_create_backlog(req: AdminBacklogCreateReq) -> dict[str, Any]:
        try:
            saved = await get_rt("backlog").create(
                title=req.title,
                summary=req.summary,
                entity_path=req.entity_path,
                anchors=req.anchors,
                remind_after=req.remind_after,
                visibility=req.visibility,
            )
            return {"backlog_item": saved}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/backlog/trigger-due")
    async def admin_trigger_due_backlog() -> dict[str, Any]:
        items = await get_rt("backlog").trigger_due_reminders()
        return {"triggered": len(items), "backlog_items": items}

    @router.post("/backlog/{item_id}/activate")
    async def admin_activate_backlog(item_id: str) -> dict[str, Any]:
        try:
            return await get_rt("backlog").activate(item_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/backlog/{item_id}/archive")
    async def admin_archive_backlog(item_id: str) -> dict[str, Any]:
        try:
            saved = await get_rt("backlog").archive(item_id)
            return {"backlog_item": saved}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.delete("/backlog/{item_id}")
    async def admin_delete_backlog(item_id: str) -> dict[str, Any]:
        deleted = await get_rt("backlog").delete(item_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Backlog item '{item_id}' not found")
        return {"status": "deleted", "id": item_id}

    # ---- Phase 2: Events Timeline ----

    @router.get("/events")
    async def admin_list_events(
        days: int = Query(default=30, ge=1, le=365),
        scope: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        items = await get_rt("events").list_events(days=days, scope=scope, limit=limit)
        return {"events": items}

    @router.post("/events/rollup")
    async def admin_rollup_events(req: AdminEventsRollupReq | None = None) -> dict[str, Any]:
        body = req or AdminEventsRollupReq()
        return await get_rt("events").generate_period_summary(days=body.days, dry_run=body.dry_run)

    @router.post("/short-term/by-id/{stm_id}/close")
    async def admin_close_short_term_by_id(stm_id: str, req: AdminShortTermCloseReq) -> dict[str, Any]:
        try:
            return await get_rt("short_term").close_by_id(
                stm_id,
                promote_to_memory=req.promote_to_memory,
                promotion_note=req.promotion_note,
                check_truth_conflicts=req.check_truth_conflicts,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/short-term/by-id/{stm_id}/extend")
    async def admin_extend_short_term_by_id(stm_id: str, req: AdminShortTermExtendReq) -> dict[str, Any]:
        try:
            updated = await get_rt("short_term").extend_by_id(stm_id, ttl_hours=req.ttl_hours)
            return {"short_term_memory": updated}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.delete("/short-term/by-id/{stm_id}")
    async def admin_delete_short_term_by_id(stm_id: str) -> dict[str, Any]:
        deleted = await get_rt("short_term").delete_by_id(stm_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Short-term memory '{stm_id}' not found")
        return {"status": "deleted", "id": stm_id}

    @router.post("/short-term/{scope_key:path}/close")
    async def admin_close_short_term(scope_key: str, req: AdminShortTermCloseReq) -> dict[str, Any]:
        try:
            clean_scope = validate_scope_key(scope_key)
            return await get_rt("short_term").close(
                scope_key=clean_scope,
                promote_to_memory=req.promote_to_memory,
                promotion_note=req.promotion_note,
                check_truth_conflicts=req.check_truth_conflicts,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/short-term/{scope_key:path}/extend")
    async def admin_extend_short_term(scope_key: str, req: AdminShortTermExtendReq) -> dict[str, Any]:
        try:
            clean_scope = validate_scope_key(scope_key)
            updated = await get_rt("short_term").extend_ttl(clean_scope, ttl_hours=req.ttl_hours)
            return {"short_term_memory": updated}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.put("/short-term/{scope_key:path}")
    async def admin_upsert_short_term(scope_key: str, req: AdminShortTermUpsertReq) -> dict[str, Any]:
        try:
            clean_scope = validate_scope_key(scope_key)
            saved = await get_rt("short_term").save(
                scope_key=clean_scope,
                title=req.title,
                summary=req.summary,
                anchors=req.anchors,
                next_actions=req.next_actions,
                tags=req.tags,
                visibility=req.visibility,
                ttl_hours=req.ttl_hours,
                source_agent=req.source_agent or "console",
                source_session=req.source_session,
                source_locator=req.source_locator,
            )
            return {"short_term_memory": saved}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/short-term/{scope_key:path}")
    async def admin_delete_short_term(scope_key: str) -> dict[str, Any]:
        try:
            clean_scope = validate_scope_key(scope_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        deleted = await get_rt("short_term").delete(clean_scope)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Short-term memory '{clean_scope}' not found")
        return {"status": "deleted", "scope_key": clean_scope}

    @router.get("/embedding/status")
    async def admin_embedding_status() -> dict[str, Any]:
        db = get_rt("db")
        embedder = get_rt("embedder")
        configured_fp = embedder.fingerprint() if hasattr(embedder, "fingerprint") else None
        db_fp = await get_db_embedding_fingerprint(db)
        matched = True
        if db_fp is not None and configured_fp is not None:
            matched = (
                db_fp.get("provider") == configured_fp.get("provider")
                and db_fp.get("model") == configured_fp.get("model")
                and int(db_fp.get("dims") or 1024) == int(configured_fp.get("dims") or 1024)
            )
        write_blocked_reason = getattr(embedder, "write_blocked_reason", None)
        vector_counts = await count_vector_rows(db)
        try:
            reembed_status = get_rt("reembed").get_status()
        except RuntimeError:
            reembed_status = {"status": "idle", "total": 0, "processed": 0}
        return {
            "configured_fingerprint": configured_fp,
            "db_fingerprint": db_fp,
            "matched": matched,
            "write_blocked_reason": write_blocked_reason,
            "vector_counts": vector_counts,
            "reembed": reembed_status,
        }

    @router.post("/embedding/test")
    async def admin_embedding_test(req: AdminEmbeddingConfigReq) -> dict[str, Any]:
        try:
            candidate = build_embedder(
                provider=req.provider,
                model=req.model,
                base_url=req.base_url,
                api_key=req.api_key,
                dims=req.dims,
                keep_alive=req.keep_alive,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            return await ReembedService.probe_target(candidate)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=scrub_secrets(f"Embedding probe failed: {exc}")) from exc

    @router.post("/embedding/reembed")
    async def admin_embedding_reembed(req: AdminEmbeddingConfigReq) -> dict[str, Any]:
        if int(req.dims) != 1024:
            raise HTTPException(status_code=400, detail="Only 1024 dimensions are supported for re-embedding")
        try:
            candidate = build_embedder(
                provider=req.provider,
                model=req.model,
                base_url=req.base_url,
                api_key=req.api_key,
                dims=req.dims,
                keep_alive=req.keep_alive,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        reembed_svc = get_rt("reembed")
        try:
            env_path = get_rt("env_path")
        except RuntimeError:
            env_path = resolve_config_path(".env")
        try:
            cfg = get_rt("cfg")
        except RuntimeError:
            cfg = None

        def _persist_embedding(_fp: dict[str, Any]) -> None:
            save_embedding_env(
                env_path,
                cfg,
                provider=req.provider,
                model=req.model,
                base_url=req.base_url,
                api_key=req.api_key,
                dims=req.dims,
            )

        try:
            return await reembed_svc.start_background_reembed(candidate, on_success=_persist_embedding)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=scrub_secrets(f"Embedding probe failed: {exc}")) from exc

    @router.get("/embedding/reembed/status")
    async def admin_embedding_reembed_status() -> dict[str, Any]:
        return get_rt("reembed").get_status()

    @router.get("/config/llm")
    async def admin_get_llm_config() -> dict[str, Any]:
        try:
            router_obj = get_rt("router")
        except RuntimeError:
            router_obj = None
        try:
            models_path = get_rt("models_path")
        except RuntimeError:
            models_path = resolve_config_path("models.yaml")
        return get_llm_config_summary(router_obj, models_path)

    @router.put("/config/llm")
    async def admin_update_llm_config(req: AdminLLMConfigUpdateReq) -> dict[str, Any]:
        try:
            router_obj = get_rt("router")
        except RuntimeError:
            router_obj = None
        try:
            models_path = get_rt("models_path")
        except RuntimeError:
            models_path = resolve_config_path("models.yaml")
        try:
            env_path = get_rt("env_path")
        except RuntimeError:
            env_path = resolve_config_path(".env")
        try:
            return save_llm_config(
                models_path,
                env_path,
                router_obj,
                provider=req.provider,
                base_url=req.base_url,
                api_key=req.api_key,
                default_model=req.default_model,
                ingest_model=req.ingest_model or req.default_model,
                api_key_env=req.api_key_env or None,
                as_fallback=req.as_fallback,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/config/llm/routes")
    async def admin_update_llm_routes(req: AdminLLMRoutesUpdateReq) -> dict[str, Any]:
        try:
            router_obj = get_rt("router")
        except RuntimeError:
            router_obj = None
        try:
            models_path = get_rt("models_path")
        except RuntimeError:
            models_path = resolve_config_path("models.yaml")
        try:
            return save_llm_routes(
                models_path,
                router_obj,
                default_routes=req.default,
                ingest_routes=req.bulk_ingest,
                sync_bulk_ingest=req.sync_bulk_ingest,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/config/llm/providers/{name}")
    async def admin_upsert_llm_provider(name: str, req: AdminLLMProviderUpsertReq) -> dict[str, Any]:
        try:
            router_obj = get_rt("router")
        except RuntimeError:
            router_obj = None
        try:
            models_path = get_rt("models_path")
        except RuntimeError:
            models_path = resolve_config_path("models.yaml")
        try:
            env_path = get_rt("env_path")
        except RuntimeError:
            env_path = resolve_config_path(".env")
        try:
            return upsert_llm_provider(
                models_path,
                env_path,
                router_obj,
                name=name,
                base_url=req.base_url,
                api_key=req.api_key,
                api_key_env=req.api_key_env or None,
                currency=req.currency,
                proxy=req.proxy,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/config/llm/providers/{name}")
    async def admin_delete_llm_provider(name: str) -> dict[str, Any]:
        try:
            router_obj = get_rt("router")
        except RuntimeError:
            router_obj = None
        try:
            models_path = get_rt("models_path")
        except RuntimeError:
            models_path = resolve_config_path("models.yaml")
        try:
            return delete_llm_provider(models_path, router_obj, name=name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/config/llm/providers/models")
    async def admin_list_provider_models(req: AdminProviderModelsReq) -> dict[str, Any]:
        resolved_base = req.base_url.strip()
        resolved_key = req.api_key.strip()
        if req.provider.strip():
            try:
                router_obj = get_rt("router")
                prov_cfg = getattr(router_obj, "providers_by_name", {}).get(req.provider.strip()) or {}
                if not resolved_base:
                    resolved_base = str(prov_cfg.get("base_url") or "").strip()
                if not resolved_key:
                    env_name = str(prov_cfg.get("api_key_env") or "").strip()
                    if env_name:
                        resolved_key = os.environ.get(env_name, "").strip()
            except RuntimeError:
                pass
        try:
            models = await fetch_provider_models(base_url=resolved_base, api_key=resolved_key)
            return {"models": models}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=scrub_secrets(f"Failed to fetch models: {exc}")) from exc

    @router.post("/config/llm/test")
    async def admin_test_llm_config(req: AdminLLMTestReq) -> dict[str, Any]:
        resolved_key = req.api_key.strip()
        if not resolved_key and req.provider.strip():
            try:
                router_obj = get_rt("router")
                prov_cfg = getattr(router_obj, "providers_by_name", {}).get(req.provider.strip()) or {}
                env_name = str(prov_cfg.get("api_key_env") or "").strip()
                if env_name:
                    resolved_key = os.environ.get(env_name, "").strip()
            except RuntimeError:
                pass
        try:
            return await test_llm_provider(
                base_url=req.base_url,
                api_key=resolved_key,
                model=req.model,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=scrub_secrets(f"LLM probe failed: {exc}")) from exc

    @router.get("/diagnostics/export")
    async def admin_export_diagnostics() -> dict[str, Any]:
        overview = await admin_overview()
        llm_summary = await admin_get_llm_config()
        emb_status = await admin_embedding_status()
        return build_sanitized_diagnostics(overview, llm_summary, emb_status)

    return router
