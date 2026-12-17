"""Productization guard: release templates must stay free of the legacy brand, private
infrastructure and literal credentials; compat files may keep registered legacy strings only."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_product_templates.py"


@pytest.fixture(scope="module")
def guard():
    spec = importlib.util.spec_from_file_location("check_product_templates", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- patterns


@pytest.mark.parametrize(
    "line,rule",
    [
        ("container_name: homebrain-pg", "legacy-brand"),
        ("# HomeBrain compat", "legacy-brand"),
        ("cp /Users/alice/x .", "private-path"),
        ("WORKDIR=/home/bob/project", "private-path"),
        ("NAS=192.168.10.2", "private-network"),
        ("host=10.0.0.8", "private-network"),
        ("host=172.20.1.5", "private-network"),
        ("PGPASSWORD=homebrain_pass", "legacy-credential"),
        ("DATABASE_URL=postgresql://xbrain:S3cret@127.0.0.1:5432/xbrain", "literal-password"),
        ("DATABASE_URL=postgresql://xbrain:change-me@127.0.0.1:5432/xbrain", "literal-password"),
        ("POSTGRES_PASSWORD=hunter2", "literal-password"),
    ],
)
def test_strict_patterns_catch_each_forbidden_class(guard, line, rule) -> None:
    assert rule in [v["rule"] for v in guard.scan_text(line, compat=False)]


@pytest.mark.parametrize(
    "line",
    [
        "container_name: xbrain-pg",
        "DATABASE_URL=postgresql://xbrain:<set-password>@127.0.0.1:5432/xbrain",
        "DATABASE_URL=postgresql://xbrain:${PGPASSWORD}@127.0.0.1:5432/xbrain",
        "POSTGRES_PASSWORD=",
        "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set in .env}",
        "listen 127.0.0.1:8765  # localhost only",
        "version 10.0",  # not a network address
        "postgresql.org/docs/16/app-pg-dumpall",  # 16 is not an address either
    ],
)
def test_strict_patterns_allow_placeholders_and_loopback(guard, line) -> None:
    assert guard.scan_text(line, compat=False) == []


def test_extra_rules_blocklist_from_json(guard, tmp_path: Path) -> None:
    rules_file = tmp_path / "local-rules.json"
    rules_file.write_text(
        json.dumps({"rules": [{"name": "private-domain", "pattern": r"corp\.example\.com"}]}),
        encoding="utf-8",
    )
    extra = guard.load_extra_rules(rules_file)
    hits = guard.scan_text("curl https://internal.corp.example.com/mcp", compat=False, extra_rules=extra)
    assert [h["rule"] for h in hits] == ["private-domain"]


# ---------------------------------------------------------------- compat layer


def test_compat_file_new_brand_string_fails_but_registered_one_passes(guard) -> None:
    allow = ["HOMEBRAIN_URL", "~/.config/homebrain/client.env"]
    ok = "for key in (\"XBRAIN_URL\", \"HOMEBRAIN_URL\"):\n  legacy = ~/.config/homebrain/client.env\n"
    assert guard.scan_text(ok, compat=True, allowlist=allow) == []
    bad = ok + "cp x ~/.local/bin/homebrain-tool.sh\n"
    (v,) = guard.scan_text(bad, compat=True, allowlist=allow)
    assert v["rule"] == "legacy-brand" and v["line"] == 3


def test_compat_file_still_rejects_private_information(guard) -> None:
    allow = ["HOMEBRAIN_URL"]
    text = "x = HOMEBRAIN_URL\npath = /Users/alice/work\n"
    (v,) = guard.scan_text(text, compat=True, allowlist=allow)
    assert v["rule"] == "private-path"


# ---------------------------------------------------------------- repo


def test_repository_passes_the_guard(guard) -> None:
    report = guard.scan_repo(ROOT)
    assert report["violations"] == [], report["violations"]
    assert report["files_scanned"] >= len(guard.STRICT_FILES) + len(guard.COMPAT_FILES) - 1  # every listed file that exists


def test_internal_docs_are_not_scanned(guard, tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "history.md").write_text("homebrain /Users/alice/x homebrain_pass\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "x.py").write_text("homebrain_pass\n", encoding="utf-8")
    assert guard.scan_repo(tmp_path)["violations"] == []


def test_seed_files_would_be_scanned_strictly(guard, tmp_path: Path) -> None:
    seed = tmp_path / "deploy" / "seeds" / "truths.md"
    seed.parent.mkdir(parents=True)
    seed.write_text("home = 192.168.10.1\n", encoding="utf-8")
    report = guard.scan_repo(tmp_path)
    assert [v["file"] for v in report["violations"]] == ["deploy/seeds/truths.md"] and report["seeds"] == ["deploy/seeds/truths.md"]


def test_cli_exit_code_and_json(guard, capsys: pytest.CaptureFixture) -> None:
    assert guard.main(["--root", str(ROOT)]) == 0
    out = capsys.readouterr().out
    assert "0 violation(s)" in out
    assert guard.main(["--root", str(ROOT), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["violations"] == []


def test_allowlist_entries_all_still_present(guard) -> None:
    # an entry whose string disappeared from its file must be removed from LEGACY_ALLOWLIST
    report = guard.scan_repo(ROOT)
    assert all(not unused for unused in report["allowlist_unused"].values()), report["allowlist_unused"]
