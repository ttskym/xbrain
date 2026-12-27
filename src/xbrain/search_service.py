from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any

from xbrain.config import MEM0_COLLECTION_NAME
from xbrain.embedder import OllamaEmbedder, Reranker
from xbrain.entity_path import list_aliases_for_path, resolve_entity_path
from xbrain.policy import PolicyConfig
from xbrain.text_utils import rrf_fuse, tokenize_for_fts

_TSQUERY_ALLOW_RE = re.compile(r"[A-Za-z0-9一-鿿]+(?:[._-][A-Za-z0-9一-鿿]+)*")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)

VALID_CHANNELS = frozenset({"truth", "short_term", "doc", "memory"})
_CHANNEL_ORDER = ("truth", "short_term", "doc", "memory")  # stable order for messages/gather
_LEXICAL_TRGM_MIN = 0.30
_DOC_CHUNK_SNIPPET_CHARS = 600
_TRUTH_DOMAIN_KINDS = frozenset({"profile", "entities", "preferences"})
_MEMORY_DOMAIN_KINDS = frozenset({"cases", "patterns", "events"})


def _build_safe_tsquery(query: str) -> tuple[str, str]:
    """Return `(sql_tsquery_expr, param)` safe against tsquery syntax errors on punctuation/URLs."""
    q_tokens = tokenize_for_fts(query)
    clean_tokens = list(dict.fromkeys(_TSQUERY_ALLOW_RE.findall(q_tokens)))
    if clean_tokens:
        return "to_tsquery('simple', %s)", " | ".join(clean_tokens)
    return "plainto_tsquery('simple', %s)", query


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


