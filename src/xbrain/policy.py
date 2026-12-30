from __future__ import annotations

import configparser
import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse, urlunparse

import yaml

DEFAULT_PUBLIC_GIT_HOSTS = (
    "github.com",
    "gitlab.com",
    "gitee.com",
    "bitbucket.org",
    "codeberg.org",
)

_SCP_GIT_RE = re.compile(r"^(?:[^@/\s]+@)?([A-Za-z0-9.-]+):([^/\s].*)$")


def sanitize_git_remote_url(url: str) -> str:
    """Strip embedded credentials from HTTP/HTTPS/SSH Git remote URLs."""
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        try:
            parsed = urlparse(raw)
            if parsed.username or parsed.password:
                netloc = parsed.hostname or ""
                if parsed.port:
                    netloc = f"{netloc}:{parsed.port}"
                return urlunparse(parsed._replace(netloc=netloc))
        except ValueError:
            return raw
    return raw


def extract_git_host_and_slug(git_remote: str | None) -> tuple[str, str]:
    """Extract `(lowercased_host, normalized_host_and_path_slug)` from a Git remote URL."""
    raw = (git_remote or "").strip()
    if not raw:
        return "", ""

    host = ""
    path = ""
    if "://" in raw:
        try:
            parsed = urlparse(raw)
        except ValueError:
            return "", ""
        host = (parsed.hostname or "").strip().lower()
        path = (parsed.path or "").strip("/")
    else:
        m = _SCP_GIT_RE.match(raw)
        if not m:
            return "", ""
        host = m.group(1).strip().lower()
        path = m.group(2).strip("/")

    if not host or "." not in host and host != "localhost":
        if not host:
            return "", ""
    if path.endswith(".git"):
        path = path[:-4].rstrip("/")
    slug = f"{host}/{path}" if path else host
    return host, slug


def detect_git_remote(cwd: str | None) -> str | None:
    """Detect sanitized Git remote URL by walking up from `cwd` (returns None if missing)."""
    if not cwd or not isinstance(cwd, str):
        return None
    try:
        start = Path(os.path.expanduser(cwd))
        if not start.exists():
            return None
    except OSError:
        return None

    for candidate_dir in (start, *start.parents):
        dot_git = candidate_dir / ".git"
        if not dot_git.exists():
            continue
        config_path: Path | None = None
        if dot_git.is_dir():
            p = dot_git / "config"
            if p.is_file():
                config_path = p
        elif dot_git.is_file():
            try:
                content = dot_git.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                content = ""
            if content.lower().startswith("gitdir:"):
                gitdir_raw = content.split(":", 1)[1].strip()
                gitdir = Path(gitdir_raw)
                if not gitdir.is_absolute():
                    gitdir = (candidate_dir / gitdir).resolve()
                if (gitdir / "config").is_file():
                    config_path = gitdir / "config"
                elif (gitdir / "commondir").is_file():
                    try:
                        common_rel = (gitdir / "commondir").read_text(encoding="utf-8").strip()
                        common_dir = (gitdir / common_rel).resolve()
                        if (common_dir / "config").is_file():
                            config_path = common_dir / "config"
                    except OSError:
                        pass
        if config_path is None:
            continue

        parser = configparser.ConfigParser(strict=False)
        try:
            parser.read(config_path, encoding="utf-8")
        except (configparser.Error, OSError):
            continue

        if parser.has_section('remote "origin"') and parser.has_option('remote "origin"', "url"):
            url = sanitize_git_remote_url(parser.get('remote "origin"', "url"))
            if url:
                return url
        for section in parser.sections():
            if section.startswith('remote "') and parser.has_option(section, "url"):
                url = sanitize_git_remote_url(parser.get(section, "url"))
                if url:
                    return url
    return None


def _normalize_posix_path(raw_path: str) -> PurePosixPath:
    expanded = os.path.expanduser(raw_path.strip())
    norm = os.path.normpath(expanded).replace("\\", "/")
    return PurePosixPath(norm)


