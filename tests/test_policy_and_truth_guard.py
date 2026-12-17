from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from xbrain.mem_service import MemService, parse_antigravity_transcript_rich
from xbrain.policy import (
    PolicyConfig,
    TruthGuardConfig,
    WorkspacePolicy,
    WorkspaceRule,
    extract_git_host_and_slug,
    load_policy_config,
)


def test_extract_git_host_and_slug_formats() -> None:
    assert extract_git_host_and_slug("https://oauth2:tok123@git.corp.internal:8443/team/service-a.git") == (
        "git.corp.internal",
        "git.corp.internal/team/service-a",
    )
    assert extract_git_host_and_slug("ssh://git@gitlab.company.com:2222/org/repo.git") == (
        "gitlab.company.com",
        "gitlab.company.com/org/repo",
    )
    assert extract_git_host_and_slug("git@github.com:octocat/Hello-World.git") == (
        "github.com",
        "github.com/octocat/Hello-World",
    )
    assert extract_git_host_and_slug("") == ("", "")
    assert extract_git_host_and_slug(None) == ("", "")


def test_workspace_policy_defaults_and_rules(tmp_path: Path) -> None:
    policy = WorkspacePolicy(
        rules=[
            WorkspaceRule(
                name="company-github-org",
                git_url_patterns=["github.com/my-company/*"],
                force_tags=["work", "backend"],
            ),
            WorkspaceRule(
                name="personal-lab",
                git_hosts=["git.homelab.local"],
                force_tags=["homelab"],
                force_visibility="family",
                exempt_unlisted_git_host=True,
            ),
            WorkspaceRule(
                name="work-dir",
                path_prefixes=["/Users/alice/Work"],
                force_tags=["work"],
            ),
        ]
    )

    # 1. Unlisted corporate Git host automatically marked work + private
    dec_corp = policy.evaluate(cwd="/Users/alice/src/svc", git_remote="git@git.acme.internal:core/api.git")
    assert "work" in dec_corp.force_tags
    assert dec_corp.force_visibility == "private"
    assert "unlisted_git_host:git.acme.internal" in dec_corp.matched_reasons

    # 2. Public GitHub personal repo is NOT work
    dec_pub = policy.evaluate(cwd="/Users/alice/src/oss", git_remote="https://github.com/alice/my-oss.git")
    assert dec_pub.force_tags == []
    assert dec_pub.force_visibility is None

    # 3. Explicit company org on GitHub triggers work + private
    dec_org = policy.evaluate(cwd="/Users/alice/src/oss", git_remote="git@github.com:my-company/billing.git")
    assert set(dec_org.force_tags) == {"work", "backend"}
    assert dec_org.force_visibility == "private"

    # 4. Exempted private host does not get forced into work
    dec_home = policy.evaluate(cwd="/Users/alice/home", git_remote="ssh://git@git.homelab.local/infra/dns.git")
    assert dec_home.force_tags == ["homelab"]
    assert dec_home.force_visibility == "family"

    # 5. Path prefix match works even when path does not exist on server disk
    dec_path = policy.evaluate(cwd="/Users/alice/Work/secret-app/sub", git_remote=None)
    assert dec_path.force_tags == ["work"]
    assert dec_path.force_visibility == "private"

    # 6. Missing policy file falls back cleanly
    assert load_policy_config(tmp_path / "missing.yaml") == PolicyConfig.default()


