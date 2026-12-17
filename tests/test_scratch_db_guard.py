"""2026-12-07: the scratch-DB integration suite must refuse anything that is not a *_test database.

A DSN derived with a sed that silently did nothing once pointed tests/test_consolidation_integration.py
at production; its fixture truncated six tables before any test asserted anything. The suite now exits
before connecting unless the database name ends in _test — this test pins that gate.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "tests" / "test_consolidation_integration.py"


def _run(dsn: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "XBRAIN_TEST_DATABASE_URL"}
    env["XBRAIN_TEST_DATABASE_URL"] = dsn
    env["MEM0_TELEMETRY"] = "false"
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(SUITE), "-q", "-x", "-p", "no:cacheprovider"],
        capture_output=True, text=True, env=env, cwd=ROOT, check=False, timeout=120,
    )


def test_integration_suite_refuses_a_production_shaped_dsn_before_connecting() -> None:
    for dsn in (
        "postgresql://xbrain:pw@127.0.0.1:5432/xbrain",
        "postgresql://xbrain:pw@127.0.0.1:5432/xbrain?sslmode=disable",
        "postgresql://xbrain:pw@127.0.0.1:5432/xbrain_test_backup",
    ):
        r = _run(dsn)
        out = r.stdout + r.stderr
        assert r.returncode != 0, out  # the guard fires at import, so the suite is a collection error, never a silent skip
        assert "REFUSED" in out and "_test" in out and "xbrain" in out
        assert "ERROR collecting tests/test_consolidation_integration.py" in out and "TRUNCATE" not in out  # refused before any connection attempt


def test_integration_suite_still_accepts_a_scratch_name() -> None:
    r = _run("postgresql://xbrain:pw@127.0.0.1:1/xbrain_p24_test")  # port 1: nothing listens, so the fixture fails to connect
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "REFUSED" not in out and "OperationalError" in out  # past the guard; the port simply refuses
