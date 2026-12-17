from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

from xbrain.entity_path import derive_repo_entity_path, normalize_entity_path, resolve_entity_path
from xbrain.mem_service import AddFactsResult
from xbrain.policy import classify_artifact, detect_git_remote
from xbrain.text_utils import scrub_secrets

logger = logging.getLogger(__name__)


class RouterTransientError(RuntimeError):
    """Router produced no usable routing decision (provider down, bad JSON, legacy-shaped output).

    Raised instead of silently falling back to the old whole-conversation extraction: the HTTP
    layer maps it to 503 so the scanner keeps its watermark and retries next round.
    """

_CHANNEL_KEYS = (
    "episodic_facts",
    "state_change_candidates",
    "active_work_context",
    "approved_artifacts",
)
_USER_HOME_PREFIX_RE = re.compile(r"^/(?:Users|home)/[^/]+(?:/(.*))?$")
_L0_IDLE_THRESHOLD_MINUTES = 30

_ORCHESTRATOR_SYSTEM_PROMPT = """You are the background 4-channel cognitive router for xBrain.
Given an incremental conversation, existing entity_path skeleton, and optional candidate Markdown artifacts touched during the session, classify and route knowledge into 4 distinct channels in ONE strict JSON object:

1. `episodic_facts`: list of `{"fact": "...", "entity_path": "..."}` objects for durable, standalone technical takeaways (troubleshooting root causes, non-obvious architecture learnings, `kind = cases` by default).
   - Reuse an existing path from `existing_entity_paths` (or anchor under established top-level roots: `home`, `xbrain`, `me`, `dev`, `work`, or an existing project root) whenever the topic matches.
   - NEVER invent a new top-level `entity_path` from generic topic/tool/adjective tags (e.g. `debugging`, `ui-refactor`, `smb`, `backend`, `security`, `workflow`, `backup`); place cross-project technical learnings under `dev/<topic>` (e.g. `dev/macos`, `dev/toolchain`, `dev/security`), or use `inbox` when unsure.
   - NEVER put static configuration/device/network baselines or subjective user preferences here (those belong to `state_change_candidates` only — no double-write), and never single-host details (local paths, env vars, CLI/IDE switches, repo-internal settings).
   - Exclude temporary progress chatter and full document outlines.
2. `state_change_candidates`: list of `{"fact": "...", "evidence": "...", "kind": "entities"|"preferences"|"profile", "entity_path": "..."}` objects for:
   - `kind = "entities"`: concrete, ALREADY APPLIED objective baseline/configuration facts (IP, port, domain, model/route, path, hardware/device, version) that may supersede existing authoritative truths.
   - `kind = "preferences"`: the user's explicit subjective preferences, communication habits, or workflow conventions (e.g. "讲架构一次只讲一个点").
   - `kind = "profile"`: core user/family identity facts (`me/identity`, `me/goals`, `family/members`).
   - Admission: only facts useful from OTHER devices/agents that stay true for months. NEVER propose single-host config (local env vars, CLI/IDE switches, repo-internal settings), plans ("打算/准备"), suggestions, guesses or troubleshooting steps — those go to `active_work_context.next_actions` or nowhere.
   - `evidence` (<= 120 chars, verbatim): the user's own affirmative statement (physical world / unreachable systems / user preferences count as applied when the USER states them) OR the execution confirmation for AI-operated changes (file edited, command run, verification passed). Leave it empty when unsure.
3. `active_work_context`: L0 working context snapshot ONLY for **interrupted/suspended multi-step work needing cross-device or cross-agent handoff** (NOT normal continuous progress).
   - `interrupted`: boolean — set `true` ONLY when the conversation hits an explicit blocker/error/quota/environment interruption, awaits an external dependency, or the user explicitly requests a pause/handoff ("先到这/明天继续/切 Claude/换电脑").
   - `should_update`: boolean — set `true` ONLY when:
     (a) closing an existing `active_l0` (`status == "completed"`), OR
     (b) `interrupted == true`, OR
     (c) `session_idle_minutes >= 30` and a multi-step task stopped mid-way with concrete remaining `next_actions`.
     Otherwise (normal active chat still progressing smoothly, or one-off tasks), set `should_update: false`. Plans ("打算/准备/明天把端口改成 X") go to `next_actions` when paused, never to `state_change_candidates`.
   - `summary`: concise factual snapshot of the current goal, progress, and rejected pitfalls — NEVER include meta-reasoning, prompt rule quotes, or `scope_key` selection commentary.
   - `title`: concise title matching this conversation's topic
   - `scope_key`: concise `/`-separated or dot/hyphen identifier (e.g. "xbrain/macos-evolution"). First decide whether this conversation actually continues one of the `active_l0` topics: if YES, copy that exact key verbatim (NEVER append subtopics/suffixes); if NO (unrelated topic), invent a new key matching this conversation's topic — NEVER reuse an unrelated `active_l0` key or title.
   - `status`: "active" or "completed". Set `"completed"` once the core implementation, deployment, or fix is finished — do NOT keep `"active"` merely for passive waiting ("wait for tomorrow's cron", "monitor later") or optional follow-ups.
   - `anchors`: verbatim repo-relative paths, commands, or constraints (NEVER absolute host paths)
   - `next_actions`: concrete next steps
   - `close_scopes`: optional list of existing `active_l0` `scope_key`s that are now completed or superseded by this turn (e.g. an older `doc.*` twin when work moved to a project key).
4. `approved_artifacts`: subset of `artifact_candidates` (each shown as rel_path + title + heading outline) worth keeping in the long-form Document Store for OTHER devices. Each item: `{"rel_path": "...", "doc_kind": "doc"|"spec"|"roadmap"|"runbook", "title": "..."}`. Ordinary project-internal docs that any agent can read from the repo (README, module notes, implementation plans) MUST be rejected; approve only cross-device architecture designs, roadmaps and deep research.

`worth_saving` rule: it MUST be true as soon as ANY channel has output (non-empty `episodic_facts`, non-empty `state_change_candidates`, `active_work_context.should_update == true`, non-empty `active_work_context.close_scopes`, or non-empty `approved_artifacts`). Set it to false ONLY when all four channels are empty — pure chit-chat, a one-off question, or a bare acknowledgement.

Return ONLY a valid JSON object:
{
  "worth_saving": true/false,
  "tags": ["2-5 lowercase tags"],
  "visibility": "private"|"family",
  "reason": "concise reason in conversation language",
  "episodic_facts": [{"fact": "...", "entity_path": "..."}],
  "state_change_candidates": [{"fact": "...", "evidence": "...", "kind": "entities", "entity_path": "..."}],
  "active_work_context": {
    "should_update": false,
    "interrupted": false,
    "summary": "",
    "title": "",
    "scope_key": "",
    "status": "active",
    "anchors": [],
    "next_actions": [],
    "close_scopes": []
  },
  "approved_artifacts": []
}"""


