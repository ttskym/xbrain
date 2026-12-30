"""C3 sleep consolidation (design: docs/superpowers/specs/2026-12-05-c3-sleep-consolidation-design.md).

Periodically find memories that describe the same event/fact, merge them *losslessly* and let the
user approve the result in the inbox; the originals are soft-archived, never deleted.

Two lessons from the real store shape this module:

* A pure vector gate does not work — at 0.08 nothing is left (B-R6 archived everything closer than
  0.10), while true restatements sit at 0.15-0.30 next to thousands of "same project, different
  fact" pairs. So distance only *recalls* (``coarse_distance``) and a second signal (shared technical
  tokens or a shared source session) decides what becomes a candidate; the LLM + human approve.
* Pairs only, never connected components: 123 ARTEX memories form 674 pairs inside 0.30 and chaining
  them would glue different chapters together.

P2-1 ships recall, the queue, the strict merge, the lossless gate and the dry-run report. P2-2 adds
the approval transaction (`resolve_proposal`: one PG transaction writes the merged row, soft-archives
the originals and records the audit) and the per-signal bookkeeping the D2 calibration asked for. The
inbox UI is P2-3.

P2-4 adds the scheduled shape: `run()` (one enqueue → worker → ledger pass, `auto` = incremental plus a
full scan every `full_refresh_days`), the inbox-backlog gate before enqueueing, the reclaim of pairs a
crashed worker left in `processing`, the archive snapshot on every run row and `queue_outcomes` — the
per-signal fate of every queued pair, which the proposal calibration alone could not show.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from mem0.utils.lemmatization import lemmatize_for_bm25

from xbrain.config import MEM0_COLLECTION_NAME
from xbrain.mem_service import norm_hash, token_signature
from xbrain.policy import ConsolidationPolicy, PolicyConfig

logger = logging.getLogger(__name__)

WORKER_LOCK_KEY = 7920251  # xbrain_consolidation_worker; any constant int works for pg advisory locks
PROCESSING_TIMEOUT_HOURS = 2  # a pair left `processing` longer than this is reclaimed at the next worker start
RUN_MODES = ("auto", "incremental", "full")
SIGNAL_KINDS = ("token_and_session", "token_only", "same_session_only", "other")
QUEUE_STATUSES = ("queued", "processing", "done", "skipped", "failed", "expired")


# ---------------------------------------------------------------- daily in-server schedule (2026-12-30)

# Background consolidation runs started by the admin API or the in-server daily scheduler share this
# registry so a manual run and the scheduled one never overlap (the worker's PG advisory lock is the
# second line of defense).
RUN_TASKS: dict[str, asyncio.Task] = {}


def run_in_progress() -> bool:
    task = RUN_TASKS.get("consolidation")
    return task is not None and not task.done()


def consolidation_slot(now: datetime, daily_at: str) -> datetime:
    """The most recent ``daily_at`` (HH:MM, server local time) that has already passed."""
    hour, minute = (int(part) for part in str(daily_at).strip().split(":")[:2])
    local_now = now.astimezone()
    slot = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return slot if slot <= local_now else slot - timedelta(days=1)


def consolidation_due(now: datetime, daily_at: str, last_run_started_at: datetime | None) -> bool:
    """True when the latest scheduled slot has passed without any run starting since.

    No scheduler state is stored: restart, a missed slot and a changed ``daily_at`` all fall out of
    this one comparison against the newest ``consolidation_runs.started_at``.
    """
    if last_run_started_at is None:
        return True
    last = last_run_started_at if last_run_started_at.tzinfo else last_run_started_at.astimezone()
    return last < consolidation_slot(now, daily_at)


async def consolidation_daily_loop(
    svc: "ConsolidationService",
    *,
    startup_delay_seconds: float = 30.0,
    interval_seconds: float = 60.0,
    now: Callable[[], datetime] | None = None,
    is_busy: Callable[[], bool] | None = None,
) -> None:
    """In-server daily scheduler: run one ``auto`` pass per day at policy ``daily_at``.

    Every tick recomputes "is the latest slot due" from the run ledger, so there is no in-memory
    schedule: a restart after a missed slot catches up on its first tick, and a changed ``daily_at``
    takes effect on the next tick. Errors are logged, never fatal to the loop.
    """
    busy_check = is_busy or run_in_progress
    clock = now or (lambda: datetime.now(timezone.utc))
    logger.info("consolidation daily scheduler started (interval=%.0fs, startup_delay=%.0fs)",
                interval_seconds, startup_delay_seconds)
    if startup_delay_seconds > 0:
        await asyncio.sleep(startup_delay_seconds)
    while True:
        try:
            policy = svc.policy
            if policy.enabled and not busy_check():
                row = await svc.db.fetchone("SELECT max(started_at) AS last FROM consolidation_runs")
                last = (row or {}).get("last")
                if consolidation_due(clock(), policy.daily_at, last):
                    report = await svc.run("auto", force=False)
                    logger.info(
                        "consolidation daily scheduler ran: run=%s processed=%s proposals=%s auto_approved=%s paused=%s",
                        report.get("run_id"), report.get("processed"), report.get("proposals"),
                        report.get("auto_approved"), report.get("paused_reason") or "-",
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("consolidation daily scheduler tick failed")
        await asyncio.sleep(interval_seconds)


class ConsolidationError(Exception):
    """A refused resolve/run; `status` is the HTTP code the admin API maps it to."""

    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.status = int(status)
        self.code = str(code)
        self.detail = str(detail)


def signal_kind_of(signals: list[str]) -> str:
    """D2 bookkeeping: which second signal let the pair in."""
    has_token = any(str(s).startswith("shared_technical_tokens") for s in signals)
    has_session = "same_session" in signals
    if has_token and has_session:
        return "token_and_session"
    if has_token:
        return "token_only"
    if has_session:
        return "same_session_only"
    return "other"


def watermark_since(state: Any) -> str | None:
    """Watermarks are stored as {"at": iso}; tolerate a bare string or nothing."""
    if isinstance(state, dict):
        state = state.get("at")
    return str(state) if state else None


def full_refresh_due(last_full_at: str | None, now: datetime | None = None, days: int = 30) -> tuple[bool, str]:
    """`auto` runs a full scan when the last one is missing, unreadable or older than `days`.

    Exactly `days` old still counts as fresh (strictly older), so a daily 04:17 job that wrote the
    watermark at 04:17 does not flip to "due" on day 30 and again on day 31 by accident.
    """
    if not last_full_at:
        return True, "never"
    try:
        last = datetime.fromisoformat(str(last_full_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return True, "unreadable"
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    age_days = (now - last).total_seconds() / 86400.0
    if age_days > max(1, int(days)):
        return True, f"older_than_{int(days)}d"
    return False, ""


def tally_queue_outcomes(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per second-signal kind, how the queued pairs ended (design §11.1).

    `rows` are `(status, signals, cnt, lossless)` groups of `c3_consolidation_queue`; `lossless` is the
    share of a group whose `last_error` says the deterministic lossless gate turned the merge down.
    `proposal_rate` = done / (done + skipped + failed): of the pairs the worker settled, the share that
    became inbox proposals. Pairs the gate or the LLM turned down never reach the proposal calibration,
    which is exactly the denominator D2 asked for before automatic mode (D3) is switched on.
    """
    out = {k: {"signal_kind": k, **{s: 0 for s in QUEUE_STATUSES}, "skipped_lossless": 0, "total": 0, "proposal_rate": None} for k in SIGNAL_KINDS}
    for r in rows:
        kind = signal_kind_of(_signals_of(r.get("signals")))
        t = out[kind]
        status = str(r.get("status") or "")
        n = int(r.get("cnt") or 0)
        if status in t:
            t[status] += n
        t["total"] += n
        if status == "skipped":
            t["skipped_lossless"] += int(r.get("lossless") or 0)
    for t in out.values():
        settled = t["done"] + t["skipped"] + t["failed"]
        t["proposal_rate"] = round(t["done"] / settled, 3) if settled else None
    return list(out.values())