@dataclass(slots=True)
class PolicyDecision:
    force_tags: list[str] = field(default_factory=list)
    force_visibility: str | None = None
    matched_reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class WorkspaceRule:
    name: str
    git_hosts: list[str] = field(default_factory=list)
    git_url_patterns: list[str] = field(default_factory=list)
    path_prefixes: list[str] = field(default_factory=list)
    force_tags: list[str] = field(default_factory=list)
    force_visibility: str | None = None
    exempt_unlisted_git_host: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize rule to a YAML-friendly dictionary."""
        return {
            "name": self.name,
            "git_hosts": list(self.git_hosts),
            "git_url_patterns": list(self.git_url_patterns),
            "path_prefixes": list(self.path_prefixes),
            "force_tags": list(self.force_tags),
            "force_visibility": self.force_visibility,
            "exempt_unlisted_git_host": bool(self.exempt_unlisted_git_host),
        }

    def matches(self, cwd: str | None, host: str, slug: str) -> bool:
        """Return True if any configured matcher (`git_hosts`, `git_url_patterns`, `path_prefixes`) matches."""
        if host and self.git_hosts:
            for pat in self.git_hosts:
                if fnmatch.fnmatchcase(host, pat.strip().lower()):
                    return True
        if slug and self.git_url_patterns:
            low_slug = slug.lower()
            for pat in self.git_url_patterns:
                low_pat = pat.strip().lower()
                if not low_pat:
                    continue
                if fnmatch.fnmatchcase(low_slug, low_pat) or low_pat in low_slug:
                    return True
        if cwd and self.path_prefixes:
            norm_cwd = _normalize_posix_path(cwd)
            for prefix in self.path_prefixes:
                if not prefix or not str(prefix).strip():
                    continue
                norm_prefix = _normalize_posix_path(str(prefix))
                if norm_cwd == norm_prefix or norm_cwd.is_relative_to(norm_prefix):
                    return True
        return False


@dataclass(slots=True)
class WorkspacePolicy:
    public_git_hosts: list[str] = field(default_factory=lambda: list(DEFAULT_PUBLIC_GIT_HOSTS))
    treat_unlisted_git_host_as_work: bool = True
    rules: list[WorkspaceRule] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize workspace policy to a dictionary."""
        return {
            "public_git_hosts": list(self.public_git_hosts),
            "treat_unlisted_git_host_as_work": bool(self.treat_unlisted_git_host_as_work),
            "rules": [r.to_dict() for r in self.rules],
        }

    def _is_public_git_host(self, host: str) -> bool:
        low_host = host.strip().lower()
        if not low_host:
            return False
        for pub in self.public_git_hosts:
            low_pub = pub.strip().lower()
            if not low_pub:
                continue
            if low_host == low_pub or low_host.endswith(f".{low_pub}"):
                return True
        return False

    def evaluate(self, cwd: str | None = None, git_remote: str | None = None) -> PolicyDecision:
        """Evaluate workspace rules and enterprise Git host defaults against `cwd` and `git_remote`."""
        host, slug = extract_git_host_and_slug(git_remote)
        force_tags: list[str] = []
        force_visibility: str | None = None
        matched_reasons: list[str] = []
        exempt_unlisted = False

        for rule in self.rules:
            if not rule.matches(cwd=cwd, host=host, slug=slug):
                continue
            for tag in rule.force_tags:
                clean = str(tag).strip().lower()
                if clean and clean not in force_tags:
                    force_tags.append(clean)
            if rule.force_visibility in ("private", "family"):
                if force_visibility != "private":
                    force_visibility = rule.force_visibility
            if rule.exempt_unlisted_git_host:
                exempt_unlisted = True
            matched_reasons.append(f"rule:{rule.name}")

        if (
            host
            and self.treat_unlisted_git_host_as_work
            and not exempt_unlisted
            and not self._is_public_git_host(host)
        ):
            if "work" not in force_tags:
                force_tags.append("work")
            force_visibility = "private"
            matched_reasons.append(f"unlisted_git_host:{host}")

        if "work" in {t.lower() for t in force_tags}:
            force_visibility = "private"

        return PolicyDecision(
            force_tags=force_tags,
            force_visibility=force_visibility,
            matched_reasons=matched_reasons,
        )


