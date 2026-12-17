from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import yaml

from xbrain.embedder import OllamaEmbedder
from xbrain.entity_path import resolve_entity_path
from xbrain.policy import PolicyConfig
from xbrain.text_utils import tokenize_for_fts

VALID_TRUTH_KINDS = ("profile", "entities", "preferences")


class TruthTooLongError(ValueError):
    """A truth card exceeded `truth_limits.max_chars` (spec §4.3)."""

    def __init__(self, key: str, length: int, max_chars: int) -> None:
        self.key = key
        self.length = int(length)
        self.max_chars = int(max_chars)
        super().__init__(
            f"truth '{key}' is {self.length} chars, over the {self.max_chars}-char card limit; "
            "split it into facet keys or store the narrative with doc_ingest"
        )


TRUTH_TOO_LONG_HINT = "按侧面拆分为多个 key，或改用 doc_ingest 存为文档"
OVERSIZED_TRUTH_EXCEPTION_ID = "oversized-truth-allowlist"  # compat_exceptions id (expires after B-R6)


def truth_too_long_payload(exc: TruthTooLongError) -> dict[str, Any]:
    return {"error": "truth_too_long", "key": exc.key, "length": exc.length, "max_chars": exc.max_chars, "hint": TRUTH_TOO_LONG_HINT}

logger = logging.getLogger(__name__)


def render_truth_markdown(
    key: str,
    title: str,
    content: str,
    tags: list[str],
    visibility: str,
    version: int,
    updated_at: str,
    kind: str = "entities",
    source: str = "",
) -> str:
    """Render an authoritative truth fact into YAML-frontmatter Markdown for NAS sync."""
    meta = {
        "key": key,
        "kind": kind,
        "title": title,
        "tags": tags,
        "visibility": visibility,
        "version": version,
        "updated_at": updated_at,
    }
    if source:
        meta["source"] = source
    fm = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{fm}\n---\n\n# {title}\n\n{content.strip()}\n"


def parse_truth_markdown(raw: str) -> dict[str, Any]:
    """Parse YAML-frontmatter truth Markdown back into structured metadata and content."""
    if not raw.startswith("---\n"):
        raise ValueError("Missing YAML frontmatter")
    _, rest = raw.split("---\n", 1)
    if "\n---\n" not in rest:
        raise ValueError("Unterminated YAML frontmatter")
    fm_text, body = rest.split("\n---\n", 1)
    meta = yaml.safe_load(fm_text) or {}
    lines = body.strip().splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    content = "\n".join(lines).strip()
    raw_kind = str(meta.get("kind") or "entities").strip().lower()
    kind = raw_kind if raw_kind in VALID_TRUTH_KINDS else "entities"
    return {
        "key": meta["key"],
        "kind": kind,
        "title": meta.get("title", meta["key"]),
        "tags": list(meta.get("tags") or []),
        "visibility": meta.get("visibility", "private"),
        "version": int(meta.get("version", 1)),
        "source": str(meta.get("source") or "").strip(),
        "content": content,
    }


