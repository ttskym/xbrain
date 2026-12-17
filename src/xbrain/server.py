from __future__ import annotations

import asyncio
import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

from xbrain import API_VERSION, __version__
from xbrain.admin_routes import create_admin_router
from xbrain.alerts import AlertManager
from xbrain.backlog_service import BacklogService
from xbrain.config import Settings, default_resource_root, get_settings, load_models_config, probe_storage_health, resolve_config_path
from xbrain.consolidation_service import ConsolidationService
from xbrain.db import Database
from xbrain.doc_service import DocService
from xbrain.embedder import HotSwappableEmbedder, Reranker, build_embedder_from_settings
from xbrain.events_service import EventsService
from xbrain.llm_router import LLMRouter, PgLedgerRepo
from xbrain.mem_service import MemService
from xbrain.node_merge_service import NodeMergeService
from xbrain.oauth import OAuthBearerMiddleware, OAuthService, register_oauth_routes
from xbrain.orchestrator import CognitiveOrchestrator, RouterTransientError, compute_fail_key
from xbrain.reembed_service import ReembedService, verify_or_init_fingerprint

logger = logging.getLogger("xbrain.server")
from xbrain.policy import load_policy_config
from xbrain.search_service import SearchService
from xbrain.short_term_service import ShortTermMemoryService
from xbrain.truth_service import TruthService, TruthTooLongError, truth_too_long_payload

mcp = MCPServer("xBrain")
mcp_external = MCPServer("xBrain External")


def _normalize_source(raw: str | None) -> str:
    low = str(raw or "").strip().lower()
    if not low:
        return ""
    if "antigravity" in low:
        return "antigravity"
    if "claude" in low:
        return "claude_code"
    if "codex" in low or "openai" in low:
        return "codex"
    if "cursor" in low:
        return "cursor"
    if "gemini" in low:
        return "gemini_app"
    if "quickbar" in low:
        return "quickbar"
    if "console" in low or "admin" in low:
        return "console"
    if low == "mcp":
        return "mcp"
    return ""


def _resolve_mcp_source(ctx: Context | None, explicit: str | None = None, default: str = "mcp") -> str:
    raw_explicit = str(explicit or "").strip()
    if raw_explicit and raw_explicit.lower() not in ("agent", "mcp"):
        norm = _normalize_source(raw_explicit)
        if norm:
            return norm
    try:
        session = getattr(ctx, "session", None)
        client_params = getattr(session, "client_params", None)
        client_info = getattr(client_params, "clientInfo", None)
        client_name = getattr(client_info, "name", None)
        norm = _normalize_source(client_name)
        if norm:
            return norm
    except Exception:
        pass
    return default
_RUNTIME: dict[str, Any] = {}


def _rt(name: str) -> Any:
    if name not in _RUNTIME:
        raise RuntimeError(f"xBrain runtime dependency '{name}' is not initialized")
    return _RUNTIME[name]


def _excluded_tags() -> set[str]:
    cfg = _RUNTIME.get("cfg")
    if cfg is not None:
        return cfg.external_excluded_tag_set
    return {"work"}


def _is_external_excluded(tags: list[str] | None, key: str = "") -> bool:
    excluded = _excluded_tags()
    if not excluded:
        return False
    norm_tags = {str(t).strip().lower() for t in (tags or []) if str(t).strip()}
    if norm_tags & excluded:
        return True
    low_key = key.strip().lower()
    if low_key.startswith("me/cognition") or low_key.startswith("me.cognition"):
        return True
    if "work" in excluded and (low_key == "work" or low_key.startswith("work.") or low_key.startswith("work:") or low_key.startswith("work/")):
        return True
    return False


def _sanitize_external_short_term(item: dict[str, Any]) -> dict[str, Any]:
    """Strip local filesystem `locator` paths from `source_refs` before returning over public `/mcp-external`."""
    out = dict(item)
    refs = out.get("source_refs")
    if isinstance(refs, list):
        out["source_refs"] = [{k: v for k, v in dict(r).items() if k != "locator"} for r in refs if isinstance(r, dict)]
    return out


@mcp_external.tool(name="kb_search")
async def external_kb_search(
    query: str,
    top_k: int = 6,
    tags: list[str] | None = None,
    visibility_scope: str = "all",
    channels: list[str] | None = None,
    scope: str | None = None,
    kinds: list[str] | None = None,
) -> dict[str, Any]:
    """Search xBrain personal/home truths, documents, memories, and active short-term memories.

    Narrow with `scope`, `kinds`, or `channels` when known to keep context compact.
    Long `doc_chunk` snippets (> 600 chars) are truncated (`truncated: true`); call `kb_get(doc_id_or_path=...)` for full L2 Markdown.
    """
    kwargs: dict[str, Any] = {
        "query": query,
        "top_k": top_k,
        "tags": tags,
        "visibility_scope": visibility_scope,
        "channels": channels,
    }
    if scope is not None:
        kwargs["scope"] = scope
    if kinds is not None:
        kwargs["kinds"] = kinds
    res = await _rt("search").kb_search(**kwargs)
    truths = [
        t for t in res.get("truths", [])
        if not _is_external_excluded(t.get("tags"), str(t.get("entity_path") or t.get("key") or ""))
    ]
    short_terms = [
        _sanitize_external_short_term(s)
        for s in res.get("short_term_memories", [])
        if not _is_external_excluded(s.get("tags"), str(s.get("entity_path") or s.get("scope_key") or ""))
    ]
    filtered_results = []
    for item in res.get("results", []):
        item_tags = item.get("tags")
        if item_tags is None and isinstance(item.get("metadata"), dict):
            item_tags = item["metadata"].get("tags")
        item_ep = str(item.get("entity_path") or "")
        if not _is_external_excluded(item_tags, item_ep):
            filtered_results.append(item)
    out: dict[str, Any] = {"truths": truths, "short_term_memories": short_terms, "results": filtered_results}
    if "scope_fallback_hint" in res:
        out["scope_fallback_hint"] = res["scope_fallback_hint"]
    return out


