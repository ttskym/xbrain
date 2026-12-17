from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from xbrain.config import Settings
from xbrain.mem_service import MemService
from xbrain.policy import PolicyConfig, load_policy_config
from xbrain.server import create_app


def _make_admin_app(
    tmp_path: Path,
    admin_api_token: str = "",
    overrides: dict | None = None,
) -> tuple[TestClient, dict]:
    policy_path = tmp_path / "policy.yaml"
    cfg = Settings(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        policy_config_path=str(policy_path),
        admin_api_token=admin_api_token,
        owner_id="default",
    )

    mock_db = MagicMock()
    mock_db.fetchone = AsyncMock(return_value={"ok": 1, "cnt": 3, "total": 1.25})
    mock_db.fetchall = AsyncMock(return_value=[])

    mock_alerts = MagicMock()
    mock_alerts.status.return_value = {"active": False, "active_alerts": []}

    mock_truth = MagicMock()
    mock_truth.list_all = AsyncMock(return_value=[])
    mock_truth.get_history = AsyncMock(return_value=[])
    mock_truth.rollback = AsyncMock(return_value={"key": "home.net", "version": 3})
    mock_truth.upsert = AsyncMock(return_value={"key": "home.net", "version": 2})
    mock_truth.delete = AsyncMock(return_value=True)

    mock_doc = MagicMock()
    mock_doc.list_documents = AsyncMock(return_value=[])
    mock_doc.get_document = AsyncMock(return_value=None)
    mock_doc.delete_document = AsyncMock(return_value=True)

    mock_mem = MagicMock()
    mock_mem.policy_config = PolicyConfig.default()
    mock_mem.manage_pending_truth = AsyncMock(return_value={"pending": []})
    mock_mem.list_memories = AsyncMock(return_value=[])
    mock_mem.add_memory = AsyncMock(return_value={"results": [{"id": "m1", "memory": "note"}]})
    mock_mem.delete_memory = AsyncMock(return_value=True)

    deps = {
        "db": mock_db,
        "alerts": mock_alerts,
        "truth": mock_truth,
        "doc": mock_doc,
        "mem": mock_mem,
        "nas_root": str(tmp_path),
    }
    if overrides:
        deps.update(overrides)

    app = create_app(settings=cfg, override_deps=deps, manage_lifespan=False)
    return TestClient(app), deps


