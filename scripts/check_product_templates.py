#!/usr/bin/env python3
"""Productization guard: what ships to customers must not carry our legacy brand, our private
infrastructure, or plaintext credentials.

Two layers, so internal history is not caught in the same net as release templates:

* STRICT  — files a customer copies verbatim (compose, env template, README, backup/mount scripts,
            macOS packaging scripts, SQL schema). Any legacy brand, private domain/IP/path/host,
            private network address or literal credential fails the build.
* COMPAT  — the client bootstrap, the scanner and pyproject still carry `homebrain` strings on
            purpose (old installs must keep upgrading). They are scanned for private information
            and credentials like STRICT files; each surviving brand string must be registered in
            LEGACY_ALLOWLIST (file + exact fragment). A new, unregistered brand string fails.

Internal docs, tests, data and the migration tools are not scanned (they legitimately hold history).

    python scripts/check_product_templates.py [--json] [--root PATH]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

STRICT_FILES = [
    "docker-compose.yml",
    ".env.example",
    "README.md",
    "pyproject.toml",
    "sql/001_init.sql",
    "src/xbrain/config.py",
    "scripts/install_consolidation_launchd.sh",
    "scripts/laptop_tunnel.sh",
    "apps/macos/scripts/build_app.sh",
    "apps/macos/scripts/package_dmg.sh",
]
COMPAT_FILES = [
    "scripts/bootstrap_client.sh",
    "scripts/scan_sessions.py",
]
SEED_GLOBS = ["deploy/seeds/**/*"]  # strict when the directory exists

# Every fragment below is a deliberate rename-compat string ("改名兼容"): old installs keep
# working through it. Register, do not add: a new `homebrain` string in a COMPAT file fails.
LEGACY_ALLOWLIST: dict[str, list[str]] = {
    "scripts/bootstrap_client.sh": [
        "~/.config/homebrain/client.env",
        ".config/homebrain",
        "HOMEBRAIN_URL",
        "HOMEBRAIN_HOST_ID",
        "homebrain-scan-sessions.py",
        '(xbrain|homebrain)[.-]tunnel',  # generic "a tunnel agent already exists" detection
        'mcp_servers["homebrain"]',
        "HOMEBRAIN:START",
        "HOMEBRAIN:END",
        "HomeBrain) Knowledge Base Routing Rules",
        "com.homebrain.session-scan",
    ],
    "scripts/scan_sessions.py": [
        '".config" / "homebrain" / "client.env"',
        "HOMEBRAIN_URL",
        "HOMEBRAIN_HOST_ID",
    ],
}

BRAND_RE = re.compile(r"homebrain", re.IGNORECASE)
PRIVATE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private-path", re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+/")),
    ("private-network", re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3})\b")),
    ("legacy-credential", re.compile(r"homebrain_pass")),
]
# value never crosses a line boundary: [ \t] instead of \s (a plain \s* after a lazy group swallows the newline and grabs the next line)
SECRET_LINE_RE = re.compile(r"^[ \t]*(?:export[ \t]+)?(POSTGRES_PASSWORD|DATABASE_URL)[ \t]*[=:][ \t]*(.*?)[ \t]*$", re.MULTILINE)
URL_PASSWORD_RE = re.compile(r"://[^:/@\s]+:([^@/\s]*)@")
PLACEHOLDER_RE = re.compile(r"^(?:\$\{[^}]*\}|<[^>]*>|)$")


def secret_violation(name: str, value: str) -> str | None:
    """A literal password in POSTGRES_PASSWORD / DATABASE_URL. Allowed: empty, `${VAR}`, `<placeholder>`."""
    if name == "DATABASE_URL":
        m = URL_PASSWORD_RE.search(value)
        if not m:
            return None
        if PLACEHOLDER_RE.match(m.group(1)):
            return None
        return "literal-password"
    if PLACEHOLDER_RE.match(value):
        return None
    return "literal-password"


def load_extra_rules(path: Path | None) -> list[tuple[str, re.Pattern[str]]]:
    """Load optional local blocklist rules from JSON: {"rules": [{"name": "...", "pattern": "..."}]}."""
    if path is None or not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[tuple[str, re.Pattern[str]]] = []
    for item in data.get("rules") or []:
        name = str(item.get("name") or "").strip()
        pattern = str(item.get("pattern") or "").strip()
        if name and pattern:
            out.append((name, re.compile(pattern)))
    return out


def scan_text(
    text: str,
    *,
    compat: bool,
    allowlist: list[str] | None = None,
    extra_rules: list[tuple[str, re.Pattern[str]]] | None = None,
) -> list[dict[str, Any]]:
    """Return violations for one file's text (no I/O)."""
    found: list[dict[str, Any]] = []
    rules = PRIVATE_PATTERNS + list(extra_rules or [])
    for lineno, line in enumerate(text.splitlines(), 1):
        for label, rx in rules:
            if rx.search(line):
                found.append({"line": lineno, "rule": label, "text": line.strip()[:160]})
        if BRAND_RE.search(line) and not compat:
            found.append({"line": lineno, "rule": "legacy-brand", "text": line.strip()[:160]})
    # secrets (line-anchored, value checked against placeholders)
    for m in SECRET_LINE_RE.finditer(text):
        lineno = text.count("\n", 0, m.start()) + 1
        v = secret_violation(m.group(1), m.group(2))
        if v:
            line = text.splitlines()[lineno - 1] if lineno - 1 < len(text.splitlines()) else ""
            found.append({"line": lineno, "rule": v, "text": line.strip()[:160]})
    if compat and BRAND_RE.search(text):
        allowed = allowlist or []
        used: set[str] = set()
        for lineno, line in enumerate(text.splitlines(), 1):
            if not BRAND_RE.search(line):
                continue
            hit = next((a for a in allowed if a in line), None)
            if hit:
                used.add(hit)
            else:
                found.append({"line": lineno, "rule": "legacy-brand", "text": line.strip()[:160]})
    return sorted(found, key=lambda f: (f["line"], f["rule"]))


