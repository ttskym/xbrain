from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

# mem0ai reads MEM0_TELEMETRY from os.environ the instant it is imported (PostHog, US endpoint).
# pydantic-settings only loads `.env` into the Settings object — never into os.environ — and
# server.py's load_dotenv() runs long after this module is imported, so the switch must be set
# here, before the first `import mem0` anywhere in the process.
os.environ.setdefault("MEM0_TELEMETRY", "false")

from mem0 import Memory  # noqa: E402

from xbrain.config import MEM0_COLLECTION_NAME
from xbrain.entity_path import resolve_entity_path
from xbrain.policy import PolicyConfig, load_policy_config
from xbrain.text_utils import scrub_secrets

VALID_C3_KINDS = ("cases", "patterns", "events")
VALID_TRUTH_KINDS = ("profile", "entities", "preferences")

logger = logging.getLogger(__name__)

MEM0_INFER_DISABLED_MESSAGE = (
    "mem0 infer disabled: xBrain is the only extractor; write through MemService.add_episodic_facts(...)"
)


def install_infer_guard(memory: Any) -> None:
    """Neutralise mem0's LLM entry point so no stray ``infer=True`` call can ever run.

    mem0ai 2.2.1 needs its ``llm`` config present (omitting it silently falls back to public
    OpenAI, passing None crashes), so instead of deleting the config we replace the call site:
    any residual extraction path now fails loudly with zero network traffic.
    """

    def _disabled(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(MEM0_INFER_DISABLED_MESSAGE)

    memory.llm.generate_response = _disabled


_PUNCT_RE = re.compile(r"[^\w\s]|_", re.UNICODE)
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)*")
_IDENTIFIER_RE = re.compile(r"[A-Za-z][\w.-]*")
_NEGATION_WORDS = ("不", "无", "没", "别", "非", "勿", "未", "never", "not", "no", "without")
_NEGATION_RE = re.compile(
    r"(?<![\w])(?:" + "|".join(sorted((re.escape(w) for w in _NEGATION_WORDS), key=len, reverse=True)) + r")(?![\w])|"
    r"[无没别非勿未不]"
)


def normalize_for_dedup(text: str) -> str:
    """Case-folded, punctuation-free form — used *only* for the exact (L1) hash."""
    t = unicodedata.normalize("NFKC", str(text)).lower()
    t = _PUNCT_RE.sub("", t)
    return " ".join(t.split())


def norm_hash(text: str) -> str:
    return hashlib.sha256(normalize_for_dedup(text).encode("utf-8")).hexdigest()


def token_signature(text: str) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """(numbers, ascii identifiers, negation words) extracted from the *raw* sentence.

    The L2 guard: a near-identical vector only counts as a duplicate when every number /
    identifier / negation is identical too, so ``8765`` never shadows ``8766``.
    """
    raw = str(text)
    numbers = frozenset(_NUMBER_RE.findall(raw))
    identifiers = frozenset(m.lower() for m in _IDENTIFIER_RE.findall(raw))
    negations = frozenset(m.group(0).lower() for m in _NEGATION_RE.finditer(raw))
    return (numbers, identifiers, negations)


@dataclass
class AddFactsResult:
    """Outcome of one unified C3 write: what was inserted and what dedup kept out."""

    added: int = 0
    skipped_exact: int = 0
    skipped_near: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)


# Archived rows are excluded on purpose: a soft-archived memory must never block a
# legitimately re-learned fact, otherwise the store becomes "can't find it, can't write it".
# Visibility is part of the dedup signature: a `private` row must never swallow a later
# `family` write of the same content (append-only, so the family copy is a second row).
_L1_EXACT_SQL = f"""
    SELECT 1 AS hit
    FROM {MEM0_COLLECTION_NAME}
    WHERE payload->>'user_id' = %s
      AND payload->>'norm_hash' = %s
      AND COALESCE(payload->>'visibility', 'private') = %s
      AND COALESCE(payload->>'archived', 'false') <> 'true'
    LIMIT 1
"""

_L2_NEAR_SQL = f"""
    SELECT payload->>'data' AS data, vector <=> %s::vector AS dist
    FROM {MEM0_COLLECTION_NAME}
    WHERE payload->>'user_id' = %s
      AND COALESCE(payload->>'visibility', 'private') = %s
      AND COALESCE(payload->>'archived', 'false') <> 'true'
    ORDER BY vector <=> %s::vector LIMIT 1
"""

_L2_NEAR_DISTANCE = 0.04

_MEM0_NORM_HASH_INDEX_SQL = (
    f"CREATE INDEX IF NOT EXISTS idx_mem0_norm_hash ON {MEM0_COLLECTION_NAME} ((payload->>'norm_hash'))"
)

_MEM0_DOMAIN_MODEL_DDL = (
    f"ALTER TABLE {MEM0_COLLECTION_NAME} ADD COLUMN IF NOT EXISTS kind TEXT GENERATED ALWAYS AS (COALESCE(payload->>'kind', 'cases')) STORED",
    f"ALTER TABLE {MEM0_COLLECTION_NAME} ADD COLUMN IF NOT EXISTS entity_path TEXT GENERATED ALWAYS AS (COALESCE(payload->>'entity_path', '')) STORED",
    f"CREATE INDEX IF NOT EXISTS idx_mem0_entity_path ON {MEM0_COLLECTION_NAME} (entity_path text_pattern_ops)",
    f"CREATE INDEX IF NOT EXISTS idx_mem0_kind_entity_path ON {MEM0_COLLECTION_NAME} (kind, entity_path text_pattern_ops)",
)

TRUTH_ADMISSION_PROMPT = (
    "You are the admission gate for new authoritative truth cards in a personal knowledge base. "
    "Each item is a state-change fact extracted from a conversation, with optional evidence and kind. "
    "Decide for EVERY item in strict JSON:\n"
    '{"proposals": [{"fact": "<verbatim input fact>", "admit": true|false, '
    '"kind": "entities"|"preferences"|"profile", '
    '"key": "home/x/y|work/x/y|<project>/x/y|me/x/y", "title": "short title", '
    '"content": "small markdown card (<= 1200 chars)", "tags": ["..."], "visibility": "private"|"family", "reason": "one line"}]}\n'
    "Use `kind=\"preferences\"` for the user's own subjective preferences, communication habits, or workflow conventions; "
    "`kind=\"profile\"` for core user/family identity (`me/identity`, `me/goals`, `family/members`); "
    "`kind=\"entities\"` for objective infrastructure, devices, and project baselines.\n"
    "ADMIT (admit=true) — shared infrastructure and device baselines that OTHER devices or agents connect to or rely on: "
    "NAS, servers, routers, IoT devices, static LAN/public IPs (e.g. 192.168.1.50), SSH/service ports (e.g. 2222), domains, "
    "tunnels, shared storage mount points, global model/gateway routes, family facts, the user's own long-lived preferences. "
    "A home NAS with a fixed IP IS a truth card — other devices need exactly that IP/port to reach it. "
    "REJECT (admit=false) — config that only affects ONE development tool on ONE machine: that machine's .env/shell variables, "
    "CLI/IDE local switches, a single repo's internal settings, 127.0.0.1 debug ports; plus unexecuted plans, guesses and "
    "troubleshooting steps. "
    "Rule of thumb: if another device would need the fact to connect to or use something, ADMIT it; if only the agent "
    "sitting at that one keyboard cares, REJECT it. Copy `fact` verbatim. Write title/content/tags/reason in the conversation's language."
)