class SearchService:
    """Unified retrieval across Channel 1 (truths), L0 (short-term), Channel 2 (docs) and Channel 3 (memories).

    B-R3 contract (spec §4): the caller picks channels; every item is scored on one scale — the
    raw cosine of the shared embedding model — and only passes if it clears the policy threshold
    (or a lexical hit vouches for it). Nothing is padded to fill a quota.
    """

    def __init__(
        self,
        db: Any,
        embedder: OllamaEmbedder,
        reranker: Reranker,
        mem_service: Any,
        short_term_service: Any | None = None,
        policy_config: PolicyConfig | None = None,
        doc_service: Any | None = None,
        backlog_service: Any | None = None,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.reranker = reranker
        self.mem_service = mem_service
        self.short_term_service = short_term_service
        self.doc_service = doc_service
        self.backlog_service = backlog_service
        if not isinstance(policy_config, PolicyConfig):
            candidate = getattr(mem_service, "policy_config", None)
            policy_config = candidate if isinstance(candidate, PolicyConfig) else PolicyConfig.default()
        self.policy_config = policy_config

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def select_channels(channels: list[str] | None) -> set[str]:
        """`None`/empty = all channels; an unknown name is a caller error, never an empty result."""
        if not channels:
            return set(VALID_CHANNELS)
        wanted = {str(c).strip().lower() for c in channels if str(c).strip()}
        unknown = sorted(wanted - set(VALID_CHANNELS))
        if unknown:
            raise ValueError(f"unknown channel: {', '.join(unknown)}; valid channels are {', '.join(_CHANNEL_ORDER)}")
        return wanted or set(VALID_CHANNELS)

    def _passes(self, cosine: float, lexical_hit: bool, channel: str | None = None) -> bool:
        sp = self.policy_config.search
        gate = sp.for_channel(channel) if channel else sp.min_cosine
        return cosine >= gate or (lexical_hit and cosine >= sp.min_cosine_with_lexical_hit)

    def _recency_boost(self, updated_at: Any) -> float:
        sp = self.policy_config.search
        ts = _parse_ts(updated_at)
        if ts is None:
            return 0.0
        age_days = max(0.0, (datetime.now(timezone.utc) - ts).total_seconds() / 86400.0)
        return sp.recency_boost * (0.5 ** (age_days / sp.recency_half_life_days))

    def _resolve_kinds_filter(
        self, channels: list[str] | None, kinds: list[str] | None
    ) -> tuple[set[str], list[str] | None, list[str] | None]:
        """Validate `kinds` against `memory_registry` and compute active channels + per-channel kind lists."""
        base_channels = self.select_channels(channels)
        if not kinds:
            return base_channels, None, None
        reg = self.policy_config.memory_registry
        valid = reg.valid_kinds(include_disabled=True)
        norm_kinds: list[str] = []
        for raw_k in kinds:
            k = str(raw_k or "").strip().lower()
            if not k:
                continue
            if k not in valid:
                raise ValueError(f"unknown kind: {k}; valid kinds are {', '.join(sorted(valid))}")
            if k not in norm_kinds:
                norm_kinds.append(k)
        if not norm_kinds:
            return base_channels, None, None
        kind_channels = {reg.channel_for_kind(k) for k in norm_kinds if reg.channel_for_kind(k) in VALID_CHANNELS}
        selected = (base_channels & kind_channels) if channels else kind_channels
        truth_kinds = [k for k in norm_kinds if k in _TRUTH_DOMAIN_KINDS] or None
        mem_kinds = [k for k in norm_kinds if k in _MEMORY_DOMAIN_KINDS] or None
        return selected, truth_kinds, mem_kinds

    # ---------------------------------------------------------------- main entry

    async def kb_search(
        self,
        query: str,
        top_k: int = 6,
        tags: list[str] | None = None,
        visibility_scope: str = "all",
        channels: list[str] | None = None,
        scope: str | None = None,
        kinds: list[str] | None = None,
    ) -> dict[str, Any]:
        """Hybrid retrieval over selected channels/kinds, with `scope` subtree filtering and soft fallback."""
        selected, truth_kinds, mem_kinds = self._resolve_kinds_filter(channels, kinds)
        sp = self.policy_config.search
        q_vec = await self.embedder.embed_query(query)
        ts_expr, fts_param = _build_safe_tsquery(query)
        vis_filter = "family" if visibility_scope == "family" else None
        tags_filter = tags or None
        owner_id = str(getattr(self.mem_service, "owner_id", "default") or "default")
        resolved_scope = (
            await resolve_entity_path(self.db, scope, allow_empty=True)
            if scope and str(scope).strip()
            else None
        )
        if resolved_scope == "":
            resolved_scope = None

        async def _run_pass(active_scope: str | None) -> dict[str, Any]:
            scope_prefix = f"{active_scope}/" if active_scope else None

            async def search_truths() -> list[dict[str, Any]]:
                rows = await self.db.fetchall(
                    """
                    SELECT id::text, key,
                           COALESCE(kind, 'entities') AS domain_kind,
                           COALESCE(entity_path, key) AS entity_path,
                           title, content, tags, visibility, version, updated_at,
                           (1 - (embedding <=> %s::vector)) AS vec_score,
                           GREATEST(similarity(content, %s), similarity(title, %s),
                                    similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) AS trgm_score
                    FROM truth_facts
                    WHERE (%s::text IS NULL OR visibility = %s)
                      AND (%s::text[] IS NULL OR tags && %s::text[])
                      AND (%s::text IS NULL OR COALESCE(entity_path, key) = %s OR starts_with(COALESCE(entity_path, key), %s))
                      AND (%s::text[] IS NULL OR COALESCE(kind, 'entities') = ANY(%s::text[]))
                    ORDER BY (1 - (embedding <=> %s::vector)) DESC,
                             GREATEST(similarity(content, %s), similarity(title, %s),
                                      similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) DESC
                    LIMIT 10
                    """,
                    (
                        q_vec, query, query, query, query,
                        vis_filter, vis_filter,
                        tags_filter, tags_filter,
                        active_scope, active_scope, scope_prefix,
                        truth_kinds, truth_kinds,
                        q_vec, query, query, query, query,
                    ),
                )
                out: list[dict[str, Any]] = []
                for r in rows:
                    d = dict(r)
                    cos = float(d.get("vec_score") or 0.0)
                    lexical_hit = float(d.get("trgm_score") or 0.0) >= _LEXICAL_TRGM_MIN
                    if not self._passes(cos, lexical_hit, "truth"):
                        continue  # 宁缺毋滥: an unrelated truth is dropped, never padded in
                    d["domain_kind"] = str(d.get("domain_kind") or "entities")
                    d["entity_path"] = str(d.get("entity_path") or d.get("key") or "")
                    d["kind"] = "truth"
                    d["score"] = round(cos, 4)
                    d["lexical_hit"] = lexical_hit
                    d["vec_score"] = d["score"]
                    d.pop("trgm_score", None)
                    out.append(d)
                out.sort(key=lambda d: float(d.get("score") or 0.0), reverse=True)
                return out

            async def search_docs() -> list[dict[str, Any]]:
                vec_rows = await self.db.fetchall(
                    """
                    SELECT c.id::text AS id, c.content, c.heading_path, d.title, d.source_path,
                           COALESCE(d.kind, 'resources') AS domain_kind,
                           COALESCE(d.entity_path, '') AS entity_path,
                           d.media_asset_id::text AS media_asset_id, d.tags, d.visibility, d.updated_at AS doc_updated_at,
                           (1 - (c.embedding <=> %s::vector)) AS vec_score,
                           similarity(c.content, %s) AS trgm_score
                    FROM doc_chunks c
                    JOIN documents d ON d.id = c.document_id
                    WHERE (%s::text IS NULL OR d.visibility = %s)
                      AND (%s::text[] IS NULL OR d.tags && %s::text[])
                      AND (%s::text IS NULL OR COALESCE(d.entity_path, '') = %s OR starts_with(COALESCE(d.entity_path, ''), %s))
                    ORDER BY c.embedding <=> %s::vector ASC
                    LIMIT 20
                    """,
                    (q_vec, query, vis_filter, vis_filter, tags_filter, tags_filter, active_scope, active_scope, scope_prefix, q_vec),
                )
                fts_rows = await self.db.fetchall(
                    f"""
                    SELECT c.id::text AS id, c.content, c.heading_path, d.title, d.source_path,
                           COALESCE(d.kind, 'resources') AS domain_kind,
                           COALESCE(d.entity_path, '') AS entity_path,
                           d.media_asset_id::text AS media_asset_id, d.tags, d.visibility, d.updated_at AS doc_updated_at,
                           (1 - (c.embedding <=> %s::vector)) AS vec_score,
                           similarity(c.content, %s) AS trgm_score,
                           (CASE WHEN c.tsv @@ {ts_expr} THEN 1 ELSE 0 END) AS fts_hit
                    FROM doc_chunks c
                    JOIN documents d ON d.id = c.document_id
                    WHERE (%s::text IS NULL OR d.visibility = %s)
                      AND (%s::text[] IS NULL OR d.tags && %s::text[])
                      AND (%s::text IS NULL OR COALESCE(d.entity_path, '') = %s OR starts_with(COALESCE(d.entity_path, ''), %s))
                      AND (c.tsv @@ {ts_expr} OR similarity(c.content, %s) > 0.12)
                    ORDER BY ts_rank(c.tsv, {ts_expr}) + similarity(c.content, %s) DESC
                    LIMIT 20
                    """,
                    (q_vec, query, fts_param, vis_filter, vis_filter, tags_filter, tags_filter,
                     active_scope, active_scope, scope_prefix, fts_param, query, fts_param, query),
                )
                # RRF only orders/dedups the two doc lists internally; the exposed score is the raw cosine.
                lexical_by_id: dict[str, bool] = {}
                for r in list(vec_rows) + list(fts_rows):
                    d = dict(r)
                    hit = int(d.get("fts_hit") or 0) == 1 or float(d.get("trgm_score") or 0.0) >= _LEXICAL_TRGM_MIN
                    rid = str(d.get("id"))
                    lexical_by_id[rid] = lexical_by_id.get(rid, False) or hit
                fused = rrf_fuse([[dict(r) for r in vec_rows], [dict(r) for r in fts_rows]], k=60)
                out: list[dict[str, Any]] = []
                for item in fused:
                    cos = float(item.get("vec_score") or 0.0)
                    lexical_hit = lexical_by_id.get(str(item.get("id")), False)
                    if not self._passes(cos, lexical_hit, "doc"):
                        continue
                    item["domain_kind"] = str(item.get("domain_kind") or "resources")
                    item["entity_path"] = str(item.get("entity_path") or "")
                    item["kind"] = "doc_chunk"
                    item["score"] = round(cos, 4)
                    item.pop("rrf_score", None)  # D5: rrf_fuse() writes an internal rank under this key; it must never leak as a score
                    item["lexical_hit"] = lexical_hit
                    item["updated_at"] = item.get("doc_updated_at")
                    item["created_at"] = item.get("doc_updated_at")
                    for k in ("vec_score", "trgm_score", "fts_hit", "doc_updated_at"):
                        item.pop(k, None)
                    if item.get("media_asset_id"):
                        item["media_url"] = f"/media/{item['media_asset_id']}"
                    out.append(item)
                return out

            async def search_memories() -> list[dict[str, Any]]:
                # Own SQL over the mem0 table (spec §4.2): thresholds, timestamps and the archived
                # filter have to be applied here; mem0.search cannot express them reliably.
                kind_clause = (
                    "COALESCE(payload->>'kind', 'cases') = ANY(%s::text[])"
                    if mem_kinds
                    else "COALESCE(payload->>'kind', 'cases') <> 'events'"
                )
                mem_params: list[Any] = [q_vec, query, fts_param, owner_id, vis_filter, vis_filter]
                if mem_kinds:
                    mem_params.append(mem_kinds)
                mem_params.extend([active_scope, active_scope, scope_prefix, q_vec])
                try:
                    rows = await self.db.fetchall(
                        f"""
                        SELECT id::text AS id, payload->>'data' AS memory,
                               1 - (vector <=> %s::vector) AS vec_score,
                               GREATEST(similarity(payload->>'data', %s),
                                        CASE WHEN to_tsvector('simple', payload->>'data') @@ {ts_expr} THEN 1 ELSE 0 END) AS lex,
                               payload
                        FROM {MEM0_COLLECTION_NAME}
                        WHERE payload->>'user_id' = %s
                          AND COALESCE(payload->>'archived', 'false') <> 'true'
                          AND (%s::text IS NULL OR COALESCE(payload->>'visibility', 'private') = %s)
                          AND {kind_clause}
                          AND (%s::text IS NULL OR COALESCE(payload->>'entity_path', '') = %s OR starts_with(COALESCE(payload->>'entity_path', ''), %s))
                        ORDER BY vector <=> %s::vector
                        LIMIT 100
                        """,
                        tuple(mem_params),
                    )
                except Exception:
                    # The table is created lazily by mem0 on its first write; a fresh install has nothing to search.
                    return []
                out: list[dict[str, Any]] = []
                for r in rows:
                    d = dict(r)
                    payload = d.get("payload") if isinstance(d.get("payload"), dict) else {}
                    item_tags = [str(t).strip().lower() for t in (payload.get("tags") or []) if str(t).strip()]
                    if tags_filter and not set(t.lower() for t in tags_filter).intersection(item_tags):
                        continue
                    cos = float(d.get("vec_score") or 0.0)
                    lexical_hit = float(d.get("lex") or 0.0) >= _LEXICAL_TRGM_MIN
                    if not self._passes(cos, lexical_hit, "memory"):
                        continue
                    domain_k = str(payload.get("kind") or "cases")
                    ep = str(payload.get("entity_path") or "")
                    out.append(
                        {
                            "id": str(d.get("id") or ""),
                            "kind": "memory",
                            "domain_kind": domain_k,
                            "entity_path": ep,
                            "content": str(d.get("memory") or ""),
                            "score": round(cos, 4),
                            "lexical_hit": lexical_hit,
                            "created_at": str(payload.get("created_at") or ""),
                            "updated_at": str(payload.get("updated_at") or ""),
                            "metadata": {
                                "tags": item_tags,
                                "visibility": str(payload.get("visibility") or "private"),
                                "source": str(payload.get("source") or ""),
                                "kind": domain_k,
                                "entity_path": ep,
                            },
                        }
                    )
                return out

            async def search_short_term() -> list[dict[str, Any]]:
                if self.short_term_service is None:
                    return []
                kwargs: dict[str, Any] = {
                    "query": query,
                    "q_vec": q_vec,
                    "ts_expr": ts_expr,
                    "fts_param": fts_param,
                    "tags": tags_filter,
                    "visibility_scope": visibility_scope,
                    "limit": 3,
                    "min_cosine": sp.min_cosine,
                    "min_cosine_with_lexical_hit": sp.min_cosine_with_lexical_hit,
                }
                if active_scope is not None:
                    kwargs["scope"] = active_scope
                return await self.short_term_service.search_active(**kwargs)

            async def count_pending() -> int:
                row = await self.db.fetchone("SELECT COUNT(*) AS cnt FROM pending_truth_reviews WHERE status = 'pending'")
                return int(row["cnt"]) if row else 0

            order = [name for name in _CHANNEL_ORDER if name in selected]
            fns = {"truth": search_truths, "doc": search_docs, "memory": search_memories, "short_term": search_short_term}
            gathered = await asyncio.gather(count_pending(), *(fns[name]() for name in order))
            by_name: dict[str, Any] = {"pending": gathered[0]}
            for name, res in zip(order, gathered[1:]):
                by_name[name] = res
            truths = by_name.get("truth", [])
            docs = by_name.get("doc", [])
            memories = by_name.get("memory", [])
            short_terms = by_name.get("short_term", [])

            # Docs and memories compete on one scale (cosine + bounded recency boost); no 6:2 quota.
            candidates = docs + memories
            candidates.sort(key=lambda c: float(c.get("score") or 0.0) + self._recency_boost(c.get("updated_at")), reverse=True)
            candidates = candidates[: max(1, top_k)]
            if self.reranker.mode == "off" or not candidates:
                reranked_docs_mems = candidates
            else:
                reranked_docs_mems = await self.reranker.rerank(query, candidates, top_k=top_k)

            final_results = reranked_docs_mems[:top_k]
            for item in final_results:
                if item.get("kind") == "doc_chunk":
                    text = str(item.get("content") or "")
                    if len(text) > _DOC_CHUNK_SNIPPET_CHARS:
                        item["content"] = text[:_DOC_CHUNK_SNIPPET_CHARS].rstrip() + "…"
                        item["truncated"] = True

            return {
                "truths": truths[: min(4, top_k)],
                "short_term_memories": short_terms,
                "results": final_results,
                "pending_review_count": int(by_name.get("pending") or 0),
            }

        res = await _run_pass(resolved_scope)
        if resolved_scope and not (res["truths"] or res["short_term_memories"] or res["results"]):
            fallback_res = await _run_pass(None)
            if fallback_res["truths"] or fallback_res["short_term_memories"] or fallback_res["results"]:
                matched_paths = sorted(
                    {
                        str(it.get("entity_path") or "")
                        for it in (fallback_res["truths"] + fallback_res["short_term_memories"] + fallback_res["results"])
                        if str(it.get("entity_path") or "").strip()
                    }
                )
                fallback_res["scope_fallback_hint"] = {
                    "requested_scope": scope,
                    "resolved_scope": resolved_scope,
                    "matched_paths": matched_paths[:10],
                }
                res = fallback_res
        if resolved_scope and self.backlog_service is not None:
            related = await self.backlog_service.find_related_for_search(
                q_vec,
                resolved_scope,
                visibility_scope=visibility_scope,
            )
            if related is not None:
                res["related_backlog"] = related
        return res

    async def kb_tree(
        self,
        scope: str | None = None,
        depth: int = 2,
        include_active_sessions: bool = True,
        recent_days: int | None = None,
        visibility_scope: str = "all",
        active_sessions_limit: int = 20,
    ) -> dict[str, Any]:
        """L0 directory map: pure SQL GROUP BY node counts + active sessions + optional recent events."""
        resolved_scope = (
            await resolve_entity_path(self.db, scope, allow_empty=True)
            if scope and str(scope).strip()
            else ""
        )
        scope_prefix = f"{resolved_scope}/" if resolved_scope else None
        vis_filter = "family" if visibility_scope == "family" else None
        owner_id = str(getattr(self.mem_service, "owner_id", "default") or "default")

        truth_rows = await self.db.fetchall(
            """
            SELECT COALESCE(entity_path, key) AS entity_path, COALESCE(kind, 'entities') AS kind, COUNT(*) AS cnt
            FROM truth_facts
            WHERE (%s::text IS NULL OR visibility = %s)
              AND (%s::text IS NULL OR COALESCE(entity_path, key) = %s OR starts_with(COALESCE(entity_path, key), %s))
            GROUP BY COALESCE(entity_path, key), COALESCE(kind, 'entities')
            """,
            (vis_filter, vis_filter, resolved_scope or None, resolved_scope or None, scope_prefix),
        )
        doc_rows = await self.db.fetchall(
            """
            SELECT COALESCE(NULLIF(entity_path, ''), 'inbox') AS entity_path, COALESCE(kind, 'resources') AS kind, COUNT(*) AS cnt
            FROM documents
            WHERE (%s::text IS NULL OR visibility = %s)
              AND (%s::text IS NULL OR COALESCE(NULLIF(entity_path, ''), 'inbox') = %s OR starts_with(COALESCE(NULLIF(entity_path, ''), 'inbox'), %s))
            GROUP BY COALESCE(NULLIF(entity_path, ''), 'inbox'), COALESCE(kind, 'resources')
            """,
            (vis_filter, vis_filter, resolved_scope or None, resolved_scope or None, scope_prefix),
        )
        stm_rows = await self.db.fetchall(
            """
            SELECT COALESCE(NULLIF(entity_path, ''), scope_key) AS entity_path, COALESCE(kind, 'session') AS kind, COUNT(*) AS cnt
            FROM short_term_memories
            WHERE status = 'active' AND expires_at > NOW()
              AND (%s::text IS NULL OR visibility = %s)
              AND (%s::text IS NULL OR COALESCE(NULLIF(entity_path, ''), scope_key) = %s OR starts_with(COALESCE(NULLIF(entity_path, ''), scope_key), %s))
            GROUP BY COALESCE(NULLIF(entity_path, ''), scope_key), COALESCE(kind, 'session')
            """,
            (vis_filter, vis_filter, resolved_scope or None, resolved_scope or None, scope_prefix),
        )
        try:
            mem_rows = await self.db.fetchall(
                f"""
                SELECT COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox') AS entity_path,
                       COALESCE(payload->>'kind', 'cases') AS kind,
                       COUNT(*) AS cnt
                FROM {MEM0_COLLECTION_NAME}
                WHERE payload->>'user_id' = %s
                  AND COALESCE(payload->>'archived', 'false') <> 'true'
                  AND COALESCE(payload->>'kind', 'cases') <> 'events'
                  AND (%s::text IS NULL OR COALESCE(payload->>'visibility', 'private') = %s)
                  AND (%s::text IS NULL OR COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox') = %s OR starts_with(COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox'), %s))
                GROUP BY COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox'), COALESCE(payload->>'kind', 'cases')
                """,
                (owner_id, vis_filter, vis_filter, resolved_scope or None, resolved_scope or None, scope_prefix),
            )
        except Exception:
            mem_rows = []

        try:
            backlog_rows = await self.db.fetchall(
                """
                SELECT COALESCE(NULLIF(entity_path, ''), 'inbox') AS entity_path,
                       'backlog' AS kind,
                       COUNT(*) AS cnt
                FROM backlog_items
                WHERE status = 'deferred'
                  AND (%s::text IS NULL OR COALESCE(visibility, 'private') = %s)
                  AND (%s::text IS NULL OR COALESCE(NULLIF(entity_path, ''), 'inbox') = %s OR starts_with(COALESCE(NULLIF(entity_path, ''), 'inbox'), %s))
                GROUP BY COALESCE(NULLIF(entity_path, ''), 'inbox')
                """,
                (vis_filter, vis_filter, resolved_scope or None, resolved_scope or None, scope_prefix),
            )
        except Exception:
            backlog_rows = []

        base_depth = len(resolved_scope.split("/")) if resolved_scope else 0
        max_parts = base_depth + max(1, min(int(depth or 2), 6))

        node_counts: dict[str, dict[str, int]] = {}
        for row in list(truth_rows or []) + list(doc_rows or []) + list(stm_rows or []) + list(mem_rows or []) + list(backlog_rows or []):
            ep = str(row.get("entity_path") or "").strip("/") or "inbox"
            k = str(row.get("kind") or "cases")
            cnt = int(row.get("cnt") or 0)
            if cnt <= 0:
                continue
            parts = ep.split("/")
            # Roll up counts into every ancestor up to max_parts (skipping ancestors above resolved_scope)
            start_len = max(1, base_depth)
            end_len = min(len(parts), max_parts)
            for ln in range(start_len, end_len + 1):
                prefix = "/".join(parts[:ln])
                bucket = node_counts.setdefault(prefix, {})
                bucket[k] = bucket.get(k, 0) + cnt

        try:
            alias_rows = await self.db.fetchall("SELECT alias_path, canonical_path FROM entity_aliases")
        except Exception:
            alias_rows = []
        aliases_by_canon: dict[str, list[str]] = {}
        for ar in alias_rows or []:
            canon = str(ar.get("canonical_path") or "").strip("/")
            alias = str(ar.get("alias_path") or "").strip("/")
            if canon and alias:
                aliases_by_canon.setdefault(canon, []).append(alias)

        nodes: list[dict[str, Any]] = []
        for path in sorted(node_counts.keys()):
            counts = node_counts[path]
            nodes.append(
                {
                    "entity_path": path,
                    "depth": len(path.split("/")),
                    "counts": counts,
                    "total": sum(counts.values()),
                    "aliases": sorted(aliases_by_canon.get(path, [])),
                }
            )

        active_sessions: list[dict[str, Any]] = []
        if include_active_sessions and self.short_term_service is not None:
            active_sessions = await self.short_term_service.get(
                scope=resolved_scope or None,
                visibility_scope=visibility_scope,
                include_inactive=False,
                limit=max(1, min(int(active_sessions_limit), 50)),
            )

        recent_events: list[dict[str, Any]] = []
        if recent_days is not None and int(recent_days) > 0:
            try:
                ev_rows = await self.db.fetchall(
                    f"""
                    SELECT id::text AS id, payload->>'data' AS content,
                           COALESCE(payload->>'entity_path', '') AS entity_path,
                           payload->>'created_at' AS created_at
                    FROM {MEM0_COLLECTION_NAME}
                    WHERE payload->>'user_id' = %s
                      AND COALESCE(payload->>'archived', 'false') <> 'true'
                      AND COALESCE(payload->>'kind', 'cases') = 'events'
                      AND (%s::text IS NULL OR COALESCE(payload->>'visibility', 'private') = %s)
                      AND (%s::text IS NULL OR COALESCE(payload->>'entity_path', '') = %s OR starts_with(COALESCE(payload->>'entity_path', ''), %s))
                    ORDER BY COALESCE(payload->>'created_at', '') DESC
                    LIMIT 20
                    """,
                    (owner_id, vis_filter, vis_filter, resolved_scope or None, resolved_scope or None, scope_prefix),
                )
                recent_events = [dict(r) for r in (ev_rows or [])]
            except Exception:
                recent_events = []

        return {
            "scope": resolved_scope,
            "depth": int(depth or 2),
            "nodes": nodes,
            "active_sessions": active_sessions,
            "recent_events": recent_events,
        }

    async def kb_get(
        self,
        entity_path: str | None = None,
        kind: str | None = None,
        doc_id_or_path: str | None = None,
        visibility_scope: str = "all",
        memories_limit: int = 50,
        memories_offset: int = 0,
    ) -> dict[str, Any]:
        """Exact / L2 lossless document retrieval or full entity_path subtree drill-down."""
        vis_filter = "family" if visibility_scope == "family" else None

        if doc_id_or_path and str(doc_id_or_path).strip():
            target = str(doc_id_or_path).strip()
            detail: dict[str, Any] | None = None
            if self.doc_service is not None:
                if _UUID_RE.match(target):
                    detail = await self.doc_service.get_document(target)
                else:
                    detail = await self.doc_service.get_document_by_source_path(target)
                    if detail is None:
                        detail = await self.doc_service.get_document(target)
            if not detail:
                return {"found": False, "doc_id_or_path": target}
            doc_meta = detail.get("document") or {}
            if vis_filter == "family" and doc_meta.get("visibility") != "family":
                return {"found": False, "doc_id_or_path": target}
            return {"found": True, **detail}

        if not entity_path or not str(entity_path).strip():
            raise ValueError("Either `entity_path` or `doc_id_or_path` is required")

        resolved = await resolve_entity_path(self.db, entity_path, allow_empty=True)
        scope_prefix = f"{resolved}/"
        aliases = await list_aliases_for_path(self.db, resolved)
        norm_kind = str(kind).strip().lower() if kind and str(kind).strip() else None
        if norm_kind and not self.policy_config.memory_registry.is_valid_kind(norm_kind, include_disabled=True):
            raise ValueError(f"unknown kind: {norm_kind}")

        truths: list[dict[str, Any]] = []
        if norm_kind is None or norm_kind in _TRUTH_DOMAIN_KINDS:
            t_rows = await self.db.fetchall(
                """
                SELECT id::text AS id, key, COALESCE(kind, 'entities') AS kind,
                       COALESCE(entity_path, key) AS entity_path,
                       title, content, tags, visibility, version, source, updated_at
                FROM truth_facts
                WHERE (COALESCE(entity_path, key) = %s OR starts_with(COALESCE(entity_path, key), %s))
                  AND (%s::text IS NULL OR COALESCE(kind, 'entities') = %s)
                  AND (%s::text IS NULL OR visibility = %s)
                ORDER BY entity_path ASC, kind ASC
                """,
                (resolved, scope_prefix, norm_kind, norm_kind, vis_filter, vis_filter),
            )
            truths = [dict(r) for r in (t_rows or [])]

        documents: list[dict[str, Any]] = []
        if norm_kind is None or norm_kind == "resources":
            d_rows = await self.db.fetchall(
                """
                SELECT id::text AS id, source_path, title, COALESCE(doc_kind, 'doc') AS doc_kind,
                       COALESCE(kind, 'resources') AS kind, COALESCE(NULLIF(entity_path, ''), 'inbox') AS entity_path,
                       tags, visibility, chunk_count, updated_at
                FROM documents
                WHERE (COALESCE(NULLIF(entity_path, ''), 'inbox') = %s OR starts_with(COALESCE(NULLIF(entity_path, ''), 'inbox'), %s))
                  AND (%s::text IS NULL OR visibility = %s)
                ORDER BY updated_at DESC
                """,
                (resolved, scope_prefix, vis_filter, vis_filter),
            )
            documents = [dict(r) for r in (d_rows or [])]

        short_term_memories: list[dict[str, Any]] = []
        if (norm_kind is None or norm_kind == "session") and self.short_term_service is not None:
            short_term_memories = await self.short_term_service.get(
                scope=resolved,
                visibility_scope=visibility_scope,
                include_inactive=False,
                limit=50,
            )

        memories: list[dict[str, Any]] = []
        memories_total = 0
        safe_limit = max(1, min(int(memories_limit or 50), 200))
        safe_offset = max(0, int(memories_offset or 0))
        if norm_kind is None or norm_kind in _MEMORY_DOMAIN_KINDS:
            owner_id = str(getattr(self.mem_service, "owner_id", "default") or "default")
            exclude_events = norm_kind is None
            try:
                cnt_row = await self.db.fetchone(
                    f"""
                    SELECT COUNT(*) AS cnt
                    FROM {MEM0_COLLECTION_NAME}
                    WHERE payload->>'user_id' = %s
                      AND COALESCE(payload->>'archived', 'false') <> 'true'
                      AND (COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox') = %s OR starts_with(COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox'), %s))
                      AND (%s::text IS NULL OR COALESCE(payload->>'kind', 'cases') = %s)
                      AND (NOT %s OR COALESCE(payload->>'kind', 'cases') <> 'events')
                      AND (%s::text IS NULL OR COALESCE(payload->>'visibility', 'private') = %s)
                    """,
                    (owner_id, resolved, scope_prefix, norm_kind, norm_kind, exclude_events, vis_filter, vis_filter),
                )
                memories_total = int((cnt_row or {}).get("cnt") or 0)
                m_rows = await self.db.fetchall(
                    f"""
                    SELECT id::text AS id, payload->>'data' AS content,
                           COALESCE(payload->>'kind', 'cases') AS kind,
                           COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox') AS entity_path,
                           payload
                    FROM {MEM0_COLLECTION_NAME}
                    WHERE payload->>'user_id' = %s
                      AND COALESCE(payload->>'archived', 'false') <> 'true'
                      AND (COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox') = %s OR starts_with(COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox'), %s))
                      AND (%s::text IS NULL OR COALESCE(payload->>'kind', 'cases') = %s)
                      AND (NOT %s OR COALESCE(payload->>'kind', 'cases') <> 'events')
                      AND (%s::text IS NULL OR COALESCE(payload->>'visibility', 'private') = %s)
                    ORDER BY COALESCE(payload->>'updated_at', payload->>'created_at', '') DESC
                    LIMIT %s OFFSET %s
                    """,
                    (owner_id, resolved, scope_prefix, norm_kind, norm_kind, exclude_events, vis_filter, vis_filter, safe_limit, safe_offset),
                )
                for r in m_rows or []:
                    payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
                    memories.append(
                        {
                            "id": str(r.get("id") or ""),
                            "content": str(r.get("content") or ""),
                            "kind": str(r.get("kind") or "cases"),
                            "entity_path": str(r.get("entity_path") or ""),
                            "tags": [str(t).strip().lower() for t in (payload.get("tags") or []) if str(t).strip()],
                            "visibility": str(payload.get("visibility") or "private"),
                            "source": str(payload.get("source") or ""),
                            "created_at": str(payload.get("created_at") or ""),
                            "updated_at": str(payload.get("updated_at") or ""),
                        }
                    )
            except Exception:
                memories = []
                memories_total = 0

        backlog_items: list[dict[str, Any]] = []
        if (norm_kind is None or norm_kind == "backlog") and self.backlog_service is not None:
            try:
                backlog_items = await self.backlog_service.list_items(
                    status="deferred",
                    scope=resolved,
                    limit=30,
                )
            except Exception:
                backlog_items = []

        return {
            "entity_path": entity_path,
            "resolved_entity_path": resolved,
            "aliases": aliases,
            "truths": truths,
            "documents": documents,
            "short_term_memories": short_term_memories,
            "backlog_items": backlog_items,
            "memories": memories,
            "memories_total": memories_total,
            "memories_has_more": (safe_offset + len(memories)) < memories_total,
        }