def test_scan_sessions_detects_git_remote_and_extracts_antigravity_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xbrain import mem_service as mem_service_mod
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "scan_sessions.py"
    spec = importlib.util.spec_from_file_location("scan_sessions_policy_test", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    repo = tmp_path / "my-repo"
    sub = repo / "src" / "pkg"
    sub.mkdir(parents=True)
    git_dir = repo / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text(
        '[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n\turl = https://oauth2:secret_tok@git.corp.internal/org/repo.git\n',
        encoding="utf-8",
    )

    remote = mod.detect_git_remote(str(sub))
    assert remote == "https://git.corp.internal/org/repo.git"
    assert "secret_tok" not in remote

    # Antigravity transcript with JSON-encoded escaped path in tool_calls
    log = tmp_path / "transcript.jsonl"
    target_file = sub / "main.py"
    target_file.write_text("print('hi')\n", encoding="utf-8")
    lines = [
        json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nFix API\n</USER_REQUEST>"}),
        json.dumps(
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "read_file", "args": {"Path": json.dumps(str(target_file))}}],
                "content": "Checked main.py",
            }
        ),
    ]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # On Linux CI, pytest's tmp_path lives under /tmp, which is in _IGNORED_CWD_PREFIXES.
    monkeypatch.setattr(mod, "_IGNORED_CWD_PREFIXES", ())
    monkeypatch.setattr(mem_service_mod, "_IGNORED_CWD_PREFIXES", ())

    rich_cli = mod.parse_antigravity_file(log, start_offset=0)
    rich_srv = parse_antigravity_transcript_rich(log, start_offset=0)
    assert rich_cli["cwd"] == str(repo)
    assert rich_srv["cwd"] == str(repo)


async def test_ingest_session_enforces_work_policy_even_when_llm_suggests_family(tmp_path: Path) -> None:
    settings = MagicMock(
        nas_brain_root=str(tmp_path),
        local_data_dir=str(tmp_path),
        server_port=8765,
        database_url="postgresql://homebrain:pw@127.0.0.1:5432/homebrain",
        embedding_dims=1024,
        embedding_model="qwen3-embedding:4b",
        owner_id="default",
    )
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[{"memory": "Service A uses port 9090"}])
    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(return_value=[])
    fake_db.fetchone = AsyncMock(return_value=None)
    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": True,
                                "tags": ["backend"],
                                "visibility": "family",
                                "reason": "service port",
                                "episodic_facts": ["Service A uses port 9090"],
                                "state_change_candidates": [],
                                "active_work_context": {"should_update": False},
                                "approved_artifacts": [],
                            }
                        )
                    }
                }
            ]
        }
    )

    svc = MemService(
        db=fake_db,
        settings=settings,
        truth_service=MagicMock(),
        enable_mem0=True,
        llm_router=fake_router,
        policy_config=PolicyConfig.default(),
    )
    svc.mem0 = fake_mem0

    res = await svc.ingest_session(
        messages=[{"role": "user", "content": "Service A runs on 9090"}, {"role": "assistant", "content": "Noted"}],
        session_id="sess-policy-1",
        source_host="laptop",
        agent_type="cursor",
        cwd="/Users/alice/Code/service-a",
        git_remote="git@git.corp.internal:core/service-a.git",
    )
    assert res["added"] == 1
    assert res["visibility"] == "private"
    assert "work" in res["tags"]
    assert fake_mem0.add.call_args.kwargs["user_id"] == "default"
    assert fake_mem0.add.call_args.kwargs["metadata"]["visibility"] == "private"