def _signals_of(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (TypeError, ValueError):
            raw = []
    return [str(s) for s in raw if s] if isinstance(raw, list) else []


def _visibility_of(sources: list[dict[str, Any]]) -> str:
    """Strictest wins: a `work` tag or any private source makes the merged memory private."""
    for p in sources:
        tags = {str(t).lower() for t in (p.get("tags") or []) if isinstance(t, str)}
        if str(p.get("visibility") or "private") == "private" or "work" in tags:
            return "private"
    return "family"


def build_merged_payload(content: str, sources: list[dict[str, Any]], source_ids: list[str], *, run_id: str | None = None) -> dict[str, Any]:
    """The mem0-shaped payload of a merged memory (design §6.4).

    Written by our own transaction, never through `mem0.add` (which would run the online L1/L2
    dedup against the very originals this merge is about to archive). Lineage is flattened to the
    original ids; sessions and tags are unions so the second signal keeps working for leftovers.
    """
    owners = {str(p.get("user_id") or "") for p in sources}
    if len(owners) != 1 or not owners.pop():
        raise ConsolidationError(422, "user_mismatch", "source memories belong to different owners")
    now = datetime.now(timezone.utc).isoformat()
    merged_from: list[str] = []
    sessions: list[str] = []
    tags: list[str] = []
    for sid, p in zip(source_ids, sources):
        lineage = lineage_of(p)
        merged_from.extend(lineage or [sid])
        sessions.extend(source_sessions_of(p))
        tags.extend(str(t) for t in (p.get("tags") or []) if isinstance(t, str) and t)
    ep_counts = Counter(
        ep
        for p in sources
        if (ep := str(p.get("entity_path") or "").strip().strip("/")) and ep.lower() != "inbox"
    )
    entity_path = ep_counts.most_common(1)[0][0] if ep_counts else ""

    valid_kinds = ("cases", "patterns", "events")
    raw_kinds = [str(p.get("kind") or "").strip().lower() for p in sources]
    if "patterns" in raw_kinds:
        kind = "patterns"
    else:
        kind = next((k for k in raw_kinds if k in valid_kinds), "cases")

    return {
        "data": content,
        "user_id": (sources[0].get("user_id") or ""),
        "role": "user",
        "source": f"consolidation:{run_id or 'manual'}",
        "kind": kind,
        "entity_path": entity_path,
        "hash": hashlib.md5(content.encode("utf-8")).hexdigest(),
        "text_lemmatized": lemmatize_for_bm25(content),
        "norm_hash": norm_hash(content),
        "visibility": _visibility_of(sources),
        "tags": sorted(dict.fromkeys(tags)),
        "merged_from": sorted(dict.fromkeys(merged_from)),
        "source_sessions": sorted(dict.fromkeys(sessions)),
        "created_at": now,
        "updated_at": now,
    }

# ---------------------------------------------------------------- text → tokens

_PATH_RE = re.compile(r"(?<![\w.])(?:~|\.{1,2})?/(?:[\w.\-]+/)*[\w.\-]+")
_FLAG_RE = re.compile(r"(?<![\w-])--?[A-Za-z][\w\-]*")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_VERSION_RE = re.compile(r"\b[vV]?\d+(?:\.\d+)+\b")
_NUMBER_RE = re.compile(r"\b\d{2,}\b")
# ASCII-only on purpose: Python's \w matches CJK, so "PPT细节" would become one token and "PPT" could
# never be found again in a merged text where it is followed by Chinese.
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_\-]*")
_STOPWORDS = frozenset(
    "about after also although among and any are because been before both but can could did does doing done "
    "down each else ever every for from had has have having her him his how into its just let may more most much "
    "must nor not off once only or other our out over own same shall she should since some such than that the "
    "their them then there these they this those though through too under until upon use used very was way we "
    "were what when where which while who whom why will with within without would you your".split()
)


def technical_tokens(text: str) -> frozenset[str]:
    """Tokens that tie two notes to the *same* thing: paths, commands/flags, dates, versions/ IPs,
    numbers and identifiers of 4+ letters — never ordinary words or CJK."""
    t = str(text or "")
    out: set[str] = set()
    for m in _PATH_RE.finditer(t):
        path = m.group(0).lower()
        out.add(path)
        out.update(c for c in re.split(r"[/.]", path) if len(c) >= 4)
    out.update(m.group(0).lower() for m in _FLAG_RE.finditer(t))
    out.update(m.group(0).lower() for m in _DATE_RE.finditer(t))
    for m in _VERSION_RE.finditer(t):
        v = m.group(0).lower()
        out.add(v)
        out.add(v[1:] if v.startswith("v") else f"v{v}")  # "1.2.3" and "v1.2.3" are the same version
    out.update(m.group(0) for m in _NUMBER_RE.finditer(t))
    out.update(w.lower() for w in _WORD_RE.findall(t) if len(w) >= 4 and w.lower() not in _STOPWORDS)
    return frozenset(out)


def loss_tokens(text: str) -> frozenset[str]:
    """Everything a lossless merge must preserve: technical tokens plus `token_signature`'s numbers,
    ASCII identifiers and negation words."""
    numbers, _identifiers, negations = token_signature(text)
    ascii_ids = {w.lower() for w in _WORD_RE.findall(text)}
    return technical_tokens(text) | ascii_ids | frozenset(numbers) | frozenset(negations)


def lossless_missing(originals: list[str], merged: str) -> list[str]:
    """Tokens present in the originals but absent from the merged text (empty list = lossless)."""
    required: set[str] = set()
    for o in originals:
        required |= loss_tokens(o)
    return sorted(required - loss_tokens(merged))


def source_sessions_of(payload: dict[str, Any]) -> set[str]:
    """Sessions a memory came from. Merged memories carry `source_sessions`; plain ones are parsed
    from `source` = host:agent:session."""
    raw = payload.get("source_sessions")
    if isinstance(raw, list) and raw:
        return {str(s) for s in raw if str(s).strip()}
    parts = str(payload.get("source") or "").split(":")
    return {parts[2]} if len(parts) >= 3 and parts[2].strip() else set()


