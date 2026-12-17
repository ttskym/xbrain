from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import re
from pathlib import Path
from typing import Any

from xbrain.embedder import OllamaEmbedder
from xbrain.entity_path import resolve_entity_path
from xbrain.text_utils import chunk_markdown, scrub_secrets, tokenize_for_fts

logger = logging.getLogger(__name__)

VALID_DOC_KINDS = ("doc", "spec", "roadmap", "runbook")


def normalize_source_path(source_path: str | None, title: str) -> str:
    """Normalize repo-relative document path and reject unsafe traversal."""
    if source_path is not None and source_path.strip():
        raw = source_path.strip().replace("\\", "/")
        raw = re.sub(r"/+", "/", raw)
        cleaned = re.sub(r"^(?:\./|/)+", "", raw)
        if not cleaned or ".." in Path(cleaned).parts:
            raise ValueError(f"Invalid or unsafe source_path: {source_path!r}")
        return cleaned
    return f"tech/{title.replace('/', '_').replace(' ', '_')}.md"


def resolve_doc_kind(
    doc_kind: str | None,
    source_path: str,
    title: str,
    tags: list[str],
) -> str:
    """Validate explicit `doc_kind` or infer from tags, source_path, and title."""
    if doc_kind is not None and doc_kind.strip():
        norm = doc_kind.strip().lower()
        if norm not in VALID_DOC_KINDS:
            raise ValueError(f"Invalid doc_kind {doc_kind!r}; expected one of {VALID_DOC_KINDS}")
        return norm

    tag_set = {t.strip().lower() for t in tags if t.strip()}
    sp_low = source_path.lower()
    title_low = title.lower()

    if "roadmap" in tag_set or "roadmap" in sp_low or "路线图" in title_low:
        return "roadmap"
    if "runbook" in tag_set or "runbook" in sp_low or "runbook" in title_low or "运维手册" in title_low:
        return "runbook"
    if (
        "spec" in tag_set
        or "/specs/" in f"/{sp_low}"
        or sp_low.endswith("-spec.md")
        or "spec" in title_low
        or "架构设计" in title_low
        or "设计规范" in title_low
    ):
        return "spec"
    return "doc"


def reassemble_chunks_markdown(title: str, chunks: list[dict[str, Any]]) -> str:
    """Reconstruct readable Markdown from ordered `doc_chunks` with overlap deduplication."""
    if not chunks:
        return ""

    blocks: list[str] = []
    prev_hp: str | None = None
    prev_sub_headings: list[str] = []
    prev_piece = ""
    emitted_title = False

    for chunk in chunks:
        hp = str(chunk.get("heading_path") or "").strip()
        piece = str(chunk.get("content") or "")
        prefix = f"[{hp}]\n" if hp else ""
        if prefix and piece.startswith(prefix):
            piece = piece[len(prefix):]
        piece = piece.strip()
        if not piece:
            continue

        parts = [p.strip() for p in hp.split(" > ") if p.strip()] if hp else []
        if title and parts and parts[0] == title:
            parts = parts[1:]
        if title and parts and parts[0] == title:
            parts = parts[1:]
        sub_headings = parts

        if not emitted_title:
            if title and not piece.startswith("# "):
                blocks.append(f"# {title}")
            emitted_title = True

        if hp != prev_hp:
            common = 0
            while (
                common < len(prev_sub_headings)
                and common < len(sub_headings)
                and prev_sub_headings[common] == sub_headings[common]
            ):
                common += 1
            for idx in range(common, len(sub_headings)):
                level = min(6, idx + 2)
                blocks.append(f"{'#' * level} {sub_headings[idx]}")
            blocks.append(piece)
            prev_hp = hp
            prev_sub_headings = sub_headings
            prev_piece = piece
        else:
            deduped = False
            max_overlap = min(len(prev_piece), len(piece), 200)
            for k in range(max_overlap, 0, -1):
                if (k >= 8 or "\n" in piece[:k]) and prev_piece.endswith(piece[:k]):
                    blocks[-1] = blocks[-1] + piece[k:]
                    deduped = True
                    break
            if not deduped:
                blocks[-1] = blocks[-1] + "\n" + piece
            prev_piece = piece

    return "\n\n".join(blocks).strip()


