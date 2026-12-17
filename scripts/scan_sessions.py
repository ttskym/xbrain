#!/usr/bin/env python3
"""Zero-dependency cross-device xBrain session scanner (Claude Code + Antigravity).

Uses ONLY Python 3.9+ standard library so any new Mac/Linux machine can run it
with system python3 without cloning xBrain's virtualenv or installing packages.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import platform
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any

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
_LEGACY_CLIENT_ENV = Path.home() / ".config" / "homebrain" / "client.env"
_DEFAULT_CLIENT_ENV = Path.home() / ".config" / "xbrain" / "client.env"
# Identity pin (P1.6): the host id a scanner first ran with. Watermarks are keyed by source_host, so a
# lost or renamed env must never let the scanner come back as a "new device" and re-read every session.
_DEFAULT_HOST_MARKER = Path.home() / ".config" / "xbrain" / "host_id"
_DEFAULT_NOTIFY_STATE = Path.home() / ".cache" / "xbrain" / "scan_notify_state.json"
_DEFAULT_TRACKED_DOCS = Path.home() / ".config" / "xbrain" / "tracked_docs.json"
_DEFAULT_NOTIFY_COOLDOWN_SEC = 1800.0
_MIN_SUBSTANTIVE_CHARS = 60
_MIN_ARTIFACT_CHARS = 600
_MAX_ARTIFACT_BYTES = 65536
_IGNORED_ARTIFACT_DIRS = frozenset({
    "node_modules",
    ".venv",
    "venv",
    ".git",
    "__pycache__",
    "dist",
    "build",
    ".build",
    ".superpowers",
    ".gemini",
})
_IGNORED_ARTIFACT_FILENAMES = frozenset({"changelog.md", "license.md", "changes.md"})
_HEADING_LINE_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")


def _notify_macos(title: str, message: str) -> None:
    """Send a non-blocking macOS desktop notification via osascript."""
    if platform.system() != "Darwin":
        return
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    safe_msg = message[:240].replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        subprocess.Popen(
            ["osascript", "-e", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def notify_with_cooldown(
    key: str,
    title: str,
    message: str,
    cooldown_seconds: float = _DEFAULT_NOTIFY_COOLDOWN_SEC,
    state_path: Path | None = None,
    notify_fn: Any | None = None,
    now_ts: float | None = None,
) -> bool:
    """Emit a local notification at most once per `cooldown_seconds` for a given `key`."""
    path = state_path or _DEFAULT_NOTIFY_STATE
    now = time.time() if now_ts is None else now_ts
    state: dict[str, float] = {}
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state = {str(k): float(v) for k, v in raw.items()}
    except (OSError, ValueError, TypeError):
        state = {}

    last_ts = state.get(key)
    if last_ts is not None and (now - last_ts) < cooldown_seconds:
        return False

    state[key] = now
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass

    fn = notify_fn or _notify_macos
    fn(title, message)
    return True


def _check_server_alerts(
    base: str,
    notify_state_path: Path | None = None,
    notify_fn: Any | None = None,
    cooldown_seconds: float = _DEFAULT_NOTIFY_COOLDOWN_SEC,
) -> None:
    """Query xBrain /health and surface active server-side LLM alerts locally."""
    try:
        health = _http_json("GET", f"{base}/health", timeout=10.0)
    except Exception:
        return
    alert = health.get("alert")
    if not isinstance(alert, dict) or not alert.get("active"):
        return

    active_list = alert.get("active_alerts")
    items = [a for a in active_list if isinstance(a, dict) and a.get("active")] if isinstance(active_list, list) else []
    if not items:
        items = [alert]

    for item in items:
        kind = str(item.get("kind") or "unknown")
        msg = str(item.get("message") or "xBrain active alert")
        notify_with_cooldown(
            key=f"server:{kind}",
            title=f"xBrain 服务端告警 ({kind})",
            message=msg,
            cooldown_seconds=cooldown_seconds,
            state_path=notify_state_path,
            notify_fn=notify_fn,
        )


def _parse_env_file(path: Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    if not path.is_file():
        return cfg
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def load_client_env(env_path: Path | None = None) -> dict[str, str]:
    """Load key=value pairs from ~/.config/xbrain/client.env with legacy fallback."""
    if env_path is not None:
        return _parse_env_file(env_path)
    cfg = _parse_env_file(_LEGACY_CLIENT_ENV)
    cfg.update(_parse_env_file(_DEFAULT_CLIENT_ENV))
    return cfg


def resolve_server_url(explicit: str | None = None, env_cfg: dict[str, str] | None = None) -> str:
    """Resolve server URL preferring XBRAIN_URL with HOMEBRAIN_URL fallback."""
    if explicit and explicit.strip():
        return explicit.strip()
    for key in ("XBRAIN_URL", "HOMEBRAIN_URL"):
        env_val = os.environ.get(key, "").strip()
        if env_val:
            return env_val
    if env_cfg:
        for key in ("XBRAIN_URL", "HOMEBRAIN_URL"):
            cfg_val = (env_cfg.get(key) or "").strip()
            if cfg_val:
                return cfg_val
    return "http://127.0.0.1:18765"


def resolve_host_id(explicit: str | None = None, env_cfg: dict[str, str] | None = None) -> str:
    """Resolve stable host identifier resistant to macOS Wi-Fi hostname drift."""
    return resolve_host_id_with_source(explicit=explicit, env_cfg=env_cfg)[0]


def resolve_host_id_with_source(
    explicit: str | None = None, env_cfg: dict[str, str] | None = None
) -> tuple[str, str]:
    """Resolve the host id and where it came from.

    Priority: explicit flag > process env > client.env > identity pin (``host_id`` marker) >
    ``scutil --get LocalHostName`` > socket hostname. The pin sits above the hostname so a deleted env
    does not change the device identity.
    """
    if explicit and explicit.strip():
        return explicit.strip(), "explicit"
    for key in ("XBRAIN_HOST_ID", "HOMEBRAIN_HOST_ID"):
        env_val = os.environ.get(key, "").strip()
        if env_val:
            return env_val, "environ"
    if env_cfg:
        for key in ("XBRAIN_HOST_ID", "HOMEBRAIN_HOST_ID"):
            cfg_val = (env_cfg.get(key) or "").strip()
            if cfg_val:
                return cfg_val, "client.env"
    pinned = _read_host_marker()
    if pinned:
        return pinned, "marker"
    if platform.system() == "Darwin":
        try:
            out = subprocess.check_output(
                ["scutil", "--get", "LocalHostName"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            ).strip()
            if out and out.lower() not in ("localhost", "bogon"):
                return out, "scutil"
        except Exception:
            pass
    host = socket.gethostname().split(".")[0].strip()
    if host and host.lower() not in ("localhost", "bogon"):
        return host, "socket"
    return "mac-client", "fallback"


class HostIdentityRefused(RuntimeError):
    """The resolved host id differs from the pinned one; the scanner must not run."""


def _read_host_marker(path: Path | None = None) -> str:
    marker = path or _DEFAULT_HOST_MARKER
    try:
        return marker.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _write_host_marker(identity: str, path: Path | None = None) -> None:
    marker = path or _DEFAULT_HOST_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(identity.strip() + "\n")


def ensure_host_identity(resolved: str, marker_path: Path | None = None, *, accept_new: bool = False) -> tuple[str, str]:
    """Pin the scanner's host identity to ``marker_path`` (single line, 0644, no secrets).

    Returns ``(identity, source, previous_pin)`` with source ``marker-created`` (first run),
    ``match`` (pin and resolution agree) or ``marker-updated`` (``accept_new``); ``previous_pin`` is
    the identity the pin held before, ``""`` on first run.
    Raises :class:`HostIdentityRefused` when the resolved id differs from the pin and ``accept_new``
    is not set — callers must then exit without scanning, writing, or advancing watermarks.
    """
    identity = resolved.strip()
    if not identity:
        raise HostIdentityRefused("resolved host id is empty")
    pinned = _read_host_marker(marker_path)
    if not pinned:
        _write_host_marker(identity, marker_path)
        return identity, "marker-created", ""
    if pinned == identity:
        return identity, "match", pinned
    if not accept_new:
        raise HostIdentityRefused(f"resolved={identity} marker={pinned}")
    _write_host_marker(identity, marker_path)
    return identity, "marker-updated", pinned


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Perform HTTP JSON request bypassing system/Clash proxies for local/tunnel endpoints."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _extract_agy_user_text(raw_content: Any) -> str:
    text = str(raw_content or "").strip()
    m = _USER_REQUEST_RE.search(text)
    return m.group(1).strip() if m else text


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


def _record_explicit_write(
    ledger: dict[str, Any],
    tool_name: str,
    args: dict[str, Any],
    doc_meta_list: list[dict[str, Any]] | None = None,
) -> bool:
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
        if doc_meta_list is not None and sp:
            doc_meta_list.append(
                {
                    "source_path": sp,
                    "title": str(args.get("title") or "").strip(),
                    "tags": [str(t).strip().lower() for t in (args.get("tags") or []) if str(t).strip()],
                    "visibility": str(args.get("visibility") or "private").strip().lower(),
                    "doc_kind": str(args.get("doc_kind") or "").strip().lower() or None,
                }
            )
    elif "short_memory_save" in tool_name or "short_memory_close" in tool_name:
        matched = True
        sk = str(args.get("scope_key") or "").strip()
        if sk and sk not in ledger["short_term_scopes"]:
            ledger["short_term_scopes"].append(sk)
    elif "memory_add" in tool_name:
        matched = True
        ledger["memory_count"] += 1
    return matched


def _record_touched_path(touched_paths: list[str], tool_name: str, args: dict[str, Any]) -> None:
    low = tool_name.lower()
    raw_path = ""
    if low in ("write", "edit", "multiedit"):
        raw_path = str(args.get("file_path") or args.get("path") or "").strip()
    elif low in ("write_file", "edit_file"):
        raw_path = str(args.get("Path") or args.get("TargetFile") or "").strip()
    if raw_path and raw_path.lower().endswith(".md") and raw_path not in touched_paths:
        touched_paths.append(raw_path)


def _collect_agy_kb_writes(
    tool_calls: Any,
    ledger: dict[str, Any],
    touched_paths: list[str] | None = None,
    doc_meta_list: list[dict[str, Any]] | None = None,
) -> bool:
    if not isinstance(tool_calls, list):
        return False
    wrote = False
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        name = str(tc.get("name") or "")
        args = _parse_tool_args(tc.get("args"))
        if touched_paths is not None:
            _record_touched_path(touched_paths, name, args)
        if name == "call_mcp_tool":
            tname = str(args.get("ToolName") or "")
            targs = _parse_tool_args(args.get("Arguments"))
            if any(t in tname for t in _KB_WRITE_TOOLS):
                if _record_explicit_write(ledger, tname, targs, doc_meta_list=doc_meta_list):
                    wrote = True
        elif any(t in name for t in _KB_WRITE_TOOLS):
            if _record_explicit_write(ledger, name, args, doc_meta_list=doc_meta_list):
                wrote = True
    return wrote


def sanitize_git_remote_url(url: str) -> str:
    """Strip embedded credentials from HTTP/HTTPS/SSH Git remote URLs."""
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        try:
            parsed = urllib.parse.urlparse(raw)
            if parsed.username or parsed.password:
                netloc = parsed.hostname or ""
                if parsed.port:
                    netloc = f"{netloc}:{parsed.port}"
                return urllib.parse.urlunparse(parsed._replace(netloc=netloc))
        except ValueError:
            return raw
    return raw


def detect_git_remote(cwd: str | None) -> str | None:
    """Walk up from `cwd` looking for `.git/config` and return sanitized remote URL."""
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


def parse_claude_file(path: Path, start_offset: int = 0) -> dict[str, Any]:
    messages: list[dict[str, str]] = []
    message_offsets: list[int] = []  # absolute line index *after* each message (per-batch watermark)
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    cwd: str | None = None
    already_wrote_kb = False
    explicit_writes: dict[str, Any] = {
        "truth_keys": [],
        "doc_paths": [],
        "short_term_scopes": [],
        "memory_count": 0,
    }
    touched_paths: list[str] = []
    explicit_doc_meta: list[dict[str, Any]] = []

    for line_no, line in enumerate(lines[start_offset:], start=start_offset):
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
            parts: list[str] = []
            for c in raw:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "tool_use":
                    tname = str(c.get("name") or "")
                    targs = _parse_tool_args(c.get("input"))
                    _record_touched_path(touched_paths, tname, targs)
                    if any(t in tname for t in _KB_WRITE_TOOLS):
                        if _record_explicit_write(explicit_writes, tname, targs, doc_meta_list=explicit_doc_meta):
                            already_wrote_kb = True
                elif c.get("type") == "text":
                    parts.append(str(c.get("text", "")))
            raw = "\n".join(parts)
        text = str(raw).strip()
        if not text or text.startswith("<local-command") or text.startswith("<command-"):
            continue
        messages.append({"role": role, "content": text[:4000]})
        message_offsets.append(line_no + 1)

    return {
        "messages": messages,
        "message_offsets": message_offsets,
        "new_offset": len(lines),
        "cwd": cwd,
        "already_wrote_kb": already_wrote_kb,
        "explicit_writes": explicit_writes,
        "touched_paths": touched_paths,
        "explicit_doc_meta": explicit_doc_meta,
        "is_subagent": False,
    }


def parse_antigravity_file(path: Path, start_offset: int = 0) -> dict[str, Any]:
    messages: list[dict[str, str]] = []
    message_offsets: list[int] = []  # absolute line index *after* each message (per-batch watermark)
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    already_wrote_kb = False
    explicit_writes: dict[str, Any] = {
        "truth_keys": [],
        "doc_paths": [],
        "short_term_scopes": [],
        "memory_count": 0,
    }
    touched_paths: list[str] = []
    explicit_doc_meta: list[dict[str, Any]] = []
    cwd: str | None = None

    has_agy_steps = False
    has_user_explicit = False
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "SYSTEM_MESSAGE"):
            has_agy_steps = True
        if d.get("source") == "USER_EXPLICIT" and d.get("type") == "USER_INPUT":
            has_user_explicit = True
        if not cwd and d.get("type") == "PLANNER_RESPONSE":
            cwd = _extract_cwd_from_agy_calls(d.get("tool_calls"))
        if has_user_explicit and cwd:
            break

    if has_agy_steps and not has_user_explicit:
        return {
            "messages": [],
            "new_offset": len(lines),
            "cwd": None,
            "already_wrote_kb": False,
            "explicit_writes": explicit_writes,
            "touched_paths": [],
            "explicit_doc_meta": [],
            "is_subagent": True,
        }

    for line_no, line in enumerate(lines[start_offset:], start=start_offset):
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
                message_offsets.append(line_no + 1)
            continue
        if step_type == "PLANNER_RESPONSE":
            if _collect_agy_kb_writes(
                d.get("tool_calls"),
                explicit_writes,
                touched_paths=touched_paths,
                doc_meta_list=explicit_doc_meta,
            ):
                already_wrote_kb = True
            if not cwd:
                cwd = _extract_cwd_from_agy_calls(d.get("tool_calls"))
            content = d.get("content")
            if isinstance(content, str) and content.strip():
                messages.append({"role": "assistant", "content": content.strip()[:4000]})
                message_offsets.append(line_no + 1)
            continue

        role = d.get("role") or step_type
        if role not in ("user", "assistant"):
            continue
        content = d.get("content") or d.get("text") or ""
        if isinstance(content, list):
            content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
        text = str(content).strip()
        if text:
            messages.append({"role": role, "content": text[:4000]})
            message_offsets.append(line_no + 1)

    return {
        "messages": messages,
        "message_offsets": message_offsets,
        "new_offset": len(lines),
        "cwd": cwd,
        "already_wrote_kb": already_wrote_kb,
        "explicit_writes": explicit_writes,
        "touched_paths": touched_paths,
        "explicit_doc_meta": explicit_doc_meta,
        "is_subagent": False,
    }


def discover_session_files(
    claude_root: Path | None = None,
    agy_root: Path | None = None,
) -> list[tuple[str, str, Path]]:
    """Discover (agent_type, session_id, path) tuples across Claude Code and Antigravity."""
    c_root = claude_root or Path("~/.claude/projects").expanduser()
    a_root = agy_root or Path("~/.gemini/antigravity/brain").expanduser()
    found: list[tuple[str, str, Path]] = []

    if c_root.is_dir():
        for p in sorted(c_root.glob("*/*.jsonl")):
            if "subagents" in p.parts:
                continue
            found.append(("claude", p.stem, p))

    if a_root.is_dir():
        for p in sorted(a_root.glob("*/.system_generated/logs/transcript.jsonl")):
            session_id = p.parents[2].name
            found.append(("antigravity", session_id, p))

    return found


def is_substantive_batch(messages: list[dict[str, str]]) -> bool:
    """Quick local zero-cost filter to skip trivial fragments before hitting LLM triage."""
    if not messages:
        return False
    has_user = any(m.get("role") == "user" for m in messages)
    has_assistant = any(m.get("role") == "assistant" for m in messages)
    total_chars = sum(len(m.get("content", "")) for m in messages)
    return has_user and has_assistant and total_chars >= _MIN_SUBSTANTIVE_CHARS


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _extract_markdown_title(content: str, fallback: str) -> str:
    for line in content.splitlines():
        m = _HEADING_LINE_RE.match(line)
        if m:
            return re.sub(r"[`*_]", "", m.group(1)).strip()[:120]
    return fallback


def extract_artifact_candidates(
    touched_paths: list[str],
    cwd: str | None,
    exclude_rel_paths: set[str] | None = None,
) -> tuple[list[dict[str, str]], dict[str, Path]]:
    """Filter touched `.md` paths inside `cwd` into sanitized `artifact_candidates` + local path map."""
    if not cwd or not touched_paths:
        return [], {}
    try:
        root = Path(os.path.expanduser(cwd)).resolve()
    except OSError:
        return [], {}
    if not root.is_dir():
        return [], {}

    excluded = {p.strip().lstrip("./") for p in (exclude_rel_paths or set()) if p.strip()}
    candidates: list[dict[str, str]] = []
    local_map: dict[str, Path] = {}

    for raw in touched_paths:
        try:
            p = Path(os.path.expanduser(raw))
            if not p.is_absolute():
                p = root / p
            resolved = p.resolve()
        except OSError:
            continue

        if not resolved.is_file() or not resolved.is_relative_to(root):
            continue
        rel = resolved.relative_to(root).as_posix()
        if rel in excluded:
            continue
        parts = PurePosixPath(rel).parts
        if any(part in _IGNORED_ARTIFACT_DIRS for part in parts):
            continue
        if resolved.name.lower() in _IGNORED_ARTIFACT_FILENAMES:
            continue

        try:
            raw_bytes = resolved.read_bytes()
        except OSError:
            continue
        if len(raw_bytes) > _MAX_ARTIFACT_BYTES:
            continue
        content = raw_bytes.decode("utf-8", errors="ignore")
        if len(content.strip()) < _MIN_ARTIFACT_CHARS:
            continue
        heading_count = sum(1 for ln in content.splitlines() if _HEADING_LINE_RE.match(ln))
        if heading_count < 2:
            continue

        title = _extract_markdown_title(content, fallback=resolved.stem)
        candidates.append({"rel_path": rel, "title": title, "content": content})
        local_map[rel] = resolved

    return candidates, local_map


def load_tracked_docs(path: Path | None = None) -> dict[str, Any]:
    target = path or _DEFAULT_TRACKED_DOCS
    if not target.is_file():
        return {"version": 1, "items": []}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            return {"version": int(raw.get("version") or 1), "items": list(raw["items"])}
    except (OSError, ValueError, TypeError):
        pass
    return {"version": 1, "items": []}


def save_tracked_docs(data: dict[str, Any], path: Path | None = None) -> None:
    target = path or _DEFAULT_TRACKED_DOCS
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def register_tracked_doc(
    tracked_docs_path: Path | None,
    *,
    local_path: str,
    source_path: str,
    title: str = "",
    tags: list[str] | None = None,
    visibility: str = "private",
    doc_kind: str | None = None,
    last_sha256: str | None = None,
) -> None:
    """Register or update a local Markdown file in `tracked_docs.json` for SHA256 drift sync."""
    clean_sp = source_path.strip().lstrip("./")
    if not clean_sp or not local_path:
        return
    p = Path(os.path.expanduser(local_path)).resolve()
    sha = last_sha256
    if sha is None:
        if not p.is_file():
            return
        sha = _sha256_text(p.read_text(encoding="utf-8", errors="ignore"))

    data = load_tracked_docs(tracked_docs_path)
    items = [it for it in data["items"] if isinstance(it, dict)]
    entry = {
        "local_path": str(p),
        "source_path": clean_sp,
        "title": title or p.stem,
        "last_sha256": sha,
        "tags": list(tags or []),
        "visibility": visibility if visibility in ("private", "family") else "private",
        "doc_kind": doc_kind,
        "offline": False,
    }
    replaced = False
    for idx, it in enumerate(items):
        if it.get("source_path") == clean_sp or it.get("local_path") == str(p):
            items[idx] = entry
            replaced = True
            break
    if not replaced:
        items.append(entry)
    data["items"] = items
    save_tracked_docs(data, tracked_docs_path)


def sync_tracked_docs(base_url: str, tracked_docs_path: Path | None = None) -> dict[str, int]:
    """Check locally tracked docs for SHA256 drift and re-ingest modified files silently."""
    data = load_tracked_docs(tracked_docs_path)
    items = [it for it in data.get("items", []) if isinstance(it, dict)]
    stats = {"synced": 0, "unchanged": 0, "offline": 0, "failed": 0}
    if not items:
        return stats

    base = base_url.rstrip("/")
    dirty = False
    for it in items:
        local_raw = str(it.get("local_path") or "").strip()
        source_path = str(it.get("source_path") or "").strip().lstrip("./")
        if not local_raw or not source_path:
            continue
        p = Path(os.path.expanduser(local_raw))
        if not p.is_file():
            if not it.get("offline"):
                it["offline"] = True
                dirty = True
            stats["offline"] += 1
            continue

        if it.get("offline"):
            it["offline"] = False
            dirty = True

        try:
            content = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            stats["failed"] += 1
            continue
        sha = _sha256_text(content)
        if sha == it.get("last_sha256"):
            stats["unchanged"] += 1
            continue

        title = str(it.get("title") or _extract_markdown_title(content, p.stem))
        payload: dict[str, Any] = {
            "source_path": source_path,
            "title": title,
            "content": content,
            "tags": list(it.get("tags") or []),
            "visibility": str(it.get("visibility") or "private"),
        }
        if it.get("doc_kind"):
            payload["doc_kind"] = it["doc_kind"]
        ep = str(it.get("entity_path") or "").strip().lower()
        if not ep:
            for anc in p.parents:
                if (anc / ".git").exists():
                    cand = anc.name.strip().lower()
                    if cand and cand not in ("tmp", "private", "var", "users", "home", "root"):
                        ep = cand
                    break
        if ep:
            payload["entity_path"] = ep
        try:
            _http_json("POST", f"{base}/api/v1/ingest/artifact-sync", payload=payload, timeout=60.0)
            it["last_sha256"] = sha
            it["title"] = title
            dirty = True
            stats["synced"] += 1
        except Exception as exc:
            stats["failed"] += 1
            print(f"xBrain artifact sync failed for {source_path}: {exc}", file=sys.stderr)

    if dirty:
        data["items"] = items
        save_tracked_docs(data, tracked_docs_path)
    return stats


_MAX_RESCAN_SUSPECT_LINES = 20


def _note_rescan_flag(resp: Any, *, agent_type: str, sid: str, suspect_keys: set[tuple[str, str]], stats: dict[str, int]) -> None:
    """The server flagged this watermark post as the host's first for a session other hosts already know."""
    if not isinstance(resp, dict) or not resp.get("rescan_suspected"):
        return
    if (agent_type, sid) not in suspect_keys:
        suspect_keys.add((agent_type, sid))
        stats["rescan_suspected"] += 1
    print(
        f"rescan_suspected: session={sid} agent={agent_type} other_hosts={resp.get('other_hosts')} (confirmed at watermark post)",
        file=sys.stderr,
    )