@dataclass(slots=True)
class TruthGuardConfig:
    enabled: bool = True
    vec_threshold: float = 0.50
    trgm_threshold: float = 0.15
    max_candidates: int = 3
    create_proposals: bool = True  # B-R4 (§5.3): zero-recall state changes become `[新建真值提案]`

    def to_dict(self) -> dict[str, Any]:
        """Serialize Truth Guard configuration to a dictionary."""
        return {
            "enabled": bool(self.enabled),
            "vec_threshold": float(self.vec_threshold),
            "trgm_threshold": float(self.trgm_threshold),
            "max_candidates": int(self.max_candidates),
            "create_proposals": bool(self.create_proposals),
        }


@dataclass(slots=True)
class TruthLimits:
    """Truth cards (spec §4.3): one key = one facet, small enough to diff and review."""

    max_chars: int = 1200
    # Registered exception (compat_exceptions: oversized-truth-allowlist, cleared in B-R6).
    legacy_allowlist: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"max_chars": int(self.max_chars), "legacy_allowlist": [str(k) for k in self.legacy_allowlist]}


@dataclass(slots=True)
class ArtifactFunnel:
    """C2 document funnel (spec §3.4): blacklist -> whitelist -> gray zone, blacklist wins."""

    blacklist_globs: list[str] = field(default_factory=list)
    whitelist_globs: list[str] = field(default_factory=list)
    min_chars: int = 600
    min_headings: int = 2
    max_bytes: int = 65536
    doc_kind_rules: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "blacklist_globs": [str(g) for g in self.blacklist_globs],
            "whitelist_globs": [str(g) for g in self.whitelist_globs],
            "min_chars": int(self.min_chars),
            "min_headings": int(self.min_headings),
            "max_bytes": int(self.max_bytes),
            "doc_kind_rules": [dict(r) for r in self.doc_kind_rules],
        }


_GLOB_SPECIALS = set(".^$+{}[]|()")


def posix_glob_match(rel_path: str, pattern: str) -> bool:
    """POSIX glob with correct `**` semantics (fnmatch gets `**/x` and root files wrong).

    ``README.md`` (no slash) matches only a root file; ``**/*roadmap*.md`` matches a root
    ``roadmap.md`` and any nested ``docs/x/roadmap-plan.md``; ``src/**`` matches everything
    below ``src/``.
    """
    path = str(rel_path or "").strip().lstrip("./").lstrip("/")
    pat = str(pattern or "").strip().lstrip("./").lstrip("/")
    if not path or not pat:
        return False
    i = 0
    out: list[str] = []
    while i < len(pat):
        ch = pat[i]
        if ch == "*":
            if pat.startswith("**/", i):
                out.append("(?:.*/)?")
                i += 3
                continue
            if pat.startswith("/**", i) and i + 3 == len(pat):
                out.append("/.*")
                i += 3
                continue
            if pat.startswith("**", i):
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
            continue
        if ch == "?":
            out.append("[^/]")
            i += 1
            continue
        out.append(re.escape(ch))
        i += 1
    return re.match("^" + "".join(out) + "$", path) is not None


_HEADING_LINE_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")