@mcp_external.tool(name="kb_tree")
async def external_kb_tree(
    scope: str | None = None,
    depth: int = 2,
    include_active_sessions: bool = True,
    recent_days: int | None = None,
    visibility_scope: str = "all",
) -> dict[str, Any]:
    """Return L0 entity_path tree map with counts and active personal/home sessions."""
    if scope and _is_external_excluded(None, scope):
        return {"scope": scope, "depth": depth, "nodes": [], "active_sessions": [], "recent_events": []}
    res = await _rt("search").kb_tree(
        scope=scope,
        depth=depth,
        include_active_sessions=include_active_sessions,
        recent_days=recent_days,
        visibility_scope=visibility_scope,
    )
    nodes = [n for n in res.get("nodes", []) if not _is_external_excluded(None, str(n.get("entity_path") or ""))]
    sessions = [
        _sanitize_external_short_term(s)
        for s in res.get("active_sessions", [])
        if not _is_external_excluded(s.get("tags"), str(s.get("entity_path") or s.get("scope_key") or ""))
    ]
    return {**res, "nodes": nodes, "active_sessions": sessions}


@mcp_external.tool(name="kb_get")
async def external_kb_get(
    entity_path: str | None = None,
    kind: str | None = None,
    doc_id_or_path: str | None = None,
    visibility_scope: str = "all",
) -> dict[str, Any]:
    """Fetch exact personal/home cards under `entity_path` or full lossless Markdown by `doc_id_or_path`."""
    if entity_path and _is_external_excluded(None, entity_path):
        return {"error": "forbidden_scope", "detail": "External MCP cannot access excluded scopes."}
    res = await _rt("search").kb_get(
        entity_path=entity_path,
        kind=kind,
        doc_id_or_path=doc_id_or_path,
        visibility_scope=visibility_scope,
    )
    if doc_id_or_path and res.get("found"):
        doc_meta = res.get("document") or {}
        if _is_external_excluded(doc_meta.get("tags"), str(doc_meta.get("entity_path") or "")):
            return {"found": False, "doc_id_or_path": doc_id_or_path}
        return res
    if entity_path:
        res["truths"] = [t for t in res.get("truths", []) if not _is_external_excluded(t.get("tags"), str(t.get("entity_path") or t.get("key") or ""))]
        res["documents"] = [d for d in res.get("documents", []) if not _is_external_excluded(d.get("tags"), str(d.get("entity_path") or ""))]
        res["short_term_memories"] = [
            _sanitize_external_short_term(s)
            for s in res.get("short_term_memories", [])
            if not _is_external_excluded(s.get("tags"), str(s.get("entity_path") or s.get("scope_key") or ""))
        ]
        res["memories"] = [m for m in res.get("memories", []) if not _is_external_excluded(m.get("tags"), str(m.get("entity_path") or ""))]
    return res


@mcp_external.tool(name="truth_get")
async def external_truth_get(key_or_prefix: str, kind: str | None = None) -> list[dict[str, Any]]:
    """Fetch exact or prefix-matched authoritative truth facts (non-work)."""
    kwargs: dict[str, Any] = {}
    if kind is not None:
        kwargs["kind"] = kind
    rows = await _rt("truth").get(key_or_prefix=key_or_prefix, **kwargs)
    return [r for r in rows if not _is_external_excluded(r.get("tags"), str(r.get("key") or ""))]


@mcp_external.tool(name="memory_add")
async def external_memory_add(
    content: str,
    tags: list[str] | None = None,
    visibility: str = "private",
    kind: str = "cases",
    entity_path: str | None = None,
) -> dict[str, Any]:
    """Save a personal/home episodic lesson (`cases`, default) or reusable rule (`patterns`) to xBrain.

    Optional `entity_path` (normalized `/`-separated lowercase, e.g. `home/network`, `me/travel`)
    places the memory on the knowledge tree.
    Admission: useful across devices and still true in three months; no single-host config
    details, no progress chatter, no document outlines.
    """
    if entity_path and _is_external_excluded(None, entity_path):
        return {"error": "forbidden_scope", "detail": "External MCP cannot modify excluded entity paths."}
    excluded = _excluded_tags()
    clean_tags = [t for t in (tags or []) if str(t).strip().lower() not in excluded]
    kwargs: dict[str, Any] = {}
    if kind and kind != "cases":
        kwargs["kind"] = kind
    if entity_path is not None:
        kwargs["entity_path"] = entity_path
    return await _rt("mem").add_memory(
        content=content,
        tags=clean_tags or None,
        visibility=visibility,
        source="gemini_app",
        **kwargs,
    )