class TruthService:
    """Channel 1 authoritative truth store with history versioning and bidirectional NAS Markdown sync."""

    def __init__(
        self,
        db: Any,
        embedder: OllamaEmbedder,
        nas_root: str,
        owner: str = "default",
        policy_config: PolicyConfig | None = None,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.truth_dir = Path(nas_root) / "truth"
        self.owner = owner.strip() if isinstance(owner, str) and owner.strip() else "default"
        self.policy_config = policy_config if isinstance(policy_config, PolicyConfig) else PolicyConfig.default()

    async def enforce_card_limit(self, key: str, content: str) -> None:
        """Truth cards stay small (spec §4.3).

        Grandfathering is data-derived, never config: a key whose *stored* truth already exceeds
        the limit may still be written (B-R6 splits those), so no personal key ever has to be
        committed to `policy.yaml`. An explicit `legacy_allowlist` is honoured too.
        """
        limits = self.policy_config.truth_limits
        max_chars = int(limits.max_chars or 0)
        if max_chars <= 0 or len(content or "") <= max_chars:
            return
        if str(key or "").strip().lower() in {str(k).strip().lower() for k in limits.legacy_allowlist}:
            return
        # D6 (方案 A): the DB-derived exemption is gated on the registered exception so it is
        # not a permanent backdoor — B-R6 removes `oversized-truth-allowlist` and this goes dead.
        registered = any(
            str(x.get("id") or "") == OVERSIZED_TRUTH_EXCEPTION_ID for x in self.policy_config.compat_exceptions if isinstance(x, dict)
        )
        if not registered:
            raise TruthTooLongError(str(key), len(content or ""), max_chars)
        oversized = await self.db.fetchone(
            "SELECT 1 AS hit FROM truth_facts WHERE key = %s AND length(content) > %s LIMIT 1",
            (str(key), max_chars),
        )
        if oversized:
            return
        raise TruthTooLongError(str(key), len(content or ""), max_chars)

    def _nas_target_path(self, truth_root: Path, key: str, kind: str = "entities") -> Path:
        if kind in ("profile", "preferences"):
            return (truth_root / kind / f"{key}.md").resolve()
        return (truth_root / f"{key}.md").resolve()

    def _write_nas_file(self, row: dict[str, Any]) -> None:
        try:
            self.truth_dir.mkdir(parents=True, exist_ok=True)
            truth_root = self.truth_dir.resolve()
            kind = str(row.get("kind") or "entities")
            target = self._nas_target_path(truth_root, str(row.get("entity_path") or row["key"]), kind=kind)
            if not target.is_relative_to(truth_root):
                logger.warning("Skipping NAS write for unsafe truth key: %s", row["key"])
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            md = render_truth_markdown(
                key=str(row.get("entity_path") or row["key"]),
                title=row["title"],
                content=row["content"],
                tags=list(row.get("tags") or []),
                visibility=row.get("visibility", "private"),
                version=int(row["version"]),
                updated_at=str(row["updated_at"]),
                kind=kind,
                source=str(row.get("source") or ""),
            )
            target.unlink(missing_ok=True)
            target.write_text(md, encoding="utf-8")
        except OSError as exc:
            logger.warning("Failed to write NAS truth file for %s: %s", row.get("key"), exc)

    async def upsert(
        self,
        key: str,
        title: str,
        content: str,
        tags: list[str] | None = None,
        visibility: str = "private",
        reason: str = "",
        source: str = "mcp",
        write_nas: bool = True,
        kind: str = "entities",
        entity_path: str | None = None,
    ) -> dict[str, Any]:
        """Create or update a truth fact, archiving superseded versions and syncing to NAS."""
        norm_kind = str(kind or "entities").strip().lower()
        if norm_kind not in VALID_TRUTH_KINDS:
            raise ValueError(f"Invalid truth kind {kind!r}; expected one of {VALID_TRUTH_KINDS}")
        resolved_path = await resolve_entity_path(self.db, entity_path or key)
        tags = list(tags or [])
        await self.enforce_card_limit(resolved_path, content or "")
        vec = (await self.embedder.embed_passages([f"{title}\n{content}"]))[0]
        tokens = tokenize_for_fts(f"{resolved_path} {title} {content} {' '.join(tags)}")

        async with self.db.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(
                    """
                    SELECT id, key, kind, entity_path, title, content, tags, visibility, version, source, updated_at
                    FROM truth_facts
                    WHERE kind = %s AND entity_path = %s
                    FOR UPDATE
                    """,
                    (norm_kind, resolved_path),
                )
                existing = await cur.fetchone()
                if existing:
                    if (
                        existing["content"] == content
                        and existing["title"] == title
                        and list(existing["tags"]) == tags
                        and existing["visibility"] == visibility
                    ):
                        res = dict(existing)
                        res.setdefault("kind", norm_kind)
                        res.setdefault("entity_path", resolved_path)
                        res["resolved_entity_path"] = resolved_path
                        return res
                    await conn.execute(
                        """
                        INSERT INTO truth_history (fact_key, kind, version, title, content, tags, reason, source)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            existing.get("entity_path") or existing["key"],
                            existing.get("kind") or norm_kind,
                            existing["version"],
                            existing["title"],
                            existing["content"],
                            existing["tags"],
                            reason,
                            str(existing.get("source") or ""),
                        ),
                    )
                    new_version = int(existing["version"]) + 1
                    cur = await conn.execute(
                        """
                        UPDATE truth_facts
                        SET key = %s, entity_path = %s, title = %s, content = %s, tags = %s, visibility = %s,
                            version = %s, embedding = %s, tsv = to_tsvector('simple', %s),
                            source = %s, updated_at = NOW()
                        WHERE id = %s
                        RETURNING id, key, kind, entity_path, title, content, tags, visibility, version, source, updated_at
                        """,
                        (resolved_path, resolved_path, title, content, tags, visibility, new_version, vec, tokens, source, existing["id"]),
                    )
                else:
                    cur = await conn.execute(
                        """
                        INSERT INTO truth_facts (key, kind, entity_path, title, content, tags, visibility, owner, version, embedding, tsv, source)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s, to_tsvector('simple', %s), %s)
                        RETURNING id, key, kind, entity_path, title, content, tags, visibility, version, source, updated_at
                        """,
                        (resolved_path, norm_kind, resolved_path, title, content, tags, visibility, self.owner, vec, tokens, source),
                    )
                saved = dict(await cur.fetchone())
                saved.setdefault("kind", norm_kind)
                saved.setdefault("entity_path", resolved_path)
                saved["resolved_entity_path"] = resolved_path

        if write_nas:
            await asyncio.to_thread(self._write_nas_file, saved)
        return saved

    async def get(self, key_or_prefix: str, kind: str | None = None) -> list[dict[str, Any]]:
        """Fetch exact or prefix-matched truth facts ordered by entity_path."""
        resolved = await resolve_entity_path(self.db, key_or_prefix, allow_empty=True)
        clauses = ["(entity_path = %s OR starts_with(entity_path, %s) OR key = %s OR key LIKE %s)"]
        params: list[Any] = [resolved or key_or_prefix, f"{resolved}/" if resolved else f"{key_or_prefix}/", key_or_prefix, f"{key_or_prefix}%"]
        if kind and str(kind).strip().lower() in VALID_TRUTH_KINDS:
            clauses.append("kind = %s")
            params.append(str(kind).strip().lower())
        where_sql = " AND ".join(clauses)
        rows = await self.db.fetchall(
            f"""
            SELECT id, key, kind, entity_path, title, content, tags, visibility, version, source, updated_at
            FROM truth_facts
            WHERE {where_sql}
            ORDER BY entity_path ASC, key ASC
            """,
            tuple(params),
        )
        return [dict(r) for r in rows]

    async def list_all(
        self,
        prefix: str | None = None,
        tag: str | None = None,
        visibility: str | None = None,
        query: str | None = None,
        limit: int = 200,
        kind: str | None = None,
        scope: str | None = None,
    ) -> list[dict[str, Any]]:
        """List truth facts with optional prefix, scope, kind, tag, visibility, and substring filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if kind and kind.strip().lower() in VALID_TRUTH_KINDS:
            clauses.append("kind = %s")
            params.append(kind.strip().lower())
        if scope and scope.strip():
            resolved_scope = await resolve_entity_path(self.db, scope, allow_empty=True)
            if resolved_scope:
                clauses.append("(entity_path = %s OR starts_with(entity_path, %s))")
                params.extend([resolved_scope, f"{resolved_scope}/"])
        if prefix and prefix.strip():
            p = prefix.strip()
            clauses.append("(key = %s OR key LIKE %s OR entity_path = %s OR starts_with(entity_path, %s))")
            params.extend([p, f"{p}%", p, f"{p}/"])
        if tag and tag.strip():
            clauses.append("%s = ANY(tags)")
            params.append(tag.strip().lower())
        if visibility and visibility.strip() in ("private", "family"):
            clauses.append("visibility = %s")
            params.append(visibility.strip())
        if query and query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(key ILIKE %s OR entity_path ILIKE %s OR title ILIKE %s OR content ILIKE %s)")
            params.extend([like, like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(int(limit), 500))
        params.append(safe_limit)
        rows = await self.db.fetchall(
            f"""
            SELECT id::text AS id, key, kind, entity_path, title, content, tags, visibility, version, source, updated_at
            FROM truth_facts
            {where_sql}
            ORDER BY updated_at DESC, key ASC
            LIMIT %s
            """,
            tuple(params),
        )
        return [dict(r) for r in rows]

    async def get_history(self, key: str, kind: str = "entities") -> list[dict[str, Any]]:
        """Return historical versions for `(kind, key)` ordered newest-first."""
        norm_kind = str(kind or "entities").strip().lower()
        resolved = await resolve_entity_path(self.db, key, allow_empty=True)
        rows = await self.db.fetchall(
            """
            SELECT id::text AS id, fact_key, kind, version, title, content, tags, reason, superseded_at
            FROM truth_history
            WHERE (fact_key = %s OR fact_key = %s) AND COALESCE(kind, 'entities') = %s
            ORDER BY version DESC
            """,
            (resolved or key, key, norm_kind),
        )
        return [dict(r) for r in rows]

    async def rollback(self, key: str, version: int, kind: str = "entities") -> dict[str, Any]:
        """Restore a historical version of `(kind, key)` as a new versioned truth fact."""
        norm_kind = str(kind or "entities").strip().lower()
        resolved = await resolve_entity_path(self.db, key, allow_empty=True)
        hist = await self.db.fetchone(
            """
            SELECT fact_key, kind, version, title, content, tags, reason, COALESCE(source, '') AS source
            FROM truth_history
            WHERE (fact_key = %s OR fact_key = %s) AND COALESCE(kind, 'entities') = %s AND version = %s
            """,
            (resolved or key, key, norm_kind, int(version)),
        )
        if not hist:
            raise KeyError(f"History version {version} not found for {key}")
        existing = await self.db.fetchone(
            "SELECT visibility FROM truth_facts WHERE (entity_path = %s OR key = %s) AND kind = %s",
            (resolved or key, key, norm_kind),
        )
        tags = [str(t).strip().lower() for t in (hist.get("tags") or []) if str(t).strip()]
        vis = existing["visibility"] if existing else "private"
        if "work" in tags:
            vis = "private"
        return await self.upsert(
            key=resolved or key,
            title=str(hist["title"]),
            content=str(hist["content"]),
            tags=tags,
            visibility=vis,
            reason=f"rollback_to_v{version}",
            source=str(hist.get("source") or ""),
            kind=norm_kind,
        )

    def _delete_nas_file(self, key: str, kind: str = "entities") -> None:
        try:
            truth_root = self.truth_dir.resolve()
            target = self._nas_target_path(truth_root, key, kind=kind)
            if target.is_relative_to(truth_root):
                target.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Failed to delete NAS truth file for %s: %s", key, exc)

    async def delete(self, key: str, reason: str = "deleted_via_console", kind: str = "entities") -> bool:
        """Archive the current truth fact into `truth_history` before deleting it and its NAS mirror."""
        norm_kind = str(kind or "entities").strip().lower()
        resolved = await resolve_entity_path(self.db, key, allow_empty=True)
        async with self.db.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(
                    """
                    SELECT id, key, kind, entity_path, title, content, tags, version
                    FROM truth_facts
                    WHERE (entity_path = %s OR key = %s) AND kind = %s
                    FOR UPDATE
                    """,
                    (resolved or key, key, norm_kind),
                )
                existing = await cur.fetchone()
                if not existing:
                    return False
                fact_key = existing.get("entity_path") or existing["key"]
                await conn.execute(
                    """
                    INSERT INTO truth_history (fact_key, kind, version, title, content, tags, reason)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (fact_key, existing.get("kind") or norm_kind, existing["version"], existing["title"], existing["content"], existing["tags"], reason),
                )
                await conn.execute("DELETE FROM truth_facts WHERE id = %s", (existing["id"],))
        await asyncio.to_thread(self._delete_nas_file, fact_key, norm_kind)
        return True

    async def get_by_id(self, truth_id: str) -> dict[str, Any] | None:
        """Fetch a single truth fact by UUID."""
        row = await self.db.fetchone(
            """
            SELECT id::text AS id, key, kind, entity_path, title, content, tags, visibility, version, source, updated_at
            FROM truth_facts
            WHERE id::text = %s
            """,
            (truth_id,),
        )
        return dict(row) if row else None

    async def update_by_id(
        self,
        truth_id: str,
        *,
        title: str,
        content: str,
        tags: list[str] | None = None,
        visibility: str = "private",
        reason: str = "",
        source: str = "console",
    ) -> dict[str, Any]:
        """Update an existing truth fact by UUID."""
        existing = await self.get_by_id(truth_id)
        if not existing:
            raise KeyError(f"Truth '{truth_id}' not found")
        return await self.upsert(
            key=str(existing.get("entity_path") or existing["key"]),
            title=title,
            content=content,
            tags=tags,
            visibility=visibility,
            reason=reason,
            source=source,
            kind=str(existing.get("kind") or "entities"),
        )

    async def delete_by_id(self, truth_id: str, reason: str = "deleted_via_console") -> bool:
        """Archive and delete a truth fact by UUID."""
        existing = await self.get_by_id(truth_id)
        if not existing:
            return False
        return await self.delete(
            str(existing.get("entity_path") or existing["key"]),
            reason=reason,
            kind=str(existing.get("kind") or "entities"),
        )

    async def sync_from_nas(self) -> list[dict[str, Any]]:
        """Scan NAS truth Markdown files and upsert any new or modified facts into PostgreSQL."""
        if not self.truth_dir.exists():
            return []
        rows = await self.db.fetchall("SELECT key, kind, entity_path, title, content, tags, visibility FROM truth_facts")
        existing = {(str(r.get("kind") or "entities"), str(r.get("entity_path") or r["key"])): r for r in rows}
        synced: list[dict[str, Any]] = []
        for path in sorted(self.truth_dir.rglob("*.md")):
            if any(part.startswith(".") for part in path.relative_to(self.truth_dir).parts):
                continue
            parsed = parse_truth_markdown(path.read_text(encoding="utf-8"))
            cur = existing.get((parsed["kind"], parsed["key"]))
            if (
                cur
                and cur["content"] == parsed["content"]
                and cur["title"] == parsed["title"]
                and list(cur.get("tags") or []) == list(parsed.get("tags") or [])
                and cur.get("visibility", "private") == parsed.get("visibility", "private")
            ):
                continue
            upsert_kwargs: dict[str, Any] = {}
            if parsed["kind"] != "entities":
                upsert_kwargs["kind"] = parsed["kind"]
            saved = await self.upsert(
                key=parsed["key"],
                title=parsed["title"],
                content=parsed["content"],
                tags=parsed["tags"],
                visibility=parsed["visibility"],
                reason="nas_sync",
                source=str(parsed.get("source") or ""),
                write_nas=False,
                **upsert_kwargs,
            )
            synced.append(saved)
        return synced