def test_admin_auth_loopback_and_bearer_token(tmp_path: Path) -> None:
    client_no_token, _ = _make_admin_app(tmp_path, admin_api_token="")
    assert client_no_token.get("/api/v1/admin/overview").status_code == 200
    forwarded = client_no_token.get(
        "/api/v1/admin/overview",
        headers={"X-Forwarded-For": "203.0.113.10"},
    )
    assert forwarded.status_code == 403

    client_with_token, _ = _make_admin_app(tmp_path, admin_api_token="secret-admin-123")
    assert client_with_token.get("/api/v1/admin/overview").status_code == 401
    assert (
        client_with_token.get(
            "/api/v1/admin/overview",
            headers={"Authorization": "Bearer wrong"},
        ).status_code
        == 401
    )
    ok_resp = client_with_token.get(
        "/api/v1/admin/overview",
        headers={"Authorization": "Bearer secret-admin-123"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["postgres"] == "ok"


def test_admin_truths_and_reviews_endpoints(tmp_path: Path) -> None:
    client, deps = _make_admin_app(tmp_path)

    deps["truth"].list_all = AsyncMock(
        return_value=[{"id": "t1", "key": "home.net", "title": "Net", "content": "10.0.0.1", "tags": ["home"], "visibility": "private", "version": 1, "source": "mcp", "updated_at": "2026-12-01T00:00:00Z"}]
    )
    r_list = client.get("/api/v1/admin/truths", params={"prefix": "home."})
    assert r_list.status_code == 200
    assert r_list.json()["truths"][0]["key"] == "home.net"

    # Put with work tag forces visibility="private"
    r_put = client.put(
        "/api/v1/admin/truths/work.repo",
        json={"title": "Repo", "content": "body", "tags": ["WORK", "git"], "visibility": "family", "reason": "edit"},
    )
    assert r_put.status_code == 200
    assert deps["truth"].upsert.call_args.kwargs["visibility"] == "private"
    assert deps["truth"].upsert.call_args.kwargs["tags"] == ["work", "git"]

    # Invalid key rejected
    assert client.put("/api/v1/admin/truths/..etc", json={"title": "x", "content": "y"}).status_code == 400

    # History & rollback
    deps["truth"].get_history = AsyncMock(return_value=[{"id": "h1", "fact_key": "home.net", "version": 1, "title": "Net", "content": "old", "tags": [], "reason": "init", "superseded_at": "2026-12-01"}])
    assert client.get("/api/v1/admin/truths/home.net/history").status_code == 200
    assert client.post("/api/v1/admin/truths/home.net/rollback", json={"version": 1}).status_code == 200

    # Delete missing returns 404
    deps["truth"].delete = AsyncMock(return_value=False)
    assert client.delete("/api/v1/admin/truths/missing.key").status_code == 404

    # Reviews list + resolve with override_content
    deps["mem"].manage_pending_truth = AsyncMock(
        side_effect=[
            {
                "pending": [{"id": "rev-1", "target_key": "home.net", "proposed_content": "new", "current_content": "old"}],
                "total": 42,
            },
            {"status": "approved", "target_key": "home.net"},
        ]
    )
    rev_list = client.get("/api/v1/admin/reviews", params={"limit": 20, "offset": 0, "target_key": "home.net"})
    assert rev_list.status_code == 200
    assert rev_list.json()["pending"][0]["current_content"] == "old"
    assert rev_list.json()["total"] == 42
    deps["mem"].manage_pending_truth.assert_any_call(action="list", limit=20, offset=0, target_key="home.net")

    rev_res = client.post(
        "/api/v1/admin/reviews/rev-1/resolve",
        json={"action": "approve", "override_content": "edited merged content"},
    )
    assert rev_res.status_code == 200
    deps["mem"].manage_pending_truth.assert_awaited_with(
        action="approve",
        review_id="rev-1",
        override_content="edited merged content",
    )

    # Bulk reject endpoint
    deps["mem"].bulk_reject_reviews = AsyncMock(side_effect=[12, ValueError("At least one bulk-reject filter is required")])
    bulk_ok = client.post("/api/v1/admin/reviews/bulk-reject", json={"legacy_empty_reason_only": True})
    assert bulk_ok.status_code == 200
    assert bulk_ok.json() == {"status": "rejected", "rejected_count": 12}

    bulk_bad = client.post("/api/v1/admin/reviews/bulk-reject", json={})
    assert bulk_bad.status_code == 400


def test_admin_memories_documents_policy_and_ledger(tmp_path: Path) -> None:
    client, deps = _make_admin_app(tmp_path)

    # Mem0 list & delete
    deps["mem"].list_memories = AsyncMock(return_value={"memories": [{"id": "m1", "content": "prefer dark theme", "tags": ["ui"]}], "total": 1})
    assert client.get("/api/v1/admin/memories").json()["memories"][0]["id"] == "m1"
    assert client.post("/api/v1/admin/memories", json={"content": "remember X", "tags": ["home"]}).status_code == 200
    deps["mem"].delete_memory = AsyncMock(return_value=False)
    assert client.delete("/api/v1/admin/memories/missing-id").status_code == 404

    # Documents list, detail, delete
    deps["doc"].list_documents = AsyncMock(return_value=[{"id": "d1", "title": "Spec", "source_path": "tech/spec.md", "tags": ["tech"], "visibility": "private", "chunk_count": 2, "updated_at": "2026-12-01"}])
    assert client.get("/api/v1/admin/documents").json()["documents"][0]["id"] == "d1"
    deps["doc"].get_document = AsyncMock(return_value={"document": {"id": "d1", "title": "Spec"}, "chunks": [{"chunk_index": 0, "heading_path": "H1", "content": "body"}]})
    assert client.get("/api/v1/admin/documents/d1").json()["chunks"][0]["heading_path"] == "H1"
    assert client.delete("/api/v1/admin/documents/d1").status_code == 200

    # Policy get, hot-reload put, evaluate
    new_policy_payload = {
        "workspace_policy": {
            "public_git_hosts": ["github.com"],
            "treat_unlisted_git_host_as_work": True,
            "rules": [
                {
                    "name": "corp-dir",
                    "path_prefixes": ["~/corp"],
                    "force_tags": ["work"],
                    "force_visibility": "private",
                }
            ],
        },
        "truth_guard": {"enabled": True, "vec_threshold": 0.55, "trgm_threshold": 0.2, "max_candidates": 4},
    }
    put_pol = client.put("/api/v1/admin/policy", json=new_policy_payload)
    assert put_pol.status_code == 200
    assert (tmp_path / "policy.yaml").is_file()
    loaded = load_policy_config(tmp_path / "policy.yaml")
    assert loaded.truth_guard.vec_threshold == 0.55
    assert deps["mem"].policy_config.truth_guard.max_candidates == 4

    eval_pol = client.post("/api/v1/admin/policy/evaluate", json={"cwd": "~/corp/service"})
    assert eval_pol.status_code == 200
    assert "work" in eval_pol.json()["force_tags"]
    assert eval_pol.json()["force_visibility"] == "private"

    # Ledger with multi-currency rows + overview by-currency totals + active routes
    mock_router = MagicMock()
    mock_router.routes = {"default": [], "bulk_ingest": []}
    mock_router._resolve_chain = lambda name: (
        [{"name": "qwen_plan", "model": "qwen3.8-max"}, {"name": "deepseek_api", "model": "deepseek-chat"}]
        if name == "default"
        else [{"name": "qwen_plan", "model": "qwen3.8-flash"}]
    )
    deps["router"] = mock_router
    app_with_router = create_app(
        settings=Settings(
            nas_brain_root=str(tmp_path),
            local_data_dir=str(tmp_path),
            policy_config_path=str(tmp_path / "policy.yaml"),
        ),
        override_deps=deps,
        manage_lifespan=False,
    )
    client_r = TestClient(app_with_router)
    deps["db"].fetchall = AsyncMock(
        side_effect=[
            [
                {"provider": "qwen_plan", "model": "qwen3.8-max", "currency": "CNY", "calls": 190, "ok_calls": 118, "error_calls": 72, "prompt_tokens": 1000, "completion_tokens": 200, "total_cost_usd": 0.0, "total_cost_local": 0.0},
                {"provider": "deepseek_api", "model": "deepseek-chat", "currency": "CNY", "calls": 5, "ok_calls": 4, "error_calls": 1, "prompt_tokens": 1000, "completion_tokens": 200, "total_cost_usd": 0.05, "total_cost_local": 0.36},
                {"provider": "deepseek", "model": "deepseek-flash", "currency": "CNY", "calls": 10, "ok_calls": 10, "error_calls": 0, "prompt_tokens": 1000, "completion_tokens": 200, "total_cost_usd": 0.0, "total_cost_local": 0.0},
            ],
            [
                {"provider": "qwen_plan", "model": "qwen3.8-max", "task_type": "default", "status": "fallback_error", "fallback_from": None, "latency_ms": 25000, "error_message": "qwen_plan ReadTimeout", "created_at": "2026-12-01T09:14:00Z"},
            ],
            [
                {"provider": "qwen_plan", "model": "qwen3.8-max", "status": "ok", "error_message": "", "created_at": "2026-12-01T10:00:00Z"},
                {"provider": "deepseek_api", "model": "deepseek-chat", "status": "fallback_error", "error_message": "invalid JSON", "created_at": "2026-12-01T09:14:01Z"},
                {"provider": "deepseek", "model": "deepseek-flash", "status": "ok", "error_message": "", "created_at": "2026-11-27T08:00:00Z"},
            ],
            [{"currency": "CNY", "total": 0.36}],
            [{"currency": "CNY", "total": 1.44}],
        ]
    )
    ledger = client_r.get("/api/v1/admin/ledger", params={"days": 7})
    assert ledger.status_code == 200
    body = ledger.json()
    assert body["summary"][0]["current_status"] == "ok"
    assert body["summary"][0]["ok_calls"] == 118
    assert body["summary"][0]["error_calls"] == 72
    assert body["summary"][1]["currency"] == "CNY"
    assert body["summary"][1]["total_cost_local"] == 0.36
    assert body["summary"][1]["current_status"] == "degraded"
    assert body["summary"][1]["last_error"] == "invalid JSON"
    assert body["summary"][1]["is_active"] is True
    assert body["summary"][2]["is_active"] is False
    assert body["summary"][2]["current_status"] == "retired"
    assert body["active_providers"] == ["qwen_plan", "deepseek_api"]
    assert body["active_routes"]["default"] == ["qwen_plan/qwen3.8-max", "deepseek_api/deepseek-chat"]
    assert body["model_statuses"]["qwen_plan/qwen3.8-max"]["status"] == "ok"
    assert body["model_statuses"]["qwen_plan/qwen3.8-flash"]["status"] == "idle"
    assert body["recent_failures"][0]["error_message"] == "qwen_plan ReadTimeout"

    ov = client_r.get("/api/v1/admin/overview")
    assert ov.status_code == 200
    assert ov.json()["cost_7d_by_currency"] == {"CNY": 0.36}
    assert ov.json()["cost_30d_by_currency"] == {"CNY": 1.44}

    # Verify summary_rows SQL excludes health_probe
    summary_sql = deps["db"].fetchall.call_args_list[0].args[0]
    assert "health_probe" in summary_sql

    # Probe endpoint: single node, probe all, and validation error
    mock_router.active_route_hops = MagicMock(
        return_value=[("qwen_plan", "qwen3.8-max"), ("deepseek_api", "deepseek-chat")]
    )
    mock_router.probe_model = AsyncMock(
        side_effect=[
            {"provider": "deepseek_api", "model": "deepseek-chat", "ok": True, "status": "ok", "latency_ms": 120, "error_message": ""},
            {"provider": "qwen_plan", "model": "qwen3.8-max", "ok": True, "status": "ok", "latency_ms": 95, "error_message": ""},
            {"provider": "deepseek_api", "model": "deepseek-chat", "ok": False, "status": "degraded", "latency_ms": 40, "error_message": "HTTP 400"},
        ]
    )
    p_one = client_r.post("/api/v1/admin/models/probe", json={"provider": "deepseek_api", "model": "deepseek-chat"})
    assert p_one.status_code == 200
    assert len(p_one.json()["results"]) == 1
    assert p_one.json()["results"][0]["ok"] is True

    p_all = client_r.post("/api/v1/admin/models/probe", json={})
    assert p_all.status_code == 200
    assert len(p_all.json()["results"]) == 2
    assert p_all.json()["results"][1]["ok"] is False

    p_bad = client_r.post("/api/v1/admin/models/probe", json={"provider": "deepseek_api"})
    assert p_bad.status_code == 400


async def test_mem_service_list_and_delete_uses_filters(tmp_path: Path) -> None:
    # B-R3: the console list reads the mem0 table via own SQL (archived excluded, real total); no mem0.get_all.
    fake_mem0 = MagicMock()
    fake_mem0.delete.side_effect = [None, ValueError("Memory with id missing not found")]
    fake_db = MagicMock()
    fake_db.fetchone = AsyncMock(return_value={"cnt": 1})
    fake_db.fetchall = AsyncMock(
        return_value=[
            {"id": "m2", "memory": "fact 2", "vec_score": None,
             "payload": {"tags": ["work"], "visibility": "private", "source": "s", "created_at": "2026-12-01T02:00:00Z", "updated_at": "2026-12-01T02:00:00Z"}}
        ]
    )
    svc = MemService(
        db=fake_db,
        settings=Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), owner_id="alice"),
        truth_service=MagicMock(),
        enable_mem0=False,
    )
    svc.mem0 = fake_mem0

    res = await svc.list_memories(tag="work", limit=50)
    fake_mem0.get_all.assert_not_called()
    sqls = " ".join(c.args[0] for c in fake_db.fetchall.call_args_list) + " ".join(c.args[0] for c in fake_db.fetchone.call_args_list)
    assert "archived" in sqls and "payload->'tags' ? %s" in sqls
    assert res["total"] == 1 and [m["id"] for m in res["memories"]] == ["m2"]

    assert await svc.delete_memory("m1") is True
    assert await svc.delete_memory("missing") is False


