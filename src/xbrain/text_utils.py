from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

import jieba

_TECH_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{1,}")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{16,}"),
    re.compile(r"(https?://[^/\s:@]+:)([^@\s]+)(@)"),
)


def scrub_secrets(text: str) -> str:
    """Redact common API tokens, Bearer secrets, and embedded URL credentials."""
    if not text:
        return text
    cleaned = text
    cleaned = _SECRET_PATTERNS[0].sub("[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[1].sub("[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[2].sub("[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[3].sub(r"\1[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[4].sub(r"\1[REDACTED]\3", cleaned)
    return cleaned


def tokenize_for_fts(text: str) -> str:
    """Tokenize mixed Chinese/English technical text for PostgreSQL FTS."""
    if not text.strip():
        return ""
    tech_tokens = _TECH_TOKEN_RE.findall(text)
    cut_tokens = [tok.strip() for tok in jieba.cut_for_search(text) if tok.strip()]
    seen: set[str] = set()
    merged: list[str] = []
    for tok in tech_tokens + cut_tokens:
        if tok not in seen:
            seen.add(tok)
            merged.append(tok)
    return " ".join(merged)


def chunk_markdown(
    title: str,
    text: str,
    max_chars: int = 700,
    overlap: int = 80,
) -> list[dict[str, Any]]:
    """Split markdown into heading-prefixed chunks with line-boundary preference and overlap."""
    lines = text.splitlines()
    stack: list[tuple[int, str]] = []
    sections: list[tuple[str, str]] = []
    buf: list[str] = []

    def current_path() -> str:
        parts = [title] + [h for _, h in stack]
        return " > ".join(p for p in parts if p)

    for line in lines:
        m = _HEADING_RE.match(line.strip())
        if m:
            if buf:
                body = "\n".join(buf).strip()
                if body:
                    sections.append((current_path(), body))
                buf = []
            level = len(m.group(1))
            heading = m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
        else:
            buf.append(line)

    if buf:
        body = "\n".join(buf).strip()
        if body:
            sections.append((current_path(), body))

    if not sections and text.strip():
        sections.append((title, text.strip()))

    chunks: list[dict[str, Any]] = []
    idx = 0
    for heading_path, body in sections:
        prefix = f"[{heading_path}]\n" if heading_path else ""
        budget = max(120, max_chars - len(prefix))
        start = 0
        while start < len(body):
            end = min(len(body), start + budget)
            if end < len(body):
                nl = body.rfind("\n", start + budget // 2, end)
                if nl != -1:
                    end = nl + 1
            piece = body[start:end].strip()
            if piece:
                chunks.append(
                    {
                        "chunk_index": idx,
                        "heading_path": heading_path,
                        "content": f"{prefix}{piece}",
                    }
                )
                idx += 1
            if end >= len(body):
                break
            start = max(start + 1, end - overlap)
    return chunks


def rrf_fuse(
    ranked_lists: list[list[dict[str, Any]]],
    id_key: str = "id",
    k: int = 60,
) -> list[dict[str, Any]]:
    """Fuse multiple ranked result lists using Reciprocal Rank Fusion."""
    scores: dict[Any, float] = defaultdict(float)
    items_by_id: dict[Any, dict[str, Any]] = {}
    for ranked in ranked_lists:
        for rank, item in enumerate(ranked, start=1):
            item_id = item[id_key]
            scores[item_id] += 1.0 / (k + rank)
            if item_id not in items_by_id:
                items_by_id[item_id] = dict(item)
    ordered = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    result: list[dict[str, Any]] = []
    for item_id, rrf_score in ordered:
        entry = items_by_id[item_id]
        entry["rrf_score"] = rrf_score
        result.append(entry)
    return result
