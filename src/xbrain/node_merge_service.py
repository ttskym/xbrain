from __future__ import annotations

import difflib
import json
import re
from typing import Any

from xbrain.config import MEM0_COLLECTION_NAME
from xbrain.entity_path import normalize_entity_path, resolve_entity_path

_TOKEN_SPLIT_RE = re.compile(r"[/\-_.]+")

_GENERIC_ROOT_TARGETS: dict[str, str] = {
    "backend": "dev/backend",
    "frontend": "dev/frontend",
    "security": "dev/security",
    "debugging": "dev/debugging",
    "git": "dev/git",
    "docker": "dev/docker",
    "toolchain": "dev/toolchain",
    "tooling": "dev/toolchain",
    "product": "dev/product",
    "product-strategy": "dev/product",
    "ui-refactor": "dev/ui",
    "ui-design": "dev/ui",
    "ui-refinement": "dev/ui",
    "workflow": "me/workflow",
    "personal": "me",
    "study": "me/study",
    "backup": "home/nas",
    "nas-backup": "home/nas",
    "smb": "home/nas",
    "afp": "home/nas",
}

_DOMAIN_HINT_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("openwrt", "router", "vlan", "wifi", "dns", "proxy"), "home/network"),
    (("nas", "smb", "afp", "timemachine"), "home/nas"),
    (("homeassistant", "haos", "sensor"), "home/iot"),
)


def _stem_token(tok: str) -> str:
    for suffix in ("ing", "ers", "er", "es", "s"):
        if len(tok) > len(suffix) + 2 and tok.endswith(suffix):
            return tok[: -len(suffix)]
    return tok


def compute_node_similarity(a: str, b: str) -> tuple[float, list[str]]:
    """Score similarity between two `entity_path` nodes using sequence ratio and stemmed token overlap."""
    na = normalize_entity_path(a, allow_empty=True)
    nb = normalize_entity_path(b, allow_empty=True)
    if not na or not nb or na == nb:
        return 0.0, []
    # Only compare nodes at the same top-level or same parent prefix to avoid unrelated cross-tree noise
    pa = na.rsplit("/", 1)[0] if "/" in na else ""
    pb = nb.rsplit("/", 1)[0] if "/" in nb else ""
    if pa != pb:
        return 0.0, []

    leaf_a = na.rsplit("/", 1)[-1]
    leaf_b = nb.rsplit("/", 1)[-1]
    seq_ratio = difflib.SequenceMatcher(None, leaf_a, leaf_b).ratio()

    toks_a = {_stem_token(t) for t in _TOKEN_SPLIT_RE.split(leaf_a) if t}
    toks_b = {_stem_token(t) for t in _TOKEN_SPLIT_RE.split(leaf_b) if t}
    jaccard = len(toks_a & toks_b) / len(toks_a | toks_b) if (toks_a and toks_b) else 0.0

    signals: list[str] = []
    if seq_ratio >= 0.65:
        signals.append(f"lexical:{seq_ratio:.2f}")
    if jaccard >= 0.5:
        signals.append(f"stemmed_tokens:{jaccard:.2f}")
    score = max(seq_ratio, 0.5 * seq_ratio + 0.5 * jaccard)
    return round(score, 4), signals