async def test_mem_service_paginated_reviews_and_bulk_reject(tmp_path: Path) -> None:
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(
        side_effect=[
            [
                {
                    "id": "rev-1",
                    "target_key": "home.net",
                    "proposed_content": "p1",
                    "evidence_snippet": "e1",
                    "reason": "",
                    "source_session": "s1",
                    "created_at": "2026-12-01",
                    "current_title": "Net",
                    "current_content": "c1",
                    "total_count": 125,
                }
            ],
            [{"id": "rev-1"}, {"id": "rev-2"}],
        ]
    )
    svc = MemService(
        db=fake_db,
        settings=Settings(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path)),
        truth_service=MagicMock(),
        enable_mem0=False,
    )

    listed = await svc.manage_pending_truth("list", limit=10, offset=5, target_key="home.net")
    assert listed["total"] == 125
    assert len(listed["pending"]) == 1
    assert "total_count" not in listed["pending"][0]

    rejected_cnt = await svc.bulk_reject_reviews(legacy_empty_reason_only=True)
    assert rejected_cnt == 2

    import pytest
    with pytest.raises(ValueError, match="bulk-reject"):
        await svc.bulk_reject_reviews()


def test_admin_overview_storage_backend_decoupling_and_components(tmp_path: Path, monkeypatch) -> None:
    import os

    local_dir = tmp_path / "local_data"
    local_dir.mkdir(parents=True, exist_ok=True)

    def _make_client_for(nas_root: str) -> TestClient:
        mock_db = MagicMock()
        mock_db.fetchone = AsyncMock(return_value={"ok": 1, "cnt": 2, "total": 0.0})
        mock_db.fetchall = AsyncMock(return_value=[])
        mock_alerts = MagicMock()
        mock_alerts.status.return_value = {"active": False, "active_alerts": []}
        cfg = Settings(
            nas_brain_root=nas_root,
            local_data_dir=str(local_dir),
            policy_config_path=str(tmp_path / "policy.yaml"),
            owner_id="default",
        )
        app = create_app(
            settings=cfg,
            override_deps={
                "db": mock_db,
                "alerts": mock_alerts,
                "nas_root": nas_root,
            },
            manage_lifespan=False,
        )
        return TestClient(app)

    # 1) Local mode (default ./data/nas with ismount=False) -> ok, storage_backend=local
    monkeypatch.setattr(os.path, "ismount", lambda p: False)
    c_local = _make_client_for("./data/nas")
    r_local = c_local.get("/api/v1/admin/overview")
    assert r_local.status_code == 200
    body_local = r_local.json()
    assert body_local["status"] == "ok"
    assert body_local["storage_backend"] == "local"
    assert body_local["storage_ok"] is True
    assert body_local["nas_mounted"] is False
    comps_local = {c["key"]: c for c in body_local["components"]}
    assert comps_local["postgres"]["status"] == "ok"
    assert comps_local["storage"]["kind"] == "local"
    assert comps_local["storage"]["status"] == "ok"
    assert comps_local["llm_router"]["status"] == "ok"
    for c in body_local["components"]:
        assert str(tmp_path) not in c["detail"]

    # 2) External NAS unmounted -> storage_backend=nas, storage_ok=False, status=degraded
    c_nas_down = _make_client_for("/Volumes/ExternalNAS/Brain")
    r_nas_down = c_nas_down.get("/api/v1/admin/overview")
    assert r_nas_down.status_code == 200
    body_down = r_nas_down.json()
    assert body_down["storage_backend"] == "nas"
    assert body_down["storage_ok"] is False
    assert body_down["status"] == "degraded"
    comps_down = {c["key"]: c for c in body_down["components"]}
    assert comps_down["storage"]["status"] == "degraded"

    # 3) External NAS mounted -> storage_backend=nas, storage_ok=True, nas_mounted=True, status=ok
    ext_nas = tmp_path / "ext_nas"
    ext_nas.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(os.path, "ismount", lambda p: True)
    c_nas_up = _make_client_for(str(ext_nas))
    r_nas_up = c_nas_up.get("/api/v1/admin/overview")
    assert r_nas_up.status_code == 200
    body_up = r_nas_up.json()
    assert body_up["storage_backend"] == "nas"
    assert body_up["storage_ok"] is True
    assert body_up["nas_mounted"] is True
    assert body_up["status"] == "ok"
    comps_up = {c["key"]: c for c in body_up["components"]}
    assert comps_up["storage"]["status"] == "ok"


def test_xbrain_rules_block_v2_contract() -> None:
    rules_path = Path(__file__).resolve().parents[1] / "scripts" / "xbrain_rules_block.md"
    text = rules_path.read_text(encoding="utf-8")
    lines = text.strip().splitlines()
    assert len(lines) <= 35
    assert lines[0].strip() == "<!-- XBRAIN:START -->"
    assert lines[-1].strip() == "<!-- XBRAIN:END -->"
    for required_token in (
        "kb_search",
        "doc_ingest",
        "source_path",
        "roadmap",
        "short_memory_save",
        "truth_upsert",
        "memory_add",
    ):
        assert required_token in text
    assert "absolute" in text.lower() or "绝对路径" in text
    assert "secret" in text.lower() or "明文" in text or "api key" in text.lower()