@mcp_external.tool(name="truth_upsert")
async def external_truth_upsert(
    key: str,
    title: str,
    content: str,
    tags: list[str] | None = None,
    visibility: str = "private",
    reason: str = "",
    kind: str = "entities",
) -> dict[str, Any]:
    """Create or update a personal/home authoritative truth card (<= 1200 chars).

    `key` is a normalized `/`-separated `entity_path` (e.g. `home/network/router`, `me/preferences/travel`).
    `kind` is one of `entities` (default), `preferences`, or `profile`.
    Admission: only facts useful across devices that stay true for months (IP/port/path/version/
    baseline/preference). Never single-host config; plans and narratives do not belong here.
    """
    if _is_external_excluded(tags, key):
        return {"error": "forbidden_scope", "detail": "External MCP cannot modify excluded tags or keys."}
    kwargs: dict[str, Any] = {}
    if kind and kind != "entities":
        kwargs["kind"] = kind
    try:
        return await _rt("truth").upsert(
            key=key,
            title=title,
            content=content,
            tags=tags,
            visibility=visibility,
            reason=reason,
            source="gemini_app",
            **kwargs,
        )
    except TruthTooLongError as exc:
        return truth_too_long_payload(exc)


@mcp_external.tool(name="short_memory_save")
async def external_short_memory_save(
    scope_key: str,
    title: str,
    summary: str,
    anchors: list[str] | None = None,
    next_actions: list[str] | None = None,
    tags: list[str] | None = None,
    visibility: str = "private",
    ttl_hours: int | None = None,
) -> dict[str, Any]:
    """Save or rolling-update a personal/home L0 short-term memory snapshot."""
    if _is_external_excluded(tags, scope_key):
        return {"error": "forbidden_scope", "detail": "External MCP cannot modify excluded tags or scope keys."}
    saved = await _rt("short_term").save(
        scope_key=scope_key,
        title=title,
        summary=summary,
        anchors=anchors,
        next_actions=next_actions,
        tags=tags,
        visibility=visibility,
        ttl_hours=ttl_hours,
        source_agent="gemini_app",
    )
    return _sanitize_external_short_term(saved)


@mcp_external.tool(name="short_memory_get")
async def external_short_memory_get(
    scope_key: str | None = None,
    tags: list[str] | None = None,
    visibility_scope: str = "all",
    limit: int = 10,
) -> list[dict[str, Any]]:
    """List active personal/home L0 short-term memories (work-scoped items excluded)."""
    if scope_key and _is_external_excluded(None, scope_key):
        return []
    excluded = _excluded_tags()
    clean_tags = [t for t in (tags or []) if str(t).strip().lower() not in excluded] or None
    rows = await _rt("short_term").get(
        scope_key=scope_key,
        tags=clean_tags,
        visibility_scope=visibility_scope,
        include_inactive=False,
        limit=limit,
    )
    return [
        _sanitize_external_short_term(r)
        for r in rows
        if not _is_external_excluded(r.get("tags"), str(r.get("scope_key") or ""))
    ]


@mcp_external.tool(name="short_memory_close")
async def external_short_memory_close(
    scope_key: str,
    promote_to_memory: bool = False,
    promotion_note: str = "",
) -> dict[str, Any]:
    """Close a personal/home L0 short-term memory and optionally promote takeaways."""
    if _is_external_excluded(None, scope_key):
        return {"error": "forbidden_scope", "detail": "External MCP cannot modify excluded scope keys."}
    existing = await _rt("short_term").get_exact(scope_key)
    if existing and _is_external_excluded(existing.get("tags"), str(existing.get("scope_key") or "")):
        return {"error": "forbidden_scope", "detail": "External MCP cannot modify excluded tags or scope keys."}
    res = await _rt("short_term").close(
        scope_key=scope_key,
        promote_to_memory=promote_to_memory,
        promotion_note=promotion_note,
    )
    if isinstance(res.get("item"), dict):
        res = {**res, "item": _sanitize_external_short_term(res["item"])}
    return res


@mcp.tool()
async def kb_search(
    query: str,
    top_k: int = 6,
    tags: list[str] | None = None,
    visibility_scope: str = "all",
    channels: list[str] | None = None,
    scope: str | None = None,
    kinds: list[str] | None = None,
) -> dict[str, Any]:
    """Search xBrain: truths (C1), active working context (Working), documents (C2) and memories (C3).

    Narrow with `scope` (`entity_path` subtree, automatic soft fallback if empty), `kinds` (`profile`, `entities`,
    `preferences`, `resources`, `session`, `cases`, `patterns`), or `channels` ("truth" | "short_term" | "doc" | "memory")
    when known to keep context compact. Long `doc_chunk` snippets (> 600 chars) are truncated (`truncated: true`);
    call `kb_get(doc_id_or_path=...)` for full L2 Markdown. Only results above the relevance threshold are returned.
    """
    kwargs: dict[str, Any] = {
        "query": query,
        "top_k": top_k,
        "tags": tags,
        "visibility_scope": visibility_scope,
        "channels": channels,
    }
    if scope is not None:
        kwargs["scope"] = scope
    if kinds is not None:
        kwargs["kinds"] = kinds
    res = await _rt("search").kb_search(**kwargs)
    alerts = _RUNTIME.get("alerts")
    if alerts is not None:
        st = alerts.status()
        if st.get("active"):
            res["system_alert"] = st
    return res


@mcp.tool()
async def kb_tree(
    scope: str | None = None,
    depth: int = 2,
    include_active_sessions: bool = True,
    recent_days: int | None = None,
    visibility_scope: str = "all",
) -> dict[str, Any]:
    """L0 directory map: return `entity_path` tree counts, active sessions, and optional recent events."""
    return await _rt("search").kb_tree(
        scope=scope,
        depth=depth,
        include_active_sessions=include_active_sessions,
        recent_days=recent_days,
        visibility_scope=visibility_scope,
    )