class NodeMergeService:
    """Manage `entity_aliases` and offline duplicate-node merge proposals."""

    def __init__(self, db: Any, llm_router: Any | None = None) -> None:
        self.db = db
        self.llm_router = llm_router

    async def list_aliases(self, canonical_path: str | None = None) -> list[dict[str, Any]]:
        if canonical_path and canonical_path.strip():
            canon = normalize_entity_path(canonical_path)
            rows = await self.db.fetchall(
                "SELECT alias_path, canonical_path, created_at FROM entity_aliases WHERE canonical_path = %s ORDER BY alias_path ASC",
                (canon,),
            )
        else:
            rows = await self.db.fetchall(
                "SELECT alias_path, canonical_path, created_at FROM entity_aliases ORDER BY canonical_path ASC, alias_path ASC"
            )
        return [dict(r) for r in (rows or [])]

    async def add_alias(self, alias_path: str, canonical_path: str) -> dict[str, Any]:
        alias = normalize_entity_path(alias_path)
        canon = normalize_entity_path(canonical_path)
        if alias == canon:
            raise ValueError("alias_path and canonical_path must differ")
        # Prevent 2-hop cycle: if canon already aliases back to alias
        rev = await self.db.fetchone(
            "SELECT canonical_path FROM entity_aliases WHERE alias_path = %s",
            (canon,),
        )
        if rev and str(rev.get("canonical_path") or "") == alias:
            raise ValueError(f"Cycle detected: {canon} already aliases to {alias}")
        row = await self.db.fetchone(
            """
            INSERT INTO entity_aliases (alias_path, canonical_path)
            VALUES (%s, %s)
            ON CONFLICT (alias_path) DO UPDATE SET canonical_path = EXCLUDED.canonical_path
            RETURNING alias_path, canonical_path, created_at
            """,
            (alias, canon),
        )
        return dict(row) if row else {"alias_path": alias, "canonical_path": canon}

    async def delete_alias(self, alias_path: str) -> bool:
        alias = normalize_entity_path(alias_path)
        row = await self.db.fetchone(
            "DELETE FROM entity_aliases WHERE alias_path = %s RETURNING alias_path",
            (alias,),
        )
        return row is not None

    async def _node_counts_map(self) -> dict[str, dict[str, int]]:
        counts: dict[str, dict[str, int]] = {}
        queries = [
            ("truths", "SELECT COALESCE(entity_path, key) AS ep, COUNT(*) AS cnt FROM truth_facts GROUP BY ep"),
            ("documents", "SELECT entity_path AS ep, COUNT(*) AS cnt FROM documents WHERE entity_path <> '' GROUP BY ep"),
            ("sessions", "SELECT COALESCE(NULLIF(entity_path, ''), scope_key) AS ep, COUNT(*) AS cnt FROM short_term_memories WHERE status = 'active' GROUP BY ep"),
        ]
        for label, sql in queries:
            try:
                rows = await self.db.fetchall(sql)
                for r in rows or []:
                    ep = str(r.get("ep") or "").strip("/")
                    if not ep or ep == "inbox":
                        continue
                    bucket = counts.setdefault(ep, {})
                    bucket[label] = bucket.get(label, 0) + int(r.get("cnt") or 0)
            except Exception:
                pass
        try:
            m_rows = await self.db.fetchall(
                f"""
                SELECT COALESCE(payload->>'entity_path', '') AS ep, COUNT(*) AS cnt
                FROM {MEM0_COLLECTION_NAME}
                WHERE COALESCE(payload->>'archived', 'false') <> 'true'
                  AND COALESCE(payload->>'entity_path', '') <> ''
                  AND COALESCE(payload->>'entity_path', '') <> 'inbox'
                GROUP BY ep
                """
            )
            for r in m_rows or []:
                ep = str(r.get("ep") or "").strip("/")
                if not ep:
                    continue
                bucket = counts.setdefault(ep, {})
                bucket["memories"] = bucket.get("memories", 0) + int(r.get("cnt") or 0)
        except Exception:
            pass
        return counts

    async def discover_candidates(
        self,
        *,
        min_similarity: float = 0.68,
        limit: int = 30,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        counts_map = await self._node_counts_map()
        nodes = sorted(counts_map.keys())
        existing_aliases = {str(a["alias_path"]) for a in await self.list_aliases()}
        pending_rows = await self.db.fetchall(
            "SELECT source_path, target_path FROM pending_node_merges WHERE status = 'pending'"
        )
        pending_pairs = {
            tuple(sorted((str(r["source_path"]), str(r["target_path"]))))
            for r in (pending_rows or [])
        }

        candidates: list[dict[str, Any]] = []
        for i, a in enumerate(nodes):
            if a in existing_aliases:
                continue
            for b in nodes[i + 1 :]:
                if b in existing_aliases:
                    continue
                if tuple(sorted((a, b))) in pending_pairs:
                    continue
                sim, signals = compute_node_similarity(a, b)
                if sim < min_similarity or not signals:
                    continue
                tot_a = sum(counts_map[a].values())
                tot_b = sum(counts_map[b].values())
                target, source = (a, b) if (tot_a, a) >= (tot_b, b) else (b, a)
                candidates.append(
                    {
                        "source_path": source,
                        "target_path": target,
                        "similarity": sim,
                        "signals": signals,
                        "reason": f"Similar node names ({', '.join(signals)})",
                    }
                )

        candidates.sort(key=lambda c: float(c["similarity"]), reverse=True)
        candidates = candidates[: max(1, min(int(limit), 100))]
        created: list[dict[str, Any]] = []
        if not dry_run:
            for cand in candidates:
                row = await self.db.fetchone(
                    """
                    INSERT INTO pending_node_merges (source_path, target_path, reason, similarity, signals)
                    VALUES (%s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT DO NOTHING
                    RETURNING id::text AS id, source_path, target_path, reason, similarity, signals, status, created_at
                    """,
                    (cand["source_path"], cand["target_path"], cand["reason"], cand["similarity"], json.dumps(cand["signals"])),
                )
                if row:
                    created.append(dict(row))
        return {"discovered": len(candidates), "created": len(created), "candidates": candidates if dry_run else created}

    async def list_proposals(self, status: str = "pending", limit: int = 50) -> dict[str, Any]:
        safe_status = status.strip().lower()
        if safe_status == "all":
            rows = await self.db.fetchall(
                "SELECT id::text AS id, source_path, target_path, reason, similarity, signals, status, created_at, resolved_at, resolved_by FROM pending_node_merges ORDER BY created_at DESC LIMIT %s",
                (max(1, min(int(limit), 200)),),
            )
        else:
            rows = await self.db.fetchall(
                "SELECT id::text AS id, source_path, target_path, reason, similarity, signals, status, created_at, resolved_at, resolved_by FROM pending_node_merges WHERE status = %s ORDER BY created_at DESC LIMIT %s",
                (safe_status, max(1, min(int(limit), 200))),
            )
        counts_map = await self._node_counts_map()

        def _subtree_counts(prefix: str) -> dict[str, int]:
            out: dict[str, int] = {}
            for ep, c in counts_map.items():
                if ep == prefix or ep.startswith(prefix + "/"):
                    for k, v in c.items():
                        out[k] = out.get(k, 0) + v
            return out

        proposals: list[dict[str, Any]] = []
        for r in rows or []:
            d = dict(r)
            d["source_counts"] = _subtree_counts(str(d["source_path"]))
            d["target_counts"] = _subtree_counts(str(d["target_path"]))
            proposals.append(d)
        return {"proposals": proposals, "total": len(proposals)}

    async def resolve_proposal(self, proposal_id: str, action: str, resolved_by: str = "console") -> dict[str, Any]:
        act = action.strip().lower()
        if act not in ("approve", "reject"):
            raise ValueError("action must be 'approve' or 'reject'")
        row = await self.db.fetchone(
            "SELECT id::text AS id, source_path, target_path, status FROM pending_node_merges WHERE id::text = %s",
            (proposal_id,),
        )
        if not row:
            raise KeyError(f"Node merge proposal '{proposal_id}' not found")
        if row["status"] != "pending":
            raise ValueError(f"Proposal '{proposal_id}' is already {row['status']}")

        src = normalize_entity_path(str(row["source_path"]))
        dst = normalize_entity_path(str(row["target_path"]))
        if act == "reject":
            await self.db.execute(
                "UPDATE pending_node_merges SET status = 'rejected', resolved_at = NOW(), resolved_by = %s WHERE id::text = %s",
                (resolved_by, proposal_id),
            )
            return {"status": "rejected", "id": proposal_id, "source_path": src, "target_path": dst}

        async with self.db.connection() as conn:
            async with conn.transaction():
                await self._rewrite_subtree_tx(conn, src, dst, record_alias=True)
                await conn.execute(
                    "UPDATE pending_node_merges SET status = 'approved', resolved_at = NOW(), resolved_by = %s WHERE id::text = %s",
                    (resolved_by, proposal_id),
                )
        return {"status": "approved", "id": proposal_id, "source_path": src, "target_path": dst}

    async def _rewrite_subtree_tx(self, conn: Any, src: str, dst: str, *, record_alias: bool) -> None:
        """Atomically rewrite all subtree references from `src` to `dst` inside an open PG transaction."""
        src_prefix = f"{src}/"
        # 1. C1 truth_facts (skip any row whose target (kind, new_ep) already exists)
        t_cur = await conn.execute(
            "SELECT id::text AS id, kind, COALESCE(entity_path, key) AS ep FROM truth_facts WHERE COALESCE(entity_path, key) = %s OR starts_with(COALESCE(entity_path, key), %s)",
            (src, src_prefix),
        )
        for tr in await t_cur.fetchall():
            old_ep = str(tr["ep"])
            new_ep = dst if old_ep == src else f"{dst}/{old_ep[len(src_prefix):]}"
            dup_cur = await conn.execute(
                "SELECT 1 FROM truth_facts WHERE kind = %s AND entity_path = %s AND id::text <> %s LIMIT 1",
                (tr["kind"], new_ep, tr["id"]),
            )
            if not await dup_cur.fetchone():
                await conn.execute(
                    "UPDATE truth_facts SET key = %s, entity_path = %s, updated_at = NOW() WHERE id::text = %s",
                    (new_ep, new_ep, tr["id"]),
                )
        # 2. C1 truth_history & pending_truth_reviews
        await conn.execute(
            "UPDATE truth_history SET fact_key = CASE WHEN fact_key = %s THEN %s ELSE %s || '/' || substr(fact_key, %s) END WHERE fact_key = %s OR starts_with(fact_key, %s)",
            (src, dst, dst, len(src_prefix) + 1, src, src_prefix),
        )
        await conn.execute(
            "UPDATE pending_truth_reviews SET target_key = CASE WHEN target_key = %s THEN %s ELSE %s || '/' || substr(target_key, %s) END WHERE target_key = %s OR starts_with(target_key, %s)",
            (src, dst, dst, len(src_prefix) + 1, src, src_prefix),
        )
        # 3. C2 documents
        await conn.execute(
            "UPDATE documents SET entity_path = CASE WHEN entity_path = %s THEN %s ELSE %s || '/' || substr(entity_path, %s) END WHERE entity_path = %s OR starts_with(entity_path, %s)",
            (src, dst, dst, len(src_prefix) + 1, src, src_prefix),
        )
        # 4. Working short_term_memories
        await conn.execute(
            "UPDATE short_term_memories SET entity_path = CASE WHEN entity_path = %s THEN %s ELSE %s || '/' || substr(entity_path, %s) END WHERE entity_path = %s OR starts_with(entity_path, %s)",
            (src, dst, dst, len(src_prefix) + 1, src, src_prefix),
        )
        # 5. Backlog items
        await conn.execute(
            "UPDATE backlog_items SET entity_path = CASE WHEN entity_path = %s THEN %s ELSE %s || '/' || substr(entity_path, %s) END, updated_at = NOW() WHERE entity_path = %s OR starts_with(entity_path, %s)",
            (src, dst, dst, len(src_prefix) + 1, src, src_prefix),
        )
        # 6. C3 xbrain_mem0 (may not exist on fresh DB)
        try:
            await conn.execute(
                f"""
                UPDATE {MEM0_COLLECTION_NAME}
                SET payload = payload || jsonb_build_object(
                    'entity_path',
                    CASE WHEN payload->>'entity_path' = %s THEN %s
                         ELSE %s || '/' || substr(payload->>'entity_path', %s) END
                )
                WHERE payload->>'entity_path' = %s OR starts_with(COALESCE(payload->>'entity_path', ''), %s)
                """,
                (src, dst, dst, len(src_prefix) + 1, src, src_prefix),
            )
        except Exception:
            pass
        # 7. Repoint existing aliases & write new alias
        if record_alias and src != "inbox" and dst != "inbox":
            await conn.execute("UPDATE entity_aliases SET canonical_path = %s WHERE canonical_path = %s", (dst, src))
            await conn.execute(
                "INSERT INTO entity_aliases (alias_path, canonical_path) VALUES (%s, %s) ON CONFLICT (alias_path) DO UPDATE SET canonical_path = EXCLUDED.canonical_path",
                (src, dst),
            )

    async def rename_subtree(self, source_path: str, target_path: str, *, record_alias: bool = True) -> dict[str, Any]:
        """Rename or merge an `entity_path` subtree into `target_path` in a single transaction."""
        src = normalize_entity_path(source_path)
        dst = normalize_entity_path(target_path)
        if src == "inbox":
            raise ValueError("Cannot rename 'inbox'")
        if src == dst:
            raise ValueError("source_path and target_path must differ")
        if dst.startswith(src + "/"):
            raise ValueError("target_path cannot be inside source_path")
        async with self.db.connection() as conn:
            async with conn.transaction():
                await self._rewrite_subtree_tx(conn, src, dst, record_alias=record_alias)
        return {"status": "renamed", "source_path": src, "target_path": dst, "record_alias": record_alias}

    async def delete_subtree(self, entity_path: str, *, mode: str = "dissolve") -> dict[str, Any]:
        """Dissolve a subtree back to `inbox` or permanently purge all items under it."""
        src = normalize_entity_path(entity_path)
        if src == "inbox":
            raise ValueError("Cannot delete 'inbox'")
        norm_mode = (mode or "dissolve").strip().lower()
        if norm_mode not in ("dissolve", "purge"):
            raise ValueError("mode must be 'dissolve' or 'purge'")

        src_prefix = f"{src}/"
        async with self.db.connection() as conn:
            async with conn.transaction():
                if norm_mode == "dissolve":
                    t_cur = await conn.execute(
                        "SELECT id::text AS id, kind, COALESCE(entity_path, key) AS ep FROM truth_facts WHERE COALESCE(entity_path, key) = %s OR starts_with(COALESCE(entity_path, key), %s)",
                        (src, src_prefix),
                    )
                    for tr in await t_cur.fetchall():
                        old_ep = str(tr["ep"])
                        leaf = old_ep.rsplit("/", 1)[-1]
                        candidate = "inbox"
                        dup_cur = await conn.execute(
                            "SELECT 1 FROM truth_facts WHERE kind = %s AND entity_path = %s AND id::text <> %s LIMIT 1",
                            (tr["kind"], candidate, tr["id"]),
                        )
                        if await dup_cur.fetchone():
                            candidate = f"inbox/{leaf}" if leaf != "inbox" else f"inbox/{str(tr['id'])[:8]}"
                            dup_cur2 = await conn.execute(
                                "SELECT 1 FROM truth_facts WHERE kind = %s AND entity_path = %s AND id::text <> %s LIMIT 1",
                                (tr["kind"], candidate, tr["id"]),
                            )
                            if await dup_cur2.fetchone():
                                candidate = f"inbox/{str(tr['id'])[:8]}"
                        await conn.execute(
                            "UPDATE truth_facts SET key = %s, entity_path = %s, updated_at = NOW() WHERE id::text = %s",
                            (candidate, candidate, tr["id"]),
                        )
                        await conn.execute(
                            "UPDATE truth_history SET fact_key = %s WHERE fact_key = %s",
                            (candidate, old_ep),
                        )
                        await conn.execute(
                            "UPDATE pending_truth_reviews SET target_key = %s WHERE target_key = %s",
                            (candidate, old_ep),
                        )
                    await conn.execute(
                        "UPDATE documents SET entity_path = 'inbox' WHERE entity_path = %s OR starts_with(entity_path, %s)",
                        (src, src_prefix),
                    )
                    await conn.execute(
                        "UPDATE short_term_memories SET entity_path = 'inbox' WHERE entity_path = %s OR starts_with(entity_path, %s)",
                        (src, src_prefix),
                    )
                    await conn.execute(
                        "UPDATE backlog_items SET entity_path = 'inbox', updated_at = NOW() WHERE entity_path = %s OR starts_with(entity_path, %s)",
                        (src, src_prefix),
                    )
                    try:
                        await conn.execute(
                            f"""
                            UPDATE {MEM0_COLLECTION_NAME}
                            SET payload = payload || jsonb_build_object('entity_path', 'inbox')
                            WHERE payload->>'entity_path' = %s OR starts_with(COALESCE(payload->>'entity_path', ''), %s)
                            """,
                            (src, src_prefix),
                        )
                    except Exception:
                        pass
                    await conn.execute(
                        "DELETE FROM entity_aliases WHERE canonical_path = %s OR alias_path = %s",
                        (src, src),
                    )
                    return {"status": "dissolved", "entity_path": src, "target_path": "inbox"}

                # mode == "purge"
                await conn.execute(
                    "DELETE FROM truth_facts WHERE COALESCE(entity_path, key) = %s OR starts_with(COALESCE(entity_path, key), %s)",
                    (src, src_prefix),
                )
                await conn.execute(
                    "DELETE FROM pending_truth_reviews WHERE target_key = %s OR starts_with(target_key, %s)",
                    (src, src_prefix),
                )
                await conn.execute(
                    "DELETE FROM documents WHERE entity_path = %s OR starts_with(entity_path, %s)",
                    (src, src_prefix),
                )
                await conn.execute(
                    "DELETE FROM short_term_memories WHERE entity_path = %s OR starts_with(entity_path, %s)",
                    (src, src_prefix),
                )
                await conn.execute(
                    "DELETE FROM backlog_items WHERE entity_path = %s OR starts_with(entity_path, %s)",
                    (src, src_prefix),
                )
                try:
                    await conn.execute(
                        f"DELETE FROM {MEM0_COLLECTION_NAME} WHERE payload->>'entity_path' = %s OR starts_with(COALESCE(payload->>'entity_path', ''), %s)",
                        (src, src_prefix),
                    )
                except Exception:
                    pass
                await conn.execute(
                    "DELETE FROM entity_aliases WHERE canonical_path = %s OR alias_path = %s",
                    (src, src),
                )
                return {"status": "purged", "entity_path": src}

    async def move_item(self, item_type: str, item_id: str, target_entity_path: str) -> dict[str, Any]:
        """Move a single item (`truth`, `document`, `memory`, `session`, `backlog`) to `target_entity_path`."""
        kind_type = (item_type or "").strip().lower()
        if kind_type not in ("truth", "document", "memory", "session", "backlog"):
            raise ValueError(f"Unsupported item_type: {item_type!r}")
        clean_id = (item_id or "").strip()
        if not clean_id:
            raise ValueError("item_id must not be empty")
        target_ep = await resolve_entity_path(self.db, target_entity_path)

        if kind_type == "truth":
            row = await self.db.fetchone(
                "SELECT id::text AS id, kind, COALESCE(entity_path, key) AS ep FROM truth_facts WHERE id::text = %s OR COALESCE(entity_path, key) = %s LIMIT 1",
                (clean_id, clean_id),
            )
            if not row:
                raise KeyError(f"Truth '{clean_id}' not found")
            dup = await self.db.fetchone(
                "SELECT 1 FROM truth_facts WHERE kind = %s AND entity_path = %s AND id::text <> %s LIMIT 1",
                (row["kind"], target_ep, row["id"]),
            )
            if dup:
                raise ValueError(f"A '{row['kind']}' truth already exists at '{target_ep}'")
            async with self.db.connection() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "UPDATE truth_facts SET key = %s, entity_path = %s, updated_at = NOW() WHERE id::text = %s",
                        (target_ep, target_ep, row["id"]),
                    )
                    await conn.execute(
                        "UPDATE truth_history SET fact_key = %s WHERE fact_key = %s",
                        (target_ep, row["ep"]),
                    )
        elif kind_type == "document":
            row = await self.db.fetchone(
                "UPDATE documents SET entity_path = %s, updated_at = NOW() WHERE id::text = %s RETURNING id::text AS id",
                (target_ep, clean_id),
            )
            if not row:
                raise KeyError(f"Document '{clean_id}' not found")
        elif kind_type == "session":
            row = await self.db.fetchone(
                "UPDATE short_term_memories SET entity_path = %s, updated_at = NOW() WHERE id::text = %s OR scope_key = %s RETURNING id::text AS id",
                (target_ep, clean_id, clean_id),
            )
            if not row:
                raise KeyError(f"Session '{clean_id}' not found")
        elif kind_type == "backlog":
            row = await self.db.fetchone(
                "UPDATE backlog_items SET entity_path = %s, updated_at = NOW() WHERE id::text = %s RETURNING id::text AS id",
                (target_ep, clean_id),
            )
            if not row:
                raise KeyError(f"Backlog item '{clean_id}' not found")
        else:  # memory
            row = await self.db.fetchone(
                f"""
                UPDATE {MEM0_COLLECTION_NAME}
                SET payload = payload || jsonb_build_object('entity_path', %s::text)
                WHERE id::text = %s
                RETURNING id::text AS id
                """,
                (target_ep, clean_id),
            )
            if not row:
                raise KeyError(f"Memory '{clean_id}' not found")

        return {"status": "moved", "item_type": kind_type, "item_id": clean_id, "entity_path": target_ep}

    async def plan_tidy(self, max_items: int = 100) -> dict[str, Any]:
        """Generate preview suggestions for scattered top-level roots and unclassified `inbox` items."""
        counts_map = await self._node_counts_map()
        root_totals: dict[str, int] = {}
        for ep, bucket in counts_map.items():
            root = ep.split("/", 1)[0]
            root_totals[root] = root_totals.get(root, 0) + sum(int(v or 0) for v in bucket.values())

        subtree_merges: list[dict[str, Any]] = []
        seen_sources: set[str] = set()
        sorted_roots = sorted(root_totals.keys(), key=lambda r: (root_totals[r], r))

        for r in sorted_roots:
            if not r or r == "inbox" or r in seen_sources:
                continue
            target: str | None = None
            reason = ""
            if "." in r:
                candidate = normalize_entity_path(r.replace(".", "/"), allow_empty=True)
                if candidate and "/" in candidate and candidate != r:
                    target = candidate
                    reason = "legacy_dot_path"
            if not target and r in _GENERIC_ROOT_TARGETS and _GENERIC_ROOT_TARGETS[r] != r:
                target = _GENERIC_ROOT_TARGETS[r]
                reason = "generic_topic_root"
            if not target and "-" in r:
                prefix, rest = r.split("-", 1)
                if prefix and rest and prefix in root_totals and root_totals[prefix] >= root_totals[r]:
                    target = normalize_entity_path(f"{prefix}/{rest}", allow_empty=True)
                    reason = "prefix_subnode"
            if not target:
                best_other: str | None = None
                best_sim = 0.0
                for other in root_totals:
                    if other == r or other == "inbox" or root_totals[other] < root_totals[r]:
                        continue
                    sim, _ = compute_node_similarity(r, other)
                    if sim >= 0.78 and sim > best_sim:
                        best_sim = sim
                        best_other = other
                if best_other:
                    target = best_other
                    reason = "similar_root"
            if target and target != r:
                seen_sources.add(r)
                subtree_merges.append({
                    "source_path": r,
                    "target_path": target,
                    "item_count": root_totals[r],
                    "reason": reason,
                })

        # Sort largest impact first for review clarity
        subtree_merges.sort(key=lambda x: (-x["item_count"], x["source_path"]))

        # Build dynamic matcher from remaining depth-1 roots + entity_aliases
        active_roots = sorted(
            [r for r in root_totals if r != "inbox" and r not in seen_sources and len(r) >= 3],
            key=len,
            reverse=True,
        )
        alias_map: dict[str, str] = {}
        try:
            for row in await self.list_aliases():
                al = str(row.get("alias_path") or "").strip().lower()
                ca = str(row.get("canonical_path") or "").strip().lower()
                if al and ca and ca != "inbox":
                    alias_map[al] = ca
        except Exception:
            pass

        def _match_inbox_target(tags: list[str], title: str, content: str) -> tuple[str | None, str]:
            norm_tags = [str(t).strip().lower() for t in (tags or []) if str(t).strip()]
            for t in norm_tags:
                if t in alias_map:
                    return alias_map[t], f"alias:{t}"
            for t in norm_tags:
                if t in active_roots:
                    return t, f"tag:{t}"
            text = f"{title} {content}".lower()
            words = set(re.findall(r"[a-z0-9][a-z0-9\-_]{2,}", text))
            for root in active_roots:
                if root in words:
                    return root, f"keyword:{root}"
            for hints, dest in _DOMAIN_HINT_KEYWORDS:
                if any(h in norm_tags or h in words for h in hints):
                    return dest, "domain_hint"
            return None, ""

        item_moves: list[dict[str, Any]] = []
        unmatched_inbox: list[dict[str, Any]] = []
        cap = max(1, min(int(max_items or 100), 300))

        inbox_queries: list[tuple[str, str]] = [
            ("document", "SELECT id::text AS id, title, source_path AS content, tags FROM documents WHERE COALESCE(NULLIF(entity_path, ''), 'inbox') = 'inbox' LIMIT %s"),
            ("backlog", "SELECT id::text AS id, title, summary AS content, '{}'::text[] AS tags FROM backlog_items WHERE status = 'deferred' AND COALESCE(NULLIF(entity_path, ''), 'inbox') = 'inbox' LIMIT %s"),
            ("session", "SELECT id::text AS id, title, summary AS content, tags FROM short_term_memories WHERE status = 'active' AND COALESCE(NULLIF(entity_path, ''), 'inbox') = 'inbox' LIMIT %s"),
        ]
        for itype, sql in inbox_queries:
            if len(item_moves) >= cap:
                break
            try:
                rows = await self.db.fetchall(sql, (cap - len(item_moves),))
                for row in rows or []:
                    tags_val = list(row.get("tags") or [])
                    title_val = str(row.get("title") or "")
                    content_val = str(row.get("content") or "")
                    tgt, why = _match_inbox_target(tags_val, title_val, content_val)
                    if tgt and tgt != "inbox":
                        item_moves.append({
                            "item_type": itype,
                            "item_id": str(row["id"]),
                            "title": title_val[:80],
                            "current_path": "inbox",
                            "target_path": tgt,
                            "reason": why,
                        })
                    elif len(unmatched_inbox) < 30:
                        unmatched_inbox.append({
                            "item_type": itype,
                            "item_id": str(row["id"]),
                            "title": title_val[:80],
                            "tags": tags_val[:6],
                            "snippet": f"{title_val} {content_val}".strip()[:160],
                        })
            except Exception:
                pass

        if len(item_moves) < cap:
            try:
                m_rows = await self.db.fetchall(
                    f"""
                    SELECT id::text AS id, payload->>'data' AS content, payload->'tags' AS tags
                    FROM {MEM0_COLLECTION_NAME}
                    WHERE COALESCE(payload->>'archived', 'false') <> 'true'
                      AND COALESCE(NULLIF(payload->>'entity_path', ''), 'inbox') = 'inbox'
                    LIMIT %s
                    """,
                    (cap - len(item_moves),),
                )
                for row in m_rows or []:
                    raw_tags = row.get("tags")
                    tag_list = list(raw_tags) if isinstance(raw_tags, list) else []
                    body = str(row.get("content") or "")
                    tgt, why = _match_inbox_target(tag_list, "", body)
                    if tgt and tgt != "inbox":
                        item_moves.append({
                            "item_type": "memory",
                            "item_id": str(row["id"]),
                            "title": body.replace("\n", " ")[:80],
                            "current_path": "inbox",
                            "target_path": tgt,
                            "reason": why,
                        })
                    elif len(unmatched_inbox) < 30:
                        unmatched_inbox.append({
                            "item_type": "memory",
                            "item_id": str(row["id"]),
                            "title": body.replace("\n", " ")[:80],
                            "tags": tag_list[:6],
                            "snippet": body.replace("\n", " ").strip()[:160],
                        })
            except Exception:
                pass

        if self.llm_router is not None and unmatched_inbox and active_roots:
            allowed_roots = set(active_roots) | {"dev", "home", "me", "work"}
            candidate_paths = sorted(p for p in counts_map.keys() if p != "inbox" and p.split("/", 1)[0] not in seen_sources)[:40]
            prompt_payload = json.dumps(
                {
                    "existing_paths": candidate_paths,
                    "items": [
                        {"id": it["item_id"], "type": it["item_type"], "tags": it["tags"], "text": it["snippet"]}
                        for it in unmatched_inbox
                    ],
                },
                ensure_ascii=False,
            )
            sys_prompt = (
                "You classify unclassified knowledge items from `inbox` into an existing `entity_path` subtree.\n"
                "Pick a target from `existing_paths` or a concise child path under one of the existing top-level roots "
                "(e.g. `dev/backend`, `home/network`). Skip items you are unsure about.\n"
                'Return strict JSON: {"moves": [{"id": "<item_id>", "target_path": "<entity_path>"}]}'
            )
            try:
                resp = await self.llm_router.chat_completions(
                    {
                        "messages": [
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": prompt_payload},
                        ],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.0,
                    },
                    task_type="bulk_ingest",
                )
                raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content", "")
                clean_raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw).strip(), flags=re.IGNORECASE)
                parsed = json.loads(clean_raw)
                by_id = {it["item_id"]: it for it in unmatched_inbox}
                for mv in parsed.get("moves") or []:
                    if not isinstance(mv, dict):
                        continue
                    iid = str(mv.get("id") or "").strip()
                    raw_tgt = str(mv.get("target_path") or "").strip()
                    if iid not in by_id or not raw_tgt:
                        continue
                    norm_tgt = normalize_entity_path(raw_tgt, allow_empty=True)
                    if not norm_tgt or norm_tgt == "inbox":
                        continue
                    if norm_tgt.split("/", 1)[0] not in allowed_roots:
                        continue
                    src_it = by_id[iid]
                    item_moves.append({
                        "item_type": src_it["item_type"],
                        "item_id": iid,
                        "title": src_it["title"],
                        "current_path": "inbox",
                        "target_path": norm_tgt,
                        "reason": "llm",
                    })
            except Exception:
                pass

        return {
            "subtree_merges": subtree_merges,
            "item_moves": item_moves,
            "total_actions": len(subtree_merges) + len(item_moves),
        }

    async def apply_tidy(
        self,
        subtree_merges: list[dict[str, Any]],
        item_moves: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Apply user-selected tidy subtree merges and inbox item moves."""
        renamed = 0
        moved = 0
        errors: list[str] = []

        for m in subtree_merges or []:
            src = str(m.get("source_path") or "").strip()
            dst = str(m.get("target_path") or "").strip()
            if not src or not dst:
                continue
            try:
                await self.rename_subtree(src, dst, record_alias=True)
                renamed += 1
            except (ValueError, KeyError) as exc:
                errors.append(f"rename {src} -> {dst}: {exc}")

        for mv in item_moves or []:
            itype = str(mv.get("item_type") or "").strip()
            iid = str(mv.get("item_id") or "").strip()
            tgt = str(mv.get("target_path") or "").strip()
            if not itype or not iid or not tgt:
                continue
            try:
                await self.move_item(itype, iid, tgt)
                moved += 1
            except (ValueError, KeyError) as exc:
                errors.append(f"move {itype}:{iid} -> {tgt}: {exc}")

        return {"renamed": renamed, "moved": moved, "errors": errors}
