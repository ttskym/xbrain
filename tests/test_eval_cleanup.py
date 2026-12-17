"""`scripts/eval_router.py` must not touch — or roll over — anything it did not create.

Regressions from the first B-R6 run:

* The admin list route returns ``{"short_term_memories": [...]}``; cleanup read ``items`` instead,
  so the L0 cleanup silently matched nothing and eval scopes leaked into the active list.
* The orchestrator injects the active L0 list and the model "continued" a real scope
  (``project.xbrain.router-optimization``) for two eval cases, overwriting the reviewer's context.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REVIEWER_SESSION = "6ba98853-7583-4401-b31a-2b54fb157d90"


@pytest.fixture(scope="module")
def eval_router():
    spec = importlib.util.spec_from_file_location("eval_router", ROOT / "scripts" / "eval_router.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ case hygiene

def test_every_case_that_reaches_channel_writes_pins_the_eval_scope(eval_router):
    # Intercepted cases never reach a channel write; every other case may update L0 and must name the run's scope.
    for case in eval_router.CASES:
        user_text = " ".join(m["content"] for m in case["messages"] if m["role"] == "user")
        if case["expect"]["intercept"]:
            assert eval_router.EVAL_SCOPE not in user_text, case["name"]  # triage cases stay untouched
        else:
            assert eval_router.SCOPE_HINT in user_text, case["name"]


def test_eval_scope_is_a_valid_scope_key_under_the_run_tag(eval_router):
    scope = eval_router.EVAL_SCOPE
    assert scope.startswith("project.xbrain.") and eval_router.EVAL_PREFIX in scope
    assert eval_router.SCOPE_HINT == f"（scope_key: {scope}）"


def test_stability_batches_pin_the_eval_scope(eval_router):
    for n in range(3):
        user_text = " ".join(m["content"] for m in eval_router.stability_messages(n) if m["role"] == "user")
        assert eval_router.SCOPE_HINT in user_text


# ------------------------------------------------------------------ cleanup ownership

def _admin_body():
    return {"short_term_memories": [
        {"scope_key": "project.xbrain.eval-br6-calibration", "status": "active",
         "source_session": "eval-br6-scope", "source_refs": [{"session_id": "eval-br6-scope", "host": "eval-br6"}]},
        # the model rolled a real working context over during an eval case → warn, never close
        {"scope_key": "project.xbrain.router-optimization", "status": "active",
         "source_session": "eval-br6-05-plan-only", "source_refs": [{"session_id": "eval-br6-05-plan-only"}]},
        # a real session that is *about* the eval (name carries the tag, writer does not) → not ours
        {"scope_key": "project.xbrain.eval-br6-review", "status": "active",
         "source_session": REVIEWER_SESSION, "source_refs": [{"session_id": REVIEWER_SESSION}]},
        # a real session that merely mentions the eval in its text → not ours
        {"scope_key": "project.xbrain.kb-search", "status": "active",
         "source_session": "abc123", "summary": "reviewed the eval-br6 report", "source_refs": [{"session_id": "abc123"}]},
    ]}


def test_cleanup_closes_only_eval_named_scopes(eval_router):
    owned, reused = eval_router.classify_eval_l0(_admin_body())
    assert [i["scope_key"] for i in owned] == ["project.xbrain.eval-br6-calibration"]
    assert [i["scope_key"] for i in reused] == ["project.xbrain.router-optimization"]


def test_cleanup_tolerates_list_shape_and_empty(eval_router):
    assert eval_router.classify_eval_l0({"short_term_memories": []}) == ([], [])
    assert eval_router.classify_eval_l0({}) == ([], [])
    foreign = {"scope_key": "a.b", "source_session": "eval-br6-x"}
    assert eval_router.classify_eval_l0([foreign]) == ([], [foreign])
    mine = {"scope_key": "x.eval-br6-y", "source_session": "eval-br6-x"}
    assert eval_router.classify_eval_l0([mine]) == ([mine], [])


def test_cleanup_closes_owned_and_only_warns_for_reused(eval_router, monkeypatch, capsys):
    writes: list[tuple[str, str]] = []

    def fake_req(method, path, body=None, timeout=180.0):
        if method == "GET":
            if path.startswith("/api/v1/admin/short-term?"):
                assert "include_inactive=false" in path  # an already-closed eval scope needs no second close
                return 200, _admin_body()
            return 200, {"memories": [], "pending": []}
        writes.append((method, path))
        return 200, {}

    monkeypatch.setattr(eval_router, "_req", fake_req)
    out = eval_router._cleanup()
    assert out["l0"] == 1 and out["l0_reused"] == 1
    assert writes == [("POST", "/api/v1/admin/short-term/project.xbrain.eval-br6-calibration/close")]
    assert "project.xbrain.router-optimization" in capsys.readouterr().err


def test_cleanup_falls_back_to_delete_when_close_refuses(eval_router, monkeypatch):
    writes: list[tuple[str, str]] = []

    def fake_req(method, path, body=None, timeout=180.0):
        if method == "GET":
            if path.startswith("/api/v1/admin/short-term?"):
                return 200, {"short_term_memories": [{"scope_key": "project.xbrain.eval-br6-calibration", "source_session": "eval-br6-scope"}]}
            return 200, {"memories": [], "pending": []}
        writes.append((method, path))
        return (404 if path.endswith("/close") else 200), {}

    monkeypatch.setattr(eval_router, "_req", fake_req)
    assert eval_router._cleanup()["l0"] == 1
    assert [m for m, _ in writes] == ["POST", "DELETE"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