@mcp.tool()
async def kb_get(
    entity_path: str | None = None,
    kind: str | None = None,
    doc_id_or_path: str | None = None,
    visibility_scope: str = "all",
) -> dict[str, Any]:
    """Exact card fetch by `(entity_path, kind)` or L2 lossless Markdown retrieval by `doc_id_or_path`."""
    return await _rt("search").kb_get(
        entity_path=entity_path,
        kind=kind,
        doc_id_or_path=doc_id_or_path,
        visibility_scope=visibility_scope,
    )


@mcp.tool()
async def truth_upsert(
    key: str,
    title: str,
    content: str,
    tags: list[str] | None = None,
    visibility: str = "private",
    reason: str = "",
    kind: str = "entities",
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Create or update an authoritative truth fact (a small card: IP/port/path/version/baseline) and sync to NAS.

    `kind` is one of `entities` (default), `preferences`, or `profile`.
    Admission: only cross-device, long-lived facts belong here. Do NOT store single-host config
    (local env vars, CLI/IDE switches, repo-internal settings) — write those to your own agent
    memory instead. Keep each key to one facet (<= 1200 chars); narratives go to `doc_ingest`.
    Write in the user's language with clean, readable formatting (short bullets or line breaks;
    avoid dense walls of text).
    """
    kwargs: dict[str, Any] = {}
    if kind and kind != "entities":
        kwargs["kind"] = kind
    try:
        return await _rt("truth").upsert(
            key=key,
            title=title,
            content=content,
            tags=tags,
            visibility=visibility,
            reason=reason,
            source=_resolve_mcp_source(ctx),
            **kwargs,
        )
    except TruthTooLongError as exc:
        return truth_too_long_payload(exc)


@mcp.tool()
async def truth_get(key_or_prefix: str, kind: str | None = None) -> list[dict[str, Any]]:
    """[Compat wrapper] Fetch exact or prefix-matched authoritative truth facts (prefer `kb_get`)."""
    kwargs: dict[str, Any] = {}
    if kind is not None:
        kwargs["kind"] = kind
    return await _rt("truth").get(key_or_prefix=key_or_prefix, **kwargs)


@mcp.tool()
async def memory_add(
    content: str,
    tags: list[str] | None = None,
    visibility: str = "private",
    source: str = "agent",
    kind: str = "cases",
    entity_path: str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Save an episodic lesson (`cases`, default) or reusable rule (`patterns`) to Channel 3 (Mem0).

    Admission: reusable across devices/agents and still true in three months. No single-host
    config details, no progress chatter, no document outlines.
    """
    kwargs: dict[str, Any] = {}
    if kind and kind != "cases":
        kwargs["kind"] = kind
    if entity_path is not None:
        kwargs["entity_path"] = entity_path
    resolved_source = _resolve_mcp_source(ctx, explicit=source, default="mcp")
    return await _rt("mem").add_memory(content=content, tags=tags, visibility=visibility, source=resolved_source, **kwargs)


