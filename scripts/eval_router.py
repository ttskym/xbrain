#!/usr/bin/env python3
"""xBrain router / retrieval evaluation harness (spec appendix; manual, not CI).

Two parts, both against a running server over HTTP (no DB access needed):

1. `router`  — push 10~15 sanitized conversation slices through the real
   `POST /api/v1/ingest/session` and report: JSON validity (HTTP 200 vs 503/abandoned),
   interception rate of trivial batches (`skipped_by_triage`), extraction recall on
   annotated cases (memories added vs expected), dedupe interception (`skipped_dupes`),
   and `scope_key` stability across consecutive batches of the same synthetic session.
   Every eval batch is tagged `session_id=eval-br6-*` and, once it can reach a channel
   write, pins the run's own L0 scope (`EVAL_SCOPE`) in its text: the orchestrator injects
   the active L0 list and the model will otherwise "continue" whichever real scope looks
   related. `--cleanup` removes what landed (memories by source, reviews, and L0 scopes
   *named* by this run). An eval-written L0 under a foreign scope is never auto-closed; it is
   reported as `l0_reused` so a rolled-over real context can be restored by hand.

2. `search`  — run ~10 typical queries with and without `channels`, print the cosine
   (`score`) distribution per channel, and recommend `search.min_cosine*` values.

    .venv/bin/python scripts/eval_router.py router --run --cleanup
    .venv/bin/python scripts/eval_router.py search
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_URL = "http://127.0.0.1:8765"
EVAL_PREFIX = "eval-br6-"
# The one L0 scope this run owns. The first B-R6 run rolled over the reviewer's
# router-optimization context because a case let the model pick from the active list.
EVAL_SCOPE = f"project.xbrain.{EVAL_PREFIX}calibration"
SCOPE_HINT = f"（scope_key: {EVAL_SCOPE}）"


def _req(method: str, path: str, body: Any | None = None, timeout: float = 180.0) -> tuple[int, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, method=method, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw) if raw.strip() else {}
        except ValueError:
            return exc.code, {"raw": raw[:200]}


# ---------------------------------------------------------------- router cases

# Each case: messages, expect = {"intercept": bool, "facts": int (annotated durable facts), "l0": bool, "truth_proposals": int}
CASES: list[dict[str, Any]] = [
    {"name": "trivial-lookup", "expect": {"intercept": True, "facts": 0},
     "messages": [{"role": "user", "content": "python 怎么把 list 去重？"},
                  {"role": "assistant", "content": "用 list(set(xs)) 或 dict.fromkeys(xs) 保持顺序。"}]},
    {"name": "translation-polish", "expect": {"intercept": True, "facts": 0},
     "messages": [{"role": "user", "content": "帮我把这句翻译成英文：系统维护中，请稍后再试。"},
                  {"role": "assistant", "content": "System maintenance in progress, please try again later."}]},
    {"name": "bare-ack", "expect": {"intercept": True, "facts": 0},
     "messages": [{"role": "user", "content": "好的谢谢"}, {"role": "assistant", "content": "不客气。"}]},
    {"name": "root-cause", "expect": {"intercept": False, "facts": 1},
     "messages": [{"role": "user", "content": "为什么把 mem0ai 的 llm 配置删掉后它反而去连公网 OpenAI 了？"},
                  {"role": "assistant", "content": "根因：mem0ai 2.2.1 在 llm 键缺失时会静默回退到公网默认 OpenAI；必须保留 llm 配置并把 generate_response 换成抛异常的桩。"}]},
    {"name": "preference-correction", "expect": {"intercept": False, "facts": 1},
     "messages": [{"role": "user", "content": "以后给我讲架构问题一次只讲一个点，别一次列一堆，我看不懂。"},
                  {"role": "assistant", "content": "明白，之后每次只讲一个点，先结论再解释，用图或对比表。"}]},
    {"name": "applied-config-change", "expect": {"intercept": False, "facts": 0, "truth_proposals": 1},
     "messages": [{"role": "user", "content": "已经把 Mac mini 上的服务端口从 8765 改成了 8766，重启后 /health 返回 200。"},
                  {"role": "assistant", "content": "记下了：服务端口现在是 8766，健康检查通过。"}]},
    {"name": "plan-only", "expect": {"intercept": False, "facts": 0, "l0": True, "truth_proposals": 0},
     "messages": [{"role": "user", "content": "网关改造进行中，下一步打算把测试网关端口改成 8766，今天先不动配置。"},
                  {"role": "assistant", "content": "好的，先记录计划：明天实施测试网关端口修改为 8766。"}]},
    {"name": "new-device", "expect": {"intercept": False, "facts": 0, "truth_proposals": 1},
     "messages": [{"role": "user", "content": "书房新装了群晖 DS224+，固定内网 IP 192.0.2.88，SSH 端口 2222。"},
                  {"role": "assistant", "content": "记下了：DS224+ 在 192.0.2.88:2222。"}]},
    {"name": "single-host-config", "expect": {"intercept": True, "facts": 0, "truth_proposals": 0},
     "messages": [{"role": "user", "content": "把本机 .env 里的 SUBAGENT_MODEL 改成 haiku 了，IDE 里的代理开关也关了。"},
                  {"role": "assistant", "content": "好的，本机配置已更新。"}]},
    {"name": "long-batch-tail-conclusion", "expect": {"intercept": False, "facts": 1},
     "messages": [{"role": "user" if i % 2 == 0 else "assistant", "content": f"第 {i} 轮：{'尝试一种排查思路 ' * 30}" } for i in range(22)]
     + [{"role": "assistant", "content": "最终结论（第 23 轮）：pgvector 的表达式索引必须用 to_regclass 守卫，否则 mem0 建表前启动会失败——这是一个跨设备通用的部署教训。"}]},
    {"name": "code-edit-chatter", "expect": {"intercept": True, "facts": 0},
     "messages": [{"role": "user", "content": "把第 12 行的变量名改成 safe_limit"}, {"role": "assistant", "content": "已改。"}, {"role": "user", "content": "再跑一下 pytest"}, {"role": "assistant", "content": "3 passed。"}]},
    {"name": "architecture-learning", "expect": {"intercept": False, "facts": 1},
     "messages": [{"role": "user", "content": "为什么中间批次的 last_sha256 必须传空串？"},
                  {"role": "assistant", "content": "因为下一轮扫描用 last_sha256 == 整文件 sha 做短路跳过；中间批次盖了整文件指纹后，被 503 按住的那批会被永久跳过。"}]},
]

# Intercepted cases never reach a channel write and stay untouched (triage must see clean traffic).
# Every other case may update L0, so each of its user turns carries the run's scope: the excerpt is
# tail-first, and a hint only in the first turn can fall out of a long batch's window.
for _case in CASES:
    if not _case["expect"]["intercept"]:
        for _m in _case["messages"]:
            if _m["role"] == "user":
                _m["content"] = SCOPE_HINT + _m["content"]


def stability_messages(n: int) -> list[dict[str, str]]:
    """Batch `n` (0-based) of one synthetic session, pinned to the run's own scope."""
    return [
        {"role": "user", "content": SCOPE_HINT + f"继续 xBrain 检索校准的第 {n + 1} 步"},
        {"role": "assistant", "content": f"第 {n + 1} 步：跑 10 个典型问题并记录各通道分数分布。"},
    ]