async def test_semantic_truth_guard_recall_merge_dedup_and_approve(tmp_path: Path) -> None:
    existing_body = "- Region: ap-southeast-1\n- IP: 10.0.0.5\n- Caddy: 2.6.2"
    merged_body = "- Region: ap-southeast-1\n- IP: 10.0.0.99\n- Caddy: 2.6.2"

    fake_embedder = MagicMock()
    fake_embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)

    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(
        side_effect=[
            # 1) Conflict on cloud.vps
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "status": "conflict",
                                    "reason": "VPS IP updated to 10.0.0.99",
                                    "proposed_content": merged_body,
                                }
                            )
                        }
                    }
                ]
            },
            # 2) Noop on consistent fact
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"status": "noop", "reason": "already matches", "proposed_content": ""}
                            )
                        }
                    }
                ]
            },
        ]
    )

    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(
        return_value=[{"key": "cloud.vps", "title": "Cloud VPS", "content": existing_body, "vec_score": 0.82, "trgm_score": 0.25}]
    )
    # 1) First call: no existing pending -> insert returns row
    # 2) Second call: existing pending returned, LLM returns noop
    # 3) Approve call: fetchone returns rev-100
    fake_db.fetchone = AsyncMock(
        side_effect=[
            None,
            {"id": "rev-100", "target_key": "cloud.vps", "status": "pending", "reason": "VPS IP updated to 10.0.0.99"},
            {"id": "rev-100", "proposed_content": merged_body, "reason": "VPS IP updated to 10.0.0.99", "evidence_snippet": "ev"},
            {"id": "rev-100", "target_key": "cloud.vps", "proposed_content": merged_body, "reason": "VPS IP updated to 10.0.0.99"},
        ]
    )
    fake_db.execute = AsyncMock()

    fake_truth = MagicMock()
    fake_truth.get = AsyncMock(return_value=[{"title": "Cloud VPS", "tags": ["cloud"], "visibility": "private"}])
    fake_truth.upsert = AsyncMock()

    svc = MemService(
        db=fake_db,
        settings=MagicMock(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), server_port=8765, database_url="postgresql://x"),
        truth_service=fake_truth,
        enable_mem0=False,
        llm_router=fake_router,
        embedder=fake_embedder,
        policy_config=PolicyConfig(truth_guard=TruthGuardConfig(enabled=True)),
    )

    queued = await svc.check_and_queue_truth_conflicts(
        extracted_texts=["Cloud VPS IP migrated to 10.0.0.99"],
        source_session="laptop:s1",
    )
    assert len(queued) == 1
    assert queued[0]["target_key"] == "cloud.vps"

    queued2 = await svc.check_and_queue_truth_conflicts(
        extracted_texts=["Cloud VPS runs Caddy 2.6.2"],
        source_session="laptop:s2",
    )
    assert queued2 == []

    # Approve preserves untouched lines (Region & Caddy) and passes reason
    approved = await svc.manage_pending_truth("approve", review_id="rev-100")
    assert approved["status"] == "approved"
    upsert_kwargs = fake_truth.upsert.call_args.kwargs
    assert upsert_kwargs["content"] == merged_body
    assert "Caddy: 2.6.2" in upsert_kwargs["content"]
    assert "VPS IP updated to 10.0.0.99" in upsert_kwargs["reason"]