_TRUTH_CONFLICT_SYSTEM_PROMPT = """You are a semantic Truth Guard comparing newly extracted conversational memories against an existing authoritative truth document.
Note that Mem0 already stores conversational details, troubleshooting logs, and usage tips; `truth_facts` ONLY stores concise, currently active baseline facts.
Decide whether the new memory contradicts or supersedes a concrete, currently active fact in the existing truth.

Return strict JSON:
{
  "status": "noop" | "conflict",
  "reason": "one concise sentence in the SAME language as existing_truth_content (Simplified Chinese for Chinese truths), formatted like '<具体项>从<旧值>变更为<新值>'",
  "proposed_content": "complete updated markdown body when status is conflict, otherwise empty string"
}

Rules:
1. Return "noop" when:
   - Facts are already consistent or redundant with `existing_truth_content`;
   - Facts describe brainstorming, exploratory options, undecided comparisons, future roadmaps, or unimplemented plans;
   - Facts are troubleshooting steps, workarounds, or supplementary tips/context that do NOT falsify or invalidate any existing statement in the truth;
   - Facts concern unrelated services or topics that merely share keywords or hosts.
2. Return "conflict" ONLY when a concrete, currently active fact in the existing truth (IP, port, domain, model/route, path, hardware/device, version, or active architecture baseline) has genuinely changed such that keeping the old text would now be factually wrong or outdated.
3. Require "reason" to be one concise sentence in the SAME language as `existing_truth_content` (Simplified Chinese for Chinese truths) in the form "<具体项>从<旧值>变更为<新值>".
4. When returning "conflict", `proposed_content` MUST be the COMPLETE updated truth body: preserve all unaffected sections, bullet points, and lines verbatim, updating or appending only the changed facts in the same language and Markdown style."""

_KB_WRITE_TOOLS = ("truth_upsert", "doc_ingest", "memory_add", "short_memory_save", "short_memory_close")
_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_ABS_PATH_RE = re.compile(r'(/[^\s"\';|&><`]+)')
_IGNORED_CWD_PREFIXES = (
    "/tmp",
    "/private/tmp",
    "/var",
    "/etc",
    "/usr",
    "/System",
    "/opt/homebrew",
    "/bin",
    "/sbin",
)


def _strip_json_fences(content: str) -> str:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    return cleaned


def _extract_agy_user_text(raw_content: Any) -> str:
    text = str(raw_content or "").strip()
    m = _USER_REQUEST_RE.search(text)
    if m:
        return m.group(1).strip()
    return text


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        s = raw_args.strip()
        if s.startswith("{"):
            try:
                decoded = json.loads(s)
                if isinstance(decoded, dict):
                    return decoded
            except ValueError:
                pass
    return {}


def _record_explicit_write(ledger: dict[str, Any], tool_name: str, args: dict[str, Any]) -> bool:
    matched = False
    if "truth_upsert" in tool_name:
        matched = True
        key = str(args.get("key") or "").strip()
        if key and key not in ledger["truth_keys"]:
            ledger["truth_keys"].append(key)
    elif "doc_ingest" in tool_name:
        matched = True
        sp = str(args.get("source_path") or "").strip()
        if sp and sp not in ledger["doc_paths"]:
            ledger["doc_paths"].append(sp)
    elif "short_memory_save" in tool_name or "short_memory_close" in tool_name:
        matched = True
        sk = str(args.get("scope_key") or "").strip()
        if sk and sk not in ledger["short_term_scopes"]:
            ledger["short_term_scopes"].append(sk)
    elif "memory_add" in tool_name:
        matched = True
        ledger["memory_count"] += 1
    return matched


def _collect_agy_kb_writes(tool_calls: Any, ledger: dict[str, Any]) -> bool:
    if not isinstance(tool_calls, list):
        return False
    wrote = False
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        name = str(tc.get("name") or "")
        args = _parse_tool_args(tc.get("args"))
        if name == "call_mcp_tool":
            tname = str(args.get("ToolName") or "")
            targs = _parse_tool_args(args.get("Arguments"))
            if any(t in tname for t in _KB_WRITE_TOOLS):
                if _record_explicit_write(ledger, tname, targs):
                    wrote = True
        elif any(t in name for t in _KB_WRITE_TOOLS):
            if _record_explicit_write(ledger, name, args):
                wrote = True
    return wrote


def _unwrap_json_str(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded.strip()
        except ValueError:
            pass
    return s


def _is_ignored_workspace_path(raw_path: str) -> bool:
    if not raw_path.startswith("/"):
        return True
    gemini_dir = str((Path.home() / ".gemini").resolve())
    if raw_path == gemini_dir or raw_path.startswith(gemini_dir + "/") or "/.gemini/" in raw_path:
        return True
    for prefix in _IGNORED_CWD_PREFIXES:
        if raw_path == prefix or raw_path.startswith(prefix + "/"):
            return True
    return False


def _resolve_workspace_root(raw_path: str, is_dir_hint: bool = False) -> str | None:
    if _is_ignored_workspace_path(raw_path):
        return None
    p = Path(raw_path)
    if p.exists():
        start = p if p.is_dir() else p.parent
        for ancestor in (start, *start.parents):
            if (ancestor / ".git").exists():
                return str(ancestor)
        return str(start)
    if is_dir_hint:
        return raw_path
    pure = PurePosixPath(raw_path)
    parts = pure.parts
    if len(parts) >= 5 and parts[1] in ("Users", "home"):
        return str(PurePosixPath(*parts[:5]))
    return str(pure.parent) if str(pure.parent) != "/" else None


def _extract_cwd_from_agy_calls(tool_calls: Any) -> str | None:
    if not isinstance(tool_calls, list):
        return None
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        args = tc.get("args")
        if not isinstance(args, dict):
            continue
        for key in ("Cwd", "DirectoryPath"):
            val = _unwrap_json_str(args.get(key))
            if val:
                resolved = _resolve_workspace_root(val, is_dir_hint=True)
                if resolved:
                    return resolved
        for key in ("Path", "TargetFile", "SearchPath"):
            val = _unwrap_json_str(args.get(key))
            if val:
                resolved = _resolve_workspace_root(val, is_dir_hint=False)
                if resolved:
                    return resolved
        cmd = _unwrap_json_str(args.get("CommandLine"))
        if cmd:
            for match in _ABS_PATH_RE.findall(cmd):
                resolved = _resolve_workspace_root(match, is_dir_hint=False)
                if resolved:
                    return resolved
    return None


def parse_claude_jsonl_rich(path: Path, start_offset: int = 0) -> dict[str, Any]:
    """Parse Claude JSONL session log incrementally, skipping sidechains and tracking KB writes."""
    messages: list[dict[str, str]] = []
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    cwd: str | None = None
    already_wrote_kb = False
    explicit_writes: dict[str, Any] = {
        "truth_keys": [],
        "doc_paths": [],
        "short_term_scopes": [],
        "memory_count": 0,
    }

    for line in lines[start_offset:]:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not cwd and isinstance(d.get("cwd"), str) and d["cwd"].strip():
            cwd = d["cwd"].strip()
        if d.get("isSidechain") is True:
            continue
        role = d.get("type")
        if role not in ("user", "assistant"):
            continue
        raw = (d.get("message") or {}).get("content", "")
        if isinstance(raw, list):
            text_parts: list[str] = []
            for c in raw:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "tool_use":
                    tname = str(c.get("name") or "")
                    if any(t in tname for t in _KB_WRITE_TOOLS):
                        targs = _parse_tool_args(c.get("input"))
                        if _record_explicit_write(explicit_writes, tname, targs):
                            already_wrote_kb = True
                elif c.get("type") == "text":
                    text_parts.append(str(c.get("text", "")))
            raw = "\n".join(text_parts)
        text = str(raw).strip()
        if not text or text.startswith("<local-command") or text.startswith("<command-"):
            continue
        messages.append({"role": role, "content": text[:4000]})

    return {
        "messages": messages,
        "new_offset": len(lines),
        "cwd": cwd,
        "already_wrote_kb": already_wrote_kb,
        "explicit_writes": explicit_writes,
        "is_subagent": False,
    }


def parse_claude_jsonl_incremental(path: Path, start_offset: int = 0) -> tuple[list[dict[str, str]], int]:
    """Parse Claude JSONL session log starting at line `start_offset`, skipping noise."""
    rich = parse_claude_jsonl_rich(path, start_offset=start_offset)
    return rich["messages"], rich["new_offset"]


def parse_antigravity_transcript_rich(path: Path, start_offset: int = 0) -> dict[str, Any]:
    """Parse Antigravity transcript JSONL incrementally, filtering subagents and tool noise."""
    messages: list[dict[str, str]] = []
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    already_wrote_kb = False
    explicit_writes: dict[str, Any] = {
        "truth_keys": [],
        "doc_paths": [],
        "short_term_scopes": [],
        "memory_count": 0,
    }
    cwd: str | None = None

    # Inspect prefix/whole file to distinguish main interactive session vs subagent transcript.
    has_antigravity_steps = False
    has_user_explicit = False
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if "step_index" in d or "type" in d:
            if d.get("type") in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "SYSTEM_MESSAGE"):
                has_antigravity_steps = True
            if d.get("source") == "USER_EXPLICIT" and d.get("type") == "USER_INPUT":
                has_user_explicit = True
            if not cwd and d.get("type") == "PLANNER_RESPONSE":
                cwd = _extract_cwd_from_agy_calls(d.get("tool_calls"))
            if has_user_explicit and cwd:
                break

    if has_antigravity_steps and not has_user_explicit:
        return {
            "messages": [],
            "new_offset": len(lines),
            "cwd": None,
            "already_wrote_kb": False,
            "explicit_writes": explicit_writes,
            "is_subagent": True,
        }

    for line in lines[start_offset:]:
        try:
            d = json.loads(line)
        except ValueError:
            continue

        step_type = d.get("type")
        source = d.get("source")
        if step_type in ("GENERIC", "SYSTEM_MESSAGE"):
            continue
        if source == "USER_EXPLICIT" and step_type == "USER_INPUT":
            text = _extract_agy_user_text(d.get("content"))
            if text:
                messages.append({"role": "user", "content": text[:4000]})
            continue
        if step_type == "PLANNER_RESPONSE":
            if _collect_agy_kb_writes(d.get("tool_calls"), explicit_writes):
                already_wrote_kb = True
            if not cwd:
                cwd = _extract_cwd_from_agy_calls(d.get("tool_calls"))
            content = d.get("content")
            if isinstance(content, str) and content.strip():
                messages.append({"role": "assistant", "content": content.strip()[:4000]})
            continue

        # Backward compatibility with simple role/content JSONL format
        role = d.get("role") or step_type
        if role not in ("user", "assistant"):
            continue
        content = d.get("content") or d.get("text") or ""
        if isinstance(content, list):
            content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
        text = str(content).strip()
        if text:
            messages.append({"role": role, "content": text[:4000]})

    return {
        "messages": messages,
        "new_offset": len(lines),
        "cwd": cwd,
        "already_wrote_kb": already_wrote_kb,
        "explicit_writes": explicit_writes,
        "is_subagent": False,
    }


