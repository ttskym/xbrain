from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from xbrain.embedder import OllamaEmbedder
from xbrain.entity_path import resolve_entity_path
from xbrain.policy import PolicyConfig, detect_git_remote
from xbrain.text_utils import scrub_secrets, tokenize_for_fts

logger = logging.getLogger(__name__)

MIN_TTL_HOURS = 1
MAX_TTL_HOURS = 720
MAX_SOURCE_REFS = 10
VALID_STATUSES = ("active", "completed", "promoted", "expired")


def validate_scope_key(scope_key: str) -> str:
    """Validate and normalize a short-term memory `scope_key` (supports `/` hierarchy)."""
    clean = (scope_key or "").strip()
    if (
        not clean
        or len(clean) > 200
        or any(ch.isspace() for ch in clean)
        or clean.startswith("/")
        or clean.endswith("/")
        or "//" in clean
        or "\\" in clean
        or ".." in clean
    ):
        raise ValueError("Invalid scope_key")
    return clean


def _normalize_text_list(items: list[str] | None, *, scrub: bool = True) -> list[str]:
    """Strip, optionally scrub secrets, deduplicate while preserving order, and drop empties."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in items or []:
        text = str(raw or "").strip()
        if not text:
            continue
        if scrub:
            text = scrub_secrets(text).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _parse_json_list(val: Any) -> list[str]:
    """Parse a JSONB list or JSON-encoded string into `list[str]`."""
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x) for x in val if str(x).strip()]
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if str(x).strip()]
        except ValueError:
            return []
    return []


def _iso_or_str(val: Any) -> str:
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val) if val is not None else ""


def _parse_source_refs(val: Any) -> list[dict[str, str]]:
    """Parse `source_refs` JSONB list or JSON string into normalized ref dicts."""
    raw_items: Any = val
    if isinstance(val, str):
        try:
            raw_items = json.loads(val)
        except ValueError:
            return []
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "agent": str(item.get("agent") or "").strip(),
                "host": str(item.get("host") or "").strip(),
                "session_id": str(item.get("session_id") or "").strip(),
                "locator": str(item.get("locator") or "").strip(),
                "saved_at": str(item.get("saved_at") or "").strip(),
            }
        )
    return out


def _merge_source_refs(
    existing: list[dict[str, str]],
    *,
    agent: str,
    host: str,
    session_id: str,
    locator: str,
    saved_at: str,
) -> list[dict[str, str]]:
    """Deduplicate and append the current handoff source ref, keeping the latest `MAX_SOURCE_REFS`."""
    clean_agent = str(agent or "").strip()
    clean_host = str(host or "").strip()
    clean_session = str(session_id or "").strip()
    clean_locator = scrub_secrets(str(locator or "")).strip()

    if not clean_agent and not clean_session and not clean_locator:
        return list(existing[-MAX_SOURCE_REFS:])

    key = (
        (clean_agent.lower(), clean_host.lower(), clean_session)
        if clean_session
        else (clean_agent.lower(), clean_host.lower(), clean_locator)
    )

    merged: list[dict[str, str]] = []
    preserved_locator = clean_locator
    for entry in existing:
        e_agent = str(entry.get("agent") or "").strip()
        e_host = str(entry.get("host") or "").strip()
        e_session = str(entry.get("session_id") or "").strip()
        e_locator = str(entry.get("locator") or "").strip()
        e_key = (
            (e_agent.lower(), e_host.lower(), e_session)
            if e_session
            else (e_agent.lower(), e_host.lower(), e_locator)
        )
        if e_key == key:
            if not preserved_locator and e_locator:
                preserved_locator = e_locator
            continue
        merged.append(
            {
                "agent": e_agent,
                "host": e_host,
                "session_id": e_session,
                "locator": e_locator,
                "saved_at": str(entry.get("saved_at") or "").strip(),
            }
        )

    merged.append(
        {
            "agent": clean_agent,
            "host": clean_host,
            "session_id": clean_session,
            "locator": preserved_locator,
            "saved_at": saved_at,
        }
    )
    return merged[-MAX_SOURCE_REFS:]


def _format_row(row: dict[str, Any]) -> dict[str, Any]:
    """Normalize a database row from `short_term_memories` into an API/MCP dict."""
    out = dict(row)
    if "id" in out and out["id"] is not None:
        out["id"] = str(out["id"])
    out["anchors"] = _parse_json_list(out.get("anchors"))
    out["next_actions"] = _parse_json_list(out.get("next_actions"))
    out["tags"] = [str(t) for t in (out.get("tags") or []) if str(t).strip()]
    out["source_refs"] = _parse_source_refs(out.get("source_refs"))
    out["kind"] = str(out.get("kind") or "session")
    out["entity_path"] = str(out.get("entity_path") or out.get("scope_key") or "")
    if "ttl_hours" in out and out["ttl_hours"] is not None:
        out["ttl_hours"] = int(out["ttl_hours"])
    for ts_key in ("expires_at", "created_at", "updated_at"):
        if ts_key in out:
            out[ts_key] = _iso_or_str(out[ts_key])
    return out


class ShortTermMemoryService:
    """Domain-agnostic L0 short-term memory store with 3-layer fidelity, sliding TTL, and promotion."""

    def __init__(
        self,
        db: Any,
        embedder: OllamaEmbedder,
        mem_service: Any | None = None,
        policy_config: PolicyConfig | None = None,
        owner: str = "default",
        default_ttl_hours: int = 72,
        gc_retention_days: int = 7,
        llm_router: Any | None = None,
        gc_settlement_enabled: bool = True,
        gc_settlement_min_chars: int = 150,
        gc_settlement_max_per_run: int = 5,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.mem_service = mem_service
        self.policy_config = policy_config
        self.owner = owner.strip() if isinstance(owner, str) and owner.strip() else "default"
        self.default_ttl_hours = max(MIN_TTL_HOURS, min(MAX_TTL_HOURS, int(default_ttl_hours)))
        self.gc_retention_days = max(1, int(gc_retention_days))
        self.llm_router = llm_router
        self.gc_settlement_enabled = bool(gc_settlement_enabled)
        self.gc_settlement_min_chars = max(0, int(gc_settlement_min_chars))
        self.gc_settlement_max_per_run = max(1, int(gc_settlement_max_per_run))

    def _apply_policy(
        self,
        scope_key: str,
        tags: list[str] | None,
        visibility: str,
        cwd: str | None,
        git_remote: str | None,
    ) -> tuple[list[str], str]:
        norm_tags: list[str] = []
        seen: set[str] = set()
        for raw in tags or []:
            t = str(raw or "").strip().lower()
            if t and t not in seen:
                seen.add(t)
                norm_tags.append(t)

        force_private = False
        if (cwd or git_remote) and self.policy_config is not None:
            effective_remote = (git_remote or "").strip() or (detect_git_remote(cwd) if cwd else None)
            decision = self.policy_config.workspace_policy.evaluate(cwd=cwd, git_remote=effective_remote)
            for ft in decision.force_tags:
                clean_ft = str(ft).strip().lower()
                if clean_ft and clean_ft not in seen:
                    seen.add(clean_ft)
                    norm_tags.append(clean_ft)
            if decision.force_visibility == "private":
                force_private = True

        is_work_scope = scope_key.lower().startswith(("work:", "work."))
        if is_work_scope and "work" not in seen:
            seen.add("work")
            norm_tags.append("work")

        vis = "family" if visibility == "family" else "private"
        if force_private or "work" in seen or is_work_scope:
            vis = "private"
        return norm_tags, vis

    async def save(
        self,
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
        entity_path: str | None = None,
    ) -> dict[str, Any]:
        """Create or rolling-update a 3-layer short-term memory snapshot by `scope_key`."""
        clean_scope = validate_scope_key(scope_key)
        if entity_path is not None or "/" in clean_scope or "homebrain" in clean_scope.lower():
            resolved_ep = await resolve_entity_path(self.db, entity_path or clean_scope, allow_empty=True) or clean_scope
        else:
            resolved_ep = clean_scope
        clean_title = scrub_secrets((title or "").strip()).strip()
        clean_summary = scrub_secrets((summary or "").strip()).strip()
        if not clean_title:
            raise ValueError("title is required")
        if not clean_summary:
            raise ValueError("summary is required")

        clean_anchors = _normalize_text_list(anchors, scrub=True)
        clean_next = _normalize_text_list(next_actions, scrub=True)
        norm_tags, vis = self._apply_policy(
            scope_key=clean_scope,
            tags=tags,
            visibility=visibility,
            cwd=cwd,
            git_remote=git_remote,
        )

        raw_ttl = self.default_ttl_hours if ttl_hours is None else int(ttl_hours)
        eff_ttl = max(MIN_TTL_HOURS, min(MAX_TTL_HOURS, raw_ttl))
        expires_at = datetime.now(timezone.utc) + timedelta(hours=eff_ttl)

        embed_parts = [clean_title, clean_summary]
        embed_parts.extend(f"- {a}" for a in clean_anchors)
        embed_parts.extend(f"- {n}" for n in clean_next)
        vec = (await self.embedder.embed_passages(["\n".join(embed_parts)]))[0]

        fts_tokens = tokenize_for_fts(
            " ".join([clean_scope, resolved_ep, clean_title, clean_summary, *clean_anchors, *clean_next, *norm_tags])
        )

        existing_row = await self.db.fetchone(
            "SELECT source_refs FROM short_term_memories WHERE scope_key = %s",
            (clean_scope,),
        )
        existing_refs = _parse_source_refs(existing_row.get("source_refs")) if existing_row else []
        now_iso = datetime.now(timezone.utc).isoformat()
        merged_refs = _merge_source_refs(
            existing_refs,
            agent=str(source_agent or "").strip(),
            host=str(source_host or "").strip(),
            session_id=str(source_session or "").strip(),
            locator=str(source_locator or "").strip(),
            saved_at=now_iso,
        )

        row = await self.db.fetchone(
            """
            INSERT INTO short_term_memories (
                scope_key, title, summary, anchors, next_actions,
                tags, visibility, owner, source_agent, source_host, source_session, source_refs,
                status, ttl_hours, expires_at, embedding, tsv, kind, entity_path, created_at, updated_at
            )
            VALUES (
                %s, %s, %s, %s::jsonb, %s::jsonb,
                %s, %s, %s, %s, %s, %s, %s::jsonb,
                'active', %s, %s, %s, to_tsvector('simple', %s), 'session', %s, NOW(), NOW()
            )
            ON CONFLICT (scope_key) DO UPDATE SET
                kind = 'session',
                entity_path = CASE WHEN EXCLUDED.entity_path <> '' THEN EXCLUDED.entity_path ELSE short_term_memories.entity_path END,
                title = EXCLUDED.title,
                summary = EXCLUDED.summary,
                anchors = EXCLUDED.anchors,
                next_actions = EXCLUDED.next_actions,
                tags = EXCLUDED.tags,
                visibility = EXCLUDED.visibility,
                owner = EXCLUDED.owner,
                source_agent = CASE WHEN EXCLUDED.source_agent <> '' THEN EXCLUDED.source_agent ELSE short_term_memories.source_agent END,
                source_host = CASE WHEN EXCLUDED.source_host <> '' THEN EXCLUDED.source_host ELSE short_term_memories.source_host END,
                source_session = CASE WHEN EXCLUDED.source_session <> '' THEN EXCLUDED.source_session ELSE short_term_memories.source_session END,
                source_refs = EXCLUDED.source_refs,
                status = 'active',
                ttl_hours = EXCLUDED.ttl_hours,
                expires_at = EXCLUDED.expires_at,
                embedding = EXCLUDED.embedding,
                tsv = EXCLUDED.tsv,
                updated_at = NOW()
            RETURNING id::text, scope_key, kind, entity_path, title, summary, anchors, next_actions,
                      tags, visibility, owner, source_agent, source_host, source_session, source_refs,
                      status, ttl_hours, expires_at, created_at, updated_at
            """,
            (
                clean_scope,
                clean_title,
                clean_summary,
                json.dumps(clean_anchors, ensure_ascii=False),
                json.dumps(clean_next, ensure_ascii=False),
                norm_tags,
                vis,
                self.owner,
                str(source_agent or "").strip(),
                str(source_host or "").strip(),
                str(source_session or "").strip(),
                json.dumps(merged_refs, ensure_ascii=False),
                eff_ttl,
                expires_at,
                vec,
                fts_tokens,
                resolved_ep,
            ),
        )
        saved = _format_row(dict(row or {}))
        saved["resolved_entity_path"] = saved.get("entity_path") or resolved_ep
        return saved

    async def get(
        self,
        scope_key: str | None = None,
        tags: list[str] | None = None,
        visibility_scope: str = "all",
        status: str | None = None,
        include_inactive: bool = False,
        limit: int = 10,
        scope: str | None = None,
    ) -> list[dict[str, Any]]:
        """List short-term memories filtered by scope prefix, tags, visibility, and active status."""
        clauses: list[str] = []
        params: list[Any] = []

        if scope and scope.strip():
            resolved_scope = await resolve_entity_path(self.db, scope, allow_empty=True)
            if resolved_scope:
                clauses.append("(entity_path = %s OR starts_with(entity_path, %s))")
                params.extend([resolved_scope, f"{resolved_scope}/"])

        if scope_key and scope_key.strip():
            clean_scope = scope_key.strip()
            clauses.append("(scope_key = %s OR scope_key LIKE %s OR entity_path = %s OR starts_with(entity_path, %s))")
            params.extend([clean_scope, f"{clean_scope}%", clean_scope, f"{clean_scope}/"])

        norm_tags = [str(t).strip().lower() for t in (tags or []) if str(t).strip()]
        if norm_tags:
            clauses.append("tags && %s::text[]")
            params.append(norm_tags)

        if visibility_scope == "family":
            clauses.append("visibility = 'family'")

        clean_status = (status or "").strip().lower()
        if clean_status and clean_status in VALID_STATUSES:
            clauses.append("status = %s")
            params.append(clean_status)
        elif not include_inactive:
            clauses.append("status = 'active' AND expires_at > NOW()")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        clamped_limit = max(1, min(200, int(limit)))
        params.append(clamped_limit)

        rows = await self.db.fetchall(
            f"""
            SELECT id::text, scope_key, COALESCE(kind, 'session') AS kind, COALESCE(entity_path, '') AS entity_path,
                   title, summary, anchors, next_actions,
                   tags, visibility, owner, source_agent, source_host, source_session, source_refs,
                   status, ttl_hours, expires_at, created_at, updated_at
            FROM short_term_memories
            {where_sql}
            ORDER BY updated_at DESC
            LIMIT %s
            """,
            tuple(params),
        )
        return [_format_row(dict(r)) for r in rows]

    async def get_exact(self, scope_key: str) -> dict[str, Any] | None:
        """Fetch a single short-term memory by exact `scope_key`."""
        clean_scope = validate_scope_key(scope_key)
        row = await self.db.fetchone(
            """
            SELECT id::text, scope_key, COALESCE(kind, 'session') AS kind, COALESCE(entity_path, '') AS entity_path,
                   title, summary, anchors, next_actions,
                   tags, visibility, owner, source_agent, source_host, source_session, source_refs,
                   status, ttl_hours, expires_at, created_at, updated_at
            FROM short_term_memories
            WHERE scope_key = %s
            """,
            (clean_scope,),
        )
        return _format_row(dict(row)) if row else None

    async def search_active(
        self,
        query: str,
        q_vec: list[float],
        ts_expr: str,
        fts_param: str,
        tags: list[str] | None = None,
        visibility_scope: str = "all",
        limit: int = 3,
        min_score: float = 0.42,
        min_cosine: float | None = None,
        min_cosine_with_lexical_hit: float | None = None,
        scope: str | None = None,
    ) -> list[dict[str, Any]]:
        """Hybrid vector + trgm + FTS search over unexpired active short-term memories.

        With ``min_cosine`` set (B-R3, spec §4.2) the item score is the raw cosine and the same
        threshold rule as the other channels applies (cosine pass, or a lexical hit at the lower
        bound); without it the legacy blended ``min_score`` behaviour is kept for other callers.
        """
        vis_filter = "family" if visibility_scope == "family" else None
        tags_filter = [str(t).strip().lower() for t in (tags or []) if str(t).strip()] or None
        resolved_scope = await resolve_entity_path(self.db, scope, allow_empty=True) if scope else None
        scope_prefix = f"{resolved_scope}/" if resolved_scope else None
        fetch_limit = max(limit * 2, 6)

        rows = await self.db.fetchall(
            f"""
            SELECT id::text, scope_key, COALESCE(entity_path, scope_key) AS entity_path, title, summary, anchors, next_actions,
                   tags, visibility, source_agent, source_session, source_refs,
                   status, ttl_hours, expires_at, updated_at,
                   COALESCE(1 - (embedding <=> %s::vector), 0.0) AS vec_score,
                   GREATEST(similarity(title, %s), similarity(summary, %s)) AS trgm_score,
                   (CASE WHEN tsv @@ {ts_expr} THEN 1 ELSE 0 END) AS fts_hit
            FROM short_term_memories
            WHERE status = 'active'
              AND expires_at > NOW()
              AND (%s::text IS NULL OR visibility = %s)
              AND (%s::text[] IS NULL OR tags && %s::text[])
              AND (%s::text IS NULL OR entity_path = %s OR starts_with(entity_path, %s))
            ORDER BY (
                COALESCE(1 - (embedding <=> %s::vector), 0.0)
                + GREATEST(similarity(title, %s), similarity(summary, %s))
                + CASE WHEN tsv @@ {ts_expr} THEN 0.25 ELSE 0.0 END
            ) DESC, updated_at DESC
            LIMIT %s
            """,
            (
                q_vec,
                query,
                query,
                fts_param,
                vis_filter,
                vis_filter,
                tags_filter,
                tags_filter,
                resolved_scope,
                resolved_scope,
                scope_prefix,
                q_vec,
                query,
                query,
                fts_param,
                fetch_limit,
            ),
        )

        out: list[dict[str, Any]] = []
        for r in rows:
            vec_score = float(r.get("vec_score") or 0.0)
            trgm_score = float(r.get("trgm_score") or 0.0)
            fts_hit = int(r.get("fts_hit") or 0)
            item = _format_row(dict(r))
            item.pop("vec_score", None)
            item.pop("trgm_score", None)
            item.pop("fts_hit", None)
            if min_cosine is not None:
                lexical_hit = fts_hit == 1 or trgm_score >= 0.30
                passes = vec_score >= float(min_cosine) or (
                    lexical_hit and min_cosine_with_lexical_hit is not None and vec_score >= float(min_cosine_with_lexical_hit)
                )
                if not passes:
                    continue
                score = vec_score
                item["lexical_hit"] = lexical_hit
            else:
                score = vec_score + trgm_score + (0.25 if fts_hit else 0.0)
                if score < min_score and fts_hit != 1 and vec_score < min_score:
                    continue
            item["kind"] = "short_term"
            item["domain_kind"] = "session"
            item["score"] = round(score, 4)
            out.append(item)
            if len(out) >= limit:
                break
        return out

    async def close(
        self,
        scope_key: str,
        promote_to_memory: bool = False,
        promotion_note: str = "",
        check_truth_conflicts: bool = True,
    ) -> dict[str, Any]:
        """Close an active short-term memory, optionally promoting durable takeaways to Channel 3."""
        clean_scope = validate_scope_key(scope_key)
        existing = await self.get_exact(clean_scope)
        if not existing:
            raise KeyError(f"Short-term memory '{clean_scope}' not found")

        memory_result: Any = None
        queued_reviews: list[dict[str, Any]] = []
        new_status = "completed"

        if promote_to_memory:
            note = scrub_secrets(promotion_note.strip()).strip()
            if note:
                promo_text = note
            else:
                parts = [existing["title"], existing["summary"]]
                if existing["anchors"]:
                    parts.append("关键锚点:\n" + "\n".join(f"- {a}" for a in existing["anchors"]))
                promo_text = "\n".join(parts)

            if self.mem_service is not None:
                memory_result = await self.mem_service.add_memory(
                    content=promo_text,
                    tags=existing["tags"],
                    visibility=existing["visibility"],
                    source=str(existing.get("source_agent") or ""),
                    entity_path=str(existing.get("entity_path") or ""),
                )
                if check_truth_conflicts and hasattr(self.mem_service, "check_and_queue_truth_conflicts"):
                    try:
                        queued_reviews = await self.mem_service.check_and_queue_truth_conflicts(
                            [promo_text],
                            source_session=existing.get("source_session") or f"stm:{clean_scope}",
                        )
                    except Exception as exc:
                        logger.warning("Truth conflict check failed during short_term close for %s: %s", clean_scope, exc)
            new_status = "promoted"

        updated = await self.db.fetchone(
            """
            UPDATE short_term_memories
            SET status = %s, updated_at = NOW()
            WHERE scope_key = %s
            RETURNING id::text, scope_key, title, summary, anchors, next_actions,
                      tags, visibility, owner, source_agent, source_host, source_session, source_refs,
                      status, ttl_hours, expires_at, created_at, updated_at
            """,
            (new_status, clean_scope),
        )
        return {
            "item": _format_row(dict(updated or {})),
            "promoted": bool(promote_to_memory),
            "memory_result": memory_result,
            "queued_truth_reviews": queued_reviews,
        }

    async def extend_ttl(self, scope_key: str, ttl_hours: int) -> dict[str, Any]:
        """Extend or reactivate a short-term memory's sliding TTL."""
        clean_scope = validate_scope_key(scope_key)
        eff_ttl = max(MIN_TTL_HOURS, min(MAX_TTL_HOURS, int(ttl_hours)))
        expires_at = datetime.now(timezone.utc) + timedelta(hours=eff_ttl)
        row = await self.db.fetchone(
            """
            UPDATE short_term_memories
            SET status = 'active', ttl_hours = %s, expires_at = %s, updated_at = NOW()
            WHERE scope_key = %s
            RETURNING id::text, scope_key, title, summary, anchors, next_actions,
                      tags, visibility, owner, source_agent, source_host, source_session, source_refs,
                      status, ttl_hours, expires_at, created_at, updated_at
            """,
            (eff_ttl, expires_at, clean_scope),
        )
        if not row:
            raise KeyError(f"Short-term memory '{clean_scope}' not found")
        return _format_row(dict(row))

    async def delete(self, scope_key: str) -> bool:
        """Delete a short-term memory by `scope_key`."""
        clean_scope = validate_scope_key(scope_key)
        row = await self.db.fetchone(
            "DELETE FROM short_term_memories WHERE scope_key = %s RETURNING id::text",
            (clean_scope,),
        )
        return row is not None

    async def get_by_id(self, stm_id: str) -> dict[str, Any] | None:
        """Fetch a single short-term memory by UUID."""
        row = await self.db.fetchone(
            """
            SELECT id::text, scope_key, COALESCE(kind, 'session') AS kind, COALESCE(entity_path, '') AS entity_path,
                   title, summary, anchors, next_actions,
                   tags, visibility, owner, source_agent, source_host, source_session, source_refs,
                   status, ttl_hours, expires_at, created_at, updated_at
            FROM short_term_memories
            WHERE id::text = %s
            """,
            (stm_id,),
        )
        return _format_row(dict(row)) if row else None

    async def close_by_id(
        self,
        stm_id: str,
        promote_to_memory: bool = False,
        promotion_note: str = "",
        check_truth_conflicts: bool = True,
    ) -> dict[str, Any]:
        """Close a short-term memory by UUID."""
        existing = await self.get_by_id(stm_id)
        if not existing:
            raise KeyError(f"Short-term memory '{stm_id}' not found")
        return await self.close(
            scope_key=str(existing["scope_key"]),
            promote_to_memory=promote_to_memory,
            promotion_note=promotion_note,
            check_truth_conflicts=check_truth_conflicts,
        )

    async def extend_by_id(self, stm_id: str, ttl_hours: int) -> dict[str, Any]:
        """Extend a short-term memory's TTL by UUID."""
        existing = await self.get_by_id(stm_id)
        if not existing:
            raise KeyError(f"Short-term memory '{stm_id}' not found")
        return await self.extend_ttl(str(existing["scope_key"]), ttl_hours=ttl_hours)

    async def delete_by_id(self, stm_id: str) -> bool:
        """Delete a short-term memory by UUID."""
        row = await self.db.fetchone(
            "DELETE FROM short_term_memories WHERE id::text = %s RETURNING id::text",
            (stm_id,),
        )
        return row is not None

    async def _settle_expired_candidates(self) -> int:
        """Distill substantive expiring L0 records into Mem0 before marking them expired."""
        rows = await self.db.fetchall(
            """
            SELECT id::text, scope_key, title, summary, anchors, next_actions, tags, visibility
            FROM short_term_memories
            WHERE status = 'active' AND expires_at <= NOW()
            ORDER BY updated_at DESC
            LIMIT %s
            """,
            (self.gc_settlement_max_per_run,),
        )
        settled = 0
        for row in rows or []:
            item = _format_row(dict(row))
            parts = [str(item.get("title") or ""), str(item.get("summary") or "")]
            parts.extend(str(a) for a in (item.get("anchors") or []))
            combined = "\n".join(p for p in parts if p).strip()
            if len(combined) < self.gc_settlement_min_chars:
                continue
            try:
                resp = await self.llm_router.chat_completions(
                    {
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You are distilling an expiring working-context snapshot into 1-2 durable, "
                                    "standalone takeaways for long-term memory. Ignore temporary progress chatter. "
                                    'Return strict JSON: {"worth_promoting": true/false, "takeaways": ["..."]}.'
                                ),
                            },
                            {
                                "role": "user",
                                "content": f"scope_key: {item.get('scope_key')}\n{combined[:3000]}",
                            },
                        ],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.0,
                    },
                    task_type="bulk_ingest",
                )
                raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
                if raw.startswith("```"):
                    raw = raw.strip("`").strip()
                    if raw.lower().startswith("json"):
                        raw = raw[4:].strip()
                parsed = json.loads(raw)
                if not parsed.get("worth_promoting"):
                    continue
                takeaways = [str(t).strip() for t in (parsed.get("takeaways") or []) if str(t).strip()][:2]
                if not takeaways:
                    continue
                for takeaway in takeaways:
                    await self.mem_service.add_memory(
                        content=takeaway,
                        tags=item.get("tags") or [],
                        visibility=str(item.get("visibility") or "private"),
                        source=str(item.get("source_agent") or ""),
                        entity_path=str(item.get("entity_path") or ""),
                    )
                settled += 1
            except Exception as exc:
                logger.warning("L0 GC settlement failed for %s: %s", item.get("scope_key"), exc)
        return settled

    async def run_gc(self) -> dict[str, int]:
        """Settle substantive expiring records (when enabled), mark expired, and purge old inactive records."""
        should_settle = (
            self.llm_router is not None
            and self.mem_service is not None
            and self.gc_settlement_enabled
        )
        settled_count = await self._settle_expired_candidates() if should_settle else 0

        expired_rows = await self.db.fetchall(
            """
            UPDATE short_term_memories
            SET status = 'expired', updated_at = NOW()
            WHERE status = 'active' AND expires_at <= NOW()
            RETURNING id::text
            """
        )
        deleted_rows = await self.db.fetchall(
            """
            DELETE FROM short_term_memories
            WHERE status IN ('completed', 'promoted', 'expired')
              AND updated_at < NOW() - (%s || ' days')::interval
            RETURNING id::text
            """,
            (self.gc_retention_days,),
        )
        res = {
            "expired_count": len(expired_rows),
            "deleted_count": len(deleted_rows),
        }
        if should_settle:
            res["settled_count"] = settled_count
        return res