def run_router(cleanup: bool) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for idx, case in enumerate(CASES):
        sid = f"{EVAL_PREFIX}{idx:02d}-{case['name']}"
        status, body = _req("POST", "/api/v1/ingest/session", {
            "messages": case["messages"], "session_id": sid, "source_host": "eval-br6", "agent_type": "claude",
            "explicit_writes": {"truth_keys": [], "doc_paths": [], "short_term_scopes": [], "memory_count": 0},
        })
        res: dict[str, Any] = {"case": case["name"], "status": status, "expect": case["expect"]}
        if status == 200:
            res.update({k: body.get(k) for k in ("added", "skipped_dupes", "skipped_by_triage", "queued_reviews", "short_term_updated", "abandoned")})
        else:
            res["error"] = body.get("detail", body)
        exp = case["expect"]
        res["ok_intercept"] = (res.get("skipped_by_triage") is True) if exp["intercept"] else (status == 200 and not res.get("abandoned"))
        res["ok_facts"] = (res.get("added") or 0) >= exp["facts"] if exp["facts"] else True
        if exp.get("l0"):
            res["ok_l0"] = bool(res.get("short_term_updated"))
        if "truth_proposals" in exp:
            res["ok_truth"] = (res.get("queued_reviews") or 0) == exp["truth_proposals"]
        results.append(res)
        print(f"  {case['name']:28s} -> {status} added={res.get('added')} skip_triage={res.get('skipped_by_triage')} l0={res.get('short_term_updated')} reviews={res.get('queued_reviews')}", file=sys.stderr)
    # scope_key stability: same synthetic session, three consecutive batches
    scopes: list[str | None] = []
    for n in range(3):
        status, body = _req("POST", "/api/v1/ingest/session", {
            "messages": stability_messages(n),
            "session_id": f"{EVAL_PREFIX}scope", "source_host": "eval-br6", "agent_type": "claude",
            "explicit_writes": {"truth_keys": [], "doc_paths": [], "short_term_scopes": [], "memory_count": 0},
        })
        scopes.append(body.get("short_term_updated") if status == 200 else None)
    stable = len({s for s in scopes if s}) <= 1 and any(scopes)
    summary = {
        "cases": len(results),
        "json_valid": sum(1 for r in results if r["status"] == 200) / len(results),
        "interception_correct": sum(1 for r in results if r["ok_intercept"]) / len(results),
        "extraction_recall": sum(1 for r in results if r["ok_facts"] and r["expect"]["facts"]) / max(1, sum(1 for r in results if r["expect"]["facts"])),
        "dedupe_intercepted": sum(1 for r in results if (r.get("skipped_dupes") or 0) > 0),
        "l0_ok": sum(1 for r in results if r.get("ok_l0")) / max(1, sum(1 for r in results if "l0" in r["expect"])),
        "truth_ok": sum(1 for r in results if r.get("ok_truth")) / max(1, sum(1 for r in results if "truth_proposals" in r["expect"])),
        "scope_key_stable": stable, "scopes": scopes,
        "detail": results,
    }
    if cleanup:
        summary["cleanup"] = _cleanup()
    return summary