def classify_artifact(rel_path: str, content: str, funnel: ArtifactFunnel) -> tuple[str, str]:
    """Return ``(verdict, doc_kind)`` with verdict in blacklist | whitelist | gray (spec §3.4)."""
    rp = str(rel_path or "").strip().lstrip("./").lstrip("/")
    body = content or ""
    if not rp or not body.strip():
        return ("blacklist", "doc")
    if len(body.encode("utf-8")) > int(funnel.max_bytes or 65536):
        return ("blacklist", "doc")
    if len(body) < int(funnel.min_chars or 0):
        return ("blacklist", "doc")
    if sum(1 for line in body.splitlines() if _HEADING_LINE_RE.match(line)) < int(funnel.min_headings or 0):
        return ("blacklist", "doc")
    if any(posix_glob_match(rp, g) for g in funnel.blacklist_globs):
        return ("blacklist", "doc")  # blacklist always wins, even over a matching whitelist glob
    if any(posix_glob_match(rp, g) for g in funnel.whitelist_globs):
        kind = "doc"
        for rule in funnel.doc_kind_rules:
            if isinstance(rule, dict) and posix_glob_match(rp, str(rule.get("glob") or "")):
                kind = str(rule.get("kind") or "doc")
                break
        return ("whitelist", kind if kind in ("doc", "spec", "roadmap", "runbook") else "doc")
    return ("gray", "doc")


@dataclass(slots=True)
class SearchPolicy:
    """Retrieval gates (spec §4.2): unified cosine score with a lexical-hit pass."""

    min_cosine: float = 0.62
    min_cosine_with_lexical_hit: float = 0.45
    recency_boost: float = 0.03
    recency_half_life_days: float = 30.0
    # Per-channel overrides (B-R6 calibration): e.g. truths separate cleanly at 0.70 while
    # docs/L0/memories keep the global gate. Unknown channel names are ignored.
    min_cosine_by_channel: dict[str, float] = field(default_factory=dict)

    def for_channel(self, channel: str) -> float:
        return float(self.min_cosine_by_channel.get(channel, self.min_cosine))

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_cosine": float(self.min_cosine),
            "min_cosine_with_lexical_hit": float(self.min_cosine_with_lexical_hit),
            "recency_boost": float(self.recency_boost),
            "recency_half_life_days": float(self.recency_half_life_days),
            "min_cosine_by_channel": {k: float(v) for k, v in self.min_cosine_by_channel.items()},
        }


@dataclass(slots=True)
class ConsolidationRetention:
    """Soft-archive retention *warnings* only (design §9): purge stays a manual decision."""

    archive_count_warn: int = 5000
    archive_age_warn_days: int = 180

    def to_dict(self) -> dict[str, Any]:
        return {"archive_count_warn": int(self.archive_count_warn), "archive_age_warn_days": int(self.archive_age_warn_days)}


@dataclass(slots=True)
class ConsolidationPolicy:
    """C3 sleep consolidation (design §10): recall, second signal, queue, merge gates, schedule."""

    enabled: bool = True
    coarse_distance: float = 0.25          # cosine distance gate for candidate recall (calibrated via dry-run)
    min_shared_technical_tokens: int = 2   # second signal: shared numbers/identifiers/paths
    allow_same_session: bool = True        # second signal: overlapping source_sessions
    knn_top_k: int = 20                    # candidates per memory via the HNSW index
    max_lineage: int = 8                   # originals represented by one merged memory before it is flagged
    max_clusters_per_run: int = 20
    max_llm_calls_per_run: int = 20
    max_cluster_size: int = 6               # members per cluster before keeping the core sub-cluster
    merge_target_chars: int = 400           # distilled merged memory target length (prompt hint)
    merge_max_chars: int = 800              # over this a draft goes to needs_decision/too_long
    min_confidence: float = 0.7
    queue_ttl_days: int = 180
    full_enqueue_limit: int = 3000         # a full scan enqueues at most this many pairs, best priority first
    inbox_backlog_limit: int = 20          # open proposals at which generation pauses (--force overrides)
    full_refresh_days: int = 30
    daily_at: str = "04:17"
    auto_approve_clean: bool = False
    retention: ConsolidationRetention = field(default_factory=ConsolidationRetention)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "coarse_distance": float(self.coarse_distance),
            "min_shared_technical_tokens": int(self.min_shared_technical_tokens),
            "allow_same_session": bool(self.allow_same_session),
            "knn_top_k": int(self.knn_top_k),
            "max_lineage": int(self.max_lineage),
            "max_clusters_per_run": int(self.max_clusters_per_run),
            "max_llm_calls_per_run": int(self.max_llm_calls_per_run),
            "max_cluster_size": int(self.max_cluster_size),
            "merge_target_chars": int(self.merge_target_chars),
            "merge_max_chars": int(self.merge_max_chars),
            "min_confidence": float(self.min_confidence),
            "queue_ttl_days": int(self.queue_ttl_days),
            "full_enqueue_limit": int(self.full_enqueue_limit),
            "inbox_backlog_limit": int(self.inbox_backlog_limit),
            "full_refresh_days": int(self.full_refresh_days),
            "daily_at": str(self.daily_at),
            "auto_approve_clean": bool(self.auto_approve_clean),
            "retention": self.retention.to_dict(),
        }