def parse_antigravity_transcript_incremental(path: Path, start_offset: int = 0) -> tuple[list[dict[str, str]], int]:
    """Parse Antigravity transcript JSONL starting at line `start_offset`."""
    rich = parse_antigravity_transcript_rich(path, start_offset=start_offset)
    return rich["messages"], rich["new_offset"]


def _extract_mem0_results(res: Any) -> list[dict[str, Any]]:
    """Normalize Mem0 return payloads whether `res` is a dict (`results`) or a list."""
    if isinstance(res, dict):
        items = res.get("results") or []
    elif isinstance(res, list):
        items = res
    else:
        items = []
    return [dict(item) if isinstance(item, dict) else {"memory": str(item)} for item in items]


class MemService:
    """Channel 3 conversational memory service backed by Mem0, NAS journal, and Truth Guard."""

    def __init__(
        self,
        db: Any,
        settings: Any,
        truth_service: Any,
        enable_mem0: bool = True,
        llm_router: Any | None = None,
        embedder: Any | None = None,
        policy_config: PolicyConfig | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.truth_service = truth_service
        mirror_root = getattr(settings, "mirror_root", None)
        if not isinstance(mirror_root, (str, Path)) or not str(mirror_root):
            mirror_root = Path(settings.local_data_dir) / "mirror"
        self.journal_dir = Path(mirror_root) / "journal"
        self._enable_mem0 = enable_mem0
        self._mem0: Memory | None = None
        self._mem0_indexes_ready = False
        self.llm_router = llm_router
        self.embedder = embedder
        # Truth Guard LLM failures: logged (never `except: pass`) and counted so a dead router
        # shows up as a number, not as proposals that quietly never reached the inbox.
        self.truth_guard_errors: dict[str, int] = {"conflict_eval": 0, "create_gate": 0}
        self.short_term_service: Any | None = None
        self.doc_service: Any | None = None
        self._orchestrator: Any | None = None
        raw_owner = getattr(settings, "owner_id", None)
        self.owner_id = raw_owner.strip() if isinstance(raw_owner, str) and raw_owner.strip() else "default"
        if policy_config is not None:
            self.policy_config = policy_config
        else:
            raw_policy_path = getattr(settings, "policy_config_path", None)
            self.policy_config = load_policy_config(
                raw_policy_path if isinstance(raw_policy_path, (str, Path)) else None
            )

    @property
    def mem0(self) -> Memory | None:
        """Return currently initialized Mem0 instance, if any."""
        return self._mem0

    @mem0.setter
    def mem0(self, value: Memory | None) -> None:
        self._mem0 = value

    def _get_mem0(self) -> Memory | None:
        """Lazily initialize Mem0 on first use to avoid server lifespan startup deadlocks."""
        if self._mem0 is not None:
            return self._mem0
        if not self._enable_mem0:
            return None
        self._mem0 = self._build_mem0(self.settings)
        return self._mem0

    @staticmethod
    def _build_mem0_config(settings: Any) -> dict[str, Any]:
        u = urlparse(settings.database_url)
        data_dir = Path(settings.local_data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        internal_base = f"http://127.0.0.1:{settings.server_port}/internal/llm/v1"
        return {
            "vector_store": {
                "provider": "pgvector",
                "config": {
                    "user": u.username or "xbrain",
                    "password": u.password or "",
                    "host": u.hostname or "127.0.0.1",
                    "port": u.port or 5432,
                    "dbname": (u.path or "/xbrain").lstrip("/"),
                    "collection_name": MEM0_COLLECTION_NAME,
                    "embedding_model_dims": int(settings.embedding_dims),
                },
            },
            "embedder": {
                "provider": "openai",
                "config": {
                    "model": settings.embedding_model,
                    "openai_base_url": internal_base,
                    "api_key": "internal",
                    "embedding_dims": int(settings.embedding_dims),
                },
            },
            "llm": {
                "provider": "openai",
                "config": {
                    "model": "router-default",
                    "openai_base_url": internal_base,
                    "api_key": "internal",
                    "max_tokens": 4096,
                },
            },
            "history_db_path": str(data_dir / "mem0_history.db"),
        }

    @classmethod
    def _build_mem0(cls, settings: Any) -> Memory:
        memory = Memory.from_config(cls._build_mem0_config(settings))
        install_infer_guard(memory)
        return memory

    def _append_journal(self, lines: list[str]) -> None:
        if not lines:
            return
        try:
            self.journal_dir.mkdir(parents=True, exist_ok=True)
            today = datetime.now().strftime("%Y-%m-%d")
            jfile = self.journal_dir / f"{today}.md"
            stamp = datetime.now().strftime("%H:%M:%S")
            with jfile.open("a", encoding="utf-8") as fh:
                for line in lines:
                    fh.write(f"- `{stamp}` {line}\n")
        except OSError:
            pass

    async def _recall_candidate_truths(self, fact_text: str) -> list[dict[str, Any]]:
        """Recall candidate truths via vector similarity and/or pg_trgm without keyword lists."""
        cfg = self.policy_config.truth_guard
        if not cfg.enabled:
            return []
        if self.embedder is not None:
            q_vec = await self.embedder.embed_query(fact_text)
            rows = await self.db.fetchall(
                """
                SELECT key, COALESCE(kind, 'entities') AS kind, title, content,
                       (1 - (embedding <=> %s::vector)) AS vec_score,
                       GREATEST(similarity(content, %s), similarity(title, %s),
                                similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) AS trgm_score
                FROM truth_facts
                WHERE (1 - (embedding <=> %s::vector)) >= %s
                   OR GREATEST(similarity(content, %s), similarity(title, %s),
                               similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) >= %s
                ORDER BY (1 - (embedding <=> %s::vector))
                       + GREATEST(similarity(content, %s), similarity(title, %s),
                                  similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) DESC
                LIMIT %s
                """,
                (
                    q_vec, fact_text, fact_text, fact_text, fact_text,
                    q_vec, cfg.vec_threshold,
                    fact_text, fact_text, fact_text, fact_text, cfg.trgm_threshold,
                    q_vec, fact_text, fact_text, fact_text, fact_text,
                    cfg.max_candidates,
                ),
            )
            return [dict(r) for r in rows]

        rows = await self.db.fetchall(
            """
            SELECT key, COALESCE(kind, 'entities') AS kind, title, content,
                   GREATEST(similarity(content, %s), similarity(title, %s),
                            similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) AS trgm_score
            FROM truth_facts
            WHERE GREATEST(similarity(content, %s), similarity(title, %s),
                           similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) >= %s
            ORDER BY GREATEST(similarity(content, %s), similarity(title, %s),
                             similarity(key, %s), similarity(array_to_string(tags, ' '), %s)) DESC
            LIMIT %s
            """,
            (
                fact_text, fact_text, fact_text, fact_text,
                fact_text, fact_text, fact_text, fact_text, cfg.trgm_threshold,
                fact_text, fact_text, fact_text, fact_text,
                cfg.max_candidates,
            ),
        )
        return [dict(r) for r in rows]

    async def _evaluate_truth_conflict(self, truth: dict[str, Any], fact_text: str) -> dict[str, str] | None:
        """Evaluate if `fact_text` conflicts with `truth` and return a lossless merged proposal."""
        existing_content = str(truth.get("content") or "")
        if self.llm_router is not None:
            payload = (
                f"existing_truth_key: {truth.get('key', '')}\n"
                f"existing_truth_title: {truth.get('title', '')}\n"
                f"existing_truth_content:\n{existing_content}\n\n"
                f"new_fact:\n{fact_text}"
            )
            try:
                resp = await self.llm_router.chat_completions(
                    {
                        "messages": [
                            {"role": "system", "content": _TRUTH_CONFLICT_SYSTEM_PROMPT},
                            {"role": "user", "content": payload},
                        ],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.0,
                    },
                    task_type="bulk_ingest",
                )
                raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content", "")
                parsed = json.loads(_strip_json_fences(raw))
                status = str(parsed.get("status") or "noop").strip().lower()
                proposed = str(parsed.get("proposed_content") or "").strip()
                reason = str(parsed.get("reason") or "").strip()
                if status == "conflict" and proposed and proposed != existing_content.strip():
                    return {"proposed_content": proposed, "reason": reason}
                return None
            except Exception as exc:
                self.truth_guard_errors["conflict_eval"] += 1
                logger.warning("truth_guard_conflict_error: key=%s err=%s", truth.get("key", ""), exc)
                return None

        # Degraded fallback when router is absent: non-destructive append (used by offline unit tests).
        clean_fact = fact_text.strip()
        if not clean_fact or clean_fact in existing_content:
            return None
        merged = f"{existing_content.rstrip()}\n- [Pending Update] {clean_fact}" if existing_content.strip() else clean_fact
        return {"proposed_content": merged, "reason": "unverified_router_offline"}

    @staticmethod
    def _normalize_change_candidates(extracted_texts: Any) -> list[dict[str, str]]:
        """Accept legacy plain strings or `{fact, evidence, kind, entity_path}` dicts; drop empty facts."""
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        items = extracted_texts if isinstance(extracted_texts, list) else []
        for item in items:
            if isinstance(item, dict):
                fact = str(item.get("fact") or "").strip()
                evidence = str(item.get("evidence") or "").strip()[:120]
                raw_kind = str(item.get("kind") or "entities").strip().lower()
                kind = raw_kind if raw_kind in VALID_TRUTH_KINDS else "entities"
                ep = str(item.get("entity_path") or "").strip()
            else:
                fact, evidence, kind, ep = str(item or "").strip(), "", "entities", ""
            if fact and fact not in seen:
                seen.add(fact)
                out.append({"fact": fact, "evidence": evidence, "kind": kind, "entity_path": ep})
        return out

    _TRUTH_KEY_PREFIX_RE = re.compile(
        r"^(home|work|me)\.[a-z0-9._-]+$"
        r"|^project\.[a-z0-9_-]+(\.[a-z0-9_-]+)+$"
        r"|^[a-z0-9][a-z0-9._-]*(?:/[a-z0-9._-]+)+$"
    )

    def _valid_truth_key(self, key: str) -> bool:
        raw = str(key or "").strip().lower()
        if not raw or ".." in raw:
            return False
        return bool(self._TRUTH_KEY_PREFIX_RE.match(raw))

    async def _create_truth_proposals(
        self, candidates: list[dict[str, str]], source_session: str, excluded: set[str]
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Spec §5.3: zero-recall state changes go through ONE bulk admission gate.

        Returns ``(queued_create_rows, existing_key_candidates)`` — the latter are facts whose
        proposed key already exists in `truth_facts` and must be merged as updates instead.
        """
        if not candidates or self.llm_router is None or not self.policy_config.truth_guard.create_proposals:
            return ([], [])
        limits = self.policy_config.truth_limits
        allow = {str(k).strip().lower() for k in limits.legacy_allowlist}
        system_prompt = TRUTH_ADMISSION_PROMPT
        user_payload = json.dumps([{"fact": c["fact"], "evidence": c["evidence"]} for c in candidates], ensure_ascii=False)
        try:
            resp = await self.llm_router.chat_completions(
                {
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_payload},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.0,
                },
                task_type="bulk_ingest",
            )
            raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content", "")
            parsed = json.loads(_strip_json_fences(raw))
            proposals = parsed.get("proposals") if isinstance(parsed, dict) else None
        except Exception as exc:
            self.truth_guard_errors["create_gate"] += 1
            logger.warning("truth_guard_create_gate_error: err=%s", exc)
            return ([], [])
        if not isinstance(proposals, list):
            self.truth_guard_errors["create_gate"] += 1
            logger.warning("truth_guard_create_gate_error: err=malformed proposals (%s)", type(proposals).__name__)
            return ([], [])

        queued: list[dict[str, Any]] = []
        existing: list[dict[str, str]] = []
        for prop in proposals:
            if not isinstance(prop, dict) or not prop.get("admit"):
                continue
            raw_key = str(prop.get("key") or "").strip().lower()
            fact = str(prop.get("fact") or "").strip()
            content = str(prop.get("content") or "").strip()
            if not raw_key or not fact or not content or not self._valid_truth_key(raw_key):
                continue
            key = await resolve_entity_path(self.db, raw_key, allow_empty=True) or raw_key
            if key in excluded or raw_key in excluded:
                continue
            if len(content) > int(limits.max_chars or 0) and key not in allow:
                logger.warning("truth_guard_proposal_too_long: %s (%d chars) dropped", key, len(content))
                continue
            cand_match = next((c for c in candidates if c["fact"] == fact), {})
            evidence = str(cand_match.get("evidence") or "")
            raw_kind = str(prop.get("kind") or cand_match.get("kind") or "entities").strip().lower()
            kind = raw_kind if raw_kind in VALID_TRUTH_KINDS else "entities"
            tags = [str(t).strip().lower() for t in (prop.get("tags") or []) if str(t).strip()]
            visibility = str(prop.get("visibility") or "private").strip().lower()
            if visibility not in ("private", "family") or "work" in tags or key.startswith(("work.", "work/")):
                visibility = "private"
            reason = str(prop.get("reason") or "").strip()
            dup_pending = await self.db.fetchone(
                "SELECT id FROM pending_truth_reviews WHERE target_key = %s AND COALESCE(kind, 'entities') = %s AND status = 'pending' LIMIT 1",
                (key, kind),
            )
            if dup_pending:
                continue
            collide = await self.db.fetchone(
                "SELECT key, title, content FROM truth_facts WHERE key = %s AND COALESCE(kind, 'entities') = %s LIMIT 1",
                (key, kind),
            )
            if collide:
                # Pitfall 4: the key exists even though recall missed it -> merge as an update, never a blind create.
                existing.append({"fact": fact, "evidence": evidence, "key": key, "kind": kind})
                continue
            row = await self.db.fetchone(
                """
                INSERT INTO pending_truth_reviews
                    (target_key, proposed_content, evidence_snippet, reason, source_session,
                     review_kind, proposed_title, proposed_tags, proposed_visibility, kind)
                VALUES (%s, %s, %s, %s, %s, 'create', %s, %s, %s, %s)
                RETURNING id, target_key, kind, status, reason, review_kind
                """,
                (
                    key,
                    content,
                    (evidence or fact)[:300],
                    (f"[新建真值提案][待确认] {reason}" if not evidence else f"[新建真值提案] {reason}").strip(),  # §5.1
                    source_session,
                    str(prop.get("title") or key)[:200],
                    tags,
                    visibility,
                    kind,
                ),
            )
            if row:
                row["review_kind"] = "create"
                queued.append(dict(row))
        return (queued, existing)

    async def _queue_update_for_existing_key(self, cand: dict[str, str], source_session: str) -> list[dict[str, Any]]:
        """A create-proposal whose key already exists is evaluated as an update against the real truth."""
        kind = str(cand.get("kind") or "entities").strip().lower()
        if kind not in VALID_TRUTH_KINDS:
            kind = "entities"
        row = await self.db.fetchone(
            "SELECT key, title, content FROM truth_facts WHERE key = %s AND COALESCE(kind, 'entities') = %s LIMIT 1",
            (cand.get("key") or "", kind),
        )
        if not row:
            return []
        proposal = await self._evaluate_truth_conflict(dict(row), cand["fact"])
        if not proposal:
            return []
        limits = self.policy_config.truth_limits
        allow = {str(k).strip().lower() for k in limits.legacy_allowlist}
        if len(proposal.get("proposed_content") or "") > int(limits.max_chars or 0) and str(row["key"]).lower() not in allow:
            logger.warning("truth_guard_proposal_too_long: %s collided-key merge proposal dropped", row["key"])
            return []
        if not cand.get("evidence"):
            proposal["reason"] = f"[待确认] {proposal.get('reason') or ''}".strip()  # §5.1
        existing_pending = await self.db.fetchone(
            "SELECT id FROM pending_truth_reviews WHERE target_key = %s AND COALESCE(kind, 'entities') = %s AND status = 'pending' LIMIT 1",
            (row["key"], kind),
        )
        if existing_pending:
            return []
        inserted = await self.db.fetchone(
            """
            INSERT INTO pending_truth_reviews (target_key, proposed_content, evidence_snippet, reason, source_session, kind)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, target_key, kind, status, reason
            """,
            (row["key"], proposal["proposed_content"], (cand["evidence"] or cand["fact"])[:300], proposal["reason"], source_session, kind),
        )
        return [dict(inserted)] if inserted else []

    async def check_and_queue_truth_conflicts(
        self,
        extracted_texts: Any,
        source_session: str,
        exclude_keys: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Detect candidate truth conflicts via per-key batching, LLM merge, and pending consolidation.

        B-R4: candidates may be `{fact, evidence}`; evidence becomes `evidence_snippet` (reason is
        prefixed ``[待确认]`` when empty); zero-recall candidates go through the create-proposal gate.
        """
        if not self.policy_config.truth_guard.enabled:
            return []

        excluded = {str(k).strip().lower() for k in (exclude_keys or []) if str(k).strip()}
        candidates = self._normalize_change_candidates(extracted_texts)
        limits = self.policy_config.truth_limits
        allow = {str(k).strip().lower() for k in limits.legacy_allowlist}

        truth_by_key: dict[str, dict[str, Any]] = {}
        cands_by_key: dict[str, list[dict[str, str]]] = {}
        unmatched: list[dict[str, str]] = []
        for cand in candidates:
            recalled = await self._recall_candidate_truths(cand["fact"])
            hit_any = False
            for truth in recalled:
                key = str(truth.get("key") or "")
                if not key or key.lower() in excluded:
                    continue
                hit_any = True
                if key not in truth_by_key:
                    truth_by_key[key] = truth
                    cands_by_key[key] = []
                if cand["fact"] not in [c["fact"] for c in cands_by_key[key]]:
                    cands_by_key[key].append(cand)
            if not hit_any:
                unmatched.append(cand)

        queued: list[dict[str, Any]] = []
        for key, cands in cands_by_key.items():
            truth = truth_by_key[key]
            truth_kind = str(truth.get("kind") or "entities").strip().lower()
            if truth_kind not in VALID_TRUTH_KINDS:
                truth_kind = "entities"
            combined_fact = cands[0]["fact"] if len(cands) == 1 else "\n".join(f"- {c['fact']}" for c in cands)
            evidence = " | ".join(c["evidence"] for c in cands if c["evidence"]).strip()
            snippet = (evidence or " | ".join(c["fact"] for c in cands))[:300]

            existing_pending = await self.db.fetchone(
                """
                SELECT id, proposed_content, reason, evidence_snippet
                FROM pending_truth_reviews
                WHERE target_key = %s AND COALESCE(kind, 'entities') = %s AND status = 'pending'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (key, truth_kind),
            )
            if (
                existing_pending
                and str(existing_pending.get("reason") or "").strip()
                and str(existing_pending.get("proposed_content") or "").strip()
            ):
                base_truth = {**truth, "content": str(existing_pending["proposed_content"])}
            else:
                base_truth = truth

            proposal = await self._evaluate_truth_conflict(base_truth, combined_fact)
            if not proposal:
                continue
            if len(proposal.get("proposed_content") or "") > int(limits.max_chars or 0) and key.lower() not in allow:
                logger.warning("truth_guard_proposal_too_long: %s merge proposal dropped", key)
                continue
            if not evidence:
                proposal["reason"] = f"[待确认] {proposal.get('reason') or ''}".strip()

            if existing_pending is not None:
                if str(existing_pending.get("proposed_content") or "").strip() == proposal["proposed_content"].strip():
                    continue
                prev_reason = str(existing_pending.get("reason") or "").strip()
                if prev_reason:
                    new_reason = proposal["reason"].strip()
                    merged_reason = prev_reason if (not new_reason or new_reason in prev_reason) else f"{prev_reason}；{new_reason}"
                    row = await self.db.fetchone(
                        """
                        UPDATE pending_truth_reviews
                        SET proposed_content = %s,
                            evidence_snippet = %s,
                            reason = %s,
                            source_session = %s,
                            created_at = NOW()
                        WHERE id = %s
                        RETURNING id, target_key, status, reason
                        """,
                        (
                            proposal["proposed_content"],
                            snippet,
                            merged_reason,
                            source_session,
                            existing_pending["id"],
                        ),
                    )
                    if row:
                        queued.append(dict(row))
                    continue

            row = await self.db.fetchone(
                """
                INSERT INTO pending_truth_reviews (target_key, proposed_content, evidence_snippet, reason, source_session, kind)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, target_key, kind, status, reason
                """,
                (
                    key,
                    proposal["proposed_content"],
                    snippet,
                    proposal["reason"],
                    source_session,
                    truth_kind,
                ),
            )
            if row:
                queued.append(dict(row))

        created, collided = await self._create_truth_proposals(unmatched, source_session, excluded)
        queued.extend(created)
        for cand in collided:
            # Key exists but recall missed it: evaluate as an update against the real truth.
            queued.extend(await self._queue_update_for_existing_key(cand, source_session))
        return queued

    async def add_memory(
        self,
        content: str,
        tags: list[str] | None = None,
        visibility: str = "private",
        source: str = "agent",
        kind: str = "cases",
        entity_path: str | None = None,
    ) -> dict[str, Any]:
        """Add one explicitly authored memory (MCP `memory_add`, L0 promotion, GC settlement).

        Thin compatibility wrapper over :meth:`add_episodic_facts`: same keyword contract and a
        ``results`` list for existing callers, plus the dedup counters.
        """
        result = await self.add_episodic_facts(
            [content],
            tags=tags,
            visibility=visibility,
            source=source,
            kind=kind,
            entity_path=entity_path or "",
        )
        resolved_ep = ""
        if result.items:
            meta = result.items[0].get("metadata") if isinstance(result.items[0], dict) else None
            if isinstance(meta, dict):
                resolved_ep = str(meta.get("entity_path") or "")
        return {
            "results": result.items,
            "added": result.added,
            "skipped_exact": result.skipped_exact,
            "skipped_near": result.skipped_near,
            "kind": kind if kind in VALID_C3_KINDS else "cases",
            "resolved_entity_path": resolved_ep,
        }

    async def _ensure_mem0_indexes(self) -> None:
        """Create the norm_hash and Phase 1A domain-model generated columns/indexes once the mem0 table exists."""
        if self._mem0_indexes_ready:
            return
        try:
            await self.db.execute(_MEM0_NORM_HASH_INDEX_SQL)
            for stmt in _MEM0_DOMAIN_MODEL_DDL:
                await self.db.execute(stmt)
        except Exception as exc:  # table not created yet on a fresh install; retried next write
            logger.debug("mem0 indexes not ready yet: %s", exc)
            return
        self._mem0_indexes_ready = True

    async def add_episodic_facts(
        self,
        facts: list[str | dict[str, Any]],
        *,
        tags: list[str] | None = None,
        visibility: str = "private",
        source: str,
        journal_prefix: str | None = None,
        kind: str = "cases",
        entity_path: str = "",
    ) -> AddFactsResult:
        """The only write path into C3: ``mem0.add(infer=False)`` behind a two-layer read-only dedup.

        xBrain (router / foreground agent / L0 settlement) has already decided *what* to remember,
        so mem0 is used purely as a vector store here. L1 drops exact repeats by normalised hash,
        L2 drops near-identical vectors whose numbers/identifiers/negations are all identical.
        Nothing is ever updated or deleted; archived rows never block a rewrite.
        """
        mem0 = self._get_mem0()
        result = AddFactsResult()
        default_kind = str(kind or "cases").strip().lower()
        if default_kind not in VALID_C3_KINDS:
            raise ValueError(f"Invalid C3 kind {kind!r}; expected one of {VALID_C3_KINDS}")

        parsed_facts: list[tuple[str, str, str]] = []
        for raw_item in facts or []:
            if isinstance(raw_item, dict):
                f_text = scrub_secrets(str(raw_item.get("fact") or raw_item.get("content") or "")).strip()
                raw_k = str(raw_item.get("kind") or default_kind).strip().lower()
                item_k = raw_k if raw_k in VALID_C3_KINDS else default_kind
                raw_ep = str(raw_item.get("entity_path") or entity_path or "").strip()
            else:
                f_text = scrub_secrets(str(raw_item)).strip()
                item_k = default_kind
                raw_ep = str(entity_path or "").strip()
            if f_text:
                parsed_facts.append((f_text, item_k, raw_ep))

        if mem0 is None or not parsed_facts:
            return result

        await self._ensure_mem0_indexes()
        norm_tags = [str(t).strip().lower() for t in (tags or []) if str(t).strip()]
        vis = "private" if ("work" in norm_tags or visibility not in ("private", "family")) else visibility
        meta_base = {"tags": norm_tags, "visibility": vis, "source": source}
        prefix = journal_prefix if journal_prefix is not None else f"[{source}]"
        journal_lines: list[str] = []

        for fact, item_k, raw_ep in parsed_facts:
            fact_hash = norm_hash(fact)
            if await self.db.fetchone(_L1_EXACT_SQL, (self.owner_id, fact_hash, vis)):
                result.skipped_exact += 1
                result.skipped.append({"fact": fact, "reason": "exact"})
                continue

            # Embed the raw sentence exactly as mem0 will store it, so the comparison stays in-vector-space.
            vec = await asyncio.to_thread(mem0.embedding_model.embed, fact, "add")
            neighbor = await self.db.fetchone(_L2_NEAR_SQL, (vec, self.owner_id, vis, vec))
            if (
                neighbor
                and float(neighbor.get("dist") if neighbor.get("dist") is not None else 1.0) < _L2_NEAR_DISTANCE
                and token_signature(fact) == token_signature(str(neighbor.get("data") or ""))
            ):
                result.skipped_near += 1
                result.skipped.append({"fact": fact, "reason": "near", "neighbor": str(neighbor.get("data") or "")})
                continue

            resolved_ep = await resolve_entity_path(self.db, raw_ep, allow_empty=True) if raw_ep else ""
            item_ep = resolved_ep or "inbox"
            meta = {**meta_base, "norm_hash": fact_hash, "kind": item_k, "entity_path": item_ep}
            res = await asyncio.to_thread(
                mem0.add,
                [{"role": "user", "content": fact}],
                user_id=self.owner_id,
                metadata=meta,
                infer=False,
            )
            for item in _extract_mem0_results(res):
                result.items.append(item)
                result.added += 1
                journal_lines.append(f"{prefix} [{item_k}:{item_ep}] {item.get('memory') or fact}")

        if result.skipped:
            journal_lines.append(f"{prefix} # dedup skipped exact={result.skipped_exact} near={result.skipped_near}")
        await asyncio.to_thread(self._append_journal, journal_lines)
        return result

    async def list_memories(
        self,
        query: str | None = None,
        tag: str | None = None,
        limit: int = 100,
        offset: int = 0,
        kind: str | None = None,
        scope: str | None = None,
        memory_id: str | None = None,
    ) -> dict[str, Any]:
        """List or search memories for the management console via own SQL (spec §4.2 / §10.1).

        Replaces ``mem0.get_all(top_k=100)``: archived rows are excluded, ``offset`` paginates,
        and ``total`` is the real count — the console used to show a hard-coded 100.
        """
        mem0 = self._get_mem0()
        if mem0 is None:
            return {"memories": [], "total": 0}
        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))
        q = (query or "").strip()
        tag_filter = (tag or "").strip().lower()
        where = ["payload->>'user_id' = %s", "COALESCE(payload->>'archived', 'false') <> 'true'"]
        params: list[Any] = [self.owner_id]
        if memory_id and str(memory_id).strip():
            where.append("id::text = %s")
            params.append(str(memory_id).strip())
        if tag_filter:
            where.append("payload->'tags' ? %s")
            params.append(tag_filter)
        if kind and str(kind).strip().lower() in VALID_C3_KINDS:
            where.append("COALESCE(payload->>'kind', 'cases') = %s")
            params.append(str(kind).strip().lower())
        elif not (memory_id and str(memory_id).strip()):
            where.append("COALESCE(payload->>'kind', 'cases') <> 'events'")
        if scope and str(scope).strip():
            resolved_scope = await resolve_entity_path(self.db, scope, allow_empty=True)
            if resolved_scope:
                where.append("(COALESCE(payload->>'entity_path', '') = %s OR starts_with(COALESCE(payload->>'entity_path', ''), %s))")
                params.extend([resolved_scope, f"{resolved_scope}/"])
        where_sql = " AND ".join(where)

        async def _normalize(row: dict[str, Any]) -> dict[str, Any]:
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            item_tags = [str(t).strip().lower() for t in (payload.get("tags") or []) if str(t).strip()]
            return {
                "id": str(row.get("id") or ""),
                "content": str(row.get("memory") or ""),
                "kind": str(payload.get("kind") or "cases"),
                "entity_path": str(payload.get("entity_path") or ""),
                "tags": item_tags,
                "visibility": str(payload.get("visibility") or "private"),
                "source": str(payload.get("source") or ""),
                "created_at": str(payload.get("created_at") or ""),
                "updated_at": str(payload.get("updated_at") or ""),
                "score": round(float(row.get("vec_score")), 4) if row.get("vec_score") is not None else None,
            }

        try:
            if q:
                like_pat = f"%{q}%"
                vec_lit: str | None = None
                try:
                    q_vec = await asyncio.to_thread(mem0.embedding_model.embed, q, "search")
                    if q_vec:
                        vec_lit = "[" + ",".join(f"{float(x):.8f}" for x in q_vec) + "]"
                except Exception as embed_exc:
                    logger.warning("list_memories embed failed, falling back to ILIKE: %s", embed_exc)

                if vec_lit:
                    rows = await self.db.fetchall(
                        f"""
                        SELECT id::text AS id, payload->>'data' AS memory,
                               1 - (vector <=> %s::vector) AS vec_score, payload
                        FROM {MEM0_COLLECTION_NAME}
                        WHERE {where_sql}
                          AND ((1 - (vector <=> %s::vector)) >= 0.30 OR payload->>'data' ILIKE %s)
                        ORDER BY
                          CASE WHEN payload->>'data' ILIKE %s THEN 0 ELSE 1 END,
                          vector <=> %s::vector
                        LIMIT 500
                        """,
                        (*params, vec_lit, vec_lit, like_pat, like_pat, vec_lit),
                    )
                else:
                    rows = await self.db.fetchall(
                        f"""
                        SELECT id::text AS id, payload->>'data' AS memory,
                               NULL::real AS vec_score, payload
                        FROM {MEM0_COLLECTION_NAME}
                        WHERE {where_sql} AND payload->>'data' ILIKE %s
                        ORDER BY COALESCE(payload->>'updated_at', payload->>'created_at', '') DESC
                        LIMIT 500
                        """,
                        (*params, like_pat),
                    )
                items = [await _normalize(r) for r in rows]
                return {"memories": items[safe_offset : safe_offset + safe_limit], "total": len(items)}
            total_row = await self.db.fetchone(f"SELECT COUNT(*) AS cnt FROM {MEM0_COLLECTION_NAME} WHERE {where_sql}", tuple(params))
            rows = await self.db.fetchall(
                f"""
                SELECT id::text AS id, payload->>'data' AS memory, NULL::real AS vec_score, payload
                FROM {MEM0_COLLECTION_NAME}
                WHERE {where_sql}
                ORDER BY COALESCE(payload->>'updated_at', payload->>'created_at', '') DESC
                LIMIT %s OFFSET %s
                """,
                (*params, safe_limit, safe_offset),
            )
            items = [await _normalize(r) for r in rows]
            return {"memories": items, "total": int((total_row or {}).get("cnt") or 0)}
        except Exception as exc:
            logger.debug("list_memories fallback (mem0 table not ready?): %s", exc)
            return {"memories": [], "total": 0}

    async def delete_memory(self, memory_id: str) -> bool:
        """Delete a Mem0 memory by ID; return False if missing."""
        mem0 = self._get_mem0()
        if mem0 is None:
            return False
        try:
            await asyncio.to_thread(mem0.delete, memory_id)
            return True
        except ValueError:
            return False

    async def search_memories(
        self,
        query: str,
        limit: int = 10,
        visibility_scope: str = "all",
    ) -> list[dict[str, Any]]:
        """Search Mem0 memories with optional family visibility filter."""
        mem0 = self._get_mem0()
        if mem0 is None:
            return []
        filters: dict[str, Any] = {"user_id": self.owner_id}
        if visibility_scope == "family":
            filters["visibility"] = "family"
        res = await asyncio.to_thread(mem0.search, query, top_k=limit, filters=filters)
        return _extract_mem0_results(res)

    async def record_router_failure(
        self,
        source_host: str,
        agent_type: str,
        session_id: str,
        fail_key: str,
        reason: str,
        *,
        max_retries: int = 3,
    ) -> tuple[bool, int]:
        """Count consecutive router failures for the *same* batch (spec §3.5).

        Returns ``(abandoned, attempt)``. The counter lives on the session's watermark row:
        a different ``fail_key`` restarts at 1; reaching ``max_retries`` means the batch is
        unrecoverable for now, so the counter is reset and the caller abandons it (HTTP 200
        ``abandoned``) instead of blocking the watermark forever.
        """
        row = await self.db.fetchone(
            """
            INSERT INTO session_watermarks
                (source_host, agent_type, session_id, file_path, last_line_offset, fail_count, fail_key, fail_reason)
            VALUES (%s, %s, %s, '', 0, 1, %s, %s)
            ON CONFLICT (source_host, agent_type, session_id) DO UPDATE SET
                fail_count = CASE WHEN session_watermarks.fail_key = EXCLUDED.fail_key
                                  THEN session_watermarks.fail_count + 1 ELSE 1 END,
                fail_key = EXCLUDED.fail_key,
                fail_reason = EXCLUDED.fail_reason,
                updated_at = NOW()
            RETURNING fail_count
            """,
            (source_host, agent_type, session_id, fail_key, str(reason or "")[:500]),
        )
        attempt = int((row or {}).get("fail_count") or 1)
        if attempt < max(1, int(max_retries or 1)):
            return (False, attempt)
        await self.db.execute(
            """
            UPDATE session_watermarks
               SET fail_count = 0, fail_key = '', fail_reason = '', updated_at = NOW()
             WHERE source_host = %s AND agent_type = %s AND session_id = %s
            """,
            (source_host, agent_type, session_id),
        )
        return (True, attempt)

    async def record_legacy_client_hit(self, source_host: str, agent_type: str, session_id: str) -> dict[str, Any]:
        """Count a request that used the pre-v2 scanner protocol (no explicit_writes) before rejecting it (§10.1 D1)."""
        row = await self.db.fetchone(
            """
            INSERT INTO legacy_client_hits (source_host, agent_type, session_id, hits)
            VALUES (%s, %s, %s, 1)
            ON CONFLICT (source_host, agent_type, session_id) DO UPDATE
               SET hits = legacy_client_hits.hits + 1, last_seen = NOW()
            RETURNING hits, last_seen
            """,
            (source_host, agent_type, session_id),
        )
        return dict(row) if row else {}

    async def get_watermarks(self, source_host: str) -> list[dict[str, Any]]:
        """Fetch all session watermarks for a given source_host."""
        rows = await self.db.fetchall(
            """
            SELECT agent_type, session_id, file_path, last_line_offset, last_sha256
            FROM session_watermarks
            WHERE source_host = %s
            """,
            (source_host,),
        )
        return [dict(r) for r in rows]

    async def find_rescan_suspects(self, source_host: str, limit: int = 200) -> list[dict[str, Any]]:
        """Sessions with watermarks under *other* hosts but none under `source_host` (P1.6 §3).

        A scanner that finds itself in this list is probably running under a renamed identity and
        about to re-read those sessions from line 0. This only observes — the identity pin in the
        scanner is the hard stop; the observation is the second line of defence.
        """
        rows = await self.db.fetchall(
            """
            SELECT DISTINCT ON (agent_type, session_id)
                   agent_type, session_id, source_host, last_line_offset, updated_at
            FROM session_watermarks
            WHERE source_host <> %s
              AND NOT EXISTS (
                  SELECT 1 FROM session_watermarks w
                  WHERE w.source_host = %s
                    AND w.agent_type = session_watermarks.agent_type
                    AND w.session_id = session_watermarks.session_id
              )
            ORDER BY agent_type, session_id, updated_at DESC
            LIMIT %s
            """,
            (source_host, source_host, int(limit)),
        )
        return [dict(r) for r in rows]

    async def upsert_watermark(
        self,
        source_host: str,
        agent_type: str,
        session_id: str,
        file_path: str,
        last_line_offset: int,
        last_sha256: str,
    ) -> dict[str, Any]:
        """Insert or update a session watermark row.

        Observation only (P1.6 §3): if this is the host's first watermark for the session while other
        hosts already have one, the response says so (`rescan_suspected` / `other_hosts`) so the
        scanner can warn. The watermark is always written.
        """
        try:
            known = [dict(r) for r in await self.db.fetchall(
                "SELECT source_host, last_line_offset FROM session_watermarks WHERE agent_type = %s AND session_id = %s",
                (agent_type, session_id),
            )]
        except Exception:  # observation must never break the watermark write
            known = []
        await self.db.execute(
            """
            INSERT INTO session_watermarks (source_host, agent_type, session_id, file_path, last_line_offset, last_sha256)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (source_host, agent_type, session_id) DO UPDATE
            SET file_path = EXCLUDED.file_path,
                last_line_offset = EXCLUDED.last_line_offset,
                last_sha256 = EXCLUDED.last_sha256,
                fail_count = 0,
                fail_key = '',
                fail_reason = '',
                updated_at = NOW()
            """,
            (source_host, agent_type, session_id, file_path, int(last_line_offset), last_sha256),
        )
        result: dict[str, Any] = {"status": "ok", "session_id": session_id, "last_line_offset": int(last_line_offset)}
        others = [str(r.get("source_host") or "") for r in known if r.get("source_host") != source_host]
        if others and not any(r.get("source_host") == source_host for r in known):
            result["rescan_suspected"] = True
            result["other_hosts"] = sorted({o for o in others if o})
            logger.warning(
                "rescan_suspected: host=%s agent=%s session=%s other_hosts=%s offset=%s",
                source_host, agent_type, session_id, result["other_hosts"], int(last_line_offset),
            )
        return result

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
        explicit_writes: dict[str, Any] | None = None,
        artifact_candidates: list[dict[str, Any]] | None = None,
        is_final_batch: bool = True,
        idle_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Delegate session ingestion to `CognitiveOrchestrator` while preserving legacy fallback."""
        from xbrain.orchestrator import CognitiveOrchestrator

        if self._orchestrator is None:
            self._orchestrator = CognitiveOrchestrator(
                mem_service=self,
                short_term_service=self.short_term_service,
                doc_service=self.doc_service,
                settings=self.settings,
                llm_router=self.llm_router,
            )
        else:
            self._orchestrator.short_term_service = self.short_term_service
            self._orchestrator.doc_service = self.doc_service
            self._orchestrator.llm_router = self.llm_router

        return await self._orchestrator.ingest_session(
            messages=messages,
            session_id=session_id,
            source_host=source_host,
            agent_type=agent_type,
            tags=tags,
            cwd=cwd,
            already_wrote_kb=already_wrote_kb,
            git_remote=git_remote,
            explicit_writes=explicit_writes,
            artifact_candidates=artifact_candidates,
            is_final_batch=is_final_batch,
            idle_minutes=idle_minutes,
        )

    async def manage_pending_truth(
        self,
        action: str,
        review_id: str | None = None,
        override_content: str | None = None,
        limit: int = 50,
        offset: int = 0,
        target_key: str | None = None,
    ) -> dict[str, Any]:
        """List, approve, or reject pending truth conflict reviews."""
        if action == "list":
            safe_limit = max(1, min(int(limit), 200))
            safe_offset = max(0, int(offset))
            clauses = ["ptr.status = 'pending'"]
            params: list[Any] = []
            if target_key and target_key.strip():
                clauses.append("ptr.target_key = %s")
                params.append(target_key.strip())
            params.extend([safe_limit, safe_offset])
            where_sql = " AND ".join(clauses)
            rows = await self.db.fetchall(
                f"""
                SELECT ptr.id::text AS id, ptr.target_key, COALESCE(ptr.kind, 'entities') AS kind,
                       ptr.proposed_content, ptr.evidence_snippet,
                       ptr.reason, ptr.source_session, ptr.created_at,
                       COALESCE(tf.title, ptr.proposed_title, ptr.target_key) AS current_title,
                       COALESCE(tf.content, '') AS current_content,
                       COALESCE(ptr.review_kind, 'update') AS review_kind,
                       COUNT(*) OVER () AS total_count
                FROM pending_truth_reviews ptr
                LEFT JOIN truth_facts tf
                  ON (tf.entity_path = ptr.target_key OR tf.key = ptr.target_key)
                 AND COALESCE(tf.kind, 'entities') = COALESCE(ptr.kind, 'entities')
                WHERE {where_sql}
                ORDER BY ptr.created_at DESC
                LIMIT %s OFFSET %s
                """,
                tuple(params),
            )
            total = int(rows[0].get("total_count") or len(rows)) if rows else 0
            clean_rows: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d.pop("total_count", None)
                clean_rows.append(d)
            return {"pending": clean_rows, "total": total}
        if not review_id:
            raise ValueError("review_id is required for approve/reject")
        row = await self.db.fetchone("SELECT * FROM pending_truth_reviews WHERE id = %s", (review_id,))
        if not row:
            raise ValueError(f"Review {review_id} not found")
        if action == "approve":
            row_kind = str(row.get("kind") or "entities").strip().lower()
            if row_kind not in VALID_TRUTH_KINDS:
                row_kind = "entities"
            cur = await self.truth_service.get(row["target_key"], kind=row_kind)
            is_create = not cur and str(row.get("review_kind") or "update") == "create"
            if cur:
                title = cur[0]["title"]
                tags = list(cur[0]["tags"])
                vis = cur[0]["visibility"]
            elif is_create:
                # §5.3: a create proposal carries its own metadata, never title=key / tags=[].
                title = str(row.get("proposed_title") or row["target_key"])
                tags = [str(t).strip().lower() for t in (row.get("proposed_tags") or []) if str(t).strip()]
                vis = str(row.get("proposed_visibility") or "private")
            else:
                title, tags, vis = row["target_key"], [], "private"
            if "work" in tags or row["target_key"].startswith(("work.", "work/")) or vis not in ("private", "family"):
                vis = "private"
            reason_suffix = f" ({row['reason']})" if row.get("reason") else ""
            final_content = (
                override_content.strip()
                if (override_content is not None and override_content.strip())
                else row["proposed_content"]
            )
            upsert_kwargs: dict[str, Any] = {}
            if row_kind != "entities":
                upsert_kwargs["kind"] = row_kind
            await self.truth_service.upsert(
                key=row["target_key"],
                title=title,
                content=final_content,
                tags=tags,
                visibility=vis,
                reason=f"approved_review:{review_id}{reason_suffix}",
                source="console",
                **upsert_kwargs,
            )
            await self.db.execute("UPDATE pending_truth_reviews SET status = 'approved' WHERE id = %s", (review_id,))
            res_dict: dict[str, Any] = {"status": "approved", "target_key": row["target_key"]}
            if row_kind != "entities":
                res_dict["kind"] = row_kind
            return res_dict
        if action == "reject":
            await self.db.execute("UPDATE pending_truth_reviews SET status = 'rejected' WHERE id = %s", (review_id,))
            return {"status": "rejected", "target_key": row["target_key"]}
        raise ValueError(f"Unsupported action: {action}")

    async def bulk_reject_reviews(
        self,
        review_ids: list[str] | None = None,
        target_key: str | None = None,
        legacy_empty_reason_only: bool = False,
    ) -> int:
        """Bulk-reject pending truth reviews matching at least one explicit filter."""
        clauses = ["status = 'pending'"]
        params: list[Any] = []
        has_filter = False
        if review_ids:
            clean_ids = [str(rid).strip() for rid in review_ids if str(rid).strip()]
            if clean_ids:
                clauses.append("id::text = ANY(%s)")
                params.append(clean_ids)
                has_filter = True
        if target_key and target_key.strip():
            clauses.append("target_key = %s")
            params.append(target_key.strip())
            has_filter = True
        if legacy_empty_reason_only:
            clauses.append("btrim(COALESCE(reason, '')) = ''")
            has_filter = True
        if not has_filter:
            raise ValueError("At least one bulk-reject filter is required")

        where_sql = " AND ".join(clauses)
        rows = await self.db.fetchall(
            f"UPDATE pending_truth_reviews SET status = 'rejected' WHERE {where_sql} RETURNING id::text AS id",
            tuple(params),
        )
        return len(rows)