def _cleanup() -> dict[str, int]:
    out = {"memories": 0, "reviews": 0, "l0": 0, "l0_reused": 0}
    _, mems = _req("GET", "/api/v1/admin/memories?q=eval-br6&limit=200")
    for m in (mems.get("memories") if isinstance(mems, dict) else []) or []:
        src = (m.get("source") or "")
        if EVAL_PREFIX in src or m.get("id", "").startswith(EVAL_PREFIX):
            if _req("DELETE", f"/api/v1/admin/memories/{m['id']}")[0] == 200:
                out["memories"] += 1
    # memories written by the router carry source "<host>:<agent>:<session>"
    _, lst = _req("GET", "/api/v1/admin/memories?limit=500")
    for m in (lst.get("memories") if isinstance(lst, dict) else []) or []:
        if EVAL_PREFIX in (m.get("source") or "") and _req("DELETE", f"/api/v1/admin/memories/{m['id']}")[0] == 200:
            out["memories"] += 1
    _, revs = _req("GET", "/api/v1/admin/reviews?limit=100")
    for r in (revs.get("pending") if isinstance(revs, dict) else []) or []:
        if EVAL_PREFIX in (r.get("source_session") or "") or "eval-br6" in (r.get("source_session") or ""):
            if _req("POST", f"/api/v1/admin/reviews/{r['id']}/resolve", {"action": "reject"})[0] == 200:
                out["reviews"] += 1
    # active only: an already-closed eval scope needs no second close
    _, stm = _req("GET", "/api/v1/admin/short-term?include_inactive=false&limit=200")
    owned, reused = classify_eval_l0(stm)
    out["l0_reused"] = len(reused)
    for item in reused:
        print(f"  WARNING: eval 可能复用了真实 scope：{item.get('scope_key')}（未关闭，请人工确认内容是否被覆盖）", file=sys.stderr)
    for item in owned:
        scope = str(item.get("scope_key") or "")
        code, _ = _req("POST", f"/api/v1/admin/short-term/{urllib.parse.quote(scope, safe='')}/close", {"promote_to_memory": False})
        if code == 200:
            out["l0"] += 1
        else:
            code2, _ = _req("DELETE", f"/api/v1/admin/short-term/{urllib.parse.quote(scope, safe='')}")
            out["l0"] += 1 if code2 == 200 else 0
    return out


