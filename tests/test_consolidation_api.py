"""P2-2c: admin API for the «记忆合并» inbox — HTTP mapping on top of ConsolidationService.

The service is faked (its real behaviour is covered by the unit and scratch-DB integration tests);
what matters here is status codes and that a real run never starts without `confirm: "apply"`.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from xbrain.server import create_app
from xbrain.admin_routes import _RUNTIME_TASKS
from xbrain.consolidation_service import ConsolidationError, ConsolidationService


class FakeService:
    def __init__(self) -> None:
        self.policy = MagicMock()
        self.policy.full_enqueue_limit = 3000
        self.list_proposals = AsyncMock(return_value={"items": [{"id": "p1", "status": "pending"}], "total": 1})
        self.resolve_proposal = AsyncMock(return_value={"status": "approved", "merged_memory_id": "m9", "idempotent": False})
        self.status = AsyncMock(return_value={"enabled": True, "queue": {"queued": 2}, "calibration": []})
        self.sample_pairs = AsyncMock(return_value=[])
        self.get_state = AsyncMock(return_value=None)
        self.start_run = AsyncMock(return_value="run-1")
        # the service owns the dry run and the whole pass (shared with the CLI / launchd); the route only gates and schedules
        self.dry_run_report = AsyncMock(return_value={
            "dry_run": True, "mode": "full", "stats": {"pairs_scanned": 3, "within_coarse": 1, "with_signal": 1}, "candidates_total": 1,
            "plan": {"full_due": True}, "scans": {"full": {"pairs_scanned": 3}}, "sample": [{"distance": 0.2}],
        })
        self.run = AsyncMock(return_value={
            "mode": "full", "processed": 1, "llm_calls": 1, "proposals": 1, "skipped": 0, "rejected": 0, "failed": 0, "errors": 0,
            "paused_reason": "", "archive": {"archived": 0, "purge_recommended": False},
        })


def _client(fake: FakeService) -> TestClient:
    app = create_app(
        override_deps={
            "db": MagicMock(), "embedder": MagicMock(), "router": MagicMock(), "search": MagicMock(),
            "truth": MagicMock(), "doc": MagicMock(), "mem": MagicMock(), "nas_root": "/tmp", "consolidation": fake,
        },
        manage_lifespan=False,
    )
    return TestClient(app)


def test_list_and_status_pass_through_and_map_errors() -> None:
    fake = FakeService()
    c = _client(fake)
    r = c.get("/api/v1/admin/memory-merges?status=open&limit=10&offset=5")
    assert r.status_code == 200 and r.json()["total"] == 1
    fake.list_proposals.assert_awaited_once_with("open", limit=10, offset=5)
    fake.list_proposals.side_effect = ConsolidationError(422, "bad_status", "nope")
    assert c.get("/api/v1/admin/memory-merges?status=weird").status_code == 422
    assert c.get("/api/v1/admin/consolidation/status").json()["queue"] == {"queued": 2}


def test_resolve_maps_service_errors_to_http_codes() -> None:
    fake = FakeService()
    c = _client(fake)
    ok = c.post("/api/v1/admin/memory-merges/p1/resolve", json={"action": "approve", "resolved_by": "owner"})
    assert ok.status_code == 200 and ok.json()["merged_memory_id"] == "m9"
    fake.resolve_proposal.assert_awaited_once_with("p1", action="approve", override_content=None, resolved_by="owner")
    for status, code in ((404, "not_found"), (409, "duplicate_exists"), (409, "source_archived"), (422, "content_required"), (422, "validation_failed"), (422, "too_long"), (503, "embedder_unavailable")):
        fake.resolve_proposal.side_effect = ConsolidationError(status, code, f"{code} hint")
        r = c.post("/api/v1/admin/memory-merges/p1/resolve", json={"action": "approve", "override_content": "edited"})
        assert r.status_code == status and r.json()["detail"]["error"] == code, code
    # the override text travels to the service untouched
    fake.resolve_proposal.side_effect = None
    c.post("/api/v1/admin/memory-merges/p1/resolve", json={"action": "approve", "override_content": "edited text"})
    assert fake.resolve_proposal.await_args.kwargs["override_content"] == "edited text"


def _finished_task():
    task = _RUNTIME_TASKS["consolidation"]
    for _ in range(200):  # the body runs on the app's loop; give it a moment
        if task.done():
            break
        time.sleep(0.02)
    assert task.done()
    return task


def test_run_endpoint_defaults_to_dry_run_and_gates_real_runs() -> None:
    fake = FakeService()
    c = _client(fake)
    dry = c.post("/api/v1/admin/consolidation/run", json={"mode": "full"})
    assert dry.status_code == 200 and dry.json()["dry_run"] is True and dry.json()["stats"]["pairs_scanned"] == 3
    assert dry.json()["plan"] == {"full_due": True}  # what an auto run would do rides along
    fake.dry_run_report.assert_awaited_once_with("full", sample=30)  # the service owns the dry run: no run row, nothing written
    fake.start_run.assert_not_awaited() and fake.run.assert_not_awaited()
    assert c.post("/api/v1/admin/consolidation/run", json={"mode": "weird"}).status_code == 422
    refused = c.post("/api/v1/admin/consolidation/run", json={"mode": "full", "dry_run": False})
    assert refused.status_code == 400 and refused.json()["detail"]["error"] == "confirm_required"
    fake.start_run.assert_not_awaited()
    started = c.post("/api/v1/admin/consolidation/run", json={"mode": "full", "dry_run": False, "confirm": "apply", "force": True})
    assert started.status_code == 200 and started.json() == {"dry_run": False, "mode": "full", "run_id": "run-1", "status": "started"}
    _finished_task()
    fake.run.assert_awaited_once_with("full", force=True, run_id="run-1")  # one orchestration, shared with the CLI and the launchd job
    # a still-running task refuses a second start (the route only asks whether the task is done)
    _RUNTIME_TASKS["consolidation"] = SimpleNamespace(done=lambda: False)
    try:
        again = c.post("/api/v1/admin/consolidation/run", json={"mode": "incremental", "dry_run": False, "confirm": "apply"})
        assert again.status_code == 409 and again.json()["detail"]["error"] == "already_running"
    finally:
        _RUNTIME_TASKS.pop("consolidation", None)


def test_run_mode_auto_is_the_scheduled_shape_and_dry_runs_pass_through() -> None:
    fake = FakeService()
    c = _client(fake)
    assert c.post("/api/v1/admin/consolidation/run", json={"mode": "auto", "dry_run": False, "confirm": "apply"}).status_code == 200
    _finished_task()
    fake.run.assert_awaited_once_with("auto", force=False, run_id="run-1")
    fake.dry_run_report.return_value = {**fake.dry_run_report.return_value, "mode": "auto"}
    assert c.post("/api/v1/admin/consolidation/run", json={"mode": "auto", "sample": 5}).json()["mode"] == "auto"
    fake.dry_run_report.assert_awaited_with("auto", sample=5)
    _RUNTIME_TASKS.pop("consolidation", None)


def test_run_crash_is_recorded_by_the_service_and_does_not_kill_the_task() -> None:
    fake = FakeService()
    fake.run.side_effect = RuntimeError("llm down")
    c = _client(fake)
    assert c.post("/api/v1/admin/consolidation/run", json={"mode": "full", "dry_run": False, "confirm": "apply"}).status_code == 200
    task = _finished_task()
    assert task.exception() is None  # `run` already put `failed` on the run row; the background task itself ends quietly
    fake.run.side_effect = None
    assert c.post("/api/v1/admin/consolidation/run", json={"mode": "full", "dry_run": False, "confirm": "apply"}).status_code == 200  # next run can start
    _RUNTIME_TASKS.pop("consolidation", None)


def test_kill_switch_blocks_real_runs_but_not_dry_runs() -> None:
    fake = FakeService()
    fake.policy.enabled = False
    c = _client(fake)
    dry = c.post("/api/v1/admin/consolidation/run", json={"mode": "full"})
    assert dry.status_code == 200 and dry.json()["dry_run"] is True          # read-only stays available
    blocked = c.post("/api/v1/admin/consolidation/run", json={"mode": "full", "dry_run": False, "confirm": "apply"})
    assert blocked.status_code == 409 and blocked.json()["detail"]["error"] == "disabled"
    fake.start_run.assert_not_awaited() and fake.run.assert_not_awaited()    # no run row, no task
    assert "consolidation" not in _RUNTIME_TASKS
    # hot re-enable through the policy block restores real runs
    fake.policy.enabled = True
    assert c.post("/api/v1/admin/consolidation/run", json={"mode": "full", "dry_run": False, "confirm": "apply"}).status_code == 200
    _finished_task()
    _RUNTIME_TASKS.pop("consolidation", None)


def test_delete_sources_endpoint_maps_the_service() -> None:
    fake = FakeService()
    fake.delete_sources = AsyncMock(return_value={"status": "superseded", "deleted_source_ids": ["c1", "c2"], "missing_source_ids": [], "superseded_proposal_ids": ["p1", "p2"]})
    c = _client(fake)
    ok = c.post("/api/v1/admin/memory-merges/p1/delete-sources", json={"confirm": "delete", "resolved_by": "owner"})
    assert ok.status_code == 200 and ok.json()["deleted_source_ids"] == ["c1", "c2"]
    fake.delete_sources.assert_awaited_once_with("p1", confirm="delete", resolved_by="owner")
    fake.delete_sources.side_effect = ConsolidationError(400, "confirm_required", "confirm must be delete")
    r = c.post("/api/v1/admin/memory-merges/p1/delete-sources", json={"confirm": "yes"})
    assert r.status_code == 400 and r.json()["detail"]["error"] == "confirm_required"
    fake.delete_sources.side_effect = ConsolidationError(404, "sources_not_found", "gone")
    assert c.post("/api/v1/admin/memory-merges/p1/delete-sources", json={"confirm": "delete"}).status_code == 404
    assert c.post("/api/v1/admin/memory-merges/p1/remove-source", json={"source_id": "c1", "confirm": "delete"}).status_code == 404  # replaced