@dataclass(slots=True)
class MemoryKindSpec:
    """Single ontology kind entry in `memory_registry` (design §1.2)."""

    channel: str
    phase: int = 1
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": str(self.channel),
            "phase": int(self.phase),
            "enabled": bool(self.enabled),
        }


def _default_memory_kinds() -> dict[str, MemoryKindSpec]:
    return {
        "profile": MemoryKindSpec(channel="truth", phase=1, enabled=True),
        "entities": MemoryKindSpec(channel="truth", phase=1, enabled=True),
        "preferences": MemoryKindSpec(channel="truth", phase=1, enabled=True),
        "resources": MemoryKindSpec(channel="doc", phase=1, enabled=True),
        "session": MemoryKindSpec(channel="short_term", phase=1, enabled=True),
        "cases": MemoryKindSpec(channel="memory", phase=1, enabled=True),
        "patterns": MemoryKindSpec(channel="memory", phase=1, enabled=True),
        "events": MemoryKindSpec(channel="memory", phase=2, enabled=False),
        "skills": MemoryKindSpec(channel="local", phase=0, enabled=False),
    }


@dataclass(slots=True)
class MemoryRegistryConfig:
    """Closed ontology registry mapping `kind` -> channel & activation phase."""

    kinds: dict[str, MemoryKindSpec] = field(default_factory=_default_memory_kinds)

    def valid_kinds(self, include_disabled: bool = False) -> set[str]:
        if include_disabled:
            return set(self.kinds.keys())
        return {k for k, spec in self.kinds.items() if spec.enabled}

    def channel_for_kind(self, kind: str) -> str | None:
        spec = self.kinds.get(str(kind or "").strip().lower())
        return spec.channel if spec else None

    def kinds_for_channel(self, channel: str, include_disabled: bool = False) -> set[str]:
        ch = str(channel or "").strip().lower()
        return {
            k
            for k, spec in self.kinds.items()
            if spec.channel == ch and (include_disabled or spec.enabled)
        }

    def is_valid_kind(self, kind: str, channel: str | None = None, include_disabled: bool = False) -> bool:
        k = str(kind or "").strip().lower()
        spec = self.kinds.get(k)
        if spec is None:
            return False
        if not include_disabled and not spec.enabled:
            return False
        if channel is not None and spec.channel != str(channel).strip().lower():
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {k: spec.to_dict() for k, spec in self.kinds.items()}


_KNOWN_POLICY_KEYS = (
    "workspace_policy",
    "truth_guard",
    "search",
    "compat_exceptions",
    "truth_limits",
    "artifact_funnel",
    "consolidation",
    "memory_registry",
)