def lineage_of(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("merged_from")
    return [str(x) for x in raw if str(x)] if isinstance(raw, list) else []


def _parse_ts(value: Any, default: datetime) -> datetime:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- pairs


def pair_fingerprint(left_id: str, right_id: str) -> str:
    return hashlib.sha256("|".join(sorted((str(left_id), str(right_id)))).encode("utf-8")).hexdigest()


def cluster_fingerprint(member_ids: list[str]) -> str:
    """Order-insensitive fingerprint of a cluster (replaces the pair fingerprint for new rows)."""
    return hashlib.sha256("|".join(sorted(str(x) for x in member_ids)).encode("utf-8")).hexdigest()


def build_clusters(edges: list[tuple[str, str, float]], *, max_cluster_size: int) -> list[dict[str, Any]]:
    """Connected components over the recall edges; components over the cap keep the core around the
    most central member (smallest mean distance to the others) so unrelated notes are not glued."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for a, b, _ in edges:
        union(a, b)
    groups: dict[str, list[str]] = {}
    for node in parent:
        groups.setdefault(find(node), []).append(node)

    out: list[dict[str, Any]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        if len(members) > max_cluster_size:
            member_set = set(members)
            inner = [(a, b, float(d)) for a, b, d in edges if a in member_set and b in member_set]
            dist_sum: dict[str, float] = {m: 0.0 for m in members}
            dist_cnt: dict[str, int] = {m: 0 for m in members}
            for a, b, d in inner:
                dist_sum[a] += d
                dist_sum[b] += d
                dist_cnt[a] += 1
                dist_cnt[b] += 1
            center = min(members, key=lambda m: (dist_sum[m] / max(1, dist_cnt[m]), m))
            neighbors = sorted(
                (d, b if a == center else a) for a, b, d in inner if a == center or b == center
            )
            picked = [center] + [n for _, n in neighbors[: max_cluster_size - 1]]
            members = sorted(set(picked))
        member_set = set(members)
        inner = [(a, b, float(d)) for a, b, d in edges if a in member_set and b in member_set]
        max_d = max((d for _, _, d in inner), default=0.0)
        out.append({"member_ids": sorted(members), "distance": round(max_d, 6), "signals": []})
    out.sort(key=lambda c: c["distance"])
    return out


def pair_priority(distance: float, newest_created_at: datetime, attempts: int = 0, now: datetime | None = None) -> float:
    """Lower = first (design §8, v3): distance dominates, freshness helps, failed attempts push back."""
    now = now or datetime.now(timezone.utc)
    age_days = max(0.0, (now - newest_created_at).total_seconds() / 86400.0)
    return float(distance) - 0.02 * (0.5 ** (age_days / 30.0)) + 0.01 * min(int(attempts), 5)


def second_signals(
    left_text: str, left_payload: dict[str, Any], right_text: str, right_payload: dict[str, Any], policy: ConsolidationPolicy
) -> list[str]:
    signals: list[str] = []
    shared = technical_tokens(left_text) & technical_tokens(right_text)
    if len(shared) >= policy.min_shared_technical_tokens:
        signals.append(f"shared_technical_tokens:{len(shared)}")
    if policy.allow_same_session and source_sessions_of(left_payload) & source_sessions_of(right_payload):
        signals.append("same_session")
    return signals


@dataclass
class Candidate:
    left_id: str
    right_id: str
    distance: float
    signals: list[str] = field(default_factory=list)
    priority: float = 0.0
    fingerprint: str = ""
    member_ids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.member_ids:
            self.member_ids = sorted({str(self.left_id), str(self.right_id)})
        if not self.fingerprint:
            self.fingerprint = cluster_fingerprint(self.member_ids)


# ---------------------------------------------------------------- strict merge + gate

DISTILL_MERGE_SYSTEM_PROMPT = (
    "You merge several memory notes that describe the same event or fact into ONE distilled note. "
    "Answer in strict JSON only:\n"
    '{"merged_content": "...", "confidence": 0.0-1.0, "conflicts": [{"slot": "...", "values": ["...", "..."]}], "notes": ""}\n'
    "Rules:\n"
    "1. merged_content is a DISTILLED CONCLUSION, not a concatenation: keep the final state/decision, still-valid key "
    "details (dates, numbers, paths, commands, names, constraints), and a one-sentence correction history if something "
    "changed ('此前以为 X，实际是 Y'); drop duplicate wording and process detail; never invent facts not in the notes.\n"
    "2. Target about {target} characters (Chinese) — shorter is fine, never exceed {limit}.\n"
    "3. Write in the majority language of the notes; keep technical identifiers verbatim.\n"
    "4. Notes about different things (same topic, different events) are NOT a conflict: set confidence <= 0.3 and "
    "merged_content to \"\".\n"
    "5. A conflict is the same slot with contradictory or evolving values: report it in `conflicts` with a concise "
    "natural-language `slot` (NEVER raw English snake_case), 1-2 clear sentences in `notes` explaining what "
    "changed/conflicted and which conclusion is recommended, and ALWAYS provide a clean editable draft in "
    "`merged_content` (prefer the more concrete/verified/newer conclusion, keep non-conflicting details). Set confidence >= 0.8.\n"
    "6. Otherwise set conflicts to [] and confidence to how sure you are that the notes describe the same thing."
)
STRICT_MERGE_SYSTEM_PROMPT = DISTILL_MERGE_SYSTEM_PROMPT  # backward-compatible name

CONFLICT_TRUTH_REFINE_PROMPT = (
    "You are refining a memory merge conflict using current authoritative truths (C1) as read-only context. "
    "Answer in strict JSON only:\n"
    '{"merged_content": "...", "confidence": 0.9, "conflicts": [{"slot": "...", "values": ["...", "..."]}], "notes": "..."}\n'
    "Rules:\n"
    "1. Write in the majority language of the two memories; keep technical identifiers verbatim.\n"
    "2. Keep `conflicts` with concise natural-language `slot` phrases.\n"
    "3. In `notes`, write 1-2 clear sentences explaining the conflict/evolution in plain language and how it aligns with "
    "`current_authoritative_truths`.\n"
    "4. In `merged_content`, write a clean, ready-to-approve merged conclusion aligned with the newer memory and "
    "`current_authoritative_truths` (preserving key dates, components, and constraints)."
)


@dataclass
class MergeResult:
    status: str  # pending | needs_decision | rejected
    content: str
    reason: str
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def classify_merge(
    *, parsed: dict[str, Any], originals: list[str], lineage: int, policy: ConsolidationPolicy, min_confidence: float | None = None
) -> MergeResult:
    """Decide what a parsed LLM merge becomes (design 2026-12-30: distill). Order matters: conflicts
    and an empty draft need a human; length / confidence / lineage only flag. A distilled note no
    longer has to keep every token of the originals (lossless_missing is recorded, not enforced)."""
    content = str(parsed.get("merged_content") or "").strip()
    conflicts = [c for c in (parsed.get("conflicts") or []) if isinstance(c, dict)]
    notes = str(parsed.get("notes") or "").strip()
    try:
        confidence = float(parsed.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.0
    if conflicts:
        slots = ",".join(str(c.get("slot") or "?") for c in conflicts)
        reason = f"conflict:{slots} — {notes}" if notes else f"conflict:{slots}"
        return MergeResult("needs_decision", content, reason, conflicts)
    if not content:
        return MergeResult("needs_decision", "", "no_content", conflicts)
    missing = lossless_missing(originals, content)
    if len(content) > policy.merge_max_chars:
        return MergeResult("needs_decision", content, "too_long", conflicts, missing)
    if confidence < (policy.min_confidence if min_confidence is None else min_confidence):
        return MergeResult("needs_decision", content, f"low_confidence:{confidence:.2f}", conflicts, missing)
    if lineage > policy.max_lineage:
        return MergeResult("needs_decision", content, f"lineage_exceeded:{lineage}", conflicts, missing)
    return MergeResult("pending", content, "", conflicts, missing)


def _strip_json_fences(raw: str) -> str:
    s = str(raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    return s


# ---------------------------------------------------------------- service


class ConsolidationService:
    """Recall → queue → strict merge → proposal. Reads/writes only the consolidation tables and
    reads `xbrain_mem0`; it never touches memories themselves (approval is P2-2)."""

    def __init__(
        self,
        db: Any,
        policy: ConsolidationPolicy | PolicyConfig,
        llm: Any = None,
        embedder: Any = None,
        mem: Any = None,
        now: Any = None,
    ) -> None:
        self.db = db
        self.mem = mem  # MemService: D7 physical delete through mem0 (history kept)
        self._policy_cfg = policy if isinstance(policy, PolicyConfig) else PolicyConfig(consolidation=policy)
        self.policy = self._policy_cfg.consolidation
        # `embed_passages(texts) -> list[list[float]]`; approval recomputes the merged row's vector
        self.embedder = embedder
        # router-shaped async callable: llm(payload: dict, task_type: str) -> dict(choices=...)
        self.llm = llm
        self._now = now or (lambda: datetime.now(timezone.utc))

    @property
    def policy_config(self) -> PolicyConfig:
        return self._policy_cfg

    @policy_config.setter
    def policy_config(self, cfg: PolicyConfig) -> None:
        self._policy_cfg = cfg
        self.policy = cfg.consolidation

    # ---- recall

    async def knn_pairs(self, since: str | None = None, top_k: int | None = None) -> list[dict[str, Any]]:
        """Each active memory's nearest active neighbours via the HNSW index (lateral top-k)."""
        since = (since or "").strip() or None
        sql = f"""
            SELECT a.id::text AS left_id, b.id::text AS right_id, (a.vector <=> b.vector) AS dist
            FROM {MEM0_COLLECTION_NAME} a
            JOIN LATERAL (
                SELECT id, vector
                FROM {MEM0_COLLECTION_NAME} b
                WHERE b.id <> a.id
                  AND COALESCE(b.payload->>'archived', 'false') <> 'true'
                  AND COALESCE(b.payload->>'kind', 'cases') <> 'events'
                ORDER BY b.vector <=> a.vector
                LIMIT %s
            ) b ON true
            WHERE COALESCE(a.payload->>'archived', 'false') <> 'true'
              AND COALESCE(a.payload->>'kind', 'cases') <> 'events'
              -- since: incremental watermark (memories created/updated at or after it); NULL = full scan
              AND (%s::text IS NULL OR COALESCE(a.payload->>'updated_at', a.payload->>'created_at', '') >= %s::text)
        """
        rows = await self.db.fetchall(sql, (int(top_k or self.policy.knn_top_k), since, since))
        best: dict[tuple[str, str], float] = {}
        for r in rows:
            a, b = str(r["left_id"]), str(r["right_id"])
            key = (a, b) if a < b else (b, a)
            d = float(r["dist"])
            if key not in best or d < best[key]:
                best[key] = d
        return [{"left_id": k[0], "right_id": k[1], "dist": d} for k, d in best.items()]

    async def load_payloads(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        ids = [i for i in dict.fromkeys(str(x) for x in ids) if i]
        if not ids:
            return {}
        rows = await self.db.fetchall(
            f"SELECT id::text AS id, payload FROM {MEM0_COLLECTION_NAME} WHERE id = ANY(%s::uuid[])", (ids,)
        )
        return {str(r["id"]): dict(r["payload"] or {}) for r in rows}

    async def build_candidates(
        self, mode: str, *, since: str | None = None, limit: int | None = None
    ) -> dict[str, Any]:
        """Recall pairs, apply the second signal, cluster connected members, prioritise.

        Pure read. `candidates` are clusters (design 2026-12-30): one proposal per cluster instead of
        one per pair. A 2-member cluster is the old pair, so existing 2-member assertions still hold.
        """
        pairs = await self.knn_pairs(since=since if mode == "incremental" else None)
        within = [p for p in pairs if p["dist"] <= self.policy.coarse_distance]
        payloads = await self.load_payloads([p["left_id"] for p in within] + [p["right_id"] for p in within])
        now = self._now()
        edges: list[tuple[str, str, float]] = []
        edge_signals: dict[tuple[str, str], list[str]] = {}
        for p in within:
            lp, rp = payloads.get(p["left_id"]), payloads.get(p["right_id"])
            if not lp or not rp:
                continue
            sigs = second_signals(str(lp.get("data") or ""), lp, str(rp.get("data") or ""), rp, self.policy)
            if not sigs:
                continue
            key = tuple(sorted((p["left_id"], p["right_id"])))
            edges.append((p["left_id"], p["right_id"], float(p["dist"])))
            edge_signals[key] = sigs
        clusters = build_clusters(edges, max_cluster_size=self.policy.max_cluster_size)
        cands: list[Candidate] = []
        signal_counts: dict[str, int] = {}
        for cl in clusters:
            members = cl["member_ids"]
            sigs: list[str] = []
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    sigs.extend(edge_signals.get((members[i], members[j]), []))
            sigs = list(dict.fromkeys(sigs))
            if not sigs:
                continue
            newest = max(
                (_parse_ts(payloads.get(m, {}).get("created_at"), now) for m in members), default=now
            )
            cands.append(Candidate(
                members[0], members[1] if len(members) > 1 else members[0], cl["distance"], sigs,
                pair_priority(cl["distance"], newest, 0, now), member_ids=members,
            ))
            for s in sigs:
                name = s.split(":")[0]
                signal_counts[name] = signal_counts.get(name, 0) + 1
        cands.sort(key=lambda c: (c.priority, c.fingerprint))
        cap = int(limit if limit is not None else self.policy.full_enqueue_limit)
        hist = self._histogram(within)
        return {
            "candidates": cands[:cap],
            "stats": {
                "mode": mode,
                "pairs_scanned": len(pairs),
                "within_coarse": len(within),
                "with_signal": len(cands),
                "clusters": len(cands),
                "by_signal": signal_counts,
                "distance_hist": hist,
            },
        }

    @staticmethod
    def _histogram(pairs: list[dict[str, Any]]) -> dict[str, int]:
        buckets = [("<=0.05", 0.05), ("<=0.10", 0.10), ("<=0.15", 0.15), ("<=0.20", 0.20), ("<=0.25", 0.25), ("<=0.30", 0.30)]
        out: dict[str, int] = {}
        for label, bound in buckets:
            out[label] = sum(1 for p in pairs if float(p["dist"]) <= bound)
        return out

    # ---- queue

    async def enqueue(self, candidates: list[Candidate]) -> int:
        """Insert candidates; a pair already queued/processing is a no-op (partial unique index)."""
        inserted = 0
        sql = (
            "INSERT INTO c3_consolidation_queue (fingerprint, left_id, right_id, distance, signals, priority, member_ids) "
            "VALUES (%s, %s::uuid, %s::uuid, %s, %s::jsonb, %s, %s::uuid[]) "
            "ON CONFLICT (fingerprint) WHERE status IN ('queued','processing') DO NOTHING RETURNING id"
        )
        for c in candidates:
            row = await self.db.fetchone(
                sql, (c.fingerprint, c.left_id, c.right_id, float(c.distance), json.dumps(c.signals, ensure_ascii=False), float(c.priority), c.member_ids)
            )
            if row:
                inserted += 1
        return inserted

    async def expire_stale(self) -> int:
        sql = (
            "UPDATE c3_consolidation_queue SET status = 'expired', processed_at = now() "
            "WHERE status = 'queued' AND enqueued_at < now() - (%s || ' days')::interval RETURNING id"
        )
        rows = await self.db.fetchall(sql, (int(self.policy.queue_ttl_days),))
        return len(rows)

    async def reclaim_stale_processing(self) -> int:
        """Send pairs a crashed worker left `processing` past the timeout back to `queued` (design §8).

        Runs first thing under the worker lock, so a row another worker legitimately owns is never
        touched: that worker holds the lock, and we would have returned `worker_lock_held` above.
        The attempt is counted so the retry sorts behind pairs that never failed.
        """
        sql = (
            "UPDATE c3_consolidation_queue SET status = 'queued', attempts = attempts + 1, last_error = 'reclaimed_stale_processing' "
            "WHERE status = 'processing' AND COALESCE(processed_at, enqueued_at) < now() - (%s || ' hours')::interval RETURNING id"
        )
        rows = await self.db.fetchall(sql, (PROCESSING_TIMEOUT_HOURS,))
        if rows:
            logger.warning("consolidation: reclaimed %d queue pair(s) stuck in processing for over %d hours", len(rows), PROCESSING_TIMEOUT_HOURS)
        return len(rows)

    async def stale_processing_count(self) -> int:
        """How many `processing` pairs the next worker start would reclaim (read-only; for the dry-run plan)."""
        row = await self.db.fetchone(
            "SELECT count(*) AS cnt FROM c3_consolidation_queue "
            "WHERE status = 'processing' AND COALESCE(processed_at, enqueued_at) < now() - (%s || ' hours')::interval",
            (PROCESSING_TIMEOUT_HOURS,),
        )
        return int((row or {}).get("cnt") or 0)

    async def inbox_backlog(self) -> int:
        row = await self.db.fetchone(
            "SELECT count(*) AS cnt FROM pending_memory_merges WHERE status IN ('pending','needs_decision')"
        )
        return int((row or {}).get("cnt") or 0)

    async def queue_depth(self) -> int:
        row = await self.db.fetchone("SELECT count(*) AS cnt FROM c3_consolidation_queue WHERE status = 'queued'")
        return int((row or {}).get("cnt") or 0)

    # ---- worker

    async def _fetch_related_truths(self, text: str, limit: int = 2) -> list[dict[str, str]]:
        """Fetch top active C1 truths for conflict refinement; best-effort and read-only."""
        if self.embedder is None or self.db is None:
            return []
        try:
            vecs = await self.embedder.embed_passages([text[:1000]])
            if not vecs:
                return []
            q_vec = vecs[0]
            rows = await self.db.fetchall(
                "SELECT key, title, content, (embedding <=> %s::vector) AS dist "
                "FROM truth_facts WHERE status = 'active' AND embedding IS NOT NULL "
                "ORDER BY embedding <=> %s::vector LIMIT %s",
                (q_vec, q_vec, limit),
            )
            out: list[dict[str, str]] = []
            for r in rows or []:
                dist = float(r.get("dist") if r.get("dist") is not None else 1.0)
                if dist <= 0.45:
                    out.append(
                        {
                            "key": str(r.get("key") or ""),
                            "title": str(r.get("title") or ""),
                            "content": str(r.get("content") or "")[:600],
                        }
                    )
            return out
        except Exception as exc:
            logger.debug("consolidation truth enrichment skipped: %s", exc)
            return []

    async def merge_group(self, members: list[tuple[str, dict[str, Any]]]) -> MergeResult:
        """Merge N memories of one cluster into one distilled note (design 2026-12-30)."""
        if self.llm is None:
            raise RuntimeError("consolidation worker has no LLM (router) configured")
        originals = [str(p.get("data") or "") for _, p in members]
        lineage = sum((len(lineage_of(p)) or 1) for _, p in members)
        user_payload = {
            "memories": [
                {"id": mid[:8], "text": str(p.get("data") or ""), "source": p.get("source"), "created_at": p.get("created_at")}
                for mid, p in members
            ]
        }
        system = DISTILL_MERGE_SYSTEM_PROMPT.replace("{target}", str(self.policy.merge_target_chars)).replace(
            "{limit}", str(self.policy.merge_max_chars)
        )
        resp = await self.llm(
            {
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.0,
            },
            task_type="bulk_ingest",
        )
        raw = ((resp or {}).get("choices") or [{}])[0].get("message", {}).get("content", "")
        parsed = json.loads(_strip_json_fences(raw))
        if not isinstance(parsed, dict):
            raise ValueError("merge output is not a JSON object")
        result = classify_merge(parsed=parsed, originals=originals, lineage=lineage, policy=self.policy)
        if result.status == "needs_decision" and result.conflicts:
            truths = await self._fetch_related_truths("\n".join(originals))
            if truths:
                refine_payload = {
                    **user_payload,
                    "detected_conflicts": result.conflicts,
                    "current_authoritative_truths": truths,
                }
                refine_messages = [
                    {"role": "system", "content": CONFLICT_TRUTH_REFINE_PROMPT},
                    {"role": "user", "content": json.dumps(refine_payload, ensure_ascii=False)},
                ]
                try:
                    try:
                        r_resp = await self.llm(
                            {"messages": refine_messages, "response_format": {"type": "json_object"}, "temperature": 0.0},
                            task_type="reasoning",
                        )
                    except Exception:
                        r_resp = await self.llm(
                            {"messages": refine_messages, "response_format": {"type": "json_object"}, "temperature": 0.0},
                            task_type="bulk_ingest",
                        )
                    r_raw = ((r_resp or {}).get("choices") or [{}])[0].get("message", {}).get("content", "")
                    r_parsed = json.loads(_strip_json_fences(r_raw))
                    if isinstance(r_parsed, dict):
                        if not r_parsed.get("conflicts"):
                            r_parsed["conflicts"] = result.conflicts
                        refined = classify_merge(parsed=r_parsed, originals=originals, lineage=lineage, policy=self.policy)
                        result = MergeResult(
                            "needs_decision",
                            refined.content or result.content,
                            refined.reason or result.reason,
                            refined.conflicts or result.conflicts,
                        )
                except Exception as exc:
                    logger.debug("consolidation conflict refinement failed: %s", exc)
        return result

    async def merge_pair(self, left: dict[str, Any], right: dict[str, Any], *, left_id: str, right_id: str) -> MergeResult:
        """Backward-compatible thin wrapper: a 2-member group."""
        return await self.merge_group([(left_id, left), (right_id, right)])

    async def process_queue(self, *, run_id: str | None = None, force: bool = False) -> dict[str, int | str]:
        """Take ≤ max pairs off the queue (single worker via advisory lock), merge, store proposals."""
        report: dict[str, int | str] = {
            "processed": 0, "llm_calls": 0, "skipped": 0, "rejected": 0, "failed": 0, "proposals": 0, "auto_approved": 0, "paused_reason": ""
        }
        if not self.policy.enabled:  # the documented rollback switch (design §12): no lock, no LLM, nothing written
            report["paused_reason"] = "disabled"
            return report
        async with self.db.connection() as conn:  # dedicated connection: session advisory locks are per-connection
            cur = await conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (WORKER_LOCK_KEY,))
            lock = await cur.fetchone()
            if not lock or not lock.get("locked"):
                report["paused_reason"] = "worker_lock_held"
                return report
            try:
                # a worker that crashed mid-merge leaves its row `processing`; past the timeout it is ours to retry
                report["reclaimed"] = await self.reclaim_stale_processing()
                if not force and await self.inbox_backlog() >= self.policy.inbox_backlog_limit:
                    report["paused_reason"] = "inbox_backlog"
                    return report
                await self.expire_stale()
                limit = min(self.policy.max_clusters_per_run, self.policy.max_llm_calls_per_run)
                rows = await self.db.fetchall(
                    "SELECT id::text AS id, left_id::text AS left_id, right_id::text AS right_id, member_ids::text[] AS member_ids, "
                    "attempts, fingerprint, distance, signals::text AS signals "
                    "FROM c3_consolidation_queue WHERE status = 'queued' ORDER BY priority ASC, enqueued_at ASC LIMIT %s",
                    (limit,),
                )
                for row in rows:
                    await self._set_queue(row["id"], "processing")
                    member_ids = [str(m) for m in (row.get("member_ids") or [])] or [row["left_id"], row["right_id"]]
                    payloads = await self.load_payloads(member_ids)
                    members = [(mid, payloads.get(mid)) for mid in member_ids]
                    if any(p is None or str(p.get("archived") or "false") == "true" for _, p in members):
                        await self._set_queue(row["id"], "skipped", "archived_or_missing")
                        report["skipped"] += 1
                        continue
                    try:
                        report["llm_calls"] = int(report["llm_calls"]) + 1
                        result = await self.merge_group([(mid, p) for mid, p in members])  # type: ignore[list-item]
                    except Exception as exc:  # LLM/parse failure: keep the cluster for a retry, count it
                        logger.warning("consolidation merge failed for %s: %s", row["fingerprint"][:12], exc)
                        await self._set_queue(row["id"], "failed", f"merge_error: {str(exc)[:160]}", bump_attempts=True)
                        report["failed"] += 1
                        continue
                    report["processed"] = int(report["processed"]) + 1  # every cluster the LLM looked at
                    if result.status == "rejected":
                        await self._set_queue(row["id"], "skipped", f"{result.reason}: missing {','.join(result.missing[:8])}")
                        report["rejected"] += 1
                        continue
                    try:
                        signals = json.loads(row.get("signals") or "[]")
                    except (TypeError, ValueError):
                        signals = []
                    stored = await self.db.fetchone(
                        "INSERT INTO pending_memory_merges (cluster_key, source_ids, proposed_content, reason, conflict_flags, status, run_id, "
                        "distance, signals, signal_kind) VALUES (%s, %s::uuid[], %s, %s, %s::jsonb, %s, %s::uuid, %s, %s::jsonb, %s) "
                        "ON CONFLICT (cluster_key) WHERE status IN ('pending','needs_decision') DO NOTHING RETURNING id",
                        (
                            row["fingerprint"], member_ids, result.content, result.reason,
                            json.dumps(result.conflicts, ensure_ascii=False), result.status, run_id,
                            float(row["distance"]) if row.get("distance") is not None else None,
                            json.dumps(signals, ensure_ascii=False), signal_kind_of(signals),
                        ),
                    )
                    await self._set_queue(row["id"], "done", "" if stored else "proposal_already_open")
                    if stored:
                        if self.policy.auto_approve_clean and result.status == "pending" and not result.conflicts:
                            try:
                                await self.resolve_proposal(
                                    str(stored["id"]), action="approve", resolved_by="auto_consolidation"
                                )
                                report["auto_approved"] = int(report["auto_approved"]) + 1
                            except Exception as exc:
                                logger.warning("consolidation auto-approve failed for %s: %s", stored["id"], exc)
                                report["proposals"] = int(report["proposals"]) + 1
                        else:
                            report["proposals"] = int(report["proposals"]) + 1
            finally:
                await conn.execute("SELECT pg_advisory_unlock(%s)", (WORKER_LOCK_KEY,))
        return report

    async def _set_queue(self, queue_id: str, status: str, error: str = "", *, bump_attempts: bool = False) -> None:
        await self.db.execute(
            "UPDATE c3_consolidation_queue SET status = %s, last_error = %s, processed_at = now(), "
            "attempts = attempts + %s WHERE id = %s::uuid",
            (status, error, 1 if bump_attempts else 0, queue_id),
        )

    # ---- state

    async def get_state(self, key: str) -> Any:
        row = await self.db.fetchone("SELECT value FROM consolidation_state WHERE key = %s", (key,))
        return (row or {}).get("value")

    async def set_state(self, key: str, value: Any) -> None:
        await self.db.execute(
            "INSERT INTO consolidation_state (key, value) VALUES (%s, %s::jsonb) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    # ---- P2-2: approval transaction, listing, status

    async def resolve_proposal(
        self,
        proposal_id: str,
        *,
        action: str,
        override_content: str | None = None,
        resolved_by: str = "",
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Approve or reject a proposal (design §6). One PG transaction; any failure rolls back everything.

        approve: merged row inserted directly into the mem0 table (no online dedup), originals
        soft-archived with `merged_into`, proposal marked approved, audit row. reject: proposal +
        audit only. Repeating a finished action is idempotent. Refusals that must leave a trace
        (a lossy edited text, an exact duplicate of an active memory) commit their audit/proposal
        rows first and only then raise; everything else rolls back untouched.
        """
        out = await self._resolve_in_transaction(
            proposal_id, action=action, override_content=override_content, resolved_by=resolved_by or "console", run_id=run_id
        )
        if isinstance(out, dict) and "deferred" in out:
            raise out["deferred"]
        return out

    async def _resolve_in_transaction(
        self,
        proposal_id: str,
        *,
        action: str,
        override_content: str | None,
        resolved_by: str,
        run_id: str | None,
    ) -> dict[str, Any]:
        """Approve or reject a proposal (design §6). One PG transaction; any failure rolls back everything.

        approve: merged row inserted directly into the mem0 table (no online dedup), originals
        soft-archived with `merged_into`, proposal marked approved, audit row. reject: proposal +
        audit only. Repeating a finished action is idempotent; anything else raises
        ConsolidationError with the HTTP status the API maps it to.
        """
        if action not in ("approve", "reject"):
            raise ConsolidationError(422, "bad_action", "action must be approve or reject")
        deferred: ConsolidationError | None = None  # committed rows + an error for the caller (see below)
        async with self.db.connection() as conn:
          async with conn.transaction():
                cur = await conn.execute(
                    "SELECT id::text AS id, status, proposed_content, reason, source_ids::text[] AS source_ids, run_id::text AS run_id, "
                    "signal_kind FROM pending_memory_merges WHERE id = %s::uuid FOR UPDATE",
                    (proposal_id,),
                )
                row = await cur.fetchone()
                if not row:
                    raise ConsolidationError(404, "not_found", "no such proposal")
                if row["status"] == action.replace("approve", "approved").replace("reject", "rejected"):
                    cur2 = await conn.execute("SELECT merged_memory_id::text AS mid FROM pending_memory_merges WHERE id = %s::uuid", (proposal_id,))
                    return {"status": row["status"], "merged_memory_id": (await cur2.fetchone())["mid"], "idempotent": True}
                if row["status"] in ("approved", "rejected", "superseded"):
                    raise ConsolidationError(409, "already_resolved", f"proposal is already {row['status']}")
                source_ids = [str(x) for x in row["source_ids"]]
                audit_base = (proposal_id, source_ids, resolved_by or "console", row["run_id"] or run_id)

                if action == "reject":
                    await conn.execute(
                        "UPDATE pending_memory_merges SET status = 'rejected', resolved_at = now(), resolved_by = %s WHERE id = %s::uuid",
                        (resolved_by or "console", proposal_id),
                    )
                    await conn.execute(
                        "INSERT INTO consolidation_audit (proposal_id, action, source_ids, operator, run_id, detail) "
                        "VALUES (%s::uuid, 'reject', %s::uuid[], %s, %s::uuid, %s::jsonb)",
                        (*audit_base[:3], audit_base[3], json.dumps({"reason": row["reason"]}, ensure_ascii=False)),
                    )
                    return {"status": "rejected", "idempotent": False}

                content = (override_content if override_content is not None and override_content.strip() else str(row["proposed_content"] or "")).strip()
                if not content:
                    raise ConsolidationError(422, "content_required", "needs_decision proposals without a draft need override_content")
                is_conflict_resolution = (row["status"] == "needs_decision") and str(row["reason"] or "").startswith("conflict:")
                if not is_conflict_resolution:
                    missing = lossless_missing(await self._source_texts(conn, source_ids), content)
                    if missing:
                        # the audit row must survive the refusal, so commit it and raise after the transaction
                        await conn.execute(
                            "INSERT INTO consolidation_audit (proposal_id, action, source_ids, operator, run_id, detail) "
                            "VALUES (%s::uuid, 'validation_failed', %s::uuid[], %s, %s::uuid, %s::jsonb)",
                            (*audit_base[:3], audit_base[3], json.dumps({"missing": missing[:50], "content": content[:400]}, ensure_ascii=False)),
                        )
                        deferred = ConsolidationError(422, "validation_failed", f"merged text lost {len(missing)} token(s): {', '.join(missing[:8])}")
                        return {"deferred": deferred}
                if len(content) > self.policy.merge_max_chars:
                    raise ConsolidationError(422, "too_long", f"{len(content)} chars > merge_max_chars={self.policy.merge_max_chars}")

                cur3 = await conn.execute(
                    f"SELECT id::text AS id, payload FROM {MEM0_COLLECTION_NAME} WHERE id = ANY(%s::uuid[])", (source_ids,)
                )
                sources = [dict(r) for r in await cur3.fetchall()]
                if len(sources) != len(source_ids):
                    raise ConsolidationError(409, "source_archived", "a source memory no longer exists")
                archived = [r["id"] for r in sources if str((r["payload"] or {}).get("archived") or "false") == "true"]
                if archived:
                    # overlap with an earlier merge: park it instead of leaving a zombie the user can never approve
                    await conn.execute(
                        "UPDATE pending_memory_merges SET status = 'superseded', reason = %s, resolved_at = now(), resolved_by = %s WHERE id = %s::uuid",
                        (f"source_archived:{archived[0][:8]}", resolved_by or "console", proposal_id),
                    )
                    await conn.execute(
                        "INSERT INTO consolidation_audit (proposal_id, action, source_ids, operator, run_id, detail) "
                        "VALUES (%s::uuid, 'superseded', %s::uuid[], %s, %s::uuid, %s::jsonb)",
                        (*audit_base[:3], audit_base[3], json.dumps({"archived_sources": archived}, ensure_ascii=False)),
                    )
                    deferred = ConsolidationError(409, "source_archived", f"source {archived[0][:8]} was already archived by another merge; this proposal is now superseded")
                    return {"deferred": deferred}
                payload_by_id = {str(r["id"]): dict(r["payload"] or {}) for r in sources}
                ordered = [payload_by_id[i] for i in source_ids]

                nh = norm_hash(content)
                cur4 = await conn.execute(
                    f"SELECT id::text AS id FROM {MEM0_COLLECTION_NAME} WHERE payload->>'norm_hash' = %s "
                    f"AND COALESCE(payload->>'archived','false') <> 'true' AND NOT (id = ANY(%s::uuid[])) LIMIT 1",
                    (nh, source_ids),
                )
                dup = await cur4.fetchone()
                if dup:
                    await conn.execute(
                        "UPDATE pending_memory_merges SET status = 'needs_decision', reason = %s WHERE id = %s::uuid",
                        (f"duplicate_exists:{dup['id'][:8]}", proposal_id),
                    )
                    await conn.execute(
                        "INSERT INTO consolidation_audit (proposal_id, action, source_ids, operator, run_id, detail) "
                        "VALUES (%s::uuid, 'duplicate_exists', %s::uuid[], %s, %s::uuid, %s::jsonb)",
                        (*audit_base[:3], audit_base[3], json.dumps({"duplicate_of": dup["id"]}, ensure_ascii=False)),
                    )
                    deferred = ConsolidationError(409, "duplicate_exists", f"an active memory with the same content already exists ({dup['id'][:8]})")
                    return {"deferred": deferred}

                if self.embedder is None:
                    raise ConsolidationError(503, "embedder_unavailable", "approval needs the embedding service")
                vectors = await self.embedder.embed_passages([content])
                if not vectors or len(vectors[0]) != 1024:
                    raise ConsolidationError(503, "embedder_unavailable", "embedding service returned no usable vector")
                payload = build_merged_payload(content, ordered, source_ids, run_id=row["run_id"] or run_id or "manual")
                new_id = str(uuid.uuid4())
                await conn.execute(
                    f"INSERT INTO {MEM0_COLLECTION_NAME} (id, vector, payload) VALUES (%s::uuid, %s::vector, %s::jsonb)",
                    (new_id, json.dumps(vectors[0]), json.dumps(payload, ensure_ascii=False)),
                )
                cur5 = await conn.execute(
                    f"UPDATE {MEM0_COLLECTION_NAME} SET payload = payload || jsonb_build_object('archived','true','archived_at',%s::text,"
                    f"'merged_into',%s::text,'consolidation_run_id',%s::text) "
                    f"WHERE id = ANY(%s::uuid[]) AND COALESCE(payload->>'archived','false') <> 'true' RETURNING id::text AS id",
                    (datetime.now(timezone.utc).isoformat(), new_id, str(row["run_id"] or run_id or ""), source_ids),
                )
                if len(await cur5.fetchall()) != len(source_ids):
                    raise ConsolidationError(409, "source_archived", "a source memory was archived concurrently")
                await conn.execute(
                    "UPDATE pending_memory_merges SET status = 'approved', merged_memory_id = %s::uuid, resolved_at = now(), resolved_by = %s, "
                    "proposed_content = %s WHERE id = %s::uuid",
                    (new_id, resolved_by or "console", content, proposal_id),
                )
                await conn.execute(
                    "INSERT INTO consolidation_audit (proposal_id, action, merged_memory_id, source_ids, operator, run_id, detail) "
                    "VALUES (%s::uuid, 'approve', %s::uuid, %s::uuid[], %s, %s::uuid, %s::jsonb)",
                    (proposal_id, new_id, source_ids, resolved_by or "console", row["run_id"] or run_id,
                     json.dumps({"signal_kind": row.get("signal_kind"), "edited": bool(override_content)}, ensure_ascii=False)),
                )
                await self._supersede_overlapping(conn, source_ids, exclude_id=proposal_id, reason_prefix="source_archived", operator=resolved_by or "console")
                return {"status": "approved", "merged_memory_id": new_id, "archived_source_ids": source_ids, "idempotent": False}

    @staticmethod
    async def _supersede_overlapping(conn: Any, source_ids: list[str], *, exclude_id: str, reason_prefix: str, operator: str) -> list[str]:
        """Close every other open proposal that uses one of `source_ids` (they can never be approved now)."""
        cur = await conn.execute(
            "UPDATE pending_memory_merges SET status = 'superseded', reason = %s, resolved_at = now(), resolved_by = %s "
            "WHERE status IN ('pending','needs_decision') AND id <> %s::uuid AND source_ids && %s::uuid[] "
            "RETURNING id::text AS id, source_ids::text[] AS source_ids",
            (f"{reason_prefix}:{source_ids[0][:8]}", operator, exclude_id, source_ids),
        )
        closed = await cur.fetchall()
        for r in closed:
            await conn.execute(
                "INSERT INTO consolidation_audit (proposal_id, action, source_ids, operator, detail) "
                "VALUES (%s::uuid, 'superseded', %s::uuid[], %s, %s::jsonb)",
                (r["id"], r["source_ids"], operator, json.dumps({"because": reason_prefix, "sources": source_ids}, ensure_ascii=False)),
            )
        return [r["id"] for r in closed]

    async def delete_sources(self, proposal_id: str, *, confirm: str, resolved_by: str = "") -> dict[str, Any]:
        """D7 (proposal-level): delete ALL source memories of an open proposal, by hand, for good.

        Physical delete through MemService (mem0 history kept) — the one place deletion is allowed, and
        only with `confirm: "delete"`. The proposal and every other open proposal that used one of the
        memories become `superseded`. Sources that no longer exist are reported, not fatal; when none of
        them could be deleted the proposal is left untouched.
        """
        if confirm != "delete":
            raise ConsolidationError(400, "confirm_required", "deleting source memories needs confirm: delete")
        if self.mem is None:
            raise ConsolidationError(503, "mem_unavailable", "the memory service is not wired")
        async with self.db.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(
                    "SELECT id::text AS id, status, source_ids::text[] AS source_ids, run_id::text AS run_id "
                    "FROM pending_memory_merges WHERE id = %s::uuid FOR UPDATE",
                    (proposal_id,),
                )
                row = await cur.fetchone()
                if not row:
                    raise ConsolidationError(404, "not_found", "no such proposal")
                if row["status"] not in ("pending", "needs_decision"):
                    raise ConsolidationError(409, "already_resolved", f"proposal is already {row['status']}")
                source_ids = [str(x) for x in row["source_ids"]]
                deleted: list[str] = []
                missing: list[str] = []
                for sid in source_ids:
                    (deleted if bool(await self.mem.delete_memory(sid)) else missing).append(sid)
                if not deleted:
                    raise ConsolidationError(404, "sources_not_found", "none of the source memories exist any more")
                await conn.execute(
                    "UPDATE pending_memory_merges SET status = 'superseded', reason = %s, resolved_at = now(), resolved_by = %s WHERE id = %s::uuid",
                    (f"sources_deleted:{len(deleted)}", resolved_by or "console", proposal_id),
                )
                await conn.execute(
                    "INSERT INTO consolidation_audit (proposal_id, action, source_ids, operator, run_id, detail) "
                    "VALUES (%s::uuid, 'source_deleted', %s::uuid[], %s, %s::uuid, %s::jsonb)",
                    (proposal_id, source_ids, resolved_by or "console", row["run_id"],
                     json.dumps({"deleted_source_ids": deleted, "missing_source_ids": missing}, ensure_ascii=False)),
                )
                others = await self._supersede_overlapping(conn, deleted, exclude_id=proposal_id, reason_prefix="source_deleted", operator=resolved_by or "console")
                return {"status": "superseded", "deleted_source_ids": deleted, "missing_source_ids": missing,
                        "superseded_proposal_ids": sorted([proposal_id, *others])}

    @staticmethod
    async def _source_texts(conn: Any, source_ids: list[str]) -> list[str]:
        cur = await conn.execute(
            f"SELECT m.payload->>'data' AS data FROM unnest(%s::uuid[]) WITH ORDINALITY AS u(id, ord) "
            f"JOIN {MEM0_COLLECTION_NAME} m ON m.id = u.id ORDER BY u.ord",
            (source_ids,),
        )
        return [str(r["data"] or "") for r in await cur.fetchall()]

    async def list_proposals(self, status: str = "open", *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """Proposals for the inbox: `open` = pending + needs_decision (default), or one status, or `all`."""
        if status == "open":
            where = "status IN ('pending','needs_decision')"
        elif status == "all":
            where = "true"
        elif status in ("pending", "needs_decision", "approved", "rejected", "superseded"):
            where = f"status = '{status}'"
        else:
            raise ConsolidationError(422, "bad_status", "status must be open|all|pending|needs_decision|approved|rejected|superseded")
        rows = await self.db.fetchall(
            f"SELECT id::text AS id, status, reason, proposed_content, conflict_flags, source_ids::text[] AS source_ids, distance, signals, "
            f"signal_kind, run_id::text AS run_id, merged_memory_id::text AS merged_memory_id, created_at, resolved_at, resolved_by "
            f"FROM pending_memory_merges WHERE {where} ORDER BY created_at DESC LIMIT %s OFFSET %s",
            (max(1, min(int(limit), 200)), max(0, int(offset))),
        )
        total = await self.db.fetchone(f"SELECT count(*) AS cnt FROM pending_memory_merges WHERE {where}")
        ids = list(dict.fromkeys(i for r in rows for i in r["source_ids"]))
        payloads = await self.load_payloads(ids) if ids else {}
        items = []
        for r in rows:
            items.append(
                {
                    **r,
                    "conflict_flags": r["conflict_flags"] if isinstance(r["conflict_flags"], list) else json.loads(r["conflict_flags"] or "[]"),
                    "signals": r["signals"] if isinstance(r["signals"], list) else json.loads(r["signals"] or "[]"),
                    "sources": [
                        {"id": i, "text": str((payloads.get(i) or {}).get("data") or "")[:300], "source": (payloads.get(i) or {}).get("source"),
                         "created_at": (payloads.get(i) or {}).get("created_at")}
                        for i in r["source_ids"]
                    ],
                }
            )
        return {"items": items, "total": int((total or {}).get("cnt") or 0), "limit": limit, "offset": offset}

    async def archive_snapshot(self) -> dict[str, Any]:
        """Soft-archive retention numbers (design §9): a warning only — purge stays a manual decision."""
        arch = await self.db.fetchone(
            f"SELECT count(*) AS cnt, min(COALESCE(payload->>'archived_at', payload->>'updated_at', payload->>'created_at')) AS oldest "
            f"FROM {MEM0_COLLECTION_NAME} WHERE COALESCE(payload->>'archived','false') = 'true'")
        archived_cnt = int((arch or {}).get("cnt") or 0)
        oldest = (arch or {}).get("oldest")
        age_days = None
        if oldest:
            try:
                age_days = max(0, (self._now() - datetime.fromisoformat(str(oldest).replace("Z", "+00:00"))).days)
            except (TypeError, ValueError):
                age_days = None
        ret = self.policy.retention
        return {
            "archived": archived_cnt, "oldest_age_days": age_days,
            "purge_recommended": bool(archived_cnt > ret.archive_count_warn or (age_days is not None and age_days > ret.archive_age_warn_days)),
            "warn_count": ret.archive_count_warn, "warn_age_days": ret.archive_age_warn_days,
        }

    async def queue_outcomes(self) -> list[dict[str, Any]]:
        """Every queued pair's fate per second-signal kind (see `tally_queue_outcomes`)."""
        rows = await self.db.fetchall(
            "SELECT status, signals::text AS signals, count(*) AS cnt, "
            "count(*) FILTER (WHERE last_error LIKE 'lossless_check_failed%%') AS lossless "  # %% : psycopg parses % whenever params are given (even ())
            
            "FROM c3_consolidation_queue GROUP BY status, signals"
        )
        return tally_queue_outcomes([dict(r) for r in rows])

    async def status(self) -> dict[str, Any]:
        """Queue / run / retention / calibration snapshot for `GET consolidation/status`."""
        queue = {r["status"]: int(r["cnt"]) for r in await self.db.fetchall(
            "SELECT status, count(*) AS cnt FROM c3_consolidation_queue GROUP BY status")}
        last_run = await self.db.fetchone(
            "SELECT id::text AS id, mode, status, scanned, enqueued, processed, proposals, llm_calls, errors, started_at, finished_at, detail "
            "FROM consolidation_runs ORDER BY started_at DESC LIMIT 1")
        archive = await self.archive_snapshot()
        calibration = [
            {"signal_kind": r["signal_kind"], "total": int(r["total"]), "pending": int(r["pending"]), "needs_decision": int(r["needs_decision"]),
             "approved": int(r["approved"]), "rejected": int(r["rejected"]), "superseded": int(r["superseded"]),
             "approve_rate": round(int(r["approved"]) / (int(r["approved"]) + int(r["rejected"])), 3) if (int(r["approved"]) + int(r["rejected"])) else None}
            for r in await self.db.fetchall(
                "SELECT signal_kind, count(*) AS total, count(*) FILTER (WHERE status = 'pending') AS pending, "
                "count(*) FILTER (WHERE status = 'needs_decision') AS needs_decision, count(*) FILTER (WHERE status = 'approved') AS approved, "
                "count(*) FILTER (WHERE status = 'rejected') AS rejected, count(*) FILTER (WHERE status = 'superseded') AS superseded "
                "FROM pending_memory_merges GROUP BY signal_kind ORDER BY signal_kind")
        ]
        state = {k: (await self.get_state(k)) for k in ("last_incremental_at", "last_full_at", "last_success_at")}
        return {
            "enabled": self.policy.enabled,
            "queue": queue,
            "backlog_open": queue.get("queued", 0) + queue.get("processing", 0),  # queued/processing pairs still to look at
            "queue_outcomes": await self.queue_outcomes(),
            "last_run": last_run,
            "archive": archive,
            "calibration": calibration,
            "state": state,
            "policy": self.policy.to_dict(),
        }

    async def start_run(self, mode: str) -> str:
        """Open a `consolidation_runs` row; `run()` closes it with `finish_run`. Dry runs never call this."""
        row = await self.db.fetchone(
            "INSERT INTO consolidation_runs (mode, status) VALUES (%s, 'running') RETURNING id::text AS id", (mode,)
        )
        return str((row or {}).get("id") or "")

    # ---- P2-4: one scheduled pass

    async def plan(self) -> dict[str, Any]:
        """What an `auto` run would do right now — read-only; the dry run prints it, the run row keeps it."""
        last_full_at = watermark_since(await self.get_state("last_full_at"))
        due, reason = full_refresh_due(last_full_at, self._now(), self.policy.full_refresh_days)
        backlog = await self.inbox_backlog()
        return {
            "incremental_since": watermark_since(await self.get_state("last_incremental_at")),
            "full_due": due,
            "full_refresh_reason": reason,
            "last_full_at": last_full_at,
            "backlog_open": backlog,
            "backlog_limit": self.policy.inbox_backlog_limit,
            "paused_by_backlog": backlog >= self.policy.inbox_backlog_limit,
            "reclaimable_processing": await self.stale_processing_count(),
        }

    async def dry_run_report(self, mode: str, *, sample: int = 0) -> dict[str, Any]:
        """Read-only preview of `run(mode)`: the plan, the scan statistics, a calibration sample. Writes nothing."""
        if mode not in RUN_MODES:
            raise ConsolidationError(422, "bad_mode", "mode must be auto, incremental or full")
        plan = await self.plan()
        scans: dict[str, dict[str, Any]] = {}
        candidates: dict[str, list[Candidate]] = {}
        if mode in ("auto", "incremental"):
            out = await self.build_candidates("incremental", since=plan["incremental_since"], limit=self.policy.full_enqueue_limit)
            scans["incremental"] = {**out["stats"], "candidates_total": len(out["candidates"])}
            candidates["incremental"] = out["candidates"]
        if mode == "full" or (mode == "auto" and plan["full_due"]):
            out = await self.build_candidates("full", limit=self.policy.full_enqueue_limit)
            scans["full"] = {**out["stats"], "candidates_total": len(out["candidates"])}
            candidates["full"] = out["candidates"]
        # a due full scan subsumes the incremental one, so its candidates are the ones worth sampling
        primary = "full" if "full" in scans else "incremental"
        return {
            "dry_run": True, "mode": mode, "plan": plan,
            # the original top-level shape (the admin API's): the scan whose candidates would be enqueued last
            "stats": {k: v for k, v in scans[primary].items() if k != "candidates_total"},
            "candidates_total": scans[primary]["candidates_total"],
            "scans": scans,
            "sample": await self.sample_pairs(candidates[primary], max(0, int(sample))),
        }

    async def run(self, mode: str, *, force: bool = False, run_id: str | None = None) -> dict[str, Any]:
        """One real pass — enqueue, then the worker, then the ledger (design §8). The CLI (`--apply`, the
        launchd `auto` job) and the admin API (`confirm: apply`) both end up here.

        auto = incremental enqueue (memories at/after `last_incremental_at`), plus a full enqueue when
        `last_full_at` is missing or older than `full_refresh_days`; then the worker merges ≤ max pairs.
        The inbox backlog pauses *before* anything is recalled or enqueued unless `force`; a watermark
        moves only when its scan ran; `last_success_at` only after a pass that was not paused. A crash
        is recorded on the run row (`failed`) and re-raised. `run_id` lets the API open the row itself
        so it can answer with the id before the background task starts.
        """
        if mode not in RUN_MODES:
            raise ConsolidationError(422, "bad_mode", "mode must be auto, incremental or full")
        if not self.policy.enabled:  # the documented rollback switch (design §12)
            raise ConsolidationError(409, "disabled", "consolidation.enabled is false in policy")
        run_id = run_id or await self.start_run(mode)
        try:
            report = await self._run_body(mode, run_id=run_id, force=force)
        except Exception as exc:
            await self.finish_run(run_id, {"mode": mode, "errors": 1, "error": str(exc)[:300]}, status="failed")
            raise
        report["run_id"] = run_id
        await self.finish_run(run_id, report)
        if report["paused_reason"]:
            logger.info("consolidation run %s (%s) paused: %s", run_id[:8], mode, report["paused_reason"])
        else:
            await self.set_state("last_success_at", {"at": self._now().isoformat(), "run_id": run_id})
        archive = report["archive"]
        if archive["purge_recommended"]:
            logger.warning(
                "consolidation: %d soft-archived memories, oldest %s days old — purge_recommended. Nothing is deleted "
                "automatically; purging the archive stays a manual, confirmed decision.",
                archive["archived"], archive["oldest_age_days"],
            )
        return report

    async def _run_body(self, mode: str, *, run_id: str, force: bool) -> dict[str, Any]:
        plan = await self.plan()
        report: dict[str, Any] = {
            "mode": mode, "scanned": 0, "enqueued": 0, "processed": 0, "llm_calls": 0, "proposals": 0, "skipped": 0, "rejected": 0,
            "failed": 0, "reclaimed": 0, "errors": 0, "paused_reason": "", "full_refresh": False, "scans": {}, "plan": plan,
        }
        if plan["paused_by_backlog"] and not force:
            # an inbox nobody is clearing only buries new proposals deeper (design §8): no recall, no enqueue, no worker
            report["paused_reason"] = "inbox_backlog"
            report["archive"] = await self.archive_snapshot()
            return report
        scans: dict[str, dict[str, Any]] = {}
        if mode in ("auto", "incremental"):
            scans["incremental"] = await self._scan_and_enqueue("incremental", run_id=run_id, since=plan["incremental_since"])
        if mode == "full" or (mode == "auto" and plan["full_due"]):
            scans["full"] = await self._scan_and_enqueue("full", run_id=run_id)
        report["scans"] = scans
        report["full_refresh"] = "full" in scans
        report["scanned"] = sum(int(s["pairs_scanned"]) for s in scans.values())
        report["enqueued"] = sum(int(s["enqueued"]) for s in scans.values())
        report.update(await self.process_queue(run_id=run_id, force=force))
        report["errors"] = int(report.get("failed") or 0)
        report["archive"] = await self.archive_snapshot()  # the retention numbers of design §9 travel on every run row
        return report

    async def _scan_and_enqueue(self, mode: str, *, run_id: str, since: str | None = None) -> dict[str, Any]:
        """One recall pass into the queue. The watermark is the time the scan *started*, so a memory
        written while it ran is still new for the next one."""
        started = self._now().isoformat()
        built = await self.build_candidates(mode, since=since, limit=self.policy.full_enqueue_limit)
        enqueued = await self.enqueue(built["candidates"])
        await self.set_state(f"last_{mode}_at", {"at": started, "enqueued": enqueued, "scanned": built["stats"]["pairs_scanned"], "run_id": run_id})
        return {**built["stats"], "enqueued": enqueued}

    async def finish_run(self, run_id: str, report: dict[str, Any], *, status: str = "done") -> None:
        await self.db.execute(
            "UPDATE consolidation_runs SET status = %s, scanned = %s, enqueued = %s, processed = %s, proposals = %s, "
            "llm_calls = %s, errors = %s, finished_at = now(), detail = %s::jsonb WHERE id = %s::uuid",
            (
                status, int(report.get("scanned", 0) or 0), int(report.get("enqueued", 0) or 0), int(report.get("processed", 0) or 0),
                int(report.get("proposals", 0) or 0), int(report.get("llm_calls", 0) or 0), int(report.get("errors", 0) or 0),
                json.dumps({k: v for k, v in report.items() if k not in ("samples", "candidates")}, ensure_ascii=False, default=str), run_id,
            ),
        )

    async def sample_pairs(self, candidates: list[Candidate], n: int) -> list[dict[str, Any]]:
        """`n` pairs spread evenly over the priority order (so calibration sees near and far alike)."""
        if not candidates:
            return []
        n = min(n, len(candidates))
        idxs = {round(i * (len(candidates) - 1) / max(1, n - 1)) for i in range(n)} if n > 1 else {0}
        picked = [candidates[i] for i in sorted(idxs)]
        payloads = await self.load_payloads([c.left_id for c in picked] + [c.right_id for c in picked])

        def _side(mid: str) -> dict[str, Any]:
            p = payloads.get(mid, {})
            return {"id": mid[:8], "text": str(p.get("data") or "")[:240], "source": p.get("source"), "created_at": p.get("created_at")}

        return [
            {"left": _side(c.left_id), "right": _side(c.right_id), "distance": round(c.distance, 4), "signals": list(c.signals), "priority": round(c.priority, 4)}
            for c in picked
        ]
