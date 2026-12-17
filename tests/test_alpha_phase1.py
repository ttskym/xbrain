from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain import API_VERSION, __version__
from xbrain.config import ensure_xbrain_home, resolve_config_path, resolve_xbrain_home
from xbrain.db import Database
from xbrain.server import create_app


def test_resolve_xbrain_home_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom_home = tmp_path / "custom_home"
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / ".env").write_text("OWNER_ID=default\n", encoding="utf-8")
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()

    # 1. Explicit XBRAIN_HOME wins
    monkeypatch.setenv("XBRAIN_HOME", str(custom_home))
    assert resolve_xbrain_home(cwd=repo_dir) == custom_home

    # 2. Existing checkout (.env or models.yaml) wins when XBRAIN_HOME unset
    monkeypatch.delenv("XBRAIN_HOME", raising=False)
    assert resolve_xbrain_home(cwd=repo_dir) == repo_dir

    # 3. Fallback to ~/.xbrain outside a repo
    assert resolve_xbrain_home(cwd=empty_dir) == Path.home() / ".xbrain"


def test_ensure_xbrain_home_and_resolve_config(tmp_path: Path) -> None:
    home = tmp_path / "xbrain_home"
    resolved = ensure_xbrain_home(home)
    assert resolved == home
    assert (home / "data").is_dir()
    assert (home / "logs").is_dir()
    assert (home / "run").is_dir()
    assert (home / "models.yaml").is_file()
    assert (home / "policy.yaml").is_file()

    assert resolve_config_path("models.yaml", xbrain_home=home, cwd=tmp_path) == home / "models.yaml"


@pytest.mark.asyncio
async def test_run_migrations_applies_ordered_and_skips_applied(tmp_path: Path) -> None:
    base_sql = tmp_path / "001_init.sql"
    base_sql.write_text("-- base ddl\n", encoding="utf-8")
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    (mig_dir / "001_system_meta.sql").write_text("CREATE TABLE IF NOT EXISTS system_meta (key TEXT PRIMARY KEY);\n", encoding="utf-8")
    (mig_dir / "002_extra.sql").write_text("CREATE TABLE IF NOT EXISTS extra_tbl (id INT);\n", encoding="utf-8")

    executed: list[tuple[str, Any]] = []

    class _FakeCursor:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        async def fetchall(self) -> list[dict[str, Any]]:
            return self._rows

    class _FakeConn:
        async def execute(self, sql: str, params: Any = None) -> _FakeCursor:
            executed.append((sql.strip(), params))
            if "SELECT version FROM schema_migrations" in sql:
                return _FakeCursor([{"version": "001_system_meta"}])
            return _FakeCursor([])

        @asynccontextmanager
        async def transaction(self):
            yield

    class _FakePool:
        @asynccontextmanager
        async def connection(self):
            yield _FakeConn()

    db = Database.__new__(Database)
    db.dsn = "postgresql://unused"
    db.pool = _FakePool()  # type: ignore[assignment]

    applied = await db.run_migrations(base_sql, mig_dir)
    assert applied == ["002_extra"]
    assert any("CREATE TABLE IF NOT EXISTS extra_tbl" in sql for sql, _ in executed)
    assert not any("CREATE TABLE IF NOT EXISTS system_meta" in sql for sql, _ in executed)


def test_health_and_overview_expose_version_handshake(tmp_path: Path) -> None:
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value={"ok": 1, "cnt": 0, "total": 0.0})
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_alerts = MagicMock()
    fake_alerts.status.return_value = {"active": False, "active_alerts": []}
    fake_orch = MagicMock()
    fake_orch.get_metrics.return_value = {"daily_calls": 0, "daily_max_calls": 120, "channel_hits": {}}

    app = create_app(
        override_deps={
            "db": fake_db,
            "alerts": fake_alerts,
            "orchestrator": fake_orch,
            "nas_root": str(tmp_path),
        },
        manage_lifespan=False,
    )
    client = TestClient(app)

    h = client.get("/health")
    assert h.status_code == 200
    h_data = h.json()
    assert h_data["server_version"] == __version__
    assert h_data["api_version"] == API_VERSION
    assert h_data["server_version"] == "0.1.0-alpha.2"

    ov = client.get("/api/v1/admin/overview")
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["server_version"] == __version__
    assert ov_data["api_version"] == API_VERSION