@dataclass(slots=True)
class PolicyConfig:
    workspace_policy: WorkspacePolicy = field(default_factory=WorkspacePolicy)
    truth_guard: TruthGuardConfig = field(default_factory=TruthGuardConfig)
    search: SearchPolicy = field(default_factory=SearchPolicy)
    truth_limits: TruthLimits = field(default_factory=TruthLimits)
    artifact_funnel: ArtifactFunnel = field(default_factory=ArtifactFunnel)
    consolidation: ConsolidationPolicy = field(default_factory=ConsolidationPolicy)
    memory_registry: MemoryRegistryConfig = field(default_factory=MemoryRegistryConfig)
    # Registered compatibility exceptions (spec §10 原则二): free-form list of dicts, kept verbatim.
    compat_exceptions: list[dict[str, Any]] = field(default_factory=list)
    # Top-level blocks this version does not understand yet (e.g. a future truth_limits) are
    # round-tripped untouched so a deep-merge save never drops them.
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def default(cls) -> PolicyConfig:
        """Return default commercial-safe policy configuration."""
        return cls()

    def to_dict(self) -> dict[str, Any]:
        """Serialize full policy configuration to a dictionary."""
        out: dict[str, Any] = {
            "workspace_policy": self.workspace_policy.to_dict(),
            "truth_guard": self.truth_guard.to_dict(),
            "search": self.search.to_dict(),
            "truth_limits": self.truth_limits.to_dict(),
            "artifact_funnel": self.artifact_funnel.to_dict(),
            "consolidation": self.consolidation.to_dict(),
            "memory_registry": self.memory_registry.to_dict(),
            "compat_exceptions": [dict(x) for x in self.compat_exceptions],
        }
        out.update(deep_copy_json(self.extra))
        return out