def scan(
    mode: str,
    limit_sessions: int,
    base_url: str,
    host_id: str,
    min_idle_minutes: float,
    claude_root: Path | None = None,
    agy_root: Path | None = None,
    notify_state_path: Path | None = None,
    notify_fn: Any | None = None,
    tracked_docs_path: Path | None = None,
) -> dict[str, int]:
    """Incrementally scan idle Claude + Antigravity sessions and push to xBrain HTTP API."""
    base = base_url.rstrip("/")
    try:
        wm_resp = _http_json(
            "GET",
            f"{base}/api/v1/watermarks?source_host={urllib.parse.quote(host_id)}",
            timeout=15.0,
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"xBrain unreachable at {base} ({exc}); skipping this cycle.")
        return {"scanned": 0, "ingested": 0, "skipped_triage": 0, "skipped_local": 0, "failed": 0, "transient": 0, "abandoned": 0, "rescan_suspected": 0}

    wm_map: dict[tuple[str, str], dict[str, Any]] = {
        (row["agent_type"], row["session_id"]): row
        for row in (wm_resp.get("watermarks") or [])
    }

    now = time.time()
    idle_cutoff_sec = 0.0 if mode == "bulk" else max(0.0, min_idle_minutes * 60.0)
    stats = {"scanned": 0, "ingested": 0, "skipped_triage": 0, "skipped_local": 0, "failed": 0, "transient": 0, "abandoned": 0, "rescan_suspected": 0}

    # Rescan observation (P1.6 §3): the server lists sessions other hosts already know but this host
    # does not. That is only meaningful for sessions this machine actually has on disk — the other
    # device's own sessions are not rescans — so the list is consulted per discovered session below.
    other_host_sessions: dict[tuple[str, str], dict[str, Any]] = {
        (str(sus.get("agent_type") or ""), str(sus.get("session_id") or "")): sus
        for sus in (wm_resp.get("other_host_sessions") or [])
    }
    suspect_keys: set[tuple[str, str]] = set()
    suspect_logged = 0

    def _note_local_rescan_suspect(agent_type: str, sid: str) -> None:
        """A local session with no watermark here but one under another host: the renamed-scanner signature."""
        nonlocal suspect_logged
        key = (agent_type, sid)
        if key in suspect_keys or key not in other_host_sessions:
            return
        suspect_keys.add(key)
        stats["rescan_suspected"] += 1
        if suspect_logged < _MAX_RESCAN_SUSPECT_LINES:
            suspect_logged += 1
            sus = other_host_sessions[key]
            print(
                f"rescan_suspected: session={sid} agent={agent_type} other_host={sus.get('source_host')} other_offset={sus.get('last_line_offset')}",
                file=sys.stderr,
            )
        notify_with_cooldown(
            key="rescan_suspected",
            title="xBrain 采集器：疑似主机改名",
            message=(
                f"疑似主机改名：本机会话 {sid[:8]} 在其他主机名下已有记录（{other_host_sessions[key].get('source_host')}），"
                "本机将从第 0 行重读。若确为改名：先用管理接口过户水位线，再 --accept-new-identity。"
            ),
            state_path=notify_state_path,
            notify_fn=notify_fn,
        )

    for agent_type, sid, path in discover_session_files(claude_root=claude_root, agy_root=agy_root):
        if stats["scanned"] >= limit_sessions:
            break
        _note_local_rescan_suspect(agent_type, sid)
        try:
            st = path.stat()
            if idle_cutoff_sec > 0 and (now - st.st_mtime) < idle_cutoff_sec:
                continue
            raw_bytes = path.read_bytes()
        except OSError:
            continue

        sha = hashlib.sha256(raw_bytes).hexdigest()
        wm = wm_map.get((agent_type, sid))
        if wm and wm.get("last_sha256") == sha:
            continue
        offset = int(wm["last_line_offset"]) if wm else 0

        try:
            rich = (
                parse_claude_file(path, start_offset=offset)
                if agent_type == "claude"
                else parse_antigravity_file(path, start_offset=offset)
            )
        except OSError:
            continue

        msgs = rich["messages"]
        new_offset = int(rich["new_offset"])
        msg_offsets: list[int] = list(rich.get("message_offsets") or [])
        batch_held = False  # a batch got 503 -> its watermark stays put, retry next round
        last_committed = offset  # highest watermark already posted for this session
        if rich["is_subagent"] or not is_substantive_batch(msgs):
            stats["skipped_local"] += 1
        else:
            batch_size = 24
            cwd_val = rich.get("cwd")
            git_remote = detect_git_remote(cwd_val)
            try:
                idle_minutes: int | None = max(0, int((time.time() - path.stat().st_mtime) // 60))
            except OSError:
                idle_minutes = None
            explicit_doc_paths = set((rich.get("explicit_writes") or {}).get("doc_paths") or [])
            artifact_candidates, cand_local_map = extract_artifact_candidates(
                rich.get("touched_paths") or [],
                cwd=cwd_val,
                exclude_rel_paths=explicit_doc_paths,
            )
            for doc_meta in rich.get("explicit_doc_meta") or []:
                sp = str(doc_meta.get("source_path") or "").strip().lstrip("./")
                if sp and cwd_val:
                    candidate_local = Path(os.path.expanduser(cwd_val)) / sp
                    if candidate_local.is_file():
                        register_tracked_doc(
                            tracked_docs_path,
                            local_path=str(candidate_local),
                            source_path=sp,
                            title=str(doc_meta.get("title") or candidate_local.stem),
                            tags=list(doc_meta.get("tags") or []),
                            visibility=str(doc_meta.get("visibility") or "private"),
                            doc_kind=doc_meta.get("doc_kind"),
                        )
            try:
                for i in range(0, len(msgs), batch_size):
                    batch = msgs[i : i + batch_size]
                    is_final_batch = (i + batch_size) >= len(msgs)
                    ingest_payload: dict[str, Any] = {
                        "messages": batch,
                        "session_id": sid,
                        "source_host": host_id,
                        "agent_type": agent_type,
                        "cwd": cwd_val,
                        "already_wrote_kb": bool(rich.get("already_wrote_kb")),
                        "explicit_writes": rich.get("explicit_writes"),
                        "is_final_batch": is_final_batch,
                    }
                    if idle_minutes is not None:
                        ingest_payload["idle_minutes"] = idle_minutes
                    if i == 0 and artifact_candidates:
                        ingest_payload["artifact_candidates"] = artifact_candidates
                    if git_remote:
                        ingest_payload["git_remote"] = git_remote
                    try:
                        res = _http_json(
                            "POST",
                            f"{base}/api/v1/ingest/session",
                            payload=ingest_payload,
                            timeout=120.0,
                        )
                    except urllib.error.HTTPError as exc:
                        if exc.code == 503:
                            # Router transient failure: hold THIS batch's watermark (it will be
                            # re-sent next round) and move on to the next session instead of
                            # blocking the whole scan behind one poisoned batch.
                            stats["transient"] += 1
                            batch_held = True
                            print(
                                f"xBrain router transient (503) for {agent_type}/{sid} batch at message {i}; "
                                f"watermark held, retrying next round",
                                file=sys.stderr,
                            )
                            break
                        # Any other HTTP status is a per-session problem (bad payload, server bug):
                        # report it, keep the watermark, but do not stall the remaining sessions.
                        stats["failed"] += 1
                        batch_held = True
                        print(f"xBrain ingest failed for {agent_type}/{sid}: {exc}", file=sys.stderr)
                        notify_with_cooldown(
                            key="scan_ingest_failed",
                            title="xBrain 扫描入库失败",
                            message=f"{agent_type}/{sid[:8]} 入库失败（水位线未推进，下轮自动重试）: {exc}",
                            state_path=notify_state_path,
                            notify_fn=notify_fn,
                        )
                        break
                    if res.get("abandoned"):
                        stats["abandoned"] += 1
                    elif res.get("skipped_by_triage"):
                        stats["skipped_triage"] += 1
                    else:
                        stats["ingested"] += int(res.get("added") or 0)
                        for ingested_rel in res.get("ingested_docs") or []:
                            rel_clean = str(ingested_rel).strip().lstrip("./")
                            local_p = cand_local_map.get(rel_clean)
                            if local_p is not None:
                                register_tracked_doc(
                                    tracked_docs_path,
                                    local_path=str(local_p),
                                    source_path=rel_clean,
                                    tags=list(res.get("tags") or []),
                                    visibility=str(res.get("visibility") or "private"),
                                )
                    # Commit progress batch by batch so a later 503 never re-sends an earlier batch.
                    end_idx = min(i + batch_size, len(msgs)) - 1
                    if end_idx < len(msg_offsets) and msg_offsets[end_idx] > last_committed:
                        # An INTERMEDIATE post must carry an empty sha: the next round short-circuits
                        # on `last_sha256 == whole-file sha`, which would silently skip a batch that
                        # is still held back by a 503. Only a post that reaches the end of the file
                        # may stamp the real sha.
                        reached_end = msg_offsets[end_idx] >= new_offset
                        _note_rescan_flag(
                            _http_json(
                            "POST",
                            f"{base}/api/v1/watermarks",
                            payload={
                                "source_host": host_id,
                                "agent_type": agent_type,
                                "session_id": sid,
                                "file_path": str(path),
                                "last_line_offset": msg_offsets[end_idx],
                                "last_sha256": sha if reached_end else "",
                            },
                            timeout=15.0,
                            ),
                            agent_type=agent_type, sid=sid, suspect_keys=suspect_keys, stats=stats,
                        )
                        last_committed = msg_offsets[end_idx]
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                # Connection-level failure (server unreachable): stop the whole scan, nothing advanced.
                stats["failed"] += 1
                print(f"xBrain ingest failed for {agent_type}/{sid}: {exc}", file=sys.stderr)
                notify_with_cooldown(
                    key="scan_ingest_failed",
                    title="xBrain 扫描入库失败",
                    message=f"{agent_type}/{sid[:8]} 入库失败（水位线未推进，下轮自动重试）: {exc}",
                    state_path=notify_state_path,
                    notify_fn=notify_fn,
                )
                break
            except Exception as exc:  # unexpected per-session error: contain it to this session
                stats["failed"] += 1
                batch_held = True
                print(f"xBrain ingest failed for {agent_type}/{sid}: {exc}", file=sys.stderr)
                notify_with_cooldown(
                    key="scan_ingest_failed",
                    title="xBrain 扫描入库失败",
                    message=f"{agent_type}/{sid[:8]} 入库失败（水位线未推进，下轮自动重试）: {exc}",
                    state_path=notify_state_path,
                    notify_fn=notify_fn,
                )

        if not batch_held and last_committed < new_offset:
            _note_rescan_flag(
                _http_json(
                    "POST",
                    f"{base}/api/v1/watermarks",
                    payload={
                        "source_host": host_id,
                        "agent_type": agent_type,
                        "session_id": sid,
                        "file_path": str(path),
                        "last_line_offset": new_offset,
                        "last_sha256": sha,
                    },
                    timeout=15.0,
                ),
                agent_type=agent_type, sid=sid, suspect_keys=suspect_keys, stats=stats,
            )
        stats["scanned"] += 1

    drift_stats = sync_tracked_docs(base, tracked_docs_path=tracked_docs_path)
    _check_server_alerts(base, notify_state_path=notify_state_path, notify_fn=notify_fn)
    print(
        f"Host={host_id} scanned={stats['scanned']} ingested_memories={stats['ingested']} "
        f"skipped_triage={stats['skipped_triage']} skipped_local={stats['skipped_local']} "
        f"failed={stats['failed']} transient={stats['transient']} abandoned={stats['abandoned']} docs_synced={drift_stats['synced']} "
        f"rescan_suspected={stats['rescan_suspected']}"
    )
    return stats


def main() -> None:
    env_cfg = load_client_env()
    default_url = resolve_server_url(env_cfg=env_cfg)
    default_host, default_host_source = resolve_host_id_with_source(env_cfg=env_cfg)

    parser = argparse.ArgumentParser(description="xBrain cross-device session scanner")
    parser.add_argument("--mode", choices=["live", "bulk"], default="live")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--base-url", default=default_url)
    parser.add_argument("--host-id", default=default_host)
    parser.add_argument("--min-idle-minutes", type=float, default=20.0)
    parser.add_argument(
        "--accept-new-identity",
        action="store_true",
        help="accept a host id that differs from the pin in ~/.config/xbrain/host_id (updates the pin; migrates nothing)",
    )
    parser.add_argument(
        "--check-identity",
        action="store_true",
        help="resolve and pin the host identity, print it, and exit without scanning",
    )
    args = parser.parse_args()

    # Identity lock comes first: a renamed host must never silently re-read every session from line 0.
    try:
        identity, id_source, previous_pin = ensure_host_identity(args.host_id, accept_new=args.accept_new_identity)
    except HostIdentityRefused as exc:
        print(f"host_identity_refused: {exc}", file=sys.stderr)
        _notify_macos(
            "xBrain 采集器已停止",
            f"主机身份与记录不一致（{exc}）。为避免重扫历史会话，本次未运行；确认要改名请加 --accept-new-identity。",
        )
        sys.exit(2)
    if default_host_source == "marker" and args.host_id == default_host:
        print(f"host_identity_from_marker: client.env carries no host id; continuing as the pinned identity {identity}", file=sys.stderr)
    if id_source == "marker-created":
        print(f"host_identity_pinned: {identity}", file=sys.stderr)
    elif id_source == "marker-updated":
        print(f"host_identity_updated: old={previous_pin} new={identity} (watermarks stay under {previous_pin}: migrate them with the admin rename endpoint)", file=sys.stderr)
    if args.check_identity:
        print(identity)
        return

    try:
        scan(
            mode=args.mode,
            limit_sessions=args.limit,
            base_url=args.base_url,
            host_id=identity,
            min_idle_minutes=args.min_idle_minutes,
        )
    except Exception as exc:
        print(f"xBrain scan warning: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