class DocService:
    """Channel 2 long-form document & media ingestion service with NAS archival."""

    def __init__(
        self,
        db: Any,
        embedder: OllamaEmbedder,
        nas_root: str,
        owner: str = "default",
        short_term_service: Any | None = None,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.nas_root = Path(nas_root)
        self.owner = owner.strip() if isinstance(owner, str) and owner.strip() else "default"
        self.short_term_service = short_term_service

    async def register_media(
        self,
        file_rel_path: str,
        media_type: str,
        sha256: str,
        title: str = "",
        ocr_or_transcript: str = "",
        tags: list[str] | None = None,
        visibility: str = "private",
    ) -> dict[str, Any]:
        """Register or update a media asset pointer under NAS media storage."""
        tags = list(tags or [])
        row = await self.db.fetchone(
            """
            INSERT INTO media_assets (file_rel_path, media_type, sha256, title, ocr_or_transcript, tags, visibility)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (file_rel_path) DO UPDATE
            SET sha256 = EXCLUDED.sha256, title = EXCLUDED.title,
                ocr_or_transcript = EXCLUDED.ocr_or_transcript,
                tags = EXCLUDED.tags, visibility = EXCLUDED.visibility
            RETURNING id, file_rel_path, media_type, title, visibility
            """,
            (file_rel_path, media_type, sha256, title, ocr_or_transcript, tags, visibility),
        )
        return dict(row)

    def _archive_doc_to_nas(self, slug: str, content: str) -> None:
        try:
            docs_root = (self.nas_root / "docs").resolve()
            doc_file = (docs_root / slug).resolve()
            if not doc_file.is_relative_to(docs_root):
                logger.warning("Skipping NAS archive for unsafe document path: %s", slug)
                return
            doc_file.parent.mkdir(parents=True, exist_ok=True)
            doc_file.unlink(missing_ok=True)
            doc_file.write_text(content, encoding="utf-8")
        except OSError as exc:
            logger.warning("Failed to archive document %s to NAS: %s", slug, exc)

    async def ingest(
        self,
        title: str,
        content: str,
        source_path: str | None = None,
        tags: list[str] | None = None,
        visibility: str = "private",
        media_asset_id: str | None = None,
        doc_kind: str | None = None,
        entity_path: str | None = None,
        source: str = "",
    ) -> dict[str, Any]:
        """Scrub secrets, chunk, embed, tokenize, archive to NAS, and store lossless Markdown in PostgreSQL."""
        norm_tags = [str(t).strip().lower() for t in (tags or []) if str(t).strip()]
        vis = "private" if ("work" in norm_tags or visibility not in ("private", "family")) else visibility
        slug = normalize_source_path(source_path, title)
        resolved_kind = resolve_doc_kind(doc_kind, slug, title, norm_tags)
        resolved_ep = await resolve_entity_path(self.db, entity_path, allow_empty=True) if entity_path else ""
        clean_content = scrub_secrets(content)
        sha = hashlib.sha256(clean_content.encode("utf-8")).hexdigest()

        existing = await self.db.fetchone(
            "SELECT id, sha256, chunk_count, doc_kind, COALESCE(entity_path, '') AS entity_path FROM documents WHERE source_path = %s",
            (slug,),
        )
        if existing and existing["sha256"] == sha:
            eff_ep = resolved_ep or str(existing.get("entity_path") or "")
            res: dict[str, Any] = {
                "status": "unchanged",
                "document_id": str(existing["id"]),
                "source_path": slug,
                "chunk_count": existing["chunk_count"],
                "kind": "resources",
                "entity_path": eff_ep,
            }
            if eff_ep:
                res["resolved_entity_path"] = eff_ep
            if "doc_kind" in existing:
                res["doc_kind"] = existing["doc_kind"]
            return res

        chunks = chunk_markdown(title=title, text=clean_content)
        vecs = await self.embedder.embed_passages([c["content"] for c in chunks])

        await asyncio.to_thread(self._archive_doc_to_nas, slug, clean_content)

        async with self.db.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(
                    """
                    INSERT INTO documents (source_path, title, content, doc_kind, kind, entity_path, sha256, tags, visibility, owner, media_asset_id, chunk_count, source)
                    VALUES (%s, %s, %s, %s, 'resources', %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (source_path) DO UPDATE
                    SET title = EXCLUDED.title, content = EXCLUDED.content, doc_kind = EXCLUDED.doc_kind,
                        kind = 'resources',
                        entity_path = CASE WHEN EXCLUDED.entity_path <> '' THEN EXCLUDED.entity_path ELSE documents.entity_path END,
                        sha256 = EXCLUDED.sha256, tags = EXCLUDED.tags,
                        visibility = EXCLUDED.visibility, owner = EXCLUDED.owner,
                        media_asset_id = EXCLUDED.media_asset_id,
                        chunk_count = EXCLUDED.chunk_count,
                        source = CASE WHEN EXCLUDED.source <> '' THEN EXCLUDED.source ELSE documents.source END,
                        updated_at = NOW()
                    RETURNING id, COALESCE(entity_path, '') AS entity_path
                    """,
                    (slug, title, clean_content, resolved_kind, resolved_ep, sha, norm_tags, vis, self.owner, media_asset_id, len(chunks), str(source or "").strip()),
                )
                doc_row = await cur.fetchone()
                doc_id = doc_row["id"]
                eff_ep = str(doc_row.get("entity_path") or resolved_ep)
                await conn.execute("DELETE FROM doc_chunks WHERE document_id = %s", (doc_id,))
                for chunk, vec in zip(chunks, vecs):
                    tokens = tokenize_for_fts(f"{chunk['content']} {' '.join(norm_tags)}")
                    await conn.execute(
                        """
                        INSERT INTO doc_chunks (document_id, chunk_index, heading_path, content, embedding, tsv)
                        VALUES (%s, %s, %s, %s, %s, to_tsvector('simple', %s))
                        """,
                        (doc_id, chunk["chunk_index"], chunk["heading_path"], chunk["content"], vec, tokens),
                    )

        result: dict[str, Any] = {
            "status": "ingested",
            "document_id": str(doc_id),
            "source_path": slug,
            "doc_kind": resolved_kind,
            "kind": "resources",
            "entity_path": eff_ep,
            "chunk_count": len(chunks),
        }
        if eff_ep:
            result["resolved_entity_path"] = eff_ep

        if resolved_kind in ("roadmap", "spec") and self.short_term_service is not None:
            coupled_scope = await self._couple_to_short_term(
                title=title,
                content=clean_content,
                source_path=slug,
                tags=norm_tags,
                visibility=vis,
                entity_path=eff_ep or None,
            )
            if coupled_scope:
                result["coupled_short_term_scope"] = coupled_scope

        return result

    async def _couple_to_short_term(
        self,
        *,
        title: str,
        content: str,
        source_path: str,
        tags: list[str],
        visibility: str,
        entity_path: str | None = None,
    ) -> str | None:
        """Auto-create or refresh an active L0 working context anchor for roadmap/spec docs."""
        from xbrain.orchestrator import derive_doc_scope_key, extract_doc_work_outline

        outline = extract_doc_work_outline(title=title, content=content, source_path=source_path)
        if outline is None:
            return None

        try:
            active_items = await self.short_term_service.get(include_inactive=False, limit=100)
            matched: dict[str, Any] | None = None
            default_scope = derive_doc_scope_key(source_path)
            for item in active_items or []:
                anchors = item.get("anchors") or []
                if source_path in anchors or item.get("scope_key") == default_scope:
                    matched = item
                    break

            if matched is None:
                doc_basename = Path(source_path).name
                generic_tags = {"claude", "antigravity", "codex", "doc", "spec", "roadmap", "runbook", "tech"}
                meaningful_doc_tags = {t.strip().lower() for t in tags if t and t.strip().lower() not in generic_tags}
                for item in active_items or []:
                    skey = str(item.get("scope_key") or "").strip()
                    if not skey or skey.startswith("doc."):
                        continue
                    anchors = [str(a) for a in (item.get("anchors") or [])]
                    if doc_basename and any(doc_basename in a for a in anchors):
                        matched = item
                        break
                    item_tags = {
                        str(t).strip().lower()
                        for t in (item.get("tags") or [])
                        if str(t).strip() and str(t).strip().lower() not in generic_tags
                    }
                    if len(meaningful_doc_tags & item_tags) >= 2:
                        matched = item
                        break

            if matched is None:
                get_exact = getattr(self.short_term_service, "get_exact", None)
                if callable(get_exact):
                    maybe_existing = get_exact(default_scope)
                    existing_default = await maybe_existing if inspect.isawaitable(maybe_existing) else maybe_existing
                    if isinstance(existing_default, dict) and str(existing_default.get("status") or "").lower() in ("completed", "promoted"):
                        logger.debug("Skipping doc_coupling for already-closed scope_key=%s", default_scope)
                        return None

            if matched is not None:
                target_scope = str(matched["scope_key"])
                merged_anchors = list(matched.get("anchors") or [])
                if source_path not in merged_anchors:
                    merged_anchors.insert(0, source_path)
                merged_tags = list(dict.fromkeys([*(matched.get("tags") or []), *tags]))
                save_title = str(matched.get("title") or outline["title"])
                save_summary = str(matched.get("summary") or outline["summary"])
                save_vis = "private" if ("work" in merged_tags or visibility == "private" or matched.get("visibility") == "private") else "family"
            else:
                target_scope = default_scope
                merged_anchors = outline["anchors"]
                merged_tags = tags
                save_title = outline["title"]
                save_summary = outline["summary"]
                save_vis = visibility

            save_kwargs: dict[str, Any] = {
                "scope_key": target_scope,
                "title": save_title,
                "summary": save_summary,
                "anchors": merged_anchors,
                "next_actions": outline["next_actions"],
                "tags": merged_tags,
                "visibility": save_vis,
                "source_agent": "doc_coupling",
            }
            if entity_path:
                save_kwargs["entity_path"] = entity_path
            await self.short_term_service.save(**save_kwargs)
            return target_scope
        except Exception as exc:
            logger.warning("Doc-to-L0 coupling failed for %s: %s", source_path, exc)
            return None

    async def list_documents(
        self,
        tag: str | None = None,
        query: str | None = None,
        limit: int = 100,
        scope: str | None = None,
    ) -> list[dict[str, Any]]:
        """List archived documents with optional tag, scope, and substring filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if scope and scope.strip():
            resolved_scope = await resolve_entity_path(self.db, scope, allow_empty=True)
            if resolved_scope:
                clauses.append("(entity_path = %s OR starts_with(entity_path, %s))")
                params.extend([resolved_scope, f"{resolved_scope}/"])
        if tag and tag.strip():
            clauses.append("%s = ANY(tags)")
            params.append(tag.strip().lower())
        if query and query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(title ILIKE %s OR source_path ILIKE %s OR entity_path ILIKE %s)")
            params.extend([like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(int(limit), 500))
        params.append(safe_limit)
        rows = await self.db.fetchall(
            f"""
            SELECT id::text AS id, source_path, title, COALESCE(doc_kind, 'doc') AS doc_kind,
                   COALESCE(kind, 'resources') AS kind, COALESCE(entity_path, '') AS entity_path,
                   COALESCE(source, '') AS source, tags, visibility, chunk_count, updated_at
            FROM documents
            {where_sql}
            ORDER BY updated_at DESC
            LIMIT %s
            """,
            tuple(params),
        )
        return [dict(r) for r in rows]

    def _read_archive_doc(self, source_path: str) -> str:
        try:
            docs_root = (self.nas_root / "docs").resolve()
            target = (docs_root / source_path).resolve()
            if target.is_relative_to(docs_root) and target.is_file():
                return scrub_secrets(target.read_text(encoding="utf-8"))
        except OSError as exc:
            logger.warning("Failed to read archived document %s: %s", source_path, exc)
        return ""

    async def _build_document_detail(self, doc: dict[str, Any]) -> dict[str, Any]:
        doc_id = str(doc["id"])
        chunks = await self.db.fetchall(
            """
            SELECT chunk_index, heading_path, content
            FROM doc_chunks
            WHERE document_id::text = %s
            ORDER BY chunk_index ASC
            """,
            (doc_id,),
        )
        chunk_list = [dict(c) for c in chunks]
        doc_dict = dict(doc)

        db_content = str(doc_dict.get("content") or "")
        if db_content.strip():
            resolved_content = db_content
            content_source = "db"
        else:
            archive_content = await asyncio.to_thread(
                self._read_archive_doc,
                str(doc_dict.get("source_path") or ""),
            )
            if archive_content.strip():
                resolved_content = archive_content
                content_source = "archive"
            else:
                resolved_content = reassemble_chunks_markdown(
                    str(doc_dict.get("title") or ""),
                    chunk_list,
                )
                content_source = "chunks_fallback"

        doc_dict["content"] = resolved_content
        doc_dict["content_source"] = content_source
        return {
            "document": doc_dict,
            "content": resolved_content,
            "content_source": content_source,
            "chunks": chunk_list,
        }

    async def get_document(self, doc_id: str) -> dict[str, Any] | None:
        """Fetch document metadata, lossless Markdown content (3-tier fallback), and ordered chunks."""
        doc = await self.db.fetchone(
            """
            SELECT id::text AS id, source_path, title,
                   COALESCE(content, '') AS content,
                   COALESCE(doc_kind, 'doc') AS doc_kind,
                   COALESCE(kind, 'resources') AS kind,
                   COALESCE(entity_path, '') AS entity_path,
                   COALESCE(source, '') AS source,
                   sha256, tags, visibility, chunk_count, updated_at
            FROM documents
            WHERE id::text = %s
            """,
            (doc_id,),
        )
        if not doc:
            return None
        return await self._build_document_detail(doc)

    async def get_document_by_source_path(self, source_path: str) -> dict[str, Any] | None:
        """Fetch document metadata and lossless Markdown content by repo-relative `source_path`."""
        cleaned = re.sub(r"^(?:\./|/)+", "", str(source_path or "").strip().replace("\\", "/"))
        if not cleaned:
            return None
        doc = await self.db.fetchone(
            """
            SELECT id::text AS id, source_path, title,
                   COALESCE(content, '') AS content,
                   COALESCE(doc_kind, 'doc') AS doc_kind,
                   COALESCE(kind, 'resources') AS kind,
                   COALESCE(entity_path, '') AS entity_path,
                   COALESCE(source, '') AS source,
                   sha256, tags, visibility, chunk_count, updated_at
            FROM documents
            WHERE source_path = %s
            """,
            (cleaned,),
        )
        if not doc:
            return None
        return await self._build_document_detail(doc)

    def _delete_nas_doc(self, source_path: str) -> None:
        try:
            docs_root = (self.nas_root / "docs").resolve()
            target = (docs_root / source_path).resolve()
            if target.is_relative_to(docs_root):
                target.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Failed to delete NAS document %s: %s", source_path, exc)

    async def delete_document(self, doc_id: str) -> bool:
        """Delete a document (cascading chunks) and remove its NAS archive file."""
        row = await self.db.fetchone(
            "DELETE FROM documents WHERE id::text = %s RETURNING source_path",
            (doc_id,),
        )
        if not row:
            return False
        source_path = str(row.get("source_path") or "")
        if source_path:
            await asyncio.to_thread(self._delete_nas_doc, source_path)
        return True