@mcp.tool()
async def doc_ingest(
    title: str,
    content: str,
    source_path: str | None = None,  # optional for older MCP callers; pass a repo-relative path
    tags: list[str] | None = None,
    visibility: str = "private",
    doc_kind: str | None = None,
    entity_path: str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Archive a long-form document into the Document Store for reading from any device.

    Admission: architecture designs (`spec`), evolution roadmaps (`roadmap`), runbooks and deep
    research only. Do NOT store ordinary repo-internal notes (README, module docs, short-term
    implementation plans) — any agent working in that repo can read them locally. `source_path`
    must be repo-relative (e.g. docs/superpowers/specs/foo.md), never an absolute host path.
    """
    kwargs: dict[str, Any] = {}
    if doc_kind is not None:
        kwargs["doc_kind"] = doc_kind
    if entity_path is not None:
        kwargs["entity_path"] = entity_path
    return await _rt("doc").ingest(
        title=title,
        content=content,
        source_path=source_path,
        tags=tags,
        visibility=visibility,
        source=_resolve_mcp_source(ctx),
        **kwargs,
    )


@mcp.tool()
async def pending_truth_manage(action: str, review_id: str | None = None) -> dict[str, Any]:
    """List, approve, or reject queued truth mutations detected by Channel 3."""
    try:
        return await _rt("mem").manage_pending_truth(action=action, review_id=review_id)
    except TruthTooLongError as exc:
        return truth_too_long_payload(exc)  # approving an oversized proposal must not crash the tool


@mcp.tool()
async def kb_usage_report(days: int = 30) -> dict[str, Any]:
    """Query LLM router token usage, USD cost, and fallback counts."""
    rows = await _rt("db").fetchall(
        """
        SELECT provider, model, status,
               COALESCE(currency, 'USD') AS currency,
               COUNT(*) AS calls,
               COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
               COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
               COALESCE(SUM(cost_usd), 0) AS total_cost_usd,
               COALESCE(SUM(COALESCE(cost_local, cost_usd)), 0) AS total_cost_local
        FROM llm_usage_ledger
        WHERE created_at >= NOW() - (%s || ' days')::interval
        GROUP BY provider, model, status, COALESCE(currency, 'USD')
        ORDER BY total_cost_usd DESC, calls DESC
        """,
        (days,),
    )
    return {"days": days, "summary": [dict(r) for r in rows]}


@mcp.tool()
async def session_sync(
    messages: list[dict[str, str]],
    session_id: str,
    source_host: str,
    agent_type: str = "claude",
    tags: list[str] | None = None,
    cwd: str | None = None,
    already_wrote_kb: bool = False,
    git_remote: str | None = None,
    explicit_writes: dict[str, Any] | None = None,
    artifact_candidates: list[dict[str, Any]] | None = None,
    is_final_batch: bool = True,
    idle_minutes: int | None = None,
) -> dict[str, Any]:
    """Push incremental conversation messages for 4-channel cognitive orchestration."""
    kwargs: dict[str, Any] = {
        "messages": messages,
        "session_id": session_id,
        "source_host": source_host,
        "agent_type": agent_type,
        "tags": tags,
        "cwd": cwd,
        "already_wrote_kb": already_wrote_kb,
        "git_remote": git_remote,
        "is_final_batch": is_final_batch,
        "idle_minutes": idle_minutes,
    }
    if explicit_writes is not None:
        kwargs["explicit_writes"] = explicit_writes
    if artifact_candidates is not None:
        kwargs["artifact_candidates"] = artifact_candidates
    orch = _RUNTIME.get("orchestrator")
    if orch is not None:
        return await orch.ingest_session(**kwargs)
    return await _rt("mem").ingest_session(**kwargs)


@mcp.tool()
async def short_memory_save(
    scope_key: str,
    title: str,
    summary: str,
    anchors: list[str] | None = None,
    next_actions: list[str] | None = None,
    tags: list[str] | None = None,
    visibility: str = "private",
    ttl_hours: int | None = None,
    source_agent: str = "",
    source_host: str = "",
    source_session: str = "",
    source_locator: str = "",
    cwd: str | None = None,
    git_remote: str | None = None,
) -> dict[str, Any]:
    """Save or rolling-update a domain-agnostic L0 short-term memory using the 3-layer handoff structure (summary, verbatim anchors, next_actions, and source_refs chain)."""
    return await _rt("short_term").save(
        scope_key=scope_key,
        title=title,
        summary=summary,
        anchors=anchors,
        next_actions=next_actions,
        tags=tags,
        visibility=visibility,
        ttl_hours=ttl_hours,
        source_agent=source_agent,
        source_host=source_host,
        source_session=source_session,
        source_locator=source_locator,
        cwd=cwd,
        git_remote=git_remote,
    )


@mcp.tool()
async def short_memory_get(
    scope_key: str | None = None,
    tags: list[str] | None = None,
    visibility_scope: str = "all",
    include_inactive: bool = False,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Fetch active (or historical) L0 short-term memories for session handoff or cross-device resume."""
    return await _rt("short_term").get(
        scope_key=scope_key,
        tags=tags,
        visibility_scope=visibility_scope,
        include_inactive=include_inactive,
        limit=limit,
    )


@mcp.tool()
async def short_memory_close(
    scope_key: str,
    promote_to_memory: bool = False,
    promotion_note: str = "",
    check_truth_conflicts: bool = True,
) -> dict[str, Any]:
    """Close an L0 short-term memory and optionally graduate durable conclusions to Channel 3 long-term memory."""
    return await _rt("short_term").close(
        scope_key=scope_key,
        promote_to_memory=promote_to_memory,
        promotion_note=promotion_note,
        check_truth_conflicts=check_truth_conflicts,
    )


@mcp.tool()
async def backlog_add(
    title: str,
    summary: str = "",
    entity_path: str = "inbox",
    anchors: list[str] | None = None,
    remind_after: str | None = None,
    visibility: str = "private",
) -> dict[str, Any]:
    """Explicitly save a deferred backlog item (only when the user asks to defer/remember for later)."""
    return await _rt("backlog").create(
        title=title,
        summary=summary,
        entity_path=entity_path,
        anchors=anchors,
        remind_after=remind_after,
        visibility=visibility,
    )


@mcp.tool()
async def backlog_list(
    status: str | None = None,
    scope: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List deferred/triggered backlog items, optionally filtered by `scope` or `status`."""
    return await _rt("backlog").list_items(status=status, scope=scope, limit=limit)


@mcp.tool()
async def backlog_activate(item_id: str) -> dict[str, Any]:
    """Activate a backlog item into an active `session` working context."""
    return await _rt("backlog").activate(item_id)


class SearchReq(BaseModel):
    query: str
    top_k: int = 6
    tags: list[str] | None = None
    visibility_scope: str = "all"
    channels: list[str] | None = None  # "truth" | "short_term" | "doc" | "memory"; None = all
    scope: str | None = None
    kinds: list[str] | None = None


class TruthReq(BaseModel):
    key: str
    title: str
    content: str
    tags: list[str] | None = None
    visibility: str = "private"
    reason: str = ""
    kind: str = "entities"


class DocReq(BaseModel):
    title: str
    content: str
    source_path: str | None = None
    tags: list[str] | None = None
    visibility: str = "private"
    doc_kind: str | None = None
    entity_path: str | None = None


class ArtifactSyncReq(BaseModel):
    source_path: str
    title: str
    content: str
    tags: list[str] | None = None
    visibility: str = "private"
    doc_kind: str | None = None
    entity_path: str | None = None


class SessionReq(BaseModel):
    messages: list[dict[str, str]]
    session_id: str
    source_host: str
    agent_type: str = "claude"
    tags: list[str] | None = None
    cwd: str | None = None
    already_wrote_kb: bool = False
    git_remote: str | None = None
    explicit_writes: dict[str, Any] | None = None
    artifact_candidates: list[dict[str, Any]] | None = None
    is_final_batch: bool = True
    idle_minutes: int | None = None


class WatermarkReq(BaseModel):
    source_host: str
    agent_type: str
    session_id: str
    file_path: str
    last_line_offset: int
    last_sha256: str


def create_app(
    settings: Settings | None = None,
    override_deps: dict[str, Any] | None = None,
    manage_lifespan: bool = True,
) -> FastAPI:
    """Create and configure the xBrain FastAPI + Streamable HTTP MCP application."""
    env_path = resolve_config_path(".env")
    if env_path.is_file():
        load_dotenv(env_path, override=False)
    else:
        load_dotenv()
    cfg = settings or get_settings()
    _RUNTIME["cfg"] = cfg
    mcp_app = mcp.streamable_http_app(stateless_http=True)
    mcp_external_app = mcp_external.streamable_http_app(
        streamable_http_path="/mcp-external",
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    oauth_svc = OAuthService(cfg, lambda: _rt("db"))
    external_protected_app = OAuthBearerMiddleware(mcp_external_app, oauth_svc)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp_app.router.lifespan_context(mcp_app))
            await stack.enter_async_context(mcp_external_app.router.lifespan_context(mcp_external_app))
            if override_deps:
                _RUNTIME.update(override_deps)
                _RUNTIME["cfg"] = cfg
                yield
                return
            db = Database(cfg.database_url)
            await db.open()
            try:
                sql_dir = default_resource_root() / "sql"
                await db.run_migrations(sql_dir / "001_init.sql", sql_dir / "migrations")
                embedder = HotSwappableEmbedder(build_embedder_from_settings(cfg))
                fp_status = await verify_or_init_fingerprint(db, embedder)
                if not fp_status.get("matched"):
                    logger.warning("%s", fp_status.get("message") or "Embedding fingerprint mismatch")
                reembed_svc = ReembedService(db, embedder)
                reranker = Reranker(
                    mode=cfg.reranker_mode,
                    base_url=cfg.reranker_base_url,
                    model=cfg.reranker_model,
                    api_key=cfg.reranker_api_key,
                )
                models_path = resolve_config_path(cfg.models_config_path, "models.yaml")
                policy_path = resolve_config_path(cfg.policy_config_path, "policy.yaml")
                models_cfg = load_models_config(models_path)
                policy_cfg = load_policy_config(policy_path)
                alert_manager = AlertManager()
                router = LLMRouter(models_cfg, PgLedgerRepo(db), alert_manager=alert_manager)
                truth_svc = TruthService(db, embedder, cfg.mirror_root, owner=cfg.owner_id, policy_config=policy_cfg)
                doc_svc = DocService(db, embedder, cfg.mirror_root, owner=cfg.owner_id)
                mem_svc = MemService(
                    db,
                    cfg,
                    truth_svc,
                    enable_mem0=True,
                    llm_router=router,
                    embedder=embedder,
                    policy_config=policy_cfg,
                )
                short_term_svc = ShortTermMemoryService(
                    db,
                    embedder,
                    mem_service=mem_svc,
                    policy_config=policy_cfg,
                    owner=cfg.owner_id,
                    default_ttl_hours=cfg.stm_default_ttl_hours,
                    gc_retention_days=cfg.stm_gc_retention_days,
                    llm_router=router,
                    gc_settlement_enabled=cfg.stm_gc_settlement_enabled,
                    gc_settlement_min_chars=cfg.stm_gc_settlement_min_chars,
                    gc_settlement_max_per_run=cfg.stm_gc_settlement_max_per_run,
                )
                doc_svc.short_term_service = short_term_svc
                backlog_svc = BacklogService(db, embedder, short_term_service=short_term_svc, owner=cfg.owner_id)
                node_merge_svc = NodeMergeService(db, llm_router=router)
                events_svc = EventsService(db, mem_svc, backlog_service=backlog_svc, llm_router=router)
                search_svc = SearchService(
                    db,
                    embedder,
                    reranker,
                    mem_svc,
                    short_term_service=short_term_svc,
                    doc_service=doc_svc,
                    backlog_service=backlog_svc,
                )
                consolidation_svc = ConsolidationService(db, policy_cfg, llm=router.chat_completions, embedder=embedder, mem=mem_svc)
                mem_svc.short_term_service = short_term_svc
                mem_svc.doc_service = doc_svc
                orchestrator = CognitiveOrchestrator(
                    mem_service=mem_svc,
                    short_term_service=short_term_svc,
                    doc_service=doc_svc,
                    settings=cfg,
                    llm_router=router,
                )
                _RUNTIME.update(
                    {
                        "db": db,
                        "embedder": embedder,
                        "alerts": alert_manager,
                        "router": router,
                        "truth": truth_svc,
                        "doc": doc_svc,
                        "mem": mem_svc,
                        "short_term": short_term_svc,
                        "backlog": backlog_svc,
                        "node_merge": node_merge_svc,
                        "events": events_svc,
                        "orchestrator": orchestrator,
                        "search": search_svc,
                        "consolidation": consolidation_svc,
                        "reembed": reembed_svc,
                        "embedding_fingerprint_status": fp_status,
                        "models_path": models_path,
                        "env_path": env_path,
                        "nas_root": cfg.nas_brain_root,
                    }
                )

                async def _stm_gc_loop() -> None:
                    while True:
                        try:
                            await short_term_svc.run_gc()
                            await backlog_svc.trigger_due_reminders()
                            await events_svc.cleanup_old_activity_logs(retention_days=90)
                            await events_svc.generate_period_summary(days=7)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            pass
                        await asyncio.sleep(max(60, int(cfg.stm_gc_interval_seconds)))

                gc_task = asyncio.create_task(_stm_gc_loop())
                try:
                    yield
                finally:
                    gc_task.cancel()
                    try:
                        await gc_task
                    except asyncio.CancelledError:
                        pass
            finally:
                await db.close()

    if override_deps:
        if "orchestrator" not in override_deps:
            _RUNTIME.pop("orchestrator", None)
        _RUNTIME.update(override_deps)

    app = FastAPI(title="xBrain Memory Hub", lifespan=lifespan if manage_lifespan else None)

    @app.get("/health")
    async def health() -> JSONResponse:
        pg_ok = "error"
        try:
            row = await _rt("db").fetchone("SELECT 1 AS ok")
            if row and row.get("ok") == 1:
                pg_ok = "ok"
        except Exception:
            pg_ok = "error"
        storage_info = await probe_storage_health(
            _RUNTIME.get("cfg"),
            _rt("nas_root"),
            ismount_fn=os.path.ismount,
        )
        alerts = _RUNTIME.get("alerts")
        alert_status = alerts.status() if alerts is not None else {"active": False}
        return JSONResponse(
            {
                "status": "ok" if pg_ok == "ok" else "degraded",
                "server_version": __version__,
                "api_version": API_VERSION,
                "postgres": pg_ok,
                "nas_mounted": storage_info["nas_mounted"],
                "storage_backend": storage_info["storage_backend"],
                "storage_ok": storage_info["storage_ok"],
                "alert": alert_status,
            }
        )

    @app.post("/internal/llm/v1/embeddings")
    async def internal_embeddings(body: dict[str, Any]) -> dict[str, Any]:
        raw_input = body.get("input", "")
        texts = [raw_input] if isinstance(raw_input, str) else [str(x) for x in raw_input]
        vecs = await _rt("embedder").embed_passages(texts)
        return {
            "object": "list",
            "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
            "model": body.get("model", cfg.embedding_model),
        }

    @app.post("/internal/llm/v1/chat/completions")
    async def internal_chat(body: dict[str, Any]) -> dict[str, Any]:
        fwd = dict(body)
        task_type = fwd.pop("task_type", "default")
        return await _rt("router").chat_completions(fwd, task_type=task_type)

    @app.post("/api/v1/search")
    async def api_search(req: SearchReq) -> dict[str, Any]:
        try:
            return await kb_search(
                query=req.query,
                top_k=req.top_k,
                tags=req.tags,
                visibility_scope=req.visibility_scope,
                channels=req.channels,
                scope=req.scope,
                kinds=req.kinds,
            )
        except ValueError as exc:
            # An unknown channel/kind name is a caller mistake; say so instead of returning an empty result.
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/v1/truth")
    async def api_truth(req: TruthReq) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if req.kind and req.kind != "entities":
            kwargs["kind"] = req.kind
        try:
            return await _rt("truth").upsert(key=req.key, title=req.title, content=req.content, tags=req.tags, visibility=req.visibility, reason=req.reason, **kwargs)
        except TruthTooLongError as exc:
            raise HTTPException(status_code=422, detail=truth_too_long_payload(exc)) from exc

    @app.post("/api/v1/ingest/doc")
    async def api_doc(req: DocReq) -> dict[str, Any]:
        try:
            return await doc_ingest(
                title=req.title,
                content=req.content,
                source_path=req.source_path,
                tags=req.tags,
                visibility=req.visibility,
                doc_kind=req.doc_kind,
                entity_path=req.entity_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/ingest/artifact-sync")
    async def api_artifact_sync(req: ArtifactSyncReq) -> dict[str, Any]:
        raw_sp = (req.source_path or "").strip()
        if (
            not raw_sp
            or raw_sp.startswith("/")
            or raw_sp.startswith("~")
            or "\\" in raw_sp
            or ".." in Path(raw_sp).parts
        ):
            raise HTTPException(status_code=400, detail="source_path must be a safe repo-relative path")
        try:
            return await doc_ingest(
                title=req.title,
                content=req.content,
                source_path=raw_sp,
                tags=req.tags,
                visibility=req.visibility,
                doc_kind=req.doc_kind,
                entity_path=req.entity_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/ingest/session")
    async def api_session(req: SessionReq) -> dict[str, Any]:
        if req.explicit_writes is None:
            # §10.1 (D1): the v1 scanner protocol (already_wrote_kb only) is rejected. The hit is
            # recorded first so `audit` can name any device that still runs the old scanner.
            try:
                await _rt("mem").record_legacy_client_hit(req.source_host, req.agent_type, req.session_id)
            except Exception as exc:
                logger.warning("legacy_client_hits record failed: %s", exc)
            raise HTTPException(
                status_code=400,
                detail={"error": "legacy_protocol_rejected", "detail": "scanner must send explicit_writes (v2)"},
            )
        try:
            res = await session_sync(
                messages=req.messages,
                session_id=req.session_id,
                source_host=req.source_host,
                agent_type=req.agent_type,
                tags=req.tags,
                cwd=req.cwd,
                already_wrote_kb=req.already_wrote_kb,
                git_remote=req.git_remote,
                explicit_writes=req.explicit_writes,
                artifact_candidates=req.artifact_candidates,
                is_final_batch=req.is_final_batch,
                idle_minutes=req.idle_minutes,
            )
        except RouterTransientError as exc:
            return await _handle_router_transient(req, exc)
        alerts = _RUNTIME.get("alerts")
        if alerts is not None:
            # A clean ingest proves the router is configured again -> clear the stale alert.
            alerts.resolve("router_not_configured", "Router configured")
        return res

    async def _handle_router_transient(req: SessionReq, exc: RouterTransientError) -> dict[str, Any]:
        """Spec §3.5: router failed -> 503 (scanner keeps its watermark and retries); the same
        batch failing ``orchestrator_max_batch_retries`` times in a row is abandoned with an
        alert so one poisoned batch can never block the session forever."""
        reason = str(exc) or "router_error"
        alerts = _RUNTIME.get("alerts")
        if reason == "router_not_configured":
            if alerts is not None:
                alerts.trigger(
                    "router_not_configured",
                    "Cognitive orchestrator has no llm_router configured; session ingest returns 503 until fixed",
                )
            raise HTTPException(status_code=503, detail={"error": "router_transient", "reason": reason}) from exc

        mem = _rt("mem")
        cfg = _RUNTIME.get("cfg")
        max_retries = int(getattr(cfg, "orchestrator_max_batch_retries", 3) or 3)
        fail_key = compute_fail_key(req.source_host, req.agent_type, req.session_id, req.messages)
        abandoned, attempt = False, 1
        try:
            abandoned, attempt = await mem.record_router_failure(
                req.source_host, req.agent_type, req.session_id, fail_key, reason, max_retries=max_retries
            )
        except Exception as counter_exc:  # never let the counter itself break the retry path
            logger.warning("router failure counter unavailable: %s", counter_exc)
        if not abandoned:
            raise HTTPException(
                status_code=503,
                detail={"error": "router_transient", "reason": reason, "attempt": attempt},
            ) from exc
        logger.error("Abandoning session batch after %d router failures: %s/%s/%s (%s)", attempt, req.source_host, req.agent_type, req.session_id, reason)
        try:
            await asyncio.to_thread(
                mem._append_journal,
                [f"[router] abandoned batch after {attempt} failures: {req.source_host}/{req.agent_type}/{req.session_id[:8]} ({reason})"],
            )
        except Exception:
            pass
        if alerts is not None:
            alerts.trigger(
                "router_batch_abandoned",
                f"Abandoned session batch after {attempt} router failures: {req.source_host}/{req.agent_type}/{req.session_id[:8]} ({reason})",
            )
        return {
            "abandoned": True,
            "reason": "router_repeated_failure",
            "attempts": attempt,
            "detail": reason,
            "added": 0,
            "queued_reviews": 0,
            "memories": [],
            "skipped_by_triage": False,
        }

    @app.get("/api/v1/watermarks")
    async def api_get_watermarks(source_host: str) -> dict[str, Any]:
        mem = _rt("mem")
        rows = await mem.get_watermarks(source_host=source_host)
        # `other_host_sessions` (P1.6 §3): sessions known under other hosts but not this one — a
        # renamed scanner would re-read them from line 0. Incremental field; old scanners ignore it.
        return {"source_host": source_host, "watermarks": rows, "other_host_sessions": await mem.find_rescan_suspects(source_host)}

    @app.post("/api/v1/watermarks")
    async def api_upsert_watermark(req: WatermarkReq) -> dict[str, Any]:
        return await _rt("mem").upsert_watermark(
            source_host=req.source_host,
            agent_type=req.agent_type,
            session_id=req.session_id,
            file_path=req.file_path,
            last_line_offset=req.last_line_offset,
            last_sha256=req.last_sha256,
        )

    @app.get("/media/{asset_id}")
    async def get_media(asset_id: str) -> FileResponse:
        row = await _rt("db").fetchone("SELECT file_rel_path FROM media_assets WHERE id::text = %s", (asset_id,))
        if not row:
            raise HTTPException(status_code=404, detail="Media asset not found")
        media_root = (Path(_rt("nas_root")) / "media").resolve()
        target = (media_root / row["file_rel_path"]).resolve()
        if not target.is_relative_to(media_root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Media file missing")
        return FileResponse(target)

    @app.post("/v1/chat/completions")
    async def smart_home_gateway(body: dict[str, Any]) -> dict[str, Any]:
        """Phase 3 smart-home voice/screen gateway skeleton with automatic memory retrieval."""
        msgs = list(body.get("messages") or [])
        last_user = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")
        ctx_block = ""
        if last_user:
            hits = await _rt("search").kb_search(query=str(last_user), top_k=5, visibility_scope=body.get("visibility_scope", "family"))
            lines = [f"- [真值:{t['key']}] {t['content']}" for t in hits.get("truths", [])]
            lines += [f"- [短期:{s['scope_key']}] {s['title']}: {s['summary']}" for s in hits.get("short_term_memories", [])]
            lines += [f"- [{r['kind']}] {r['content']}" for r in hits.get("results", [])]
            if lines:
                ctx_block = "以下是检索到的个人/家庭背景记忆：\n" + "\n".join(lines)
        if ctx_block:
            msgs.insert(0, {"role": "system", "content": ctx_block})
        fwd = dict(body)
        fwd["messages"] = msgs
        return await _rt("router").chat_completions(fwd, task_type="default")

    app.include_router(create_admin_router(_rt))
    register_oauth_routes(app, oauth_svc)

    async def combined_mcp_asgi(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path", "").rstrip("/") == "/mcp-external":
            if scope.get("path") != "/mcp-external":
                scope = dict(scope)
                scope["path"] = "/mcp-external"
            await external_protected_app(scope, receive, send)
            return
        await mcp_app(scope, receive, send)

    app.mount("/", combined_mcp_asgi)
    return app


def main() -> None:
    """Start the Uvicorn ASGI server for xBrain."""
    import uvicorn

    cfg = get_settings()
    uvicorn.run(create_app(cfg), host=cfg.server_host, port=cfg.server_port, loop="asyncio")


if __name__ == "__main__":
    main()