def scan_repo(root: Path, *, extra_rules: list[tuple[str, re.Pattern[str]]] | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {"violations": [], "files_scanned": 0, "allowlist_unused": {}, "seeds": []}
    strict = [root / p for p in STRICT_FILES]
    seeds: list[Path] = []
    for pattern in SEED_GLOBS:
        seeds += [p for p in root.glob(pattern) if p.is_file()]
    strict += seeds
    report["seeds"] = sorted(str(p.relative_to(root)) for p in seeds)
    for path in strict:
        if not path.is_file():
            continue
        report["files_scanned"] += 1
        for v in scan_text(path.read_text(encoding="utf-8", errors="replace"), compat=False, extra_rules=extra_rules):
            report["violations"].append({"file": str(path.relative_to(root)), **v})
    for rel in COMPAT_FILES:
        path = root / rel
        if not path.is_file():
            continue
        report["files_scanned"] += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        allow = LEGACY_ALLOWLIST.get(rel, [])
        for v in scan_text(text, compat=True, allowlist=allow, extra_rules=extra_rules):
            report["violations"].append({"file": rel, **v})
        report["allowlist_unused"][rel] = [a for a in allow if a not in text]
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--extra-rules", type=Path, default=None, help="optional JSON blocklist (or set XBRAIN_GUARD_EXTRA_RULES)")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    args = ap.parse_args(argv)
    extra_path = args.extra_rules or (Path(os.environ["XBRAIN_GUARD_EXTRA_RULES"]) if os.environ.get("XBRAIN_GUARD_EXTRA_RULES") else None)
    extra_rules = load_extra_rules(extra_path)
    report = scan_repo(args.root, extra_rules=extra_rules)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"product-template guard: {report['files_scanned']} files scanned, {len(report['violations'])} violation(s)")
        for v in report["violations"]:
            print(f"  {v['file']}:{v['line']} [{v['rule']}] {v['text']}")
        for rel, unused in report["allowlist_unused"].items():
            if unused:
                print(f"  note: {rel}: allowlist entries no longer present (remove them): {unused}")
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
