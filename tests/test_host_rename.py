"""P1.6: an explicit, audited way to move a host's watermarks when a device is really renamed —
the alternative (the scanner coming back under a new name) re-reads every session from line 0.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from xbrain.admin_routes import merge_watermark_rows
from xbrain.config import Settings
from xbrain.server import create_app

OLD, NEW = "MacBook", "MacBook-pro"


def _row(session: str, offset: int, *, path: str = "/a.jsonl", sha: str = "", fail_count: int = 0,
         fail_key: str = "", fail_reason: str = "", agent: str = "claude") -> dict[str, Any]:
    return {"source_host": OLD, "agent_type": agent, "session_id": session, "file_path": path,
            "last_line_offset": offset, "last_sha256": sha, "fail_count": fail_count,
            "fail_key": fail_key, "fail_reason": fail_reason}


# ---------------------------------------------------------------- pure merge rule


def test_merge_keeps_the_furthest_reader_and_the_worst_failure_state() -> None:
    old = [_row("s1", 500, path="/old.jsonl", sha="abc", fail_count=2, fail_key="k1", fail_reason="router_transient"),
           _row("s2", 40)]
    new = [{**_row("s1", 300, path="/new.jsonl"), "source_host": NEW}]
    merged = {r["session_id"]: r for r in merge_watermark_rows(old, new)}
    assert merged["s1"]["file_path"] == "/old.jsonl" and merged["s1"]["last_line_offset"] == 500  # furthest reader wins
    assert merged["s1"]["last_sha256"] == "abc"
    assert (merged["s1"]["fail_count"], merged["s1"]["fail_key"], merged["s1"]["fail_reason"]) == (2, "k1", "router_transient")
    assert merged["s2"]["last_line_offset"] == 40  # untouched by the new host


def test_merge_prefers_the_new_row_when_it_read_further_and_keeps_its_nonempty_failure_fields() -> None:
    old = [_row("s1", 100, fail_key="", fail_reason="")]
    new = [{**_row("s1", 900, path="/new.jsonl", sha="n", fail_count=1, fail_key="k2", fail_reason="router_repeated_failure"), "source_host": NEW}]
    merged = merge_watermark_rows(old, new)
    assert len(merged) == 1
    assert merged[0]["file_path"] == "/new.jsonl" and merged[0]["last_line_offset"] == 900 and merged[0]["last_sha256"] == "n"
    assert (merged[0]["fail_count"], merged[0]["fail_key"], merged[0]["fail_reason"]) == (1, "k2", "router_repeated_failure")


def test_merge_takes_failure_details_from_the_other_row_when_the_winner_has_none() -> None:
    old = [_row("s1", 900, fail_key="", fail_reason="")]
    new = [{**_row("s1", 10, fail_count=3, fail_key="k3", fail_reason="router_not_configured"), "source_host": NEW}]
    (m,) = merge_watermark_rows(old, new)
    assert m["last_line_offset"] == 900 and m["file_path"] == "/a.jsonl"
    assert (m["fail_count"], m["fail_key"], m["fail_reason"]) == (3, "k3", "router_not_configured")


# ---------------------------------------------------------------- route


class _FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def fetchall(self) -> list[dict[str, Any]]:
        return self.rows


class _FakeTx:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def __aenter__(self) -> "_FakeTx":
        self.log.append("BEGIN")
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        self.log.append("COMMIT")
        return False


class _FakeConn:
    def __init__(self, old_rows: list[dict[str, Any]], new_rows: list[dict[str, Any]]) -> None:
        self.old_rows, self.new_rows = old_rows, new_rows
        self.log: list[str] = []
        self.statements: list[tuple[str, Any]] = []

    async def execute(self, sql: str, params: Any = ()) -> _FakeCursor:
        head = sql.lstrip().split()[0].upper()
        self.log.append(head)
        self.statements.append((" ".join(sql.split()), params))
        if head == "SELECT":
            host = params[0]
            return _FakeCursor(self.old_rows if host == OLD else self.new_rows)
        return _FakeCursor([])

    def transaction(self) -> _FakeTx:
        return _FakeTx(self.log)


class _FakeCM:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self.conn

    async def __aexit__(self, *exc: Any) -> bool:
        return False


def _client(conn: _FakeConn, settings: Settings | None = None) -> TestClient:
    db = MagicMock()
    db.connection = lambda: _FakeCM(conn)
    deps: dict[str, Any] = {
        "db": db, "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
        "truth": MagicMock(), "doc": MagicMock(), "mem": MagicMock(), "nas_root": "/tmp",
    }
    app = create_app(settings=settings, override_deps=deps, manage_lifespan=False)
    return TestClient(app)


def test_rename_migrates_merges_and_deletes_inside_one_transaction() -> None:
    conn = _FakeConn(
        old_rows=[_row("s1", 500, path="/old.jsonl", sha="abc", fail_count=2, fail_key="k1", fail_reason="router_transient"), _row("s2", 40)],
        new_rows=[{**_row("s1", 300, path="/new.jsonl"), "source_host": NEW}],
    )
    r = _client(conn).post(f"/api/v1/admin/hosts/{OLD}/rename", json={"new_host": NEW, "confirm": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["old_host"] == OLD and body["new_host"] == NEW
    assert body["migrated"] == 2 and body["merged_into_existing"] == 1
    assert conn.log[0] == "BEGIN" and conn.log[-1] == "COMMIT"
    assert conn.log.count("INSERT") == 2 and conn.log[-2] == "DELETE"
    inserts = [(s, p) for s, p in conn.statements if s.startswith("INSERT")]
    s1_params = next(p for s, p in inserts if "s1" in p)
    assert NEW in s1_params and "/old.jsonl" in s1_params and 500 in s1_params and "abc" in s1_params  # the furthest reader's state moves to the new host
    delete_sql, delete_params = next((s, p) for s, p in conn.statements if s.startswith("DELETE"))
    assert delete_params == (OLD,) and "WHERE source_host" in delete_sql


def test_rename_is_idempotent_when_the_old_host_has_no_rows() -> None:
    conn = _FakeConn(old_rows=[], new_rows=[])
    r = _client(conn).post(f"/api/v1/admin/hosts/{OLD}/rename", json={"new_host": NEW, "confirm": True})
    assert r.status_code == 200 and r.json()["migrated"] == 0
    assert "INSERT" not in conn.log and "DELETE" not in conn.log


@pytest.mark.parametrize(
    "payload",
    [
        {"new_host": NEW},  # no confirm
        {"new_host": NEW, "confirm": False},
        {"new_host": "   ", "confirm": True},
        {"new_host": OLD, "confirm": True},  # renaming onto itself
    ],
    ids=["no-confirm", "confirm-false", "empty", "same-name"],
)
def test_rename_refuses_unconfirmed_or_degenerate_requests(payload: dict[str, Any]) -> None:
    conn = _FakeConn(old_rows=[_row("s1", 5)], new_rows=[])
    r = _client(conn).post(f"/api/v1/admin/hosts/{OLD}/rename", json=payload)
    assert r.status_code == 400, r.text
    assert conn.log == []  # nothing ran


def test_rename_requires_the_admin_bearer_token_when_one_is_configured() -> None:
    conn = _FakeConn(old_rows=[_row("s1", 5)], new_rows=[])
    client = _client(conn, settings=Settings(admin_api_token="secret-token"))
    assert client.post(f"/api/v1/admin/hosts/{OLD}/rename", json={"new_host": NEW, "confirm": True}).status_code == 401
    ok = client.post(f"/api/v1/admin/hosts/{OLD}/rename", json={"new_host": NEW, "confirm": True}, headers={"Authorization": "Bearer secret-token"})
    assert ok.status_code == 200 and ok.json()["migrated"] == 1