async def test_truth_guard_consolidates_pending_and_skips_when_already_wrote_kb(tmp_path: Path) -> None:
    existing_body = "- Region: ap-southeast-1\n- IP: 10.0.0.5\n- Port: 8080"
    merged_one = "- Region: ap-southeast-1\n- IP: 10.0.0.99\n- Port: 8080"
    merged_two = "- Region: ap-southeast-1\n- IP: 10.0.0.99\n- Port: 9090"

    fake_embedder = MagicMock()
    fake_embedder.embed_query = AsyncMock(return_value=[0.1] * 1024)

    fake_router = MagicMock()
    fake_router.chat_completions = AsyncMock(
        side_effect=[
            # 1) Batched call for 2 facts hitting cloud.vps
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "status": "conflict",
                                    "reason": "IP 从 10.0.0.5 变更为 10.0.0.99",
                                    "proposed_content": merged_one,
                                }
                            )
                        }
                    }
                ]
            },
            # 2) Second session builds on existing pending proposal
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "status": "conflict",
                                    "reason": "端口从 8080 变更为 9090",
                                    "proposed_content": merged_two,
                                }
                            )
                        }
                    }
                ]
            },
            # 3) Router failure returns None (no unverified_router_offline fallback)
            RuntimeError("upstream timeout"),
        ]
    )

    fake_db = MagicMock()
    fake_db.fetchall = AsyncMock(
        return_value=[{"key": "cloud.vps", "title": "Cloud VPS", "content": existing_body, "vec_score": 0.85, "trgm_score": 0.3}]
    )
    fake_db.fetchone = AsyncMock(
        side_effect=[
            None,
            {"id": "rev-200", "target_key": "cloud.vps", "status": "pending", "reason": "IP 从 10.0.0.5 变更为 10.0.0.99"},
            {"id": "rev-200", "proposed_content": merged_one, "reason": "IP 从 10.0.0.5 变更为 10.0.0.99", "evidence_snippet": "ev1"},
            {"id": "rev-200", "target_key": "cloud.vps", "status": "pending", "reason": "IP 从 10.0.0.5 变更为 10.0.0.99；端口从 8080 变更为 9090"},
        ]
    )

    svc = MemService(
        db=fake_db,
        settings=MagicMock(nas_brain_root=str(tmp_path), local_data_dir=str(tmp_path), server_port=8765, database_url="postgresql://x"),
        truth_service=MagicMock(),
        enable_mem0=False,
        llm_router=fake_router,
        embedder=fake_embedder,
        policy_config=PolicyConfig(truth_guard=TruthGuardConfig(enabled=True)),
    )

    # 1) Multiple facts hitting the same key are batched into 1 LLM call
    q1 = await svc.check_and_queue_truth_conflicts(
        extracted_texts=["Cloud VPS IP changed to 10.0.0.99", "Cloud VPS still in ap-southeast-1"],
        source_session="laptop:s1",
    )
    assert len(q1) == 1
    assert fake_router.chat_completions.await_count == 1

    # 2) Subsequent conflict consolidates onto existing pending proposal in place
    q2 = await svc.check_and_queue_truth_conflicts(
        extracted_texts=["Cloud VPS port changed to 9090"],
        source_session="laptop:s2",
    )
    assert len(q2) == 1
    assert "端口从 8080 变更为 9090" in q2[0]["reason"]
    second_call_payload = fake_router.chat_completions.call_args_list[1].args[0]["messages"][1]["content"]
    assert "IP: 10.0.0.99" in second_call_payload

    # 3) Router error returns None instead of unverified_router_offline fallback
    err_res = await svc._evaluate_truth_conflict({"key": "cloud.vps", "title": "Cloud VPS", "content": existing_body}, "Port 9999")
    assert err_res is None

    # 4) ingest_session skips Truth Guard when already_wrote_kb=True
    fake_mem0 = MagicMock()
    fake_mem0.add = MagicMock(return_value=[{"memory": "Cloud VPS IP changed to 10.0.0.100"}])
    svc.mem0 = fake_mem0
    fake_db.fetchone = AsyncMock(return_value=None)  # writer's L1/L2 lookups miss
    fake_db.execute = AsyncMock()
    # B-R1: the router must answer in 4-channel shape (legacy-shaped output now raises -> 503).
    fake_router.chat_completions = AsyncMock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "worth_saving": True,
                                "tags": ["cloud"],
                                "visibility": "private",
                                "reason": "ok",
                                "episodic_facts": ["Cloud VPS IP changed to 10.0.0.100"],
                                "state_change_candidates": ["Cloud VPS IP changed to 10.0.0.100"],
                                "active_work_context": {"should_update": False},
                                "approved_artifacts": [],
                            }
                        )
                    }
                }
            ]
        }
    )
    svc.check_and_queue_truth_conflicts = AsyncMock(return_value=[{"id": "should-not-run"}])
    ingest_res = await svc.ingest_session(
        messages=[{"role": "user", "content": "Updated truth directly"}],
        session_id="sess-kb-wrote",
        source_host="laptop",
        already_wrote_kb=True,
    )
    assert ingest_res["queued_reviews"] == 0
    svc.check_and_queue_truth_conflicts.assert_not_awaited()


def test_no_personal_hardcoding_in_source_and_schema() -> None:
    root = Path(__file__).resolve().parents[1]
    forbidden = re.compile(r"(acme_internal|corp_proxy|home_router_x)")
    targets = (
        list((root / "src" / "xbrain").glob("*.py"))
        + list((root / "src" / "homebrain").glob("*.py"))
        + list((root / "sql").glob("*.sql"))
        + [root / "policy.yaml", root / ".env.example"]
    )
    swift_root = root / "apps" / "macos" / "Sources"
    if swift_root.exists():
        targets.extend(swift_root.rglob("*.swift"))
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert not forbidden.search(text), f"Personal hardcoding found in {path}"