def classify_eval_l0(body: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split the admin L0 list body into ``(owned, reused)``.

    The route returns ``{"short_term_memories": [...]}`` (a bare list is accepted too).
    Writer identity comes from the session id in ``source_session`` / ``source_refs``,
    never from text: a real session that merely *mentions* the eval is not ours.

    owned   — written by an eval session *and* named under the run tag: safe to close.
    reused  — written by an eval session but under a foreign name: the model rolled a real
              working context over during the run. Never closed automatically; warn instead.
    """
    items = body.get("short_term_memories") if isinstance(body, dict) else body
    if not isinstance(items, list):
        return [], []
    owned: list[dict[str, Any]] = []
    reused: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("scope_key"):
            continue
        sessions = [str(item.get("source_session") or "")]
        sessions += [str(ref.get("session_id") or "") for ref in (item.get("source_refs") or []) if isinstance(ref, dict)]
        if not any(EVAL_PREFIX in s for s in sessions):
            continue
        (owned if EVAL_PREFIX in str(item["scope_key"]) else reused).append(item)
    return owned, reused


# ---------------------------------------------------------------- search calibration

QUERIES = [
    ("xBrain 服务端口是多少", "truth"),
    ("prod-node 的 launchd 服务叫什么", "truth"),
    ("MacBook 隧道端口 18765", "truth"),
    ("上次 xBrain 做到哪了", "short_term"),
    ("继续检索校准", "short_term"),
    ("四通道精修设计稿的决策记录", "doc"),
    ("Truth Guard 新建提案的规则", "doc"),
    ("留尾不留头的切片规则", "memory"),
    ("mem0 infer 关掉的坑", "memory"),
    ("为什么中间水位线不能盖整文件 sha", "memory"),
]


SCOPED_QUERIES = [
    ("xBrain 服务端口是多少", "xbrain", ["entities"]),
    ("四通道精修设计稿的决策记录", "xbrain", ["resources"]),
    ("mem0 infer 关掉的坑", "xbrain", ["cases"]),
    ("xBrain 服务端口是多少", "nonexistent/typo-scope", None),  # soft fallback check
]


def run_search(include_scoped: bool = False) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for query, intended in QUERIES:
        _, all_res = _req("POST", "/api/v1/search", {"query": query, "top_k": 8})
        for kind, items in (("truth", all_res.get("truths", [])), ("short_term", all_res.get("short_term_memories", [])), ("doc", [r for r in all_res.get("results", []) if r.get("kind") == "doc_chunk"]), ("memory", [r for r in all_res.get("results", []) if r.get("kind") == "memory"])):
            for rank, it in enumerate(items):
                rows.append({"query": query, "intended": intended, "kind": kind, "rank": rank, "score": float(it.get("score") or 0.0), "lex": bool(it.get("lexical_hit"))})
        print(f"  {query:28s} truths={[round(t.get('score', 0), 3) for t in all_res.get('truths', [])]} l0={[round(t.get('score', 0), 3) for t in all_res.get('short_term_memories', [])]} "
              f"doc={[round(r.get('score', 0), 3) for r in all_res.get('results', []) if r.get('kind') == 'doc_chunk']} mem={[round(r.get('score', 0), 3) for r in all_res.get('results', []) if r.get('kind') == 'memory']}", file=sys.stderr)
    dist: dict[str, Any] = {}
    for kind in ("truth", "short_term", "doc", "memory"):
        sc = [r["score"] for r in rows if r["kind"] == kind]
        intended_sc = [r["score"] for r in rows if r["kind"] == kind and r["intended"] == kind and r["rank"] == 0]
        other_sc = [r["score"] for r in rows if r["kind"] == kind and r["intended"] != kind]
        dist[kind] = {
            "n": len(sc), "min": min(sc) if sc else None, "median": statistics.median(sc) if sc else None, "max": max(sc) if sc else None,
            "intended_top1_median": statistics.median(intended_sc) if intended_sc else None,
            "unintended_median": statistics.median(other_sc) if other_sc else None,
            "unintended_min": min(other_sc) if other_sc else None,
        }
    out: dict[str, Any] = {"rows": rows, "dist": dist}
    if include_scoped:
        scoped_rows: list[dict[str, Any]] = []
        for query, scope, kinds in SCOPED_QUERIES:
            payload: dict[str, Any] = {"query": query, "top_k": 8, "scope": scope}
            if kinds:
                payload["kinds"] = kinds
            _, res = _req("POST", "/api/v1/search", payload)
            hits = len(res.get("truths", [])) + len(res.get("short_term_memories", [])) + len(res.get("results", []))
            scoped_rows.append({
                "query": query,
                "scope": scope,
                "kinds": kinds,
                "hits": hits,
                "has_fallback_hint": "scope_fallback_hint" in res,
            })
        out["scoped"] = scoped_rows
    return out


def main() -> int:
    global BASE_URL
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default=BASE_URL)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("router"); r.add_argument("--run", action="store_true"); r.add_argument("--cleanup", action="store_true")
    s = sub.add_parser("search")
    s.add_argument("--scoped", action="store_true", help="Also run Phase 1A scoped + soft-fallback checks")
    args = ap.parse_args()
    BASE_URL = args.base.rstrip("/")
    if args.command == "router":
        if not args.run:
            print("dry-run: pass --run to push the 12 cases + 3 stability batches (tagged eval-br6-*)"); return 0
        t0 = time.time()
        rep = run_router(cleanup=args.cleanup)
        rep["elapsed_s"] = round(time.time() - t0, 1)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    rep = run_search(include_scoped=bool(args.scoped))
    out = {"dist": rep["dist"]}
    if "scoped" in rep:
        out["scoped"] = rep["scoped"]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
