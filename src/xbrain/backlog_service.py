from __future__ import annotations

import json
import logging
from datetime import date, datetime
from typing import Any

from xbrain.entity_path import resolve_entity_path
from xbrain.text_utils import scrub_secrets, tokenize_for_fts

logger = logging.getLogger(__name__)

VALID_BACKLOG_STATUSES = ("deferred", "triggered", "activated", "archived")


def _format_backlog_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    if "id" in out and out["id"] is not None:
        out["id"] = str(out["id"])
    raw_anchors = out.get("anchors")
    if isinstance(raw_anchors, str):
        try:
            out["anchors"] = [str(x) for x in json.loads(raw_anchors)]
        except ValueError:
            out["anchors"] = []
    elif isinstance(raw_anchors, list):
        out["anchors"] = [str(x) for x in raw_anchors]
    else:
        out["anchors"] = []
    for k in ("remind_after", "created_at", "updated_at"):
        val = out.get(k)
        if isinstance(val, (date, datetime)):
            out[k] = val.isoformat()
        elif val is None:
            out[k] = "" if k != "remind_after" else None
        else:
            out[k] = str(val)
    return out


class BacklogService:
    """Independent deferred backlog store with due reminders, search wake-up, and session activation."""

    def __init__(
        self,
        db: Any,
        embedder: Any,
        short_term_service: Any | None = None,
        owner: str = "default",
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.short_term_service = short_term_service
        self.owner = owner.strip() if isinstance(owner, str) and owner.strip() else "default"

    async def create(
        self,
        title: str,
        *,
        summary: str = "",
        entity_path: str = "inbox",
        anchors: list[str] | None = None,
        remind_after: str | None = None,
        visibility: str = "private",
    ) -> dict[str, Any]:
        clean_title = scrub_secrets((title or "").strip()).strip()
        if not clean_title:
            raise ValueError("title is required")
        clean_summary = scrub_secrets((summary or "").strip()).strip()
        resolved_ep = await resolve_entity_path(self.db, entity_path or "inbox", allow_empty=True) or "inbox"
        clean_anchors = [scrub_secrets(str(a)).strip() for a in (anchors or []) if str(a).strip()]
        vis = "family" if visibility == "family" else "private"
        parsed_remind = date.fromisoformat(remind_after.strip()) if remind_after and remind_after.strip() else None

        embed_text = f"{clean_title}\n{clean_summary}".strip()
        vec = (await self.embedder.embed_passages([embed_text]))[0]
        tokens = tokenize_for_fts(" ".join([resolved_ep, clean_title, clean_summary, *clean_anchors]))

        row = await self.db.fetchone(
            """
            INSERT INTO backlog_items (entity_path, title, summary, anchors, status, remind_after, visibility, owner, embedding, tsv)
            VALUES (%s, %s, %s, %s::jsonb, 'deferred', %s, %s, %s, %s, to_tsvector('simple', %s))
            RETURNING id::text AS id, entity_path, title, summary, anchors, status, remind_after, visibility, owner, created_at, updated_at
            """,
            (resolved_ep, clean_title, clean_summary, json.dumps(clean_anchors, ensure_ascii=False), parsed_remind, vis, self.owner, vec, tokens),
        )
        return _format_backlog_row(dict(row or {}))

    async def list_items(
        self,
        status: str | None = None,
        scope: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status.strip().lower() in VALID_BACKLOG_STATUSES:
            clauses.append("status = %s")
            params.append(status.strip().lower())
        elif status is None:
            clauses.append("status IN ('deferred', 'triggered')")
        if scope and scope.strip():
            resolved = await resolve_entity_path(self.db, scope, allow_empty=True)
            if resolved:
                clauses.append("(entity_path = %s OR starts_with(entity_path, %s))")
                params.extend([resolved, f"{resolved}/"])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 200)))
        rows = await self.db.fetchall(
            f"""
            SELECT id::text AS id, entity_path, title, summary, anchors, status, remind_after, visibility, owner, created_at, updated_at
            FROM backlog_items
            {where_sql}
            ORDER BY CASE status WHEN 'triggered' THEN 0 WHEN 'deferred' THEN 1 ELSE 2 END, updated_at DESC
            LIMIT %s
            """,
            tuple(params),
        )
        return [_format_backlog_row(dict(r)) for r in (rows or [])]

    async def activate(self, item_id: str) -> dict[str, Any]:
        row = await self.db.fetchone(
            "SELECT id::text AS id, entity_path, title, summary, anchors, status, visibility FROM backlog_items WHERE id::text = %s",
            (item_id,),
        )
        if not row:
            raise KeyError(f"Backlog item '{item_id}' not found")
        item = _format_backlog_row(dict(row))
        ep = str(item.get("entity_path") or "inbox")
        anchors = list(item.get("anchors") or [])
        ref_anchor = f"backlog:{item['id']}"
        if ref_anchor not in anchors:
            anchors.insert(0, ref_anchor)

        session_item: dict[str, Any] | None = None
        if self.short_term_service is not None:
            scope_key = ep if ep != "inbox" else f"backlog/{item['id'][:8]}"
            session_item = await self.short_term_service.save(
                scope_key=scope_key,
                title=item["title"],
                summary=item["summary"] or item["title"],
                anchors=anchors,
                tags=[],
                visibility=item["visibility"],
                source_agent="backlog_activate",
                entity_path=ep,
            )

        updated = await self.db.fetchone(
            """
            UPDATE backlog_items
            SET status = 'activated', updated_at = NOW()
            WHERE id::text = %s
            RETURNING id::text AS id, entity_path, title, summary, anchors, status, remind_after, visibility, owner, created_at, updated_at
            """,
            (item_id,),
        )
        return {"item": _format_backlog_row(dict(updated or {})), "session": session_item}

    async def archive(self, item_id: str) -> dict[str, Any]:
        row = await self.db.fetchone(
            """
            UPDATE backlog_items
            SET status = 'archived', updated_at = NOW()
            WHERE id::text = %s
            RETURNING id::text AS id, entity_path, title, summary, anchors, status, remind_after, visibility, owner, created_at, updated_at
            """,
            (item_id,),
        )
        if not row:
            raise KeyError(f"Backlog item '{item_id}' not found")
        return _format_backlog_row(dict(row))

    async def delete(self, item_id: str) -> bool:
        row = await self.db.fetchone("DELETE FROM backlog_items WHERE id::text = %s RETURNING id::text AS id", (item_id,))
        return row is not None

    async def trigger_due_reminders(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            """
            UPDATE backlog_items
            SET status = 'triggered', updated_at = NOW()
            WHERE status = 'deferred'
              AND remind_after IS NOT NULL
              AND remind_after <= CURRENT_DATE
            RETURNING id::text AS id, entity_path, title, summary, anchors, status, remind_after, visibility, owner, created_at, updated_at
            """
        )
        return [_format_backlog_row(dict(r)) for r in (rows or [])]

    async def find_related_for_search(
        self,
        q_vec: list[float],
        scope: str,
        *,
        min_cosine: float = 0.72,
        visibility_scope: str = "all",
    ) -> dict[str, Any] | None:
        if not scope or not q_vec:
            return None
        vis_filter = "family" if visibility_scope == "family" else None
        try:
            row = await self.db.fetchone(
                """
                SELECT id::text AS id, entity_path, title, summary, status, remind_after,
                       (1 - (embedding <=> %s::vector)) AS score
                FROM backlog_items
                WHERE status IN ('deferred', 'triggered')
                  AND (entity_path = %s OR starts_with(entity_path, %s))
                  AND (%s::text IS NULL OR visibility = %s)
                  AND embedding IS NOT NULL
                ORDER BY embedding <=> %s::vector ASC
                LIMIT 1
                """,
                (q_vec, scope, f"{scope}/", vis_filter, vis_filter, q_vec),
            )
        except Exception:
            return None
        if not row:
            return None
        score = float(row.get("score") or 0.0)
        if score < min_cosine:
            return None
        out = _format_backlog_row(dict(row))
        out["score"] = round(score, 4)
        return out

    async def list_stale_items(self, days: int = 60) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            """
            SELECT id::text AS id, entity_path, title, summary, status, updated_at
            FROM backlog_items
            WHERE status = 'deferred'
              AND updated_at < NOW() - (%s || ' days')::interval
            ORDER BY updated_at ASC
            LIMIT 20
            """,
            (max(1, int(days)),),
        )
        return [_format_backlog_row(dict(r)) for r in (rows or [])]
