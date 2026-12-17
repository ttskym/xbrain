from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from xbrain.policy import detect_git_remote, extract_git_host_and_slug

logger = logging.getLogger(__name__)

ENTITY_PATH_SOFT_MAX_DEPTH = 5
ENTITY_PATH_MAX_LEN = 200
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


def normalize_entity_path(raw: str | None, *, allow_empty: bool = False) -> str:
    """Normalize a `/`-separated lowercase `entity_path` (design §1.1).

    Dots inside segments (e.g. ``python3.12``, ``v0.3``, or legacy ``home.network``) are
    preserved intact; ``..`` traversal segments, whitespace, and control chars are rejected.
    Paths deeper than ``ENTITY_PATH_SOFT_MAX_DEPTH`` trigger a warning without rejection.
    """
    text = str(raw or "").strip().lower().replace("\\", "/")
    text = re.sub(r"/+", "/", text).strip("/")
    if not text:
        if allow_empty:
            return ""
        raise ValueError("entity_path must not be empty")
    if len(text) > ENTITY_PATH_MAX_LEN:
        raise ValueError(f"entity_path exceeds {ENTITY_PATH_MAX_LEN} chars")
    if any(ch.isspace() for ch in text) or _CONTROL_CHAR_RE.search(text):
        raise ValueError(f"Invalid whitespace or control character in entity_path: {raw!r}")
    parts = text.split("/")
    if any(not p or p in (".", "..") for p in parts):
        raise ValueError(f"Invalid segment in entity_path: {raw!r}")
    if len(parts) > ENTITY_PATH_SOFT_MAX_DEPTH:
        logger.warning("entity_path depth %d exceeds soft limit %d: %s", len(parts), ENTITY_PATH_SOFT_MAX_DEPTH, text)
    return "/".join(parts)


_IGNORED_REPO_NAMES = frozenset({"", "tmp", "private", "var", "users", "home", "root"})


def derive_repo_entity_path(cwd: str | None = None, git_remote: str | None = None) -> str:
    """Deterministically derive a root `entity_path` from `git_remote` or a `.git` root in `cwd`."""
    effective_remote = (git_remote or "").strip() or (detect_git_remote(cwd) if cwd else None)
    if effective_remote:
        _, slug = extract_git_host_and_slug(effective_remote)
        if slug:
            repo_name = slug.rstrip("/").rsplit("/", 1)[-1]
            if repo_name.endswith(".git"):
                repo_name = repo_name[:-4]
            clean = repo_name.strip().lower()
            if clean and clean not in _IGNORED_REPO_NAMES:
                try:
                    return normalize_entity_path(clean)
                except ValueError:
                    pass
    if cwd and isinstance(cwd, str):
        try:
            start = Path(cwd).expanduser()
            for ancestor in (start, *start.parents):
                if (ancestor / ".git").exists():
                    clean = ancestor.name.strip().lower()
                    if clean and clean not in _IGNORED_REPO_NAMES:
                        return normalize_entity_path(clean)
                    break
        except (OSError, ValueError):
            pass
    return ""


async def resolve_entity_path(db: Any, raw_path: str | None, *, allow_empty: bool = False) -> str:
    """Normalize `raw_path` and apply longest-prefix `entity_aliases` redirect if configured."""
    norm = normalize_entity_path(raw_path, allow_empty=allow_empty)
    if not norm or db is None:
        return norm
    try:
        row = await db.fetchone(
            """
            SELECT alias_path, canonical_path
            FROM entity_aliases
            WHERE alias_path = %s OR starts_with(%s, alias_path || '/')
            ORDER BY length(alias_path) DESC
            LIMIT 1
            """,
            (norm, norm),
        )
    except Exception:
        return norm
    if not row or not isinstance(row, dict):
        return norm
    alias_path = str(row.get("alias_path") or "").strip().lower()
    canonical_path = str(row.get("canonical_path") or "").strip().lower().strip("/")
    if not alias_path or not canonical_path:
        return norm
    if norm == alias_path:
        return canonical_path
    if norm.startswith(alias_path + "/"):
        rest = norm[len(alias_path) + 1 :]
        return f"{canonical_path}/{rest}" if rest else canonical_path
    return norm


async def list_aliases_for_path(db: Any, canonical_path: str) -> list[str]:
    """Return all alias paths pointing to `canonical_path`."""
    if db is None or not canonical_path:
        return []
    try:
        rows = await db.fetchall(
            "SELECT alias_path FROM entity_aliases WHERE canonical_path = %s ORDER BY alias_path ASC",
            (canonical_path,),
        )
        return [str(r["alias_path"]) for r in (rows or []) if isinstance(r, dict) and r.get("alias_path")]
    except Exception:
        return []