def deep_copy_json(value: Any) -> Any:
    """Copy a JSON-like structure (dicts/lists/scalars) without importing copy for one call."""
    if isinstance(value, dict):
        return {k: deep_copy_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [deep_copy_json(v) for v in value]
    return value


def deep_merge_policy(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge `patch` into `base` (spec §6): dicts merge per key, lists/scalars replace.

    `PUT /api/v1/admin/policy` must never let an older client that only knows part of the
    schema wipe newer blocks or nested keys it does not send.
    """
    out = deep_copy_json(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge_policy(out[k], v)
        else:
            out[k] = deep_copy_json(v)
    return out


def parse_policy_dict(raw: dict[str, Any] | None) -> PolicyConfig:
    """Parse and validate a raw policy dictionary into a `PolicyConfig`."""
    if not isinstance(raw, dict):
        return PolicyConfig.default()

    ws_raw = raw.get("workspace_policy") or {}
    if not isinstance(ws_raw, dict):
        ws_raw = {}
    pub_hosts = [
        str(h).strip().lower()
        for h in (ws_raw.get("public_git_hosts") or DEFAULT_PUBLIC_GIT_HOSTS)
        if str(h).strip()
    ]
    treat_unlisted = bool(ws_raw.get("treat_unlisted_git_host_as_work", True))
    rules: list[WorkspaceRule] = []
    for idx, item in enumerate(ws_raw.get("rules") or []):
        if not isinstance(item, dict):
            continue
        vis = item.get("force_visibility")
        vis_str = str(vis).strip().lower() if isinstance(vis, str) and vis.strip() else None
        if vis_str not in ("private", "family"):
            vis_str = None
        rules.append(
            WorkspaceRule(
                name=str(item.get("name") or f"rule-{idx + 1}"),
                git_hosts=[str(x).strip() for x in (item.get("git_hosts") or []) if str(x).strip()],
                git_url_patterns=[str(x).strip() for x in (item.get("git_url_patterns") or []) if str(x).strip()],
                path_prefixes=[str(x).strip() for x in (item.get("path_prefixes") or []) if str(x).strip()],
                force_tags=[str(x).strip().lower() for x in (item.get("force_tags") or []) if str(x).strip()],
                force_visibility=vis_str,
                exempt_unlisted_git_host=bool(item.get("exempt_unlisted_git_host", False)),
            )
        )

    tg_raw = raw.get("truth_guard") or {}
    if not isinstance(tg_raw, dict):
        tg_raw = {}
    vec_threshold = max(0.0, min(1.0, float(tg_raw.get("vec_threshold", 0.50))))
    trgm_threshold = max(0.0, min(1.0, float(tg_raw.get("trgm_threshold", 0.15))))
    truth_guard = TruthGuardConfig(
        enabled=bool(tg_raw.get("enabled", True)),
        vec_threshold=vec_threshold,
        trgm_threshold=trgm_threshold,
        max_candidates=max(1, int(tg_raw.get("max_candidates", 3))),
        create_proposals=bool(tg_raw.get("create_proposals", True)),
    )
    tl_raw = raw.get("truth_limits") or {}
    if not isinstance(tl_raw, dict):
        tl_raw = {}
    truth_limits = TruthLimits(
        max_chars=max(200, int(tl_raw.get("max_chars", 1200) or 1200)),
        legacy_allowlist=[str(k).strip() for k in (tl_raw.get("legacy_allowlist") or []) if str(k).strip()],
    )
    af_raw = raw.get("artifact_funnel") or {}
    if not isinstance(af_raw, dict):
        af_raw = {}
    artifact_funnel = ArtifactFunnel(
        blacklist_globs=[str(g) for g in (af_raw.get("blacklist_globs") or []) if str(g).strip()],
        whitelist_globs=[str(g) for g in (af_raw.get("whitelist_globs") or []) if str(g).strip()],
        min_chars=max(0, int(af_raw.get("min_chars", 600) or 0)),
        min_headings=max(0, int(af_raw.get("min_headings", 2) or 0)),
        max_bytes=max(1024, int(af_raw.get("max_bytes", 65536) or 65536)),
        doc_kind_rules=[dict(r) for r in (af_raw.get("doc_kind_rules") or []) if isinstance(r, dict)],
    )
    search_raw = raw.get("search") or {}
    if not isinstance(search_raw, dict):
        search_raw = {}

    def _f(key: str, default: float) -> float:
        try:
            return float(search_raw.get(key, default))
        except (TypeError, ValueError):
            return default

    by_channel_raw = search_raw.get("min_cosine_by_channel") or {}
    by_channel = {}
    if isinstance(by_channel_raw, dict):
        for ch, val in by_channel_raw.items():
            try:
                by_channel[str(ch)] = max(0.0, min(1.0, float(val)))
            except (TypeError, ValueError):
                continue
    search = SearchPolicy(
        min_cosine=max(0.0, min(1.0, _f("min_cosine", 0.62))),
        min_cosine_with_lexical_hit=max(0.0, min(1.0, _f("min_cosine_with_lexical_hit", 0.45))),
        recency_boost=max(0.0, _f("recency_boost", 0.03)),
        recency_half_life_days=max(1.0, _f("recency_half_life_days", 30.0)),
        min_cosine_by_channel=by_channel,
    )
    co_raw = raw.get("consolidation") or {}
    if not isinstance(co_raw, dict):
        co_raw = {}
    ret_raw = co_raw.get("retention") or {}
    if not isinstance(ret_raw, dict):
        ret_raw = {}
    d = ConsolidationPolicy()
    consolidation = ConsolidationPolicy(
        enabled=bool(co_raw.get("enabled", d.enabled)),
        coarse_distance=max(0.0, min(1.0, float(co_raw.get("coarse_distance", d.coarse_distance)))),
        min_shared_technical_tokens=max(1, int(co_raw.get("min_shared_technical_tokens", d.min_shared_technical_tokens))),
        allow_same_session=bool(co_raw.get("allow_same_session", d.allow_same_session)),
        knn_top_k=max(1, int(co_raw.get("knn_top_k", d.knn_top_k))),
        max_lineage=max(1, int(co_raw.get("max_lineage", d.max_lineage))),
        max_clusters_per_run=max(1, int(co_raw.get("max_clusters_per_run", d.max_clusters_per_run))),
        max_llm_calls_per_run=max(1, int(co_raw.get("max_llm_calls_per_run", d.max_llm_calls_per_run))),
        max_cluster_size=max(2, int(co_raw.get("max_cluster_size", d.max_cluster_size))),
        merge_target_chars=max(100, int(co_raw.get("merge_target_chars", d.merge_target_chars))),
        merge_max_chars=max(200, int(co_raw.get("merge_max_chars", d.merge_max_chars) or d.merge_max_chars)),
        min_confidence=max(0.0, min(1.0, float(co_raw.get("min_confidence", d.min_confidence)))),
        queue_ttl_days=max(1, int(co_raw.get("queue_ttl_days", d.queue_ttl_days))),
        full_enqueue_limit=max(1, int(co_raw.get("full_enqueue_limit", d.full_enqueue_limit))),
        inbox_backlog_limit=max(1, int(co_raw.get("inbox_backlog_limit", d.inbox_backlog_limit))),
        full_refresh_days=max(1, int(co_raw.get("full_refresh_days", d.full_refresh_days))),
        daily_at=str(co_raw.get("daily_at", d.daily_at) or d.daily_at),
        auto_approve_clean=bool(co_raw.get("auto_approve_clean", d.auto_approve_clean)),
        retention=ConsolidationRetention(
            archive_count_warn=max(1, int(ret_raw.get("archive_count_warn", d.retention.archive_count_warn))),
            archive_age_warn_days=max(1, int(ret_raw.get("archive_age_warn_days", d.retention.archive_age_warn_days))),
        ),
    )
    mr_raw = raw.get("memory_registry") or {}
    kinds_map = _default_memory_kinds()
    if isinstance(mr_raw, dict):
        for k, spec_raw in mr_raw.items():
            clean_k = str(k).strip().lower()
            if not clean_k or not isinstance(spec_raw, dict):
                continue
            default_spec = kinds_map.get(clean_k)
            ch = str(spec_raw.get("channel") or (default_spec.channel if default_spec else "memory")).strip().lower()
            phase = int(spec_raw.get("phase", default_spec.phase if default_spec else 1))
            enabled = bool(spec_raw.get("enabled", default_spec.enabled if default_spec else True))
            kinds_map[clean_k] = MemoryKindSpec(channel=ch, phase=phase, enabled=enabled)
    memory_registry = MemoryRegistryConfig(kinds=kinds_map)

    compat_raw = raw.get("compat_exceptions") or []
    compat_exceptions = [dict(x) for x in compat_raw if isinstance(x, dict)] if isinstance(compat_raw, list) else []
    extra = {k: deep_copy_json(v) for k, v in raw.items() if k not in _KNOWN_POLICY_KEYS}

    return PolicyConfig(
        workspace_policy=WorkspacePolicy(
            public_git_hosts=pub_hosts,
            treat_unlisted_git_host_as_work=treat_unlisted,
            rules=rules,
        ),
        truth_guard=truth_guard,
        search=search,
        truth_limits=truth_limits,
        artifact_funnel=artifact_funnel,
        consolidation=consolidation,
        memory_registry=memory_registry,
        compat_exceptions=compat_exceptions,
        extra=extra,
    )


def load_policy_config(path: Path | str | None) -> PolicyConfig:
    """Load `policy.yaml` if present; otherwise return safe defaults without raising."""
    if not path or not isinstance(path, (str, Path)):
        return PolicyConfig.default()
    p = Path(path)
    if not p.is_file():
        return PolicyConfig.default()
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return PolicyConfig.default()
    return parse_policy_dict(raw)


def save_policy_config(path: Path | str, config: PolicyConfig) -> None:
    """Atomically write `PolicyConfig` to YAML via sibling temp file + `os.replace`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.tmp")
    payload = yaml.safe_dump(config.to_dict(), allow_unicode=True, sort_keys=False)
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, target)