def _strip_json_fences(content: str) -> str:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    return cleaned


def _dedupe_str_list(items: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if not isinstance(items, (list, tuple, set)):
        return out
    for raw in items:
        s = str(raw or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


@dataclass(slots=True)
class ExplicitWrites:
    """Fine-grained ledger of KB targets explicitly written during a session batch."""

    truth_keys: list[str] = field(default_factory=list)
    doc_paths: list[str] = field(default_factory=list)
    short_term_scopes: list[str] = field(default_factory=list)
    memory_count: int = 0

    @property
    def has_any(self) -> bool:
        return bool(self.truth_keys or self.doc_paths or self.short_term_scopes or self.memory_count > 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "truth_keys": list(self.truth_keys),
            "doc_paths": list(self.doc_paths),
            "short_term_scopes": list(self.short_term_scopes),
            "memory_count": int(self.memory_count),
        }


def normalize_explicit_writes(raw: Any) -> ExplicitWrites:
    """Normalize an incoming `explicit_writes` dict into an `ExplicitWrites` dataclass."""
    if isinstance(raw, ExplicitWrites):
        return raw
    if not isinstance(raw, dict):
        return ExplicitWrites()
    return ExplicitWrites(
        truth_keys=_dedupe_str_list(raw.get("truth_keys")),
        doc_paths=_dedupe_str_list(raw.get("doc_paths")),
        short_term_scopes=_dedupe_str_list(raw.get("short_term_scopes")),
        memory_count=max(0, int(raw.get("memory_count") or 0)),
    )


def sanitize_scope_key(raw: str, fallback: str = "session.active") -> str:
    """Sanitize a candidate L0 scope key to satisfy `validate_scope_key` rules (lowercase ``[a-z0-9._/-]``)."""
    cleaned = re.sub(r"[\s\\]+", ".", (raw or "").strip().lower())
    cleaned = re.sub(r"[^a-z0-9._/-]+", "-", cleaned)
    cleaned = re.sub(r"/{2,}", "/", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    cleaned = re.sub(r"[.-]*\.[.-]*", ".", cleaned)
    cleaned = re.sub(r"\.{2,}", ".", cleaned).strip("./-")
    if not cleaned:
        return fallback
    return cleaned[:200]


def _item_matches_session(item: dict[str, Any], session_id: str) -> bool:
    if not session_id:
        return False
    if str(item.get("source_session") or "").strip() == session_id:
        return True
    for ref in item.get("source_refs") or []:
        if isinstance(ref, dict) and str(ref.get("session_id") or "").strip() == session_id:
            return True
    return False


def _is_scope_prefix_or_ext(a: str, b: str) -> bool:
    return (
        a.startswith(b + ".")
        or a.startswith(b + "-")
        or b.startswith(a + ".")
        or b.startswith(a + "-")
    )


def _match_sanitized_active_scope(
    candidate: str,
    active_items: list[dict[str, Any]],
) -> str | None:
    """Match a candidate `scope_key` against active items, including legacy keys altered by `sanitize_scope_key`."""
    active_keys = [
        str(item.get("scope_key") or "").strip()
        for item in (active_items or [])
        if str(item.get("scope_key") or "").strip()
    ]
    if candidate in active_keys:
        return candidate
    for existing in active_keys:
        if sanitize_scope_key(existing, fallback="") == candidate:
            return existing
    return None


def resolve_canonical_l0_scope(
    scope_key: str,
    active_items: list[dict[str, Any]],
    *,
    session_id: str = "",
    mounted_doc_scopes: dict[str, str] | None = None,
    anchors: list[str] | None = None,
) -> str:
    """Resolve an L0 `scope_key` against active items to prevent same-session splitting or nested twins."""
    active_keys = [str(item.get("scope_key") or "").strip() for item in (active_items or []) if str(item.get("scope_key") or "").strip()]
    matched_existing = _match_sanitized_active_scope(scope_key, active_items)
    if matched_existing:
        return matched_existing

    if mounted_doc_scopes:
        raw_anchor_text = " ".join(str(a) for a in (anchors or []))
        for doc_rp, mounted_scope in mounted_doc_scopes.items():
            if doc_rp in raw_anchor_text:
                return mounted_scope

    if session_id:
        session_items = [
            str(item.get("scope_key") or "").strip()
            for item in (active_items or [])
            if str(item.get("scope_key") or "").strip() and _item_matches_session(item, session_id)
        ]
        # Prefer exact prefix/extension match within the same session
        for existing in session_items:
            if _is_scope_prefix_or_ext(scope_key, existing):
                return existing
        # Fallback: same top-level domain segment within the same session
        cand_root = scope_key.split(".", 1)[0]
        for existing in session_items:
            if existing.split(".", 1)[0] == cand_root:
                return existing

    # Cross-session strict sub-extension guard: reuse longest existing parent key
    parent_matches = [
        existing
        for existing in active_keys
        if scope_key.startswith(existing + ".") or scope_key.startswith(existing + "-")
    ]
    if parent_matches:
        return max(parent_matches, key=len)

    return scope_key


_HEAD_KEEP_CHARS = 400
_TAIL_KEEP_CHARS = 600
_LONG_MESSAGE_THRESHOLD = 1000


_OUTLINE_HEADING_RE = re.compile(r"^\s{0,3}#{2,4}\s+(.+?)\s*$")


def doc_outline_summary(cand: dict[str, Any]) -> dict[str, Any] | None:
    """`rel_path + title + H2/H3 outline` for a gray-zone document (spec §3.4), never its body."""
    rp = str(cand.get("rel_path") or "").strip().lstrip("./")
    if not rp:
        return None
    headings: list[str] = []
    for line in str(cand.get("content") or "").splitlines():
        m = _OUTLINE_HEADING_RE.match(line)
        if m:
            h = re.sub(r"[`*_]", "", m.group(1)).strip()
            if h and h not in headings:
                headings.append(h)
    outline = "; ".join(headings)[:_DOC_OUTLINE_MAX_CHARS]
    return {"rel_path": rp, "title": scrub_secrets(str(cand.get("title") or ""))[:120], "outline": scrub_secrets(outline)}


def tail_first_excerpt(
    messages: list[dict[str, str]],
    *,
    budget_chars: int,
    head_keep: int = _HEAD_KEEP_CHARS,
    tail_keep: int = _TAIL_KEEP_CHARS,
    long_threshold: int = _LONG_MESSAGE_THRESHOLD,
) -> list[str]:
    """Build the router's conversation excerpt tail-first (spec §3.1).

    The newest turns are kept whole; the oldest ones are dropped behind a ``[…前 N 条略…]``
    placeholder, and the kept suffix keeps its chronological order. The first user turn
    only gets a special ``head`` line when it falls inside the dropped region (it carries the
    task statement); a user turn that sits inside the kept suffix — e.g. the only user
    message of a later batch, at the very end — stays exactly where it is, uncut.
    A single very long message keeps head + tail with ``[truncated]``.
    """
    if not messages:
        return []
    first_user_idx = next((i for i, m in enumerate(messages) if m.get("role") == "user"), -1)
    prepared: list[str] = []
    for m in messages:
        role = str(m.get("role") or "user")
        content = str(m.get("content") or "")
        if len(content) > long_threshold:
            content = f"{content[:head_keep]} …[truncated]… {content[-tail_keep:]}"
        prepared.append(f"{role}: {content}")

    remaining = max(0, budget_chars)
    cutoff = len(prepared)  # prepared[cutoff:] is the kept suffix
    for idx in range(len(prepared) - 1, -1, -1):
        if len(prepared[idx]) > remaining:
            break
        remaining -= len(prepared[idx])
        cutoff = idx

    head: list[str] = []
    if cutoff > 0 and 0 <= first_user_idx < cutoff:
        head.append(f"user: {str(messages[first_user_idx].get('content') or '')[:head_keep]}")
        if cutoff - 1 > 0:
            head.append(f"[…前 {cutoff - 1} 条略…]")
    elif cutoff > 0:
        head.append(f"[…前 {cutoff} 条略…]")
    return head + prepared[cutoff:]


def compute_fail_key(source_host: str, agent_type: str, session_id: str, messages: list[dict[str, str]]) -> str:
    """Identify "the same batch" across retries from the *raw* first message, before any slicing."""
    first = str((messages[0].get("content") if messages else "") or "")[:200]
    h = hashlib.sha256()
    h.update(f"{source_host}|{agent_type}|{session_id}|".encode("utf-8"))
    h.update(hashlib.sha256(first.encode("utf-8")).hexdigest().encode("ascii"))
    return h.hexdigest()


_ROUTE_CAPS = {
    "episodic_facts": 5,
    "state_change_candidates": 3,
    "anchors": 8,
    "next_actions": 5,
}
_ANCHOR_MAX_CHARS = 200
_EVIDENCE_MAX_CHARS = 120
_DOC_OUTLINE_MAX_CHARS = 50
_NEXT_ACTION_MAX_CHARS = 160
_TITLE_MAX_CHARS = 120


def _cap_list(items: Any, limit: int, item_max: int, field: str, warn: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in items if isinstance(items, list) else []:
        text = str(raw or "").strip()
        if not text or text in cleaned:
            continue
        if len(text) > item_max:
            text = text[:item_max]
            warn.append(f"{field} item truncated to {item_max} chars")
        cleaned.append(text)
    if len(cleaned) > limit:
        warn.append(f"{field} capped from {len(cleaned)} to {limit}")
        cleaned = cleaned[:limit]
    return cleaned


def sanitize_route_fields(parsed: dict[str, Any]) -> dict[str, Any]:
    """Per-field validation (spec §3.3 + §2.4): trim or empty a bad field, never fail the batch."""
    warn: list[str] = []
    out: dict[str, Any] = {}
    out["worth_saving"] = bool(parsed.get("worth_saving", True))
    out["tags"] = [str(t).strip().lower() for t in (parsed.get("tags") or []) if str(t).strip()][:5] if isinstance(parsed.get("tags"), list) else []
    vis = str(parsed.get("visibility") or "private").strip().lower()
    out["visibility"] = vis if vis in ("private", "family") else "private"
    out["reason"] = str(parsed.get("reason") or "")
    raw_facts = parsed.get("episodic_facts")
    facts_out: list[dict[str, str]] = []
    seen_facts: set[str] = set()
    for item in raw_facts if isinstance(raw_facts, list) else []:
        if isinstance(item, dict):
            ftext = str(item.get("fact") or item.get("content") or "").strip()
            raw_ep = str(item.get("entity_path") or "").strip()
        else:
            ftext = str(item or "").strip()
            raw_ep = ""
        if not ftext:
            continue
        if len(ftext) > 2000:
            ftext = ftext[:2000]
            warn.append("episodic_facts item truncated to 2000 chars")
        if ftext in seen_facts:
            continue
        seen_facts.add(ftext)
        try:
            norm_ep = normalize_entity_path(raw_ep, allow_empty=True)
        except ValueError:
            norm_ep = ""
        facts_out.append({"fact": ftext, "entity_path": norm_ep})
    if len(facts_out) > _ROUTE_CAPS["episodic_facts"]:
        warn.append(f"episodic_facts capped from {len(facts_out)} to {_ROUTE_CAPS['episodic_facts']}")
        facts_out = facts_out[: _ROUTE_CAPS["episodic_facts"]]
    out["episodic_facts"] = facts_out

    raw_changes = parsed.get("state_change_candidates")
    changes: list[dict[str, str]] = []
    for item in raw_changes if isinstance(raw_changes, list) else []:
        if isinstance(item, dict):
            fact = str(item.get("fact") or "").strip()
            evidence = str(item.get("evidence") or "").strip()[:_EVIDENCE_MAX_CHARS]
            raw_kind = str(item.get("kind") or "entities").strip().lower()
            cand_kind = raw_kind if raw_kind in ("profile", "entities", "preferences") else "entities"
            raw_ep = str(item.get("entity_path") or "").strip()
        else:
            fact, evidence, cand_kind, raw_ep = str(item or "").strip(), "", "entities", ""
        if fact and fact not in [c["fact"] for c in changes]:
            cand_entry: dict[str, str] = {"fact": fact, "evidence": evidence}
            if cand_kind != "entities":
                cand_entry["kind"] = cand_kind
            try:
                norm_ep = normalize_entity_path(raw_ep, allow_empty=True)
            except ValueError:
                norm_ep = ""
            if norm_ep:
                cand_entry["entity_path"] = norm_ep
            changes.append(cand_entry)
    if len(changes) > _ROUTE_CAPS["state_change_candidates"]:
        warn.append(f"state_change_candidates capped from {len(changes)} to {_ROUTE_CAPS['state_change_candidates']}")
        changes = changes[: _ROUTE_CAPS["state_change_candidates"]]
    out["state_change_candidates"] = changes

    l0_raw = parsed.get("active_work_context")
    if isinstance(l0_raw, dict):
        raw_close = l0_raw.get("close_scopes")
        close_scopes: list[str] = []
        if isinstance(raw_close, list):
            for raw_cs in raw_close:
                cs = sanitize_scope_key(str(raw_cs or ""), fallback="")
                if cs and cs not in close_scopes:
                    close_scopes.append(cs)
        close_scopes = close_scopes[:5]
        should_update = bool(l0_raw.get("should_update"))
        if should_update or close_scopes:
            title = str(l0_raw.get("title") or "").strip()
            if len(title) > _TITLE_MAX_CHARS:
                title = title[:_TITLE_MAX_CHARS]
                warn.append("active_work_context.title truncated")
            out["active_work_context"] = {
                "should_update": should_update,
                "interrupted": bool(l0_raw.get("interrupted")),
                "scope_key": sanitize_scope_key(str(l0_raw.get("scope_key") or ""), fallback="") if should_update else "",
                "status": "completed" if str(l0_raw.get("status") or "").strip().lower() == "completed" else "active",
                "title": title if should_update else "",
                "summary": str(l0_raw.get("summary") or "").strip()[:4000] if should_update else "",
                "anchors": _cap_list(l0_raw.get("anchors"), _ROUTE_CAPS["anchors"], _ANCHOR_MAX_CHARS, "active_work_context.anchors", warn) if should_update else [],
                "next_actions": _cap_list(l0_raw.get("next_actions"), _ROUTE_CAPS["next_actions"], _NEXT_ACTION_MAX_CHARS, "active_work_context.next_actions", warn) if should_update else [],
                "close_scopes": close_scopes,
            }
        else:
            out["active_work_context"] = {}
    else:
        out["active_work_context"] = {}

    artifacts: list[dict[str, Any]] = []
    for a in parsed.get("approved_artifacts") or []:
        if not isinstance(a, dict) or not str(a.get("rel_path") or "").strip():
            continue
        kind = str(a.get("doc_kind") or "doc").strip().lower()
        artifacts.append({"rel_path": str(a["rel_path"]).strip(), "doc_kind": kind if kind in ("doc", "spec", "roadmap", "runbook") else "doc", "title": str(a.get("title") or "")[:200]})
    out["approved_artifacts"] = artifacts[:8]
    if warn:
        logger.warning("Router field validation: %s", "; ".join(warn))
    return out


def sanitize_anchor_text(raw: str, cwd: str | None = None) -> str:
    """Strip host-specific `cwd` or `/Users/<user>/` prefixes from L0 anchors."""
    text = scrub_secrets(str(raw or "").strip()).strip()
    if not text:
        return ""
    if cwd:
        norm_cwd = cwd.rstrip("/")
        if norm_cwd:
            if text == norm_cwd:
                return "."
            if text.startswith(norm_cwd + "/"):
                return text[len(norm_cwd) + 1 :]
    m = _USER_HOME_PREFIX_RE.match(text)
    if m:
        rest = m.group(1) or ""
        return f"~/{rest}" if rest else "~"
    return text


def derive_doc_scope_key(source_path: str) -> str:
    """Derive a deterministic `doc.<slug>` L0 scope key from a repo-relative `source_path`."""
    stem = re.sub(r"\.[^.]+$", "", (source_path or "").strip().lower())
    slug = re.sub(r"[^a-z0-9._-]+", "-", stem.replace("/", ".")).strip(".-")
    if not slug:
        slug = "document"
    return sanitize_scope_key(f"doc.{slug}", fallback="doc.document")


_PHASE_HEADING_RE = re.compile(r"^\s{0,3}#{2,4}\s+(.+?)\s*$")
_UNCHECKED_TASK_RE = re.compile(r"^\s*[-*]\s+\[\s\]\s+(.+?)\s*$")
_PENDING_KEYWORDS = (
    "phase",
    "stage",
    "task",
    "next",
    "todo",
    "待",
    "计划",
    "阶段",
    "下一步",
    "实施",
    "分步",
    "roadmap",
    "milestone",
)


_COMPLETED_MARKERS = ("completed", "archived", "deprecated", "已完成", "已归档", "已废弃", "✅")


def extract_doc_work_outline(title: str, content: str, source_path: str) -> dict[str, Any] | None:
    """Extract actionable summary & next_actions from a `roadmap`/`spec` document, or return None if none."""
    lines = (content or "").splitlines()
    unchecked: list[str] = []
    phase_headings: list[str] = []
    for line in lines:
        m_task = _UNCHECKED_TASK_RE.match(line)
        if m_task:
            item = m_task.group(1).strip()
            if item and item not in unchecked:
                unchecked.append(item[:160])
            continue
        m_head = _PHASE_HEADING_RE.match(line)
        if m_head:
            heading = re.sub(r"[`*_]", "", m_head.group(1)).strip()
            low_h = heading.lower()
            if (
                any(kw in low_h for kw in _PENDING_KEYWORDS)
                and not any(done in low_h for done in _COMPLETED_MARKERS)
                and heading not in phase_headings
            ):
                phase_headings.append(heading[:120])

    next_actions = (unchecked or phase_headings)[:5]
    if not next_actions:
        return None

    clean_title = (title or source_path).strip()[:120]
    summary = f"Active {clean_title} ({source_path}) with {len(next_actions)} tracked phase/action items."
    return {
        "title": clean_title,
        "summary": summary,
        "anchors": [source_path],
        "next_actions": next_actions,
    }


class CognitiveOrchestrator:
    """Single-pass 4-channel cognitive router and lifecycle orchestrator."""

    def __init__(
        self,
        mem_service: Any,
        short_term_service: Any | None = None,
        doc_service: Any | None = None,
        settings: Any | None = None,
        llm_router: Any | None = None,
    ) -> None:
        self.mem_service = mem_service
        self.short_term_service = short_term_service
        self.doc_service = doc_service
        self.settings = settings or getattr(mem_service, "settings", None)
        self.llm_router = llm_router if llm_router is not None else getattr(mem_service, "llm_router", None)
        self._daily_date = ""
        self._daily_calls = 0
        self._quota_skipped_calls = 0
        self._channel_hits: dict[str, int] = {
            "memories": 0,
            "truth_candidates": 0,
            "short_term_updates": 0,
            "l0_close_missed": 0,
            "ingested_docs": 0,
            "skipped_triage": 0,
        }

    def _daily_max_calls(self) -> int:
        raw_max = getattr(self.settings, "orchestrator_daily_max_calls", 120)
        return raw_max if isinstance(raw_max, int) and not isinstance(raw_max, bool) else 120

    def get_metrics(self) -> dict[str, Any]:
        """Return runtime quota usage and per-channel hit counters."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        daily_calls = self._daily_calls if self._daily_date == today else 0
        return {
            "daily_date": today,
            "daily_calls": daily_calls,
            "daily_max_calls": self._daily_max_calls(),
            "quota_skipped_calls": self._quota_skipped_calls,
            "channel_hits": dict(self._channel_hits),
        }

    def _check_and_consume_quota(self) -> bool:
        max_calls = self._daily_max_calls()
        if max_calls <= 0:
            return True
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._daily_date != today:
            self._daily_date = today
            self._daily_calls = 0
        if self._daily_calls >= max_calls:
            return False
        self._daily_calls += 1
        return True

    async def _load_entity_path_skeleton(self, limit: int = 30) -> list[str]:
        """Load top frequent `entity_path` prefixes (~150 tokens) to guide router node reuse."""
        db = getattr(self.mem_service, "db", None)
        if db is None:
            return []
        try:
            rows = await db.fetchall(
                """
                SELECT entity_path, COUNT(*) AS cnt
                FROM (
                    SELECT entity_path FROM truth_facts WHERE entity_path <> ''
                    UNION ALL
                    SELECT entity_path FROM documents WHERE entity_path <> ''
                    UNION ALL
                    SELECT entity_path FROM short_term_memories WHERE status = 'active' AND entity_path <> ''
                ) t
                GROUP BY entity_path
                ORDER BY cnt DESC, entity_path ASC
                LIMIT %s
                """,
                (int(limit),),
            )
            return [str(r["entity_path"]) for r in (rows or []) if isinstance(r, dict) and r.get("entity_path")]
        except Exception:
            return []

    async def route_session_increment(
        self,
        messages: list[dict[str, str]],
        agent_type: str,
        cwd: str | None = None,
        explicit_writes: ExplicitWrites | None = None,
        already_wrote_kb: bool = False,
        git_remote: str | None = None,
        policy_tags: list[str] | None = None,
        artifact_candidates: list[dict[str, Any]] | None = None,
        extra_active_l0: list[str] | None = None,
        session_id: str = "",
        active_l0_items: list[dict[str, Any]] | None = None,
        is_final_batch: bool = True,
        idle_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Run single-pass structured 4-channel routing via `bulk_ingest` or fall back cleanly."""
        if self.llm_router is None:
            # Misconfiguration must surface (503 + alert in B-R2), never silently skip a batch.
            raise RouterTransientError("router_not_configured")

        if not self._check_and_consume_quota():
            self._quota_skipped_calls += 1
            return {
                "worth_saving": False,
                "tags": [],
                "visibility": "private",
                "reason": "daily_quota_exceeded",
                "_mode": "quota_skip",
            }

        # §3.1: tail-first excerpt under a character budget (no more messages[:16] / [:800]).
        budget = int(getattr(self.settings, "orchestrator_input_budget_chars", 12000) or 12000)
        excerpt_lines = tail_first_excerpt(messages, budget_chars=budget)
        # §3.2: hand the model the active L0 list so it reuses scope keys instead of inventing new ones.
        l0_items = active_l0_items
        if l0_items is None and self.short_term_service is not None:
            try:
                l0_items = await self.short_term_service.get(include_inactive=False, limit=10)
            except Exception as exc:  # never block routing on the L0 listing
                logger.debug("active L0 listing unavailable: %s", exc)
                l0_items = []
        active_l0_lines: list[str] = []
        seen_l0_keys: set[str] = set()
        for item in l0_items or []:
            skey = str(item.get("scope_key") or "").strip()
            if not skey or skey in seen_l0_keys:
                continue
            seen_l0_keys.add(skey)
            same_sess = " [same session]" if _item_matches_session(item, session_id) else ""
            active_l0_lines.append(f"{skey} | {str(item.get('title') or '')[:80]}{same_sess}")
        for scope in extra_active_l0 or []:
            if scope and scope not in seen_l0_keys:
                seen_l0_keys.add(scope)
                active_l0_lines.append(f"{scope} | (document mounted in this batch)")
        writes_dict = explicit_writes.to_dict() if explicit_writes else {}
        # §3.4: only gray-zone docs reach the router, as path + title + heading outline (no body preview).
        cand_summaries = [doc_outline_summary(c) for c in (artifact_candidates or [])[:8] if isinstance(c, dict) and str(c.get("rel_path") or "").strip()]
        cand_summaries = [c for c in cand_summaries if c]
        skeleton = await self._load_entity_path_skeleton()
        user_payload = (
            f"agent_type: {agent_type}\n"
            f"cwd: {cwd or '(unknown)'}\n"
            f"git_remote: {git_remote or '(unknown)'}\n"
            f"is_final_batch: {is_final_batch}\n"
            f"session_idle_minutes: {idle_minutes if idle_minutes is not None else '(unknown)'}\n"
            f"policy_force_tags: {policy_tags or []}\n"
            f"already_wrote_kb: {already_wrote_kb}\n"
            f"explicit_writes: {json.dumps(writes_dict, ensure_ascii=False)}\n"
            f"artifact_candidates: {json.dumps(cand_summaries, ensure_ascii=False)}\n"
            f"existing_entity_paths (reuse whenever the topic matches): {', '.join(skeleton) if skeleton else '(none)'}\n"
            f"active_l0 (ONLY reuse a scope_key if the conversation actually continues that exact topic; for an unrelated topic, invent a new scope_key):\n"
            + ("\n".join(active_l0_lines) if active_l0_lines else "(none)") + "\n"
            f"conversation:\n" + "\n".join(excerpt_lines)
        )
        try:
            resp = await self.llm_router.chat_completions(
                {
                    "messages": [
                        {"role": "system", "content": _ORCHESTRATOR_SYSTEM_PROMPT},
                        {"role": "user", "content": user_payload},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.0,
                },
                task_type="cognitive_orchestrator",
            )
            raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content", "")
            parsed = json.loads(_strip_json_fences(raw))
            if not isinstance(parsed, dict):
                raise ValueError("Router output must be a JSON object")

            # §3.3 + §2.4: per-field caps/sanitisation; a bad field never fails the batch.
            route = sanitize_route_fields(parsed)
            if route["worth_saving"] and not any(k in parsed for k in _CHANNEL_KEYS):
                # Gate said "worth saving" but produced no channel payload: that is the old
                # triage-shaped output, and there is no legitimate fallback any more.
                # (`worth_saving=false` needs no channel keys — it is a legitimate abstention.)
                raise RouterTransientError("router_legacy_shape")
            if "work" in route["tags"]:
                route["visibility"] = "private"
            route["_mode"] = "orchestrator"
            return route
        except RouterTransientError:
            raise
        except Exception as exc:
            # Provider down / timeout / bad JSON: no whole-conversation fallback (spec §3.5).
            # The HTTP layer maps this to 503 so the scanner keeps its watermark and retries.
            logger.warning("CognitiveOrchestrator routing failed: %s", exc)
            raise RouterTransientError(str(exc) or "router_error") from exc

    async def ingest_session(
        self,
        messages: list[dict[str, str]],
        session_id: str,
        source_host: str,
        agent_type: str = "claude",
        tags: list[str] | None = None,
        cwd: str | None = None,
        already_wrote_kb: bool = False,
        git_remote: str | None = None,
        explicit_writes: dict[str, Any] | ExplicitWrites | None = None,
        artifact_candidates: list[dict[str, Any]] | None = None,
        is_final_batch: bool = True,
        idle_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Scrub secrets, apply workspace policy, route across 4 channels, and persist idempotently."""
        mem0 = self.mem_service._get_mem0()
        if not messages or mem0 is None:
            return {"added": 0, "queued_reviews": 0, "skipped_by_triage": False}

        scrubbed = [
            {"role": str(m.get("role", "user")), "content": scrub_secrets(str(m.get("content", "")))}
            for m in messages
            if str(m.get("content", "")).strip()
        ]
        if not scrubbed:
            return {"added": 0, "queued_reviews": 0, "skipped_by_triage": True}

        writes = normalize_explicit_writes(explicit_writes)
        legacy_blanket_wrote = (explicit_writes is None) and bool(already_wrote_kb)

        effective_remote = git_remote or (detect_git_remote(cwd) if cwd else None)
        raw_repo_ep = derive_repo_entity_path(cwd=cwd, git_remote=effective_remote)
        repo_entity_path = (
            await resolve_entity_path(getattr(self.mem_service, "db", None), raw_repo_ep, allow_empty=True)
            if raw_repo_ep
            else ""
        )
        policy_decision = self.mem_service.policy_config.workspace_policy.evaluate(
            cwd=cwd,
            git_remote=effective_remote,
        )

        # §3.4 C2 funnel — deterministic, before the gate: blacklist -> whitelist (direct ingest) -> gray (router).
        explicit_doc_set = {PurePosixPath(p.strip().lstrip("./")).as_posix() for p in writes.doc_paths if p.strip()}
        funnel = self.mem_service.policy_config.artifact_funnel
        gray_candidates: list[dict[str, Any]] = []
        whitelist_docs: list[tuple[str, dict[str, Any], str]] = []
        for cand in artifact_candidates or []:
            if not isinstance(cand, dict):
                continue
            rp = str(cand.get("rel_path") or "").strip().lstrip("./")
            if not rp or rp in explicit_doc_set:
                continue
            verdict, kind = classify_artifact(rp, str(cand.get("content") or ""), funnel)
            if verdict == "blacklist":
                continue
            if verdict == "whitelist":
                whitelist_docs.append((rp, cand, kind))
            else:
                gray_candidates.append(cand)

        ingested_docs: list[str] = []
        mounted_doc_scopes: dict[str, str] = {}
        if whitelist_docs and self.doc_service is not None and not legacy_blanket_wrote:
            wl_tags: list[str] = []
            for t in list(tags or []) + list(policy_decision.force_tags) + [agent_type]:
                clean = str(t).strip().lower()
                if clean and clean not in wl_tags:
                    wl_tags.append(clean)
            wl_vis = "private"  # background-ingested docs are never shared before review
            for rp, cand, kind in whitelist_docs:
                raw_content = str(cand.get("content") or "")
                doc_res = await self.doc_service.ingest(
                    title=str(cand.get("title") or PurePosixPath(rp).stem),
                    content=raw_content,
                    source_path=rp,
                    tags=wl_tags,
                    visibility=wl_vis,
                    doc_kind=kind,
                    entity_path=repo_entity_path or None,
                )
                ingested_docs.append(rp)
                if isinstance(doc_res, dict) and doc_res.get("coupled_short_term_scope"):
                    mounted_doc_scopes[rp] = str(doc_res["coupled_short_term_scope"])

        active_l0_items: list[dict[str, Any]] = []
        if self.short_term_service is not None:
            try:
                active_l0_items = list(await self.short_term_service.get(include_inactive=False, limit=10) or [])
            except Exception as exc:
                logger.debug("active L0 preload unavailable: %s", exc)

        route = await self.route_session_increment(
            scrubbed,
            agent_type=agent_type,
            cwd=cwd,
            explicit_writes=writes if explicit_writes is not None else None,
            already_wrote_kb=already_wrote_kb,
            git_remote=effective_remote,
            policy_tags=policy_decision.force_tags,
            artifact_candidates=gray_candidates,
            extra_active_l0=list(mounted_doc_scopes.values()),
            session_id=session_id,
            active_l0_items=active_l0_items,
            is_final_batch=is_final_batch,
            idle_minutes=idle_minutes,
        )
        # Phase 2 (§4.2): zero-token append to router_activity_log (90-day TTL enforced by GC)
        db = getattr(self.mem_service, "db", None)
        if db is not None and hasattr(db, "execute"):
            try:
                await db.execute(
                    """
                    INSERT INTO router_activity_log (session_id, source_host, worth_saving, tags, reason)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        session_id,
                        source_host,
                        bool(route.get("worth_saving")),
                        list(route.get("tags") or []),
                        str(route.get("reason") or "")[:300],
                    ),
                )
            except Exception:
                pass
        l0_ctx = route.get("active_work_context") or {}
        has_channel_payload = bool(
            route.get("episodic_facts")
            or route.get("state_change_candidates")
            or (isinstance(l0_ctx, dict) and (l0_ctx.get("should_update") or l0_ctx.get("close_scopes")))
            or route.get("approved_artifacts")
        )
        if not route.get("worth_saving") and not has_channel_payload:
            self._channel_hits["skipped_triage"] += 1
            self._channel_hits["ingested_docs"] += len(ingested_docs)  # whitelist docs landed before the gate
            return {
                "added": 0,
                "queued_reviews": 0,
                "ingested_docs": ingested_docs,
                "skipped_by_triage": True,
                "reason": route.get("reason", ""),
            }
        if not route.get("worth_saving"):
            # The model said "not worth saving" but produced a channel payload (typically an L0
            # plan): honour the payload instead of dropping it (spec §7 acceptance line).
            logger.info("router said worth_saving=false with channel payload; honouring the payload")

        merged_tags: list[str] = []
        for t in list(tags or []) + list(route.get("tags") or []) + list(policy_decision.force_tags) + [agent_type]:
            clean = str(t).strip().lower()
            if clean and clean not in merged_tags:
                merged_tags.append(clean)
        visibility = (
            "private"
            if (policy_decision.force_visibility == "private" or "work" in merged_tags)
            else route.get("visibility", "private")
        )

        if route.get("_mode") == "legacy":
            # Defensive: route_session_increment never returns legacy any more (it raises instead).
            raise RouterTransientError(str(route.get("reason") or "router_fallback"))

        # 4-channel orchestrated persistence (whitelist docs already landed above)
        max_doc_bytes = int(getattr(self.settings, "orchestrator_max_artifact_bytes", 65536) or 65536)
        cand_by_path: dict[str, dict[str, Any]] = {}
        for cand in gray_candidates:
            rp = str(cand.get("rel_path") or "").strip().lstrip("./")
            if rp:
                cand_by_path[rp] = cand

        if self.doc_service is not None:
            for art in route.get("approved_artifacts") or []:
                rp = str(art.get("rel_path") or "").strip().lstrip("./")
                if not rp or rp in explicit_doc_set:
                    continue
                cand = cand_by_path.get(rp)
                if not cand:
                    continue
                raw_content = str(cand.get("content") or "")
                if not raw_content.strip() or len(raw_content.encode("utf-8")) > max_doc_bytes:
                    continue
                doc_title = str(art.get("title") or cand.get("title") or PurePosixPath(rp).stem).strip()
                doc_kind = str(art.get("doc_kind") or "doc").strip().lower()
                if doc_kind not in ("doc", "spec", "roadmap", "runbook"):
                    doc_kind = "doc"
                doc_res = await self.doc_service.ingest(
                    title=doc_title,
                    content=raw_content,
                    source_path=rp,
                    tags=merged_tags,
                    visibility=visibility,
                    doc_kind=doc_kind,
                    entity_path=repo_entity_path or None,
                )
                ingested_docs.append(rp)
                if isinstance(doc_res, dict) and doc_res.get("coupled_short_term_scope"):
                    mounted_doc_scopes[rp] = str(doc_res["coupled_short_term_scope"])

        # Channel L0: Working Context
        short_term_updated: str | None = None
        short_term_closed: str | None = None
        short_term_closed_scopes: list[str] = []
        l0_ctx = route.get("active_work_context") or {}
        if self.short_term_service is not None and isinstance(l0_ctx, dict):
            l0_status = str(l0_ctx.get("status") or "active").strip().lower()
            updated_scope_key: str | None = None
            if l0_ctx.get("should_update"):
                raw_scope = sanitize_scope_key(str(l0_ctx.get("scope_key") or ""), fallback=f"session.{session_id[:12]}")
                if l0_status == "completed":
                    scope_key = _match_sanitized_active_scope(raw_scope, active_l0_items) or raw_scope
                    if scope_key not in set(writes.short_term_scopes):
                        l0_summary = scrub_secrets(str(l0_ctx.get("summary") or "")).strip()
                        try:
                            await self.short_term_service.close(
                                scope_key,
                                promote_to_memory=False,
                                promotion_note=l0_summary,
                            )
                            short_term_closed = scope_key
                            short_term_closed_scopes.append(scope_key)
                        except KeyError:
                            # A close() on a key that does not exist used to be swallowed silently; the
                            # stale context then never closed. Surface it so the miss is observable.
                            logger.warning("L0 close missed: no active short-term memory for scope_key=%s", scope_key)
                            self._channel_hits["l0_close_missed"] += 1
                elif is_final_batch:
                    scope_key = resolve_canonical_l0_scope(
                        raw_scope,
                        active_l0_items,
                        session_id=session_id,
                        mounted_doc_scopes=mounted_doc_scopes,
                        anchors=l0_ctx.get("anchors") or [],
                    )
                    is_existing_active = _match_sanitized_active_scope(scope_key, active_l0_items) is not None
                    is_interrupted = bool(l0_ctx.get("interrupted"))
                    should_gate_hot_chat = (
                        idle_minutes is not None
                        and idle_minutes < _L0_IDLE_THRESHOLD_MINUTES
                        and not is_interrupted
                        and not is_existing_active
                    )
                    if not should_gate_hot_chat and scope_key not in set(writes.short_term_scopes):
                        l0_summary = scrub_secrets(str(l0_ctx.get("summary") or "")).strip()
                        l0_title = scrub_secrets(str(l0_ctx.get("title") or scope_key)).strip()
                        if l0_title and l0_summary:
                            raw_anchors = l0_ctx.get("anchors") or []
                            clean_anchors = [
                                a
                                for a in (sanitize_anchor_text(x, cwd=cwd) for x in raw_anchors)
                                if a
                            ]
                            clean_next = [
                                scrub_secrets(str(x or "")).strip()
                                for x in (l0_ctx.get("next_actions") or [])
                                if str(x or "").strip()
                            ]
                            await self.short_term_service.save(
                                scope_key=scope_key,
                                title=l0_title,
                                summary=l0_summary,
                                anchors=clean_anchors,
                                next_actions=clean_next,
                                tags=merged_tags,
                                visibility=visibility,
                                source_agent=agent_type,
                                source_host=source_host,
                                source_session=session_id,
                                cwd=cwd,
                                git_remote=effective_remote,
                                entity_path=repo_entity_path or scope_key,
                            )
                            short_term_updated = scope_key
                            updated_scope_key = scope_key

            for cs in l0_ctx.get("close_scopes") or []:
                target_cs = _match_sanitized_active_scope(cs, active_l0_items) or cs
                if target_cs in set(writes.short_term_scopes):
                    continue
                if updated_scope_key and target_cs == updated_scope_key:
                    continue
                if target_cs in short_term_closed_scopes:
                    continue
                try:
                    await self.short_term_service.close(target_cs, promote_to_memory=False)
                    short_term_closed_scopes.append(target_cs)
                    if short_term_closed is None:
                        short_term_closed = target_cs
                except KeyError:
                    logger.warning("L0 close_scopes missed: no active short-term memory for scope_key=%s", target_cs)
                    self._channel_hits["l0_close_missed"] += 1

        # Channel C3: Mem0 (episodic_facts only) — single write path, infer=False, dedup inside.
        extracted: list[str] = []
        mem_write = AddFactsResult()
        episodic_items: list[dict[str, Any]] = []
        for raw_f in route.get("episodic_facts") or []:
            if isinstance(raw_f, dict):
                f_txt = scrub_secrets(str(raw_f.get("fact") or "")).strip()
                f_ep = str(raw_f.get("entity_path") or "").strip()
            else:
                f_txt = scrub_secrets(str(raw_f)).strip()
                f_ep = ""
            if f_txt:
                episodic_items.append({"fact": f_txt, "entity_path": f_ep})
        if episodic_items:
            mem_write = await self.mem_service.add_episodic_facts(
                episodic_items,
                tags=merged_tags,
                visibility=visibility,
                source=f"{source_host}:{agent_type}:{session_id}",
                journal_prefix=f"[session:{source_host}/{agent_type}/{session_id[:8]}]",
            )
            extracted = [str(item.get("memory") or "") for item in mem_write.items if item.get("memory")]

        # Channel C1: Truth Guard (state_change_candidates only, with granular exclude_keys)
        state_candidates = []
        for c in (route.get("state_change_candidates") or []):
            if not isinstance(c, dict) or not str(c.get("fact") or "").strip():
                continue
            cand_dict: dict[str, str] = {
                "fact": scrub_secrets(str(c.get("fact") or "")).strip(),
                "evidence": scrub_secrets(str(c.get("evidence") or "")).strip()[:_EVIDENCE_MAX_CHARS],
            }
            ck = str(c.get("kind") or "entities").strip().lower()
            if ck and ck != "entities":
                cand_dict["kind"] = ck
            cep = str(c.get("entity_path") or "").strip()
            if cep:
                cand_dict["entity_path"] = cep
            state_candidates.append(cand_dict)
        queued = []
        if state_candidates and not legacy_blanket_wrote:
            queued = await self.mem_service.check_and_queue_truth_conflicts(
                state_candidates,
                source_session=f"{source_host}:{session_id}",
                exclude_keys=writes.truth_keys,
            )

        self._channel_hits["memories"] += mem_write.added
        self._channel_hits["truth_candidates"] += len(queued)
        if short_term_updated or short_term_closed:
            self._channel_hits["short_term_updates"] += 1
        self._channel_hits["ingested_docs"] += len(ingested_docs)

        return {
            "added": mem_write.added,
            "skipped_dupes": mem_write.skipped_exact + mem_write.skipped_near,
            "queued_reviews": len(queued),
            "memories": extracted,
            "skipped_by_triage": False,
            "tags": merged_tags,
            "visibility": visibility,
            "short_term_updated": short_term_updated,
            "short_term_closed": short_term_closed,
            "ingested_docs": ingested_docs,
        }
