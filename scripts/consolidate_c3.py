#!/usr/bin/env python3
"""C3 sleep consolidation CLI (design: docs/superpowers/specs/2026-12-05-c3-sleep-consolidation-design.md §8).

    .venv/bin/python scripts/consolidate_c3.py --mode auto --dry-run --sample 30 --out /tmp/dryrun.json
        READ-ONLY. What an `auto` run would do right now (incremental since the last watermark, a full
        scan if one is due, whether the inbox backlog would pause it), candidate statistics, distance
        histogram and a calibration sample. Writes nothing — no run row, no queue, no watermark.

    .venv/bin/python scripts/consolidate_c3.py --mode incremental --apply --db-name xbrain
        Enqueue candidates, then let the worker merge up to the policy limits into inbox proposals.
        `auto` does the same but decides incremental/full itself (the launchd job runs it daily).
        Never touches memories: approval (P2-2) is a separate, human-triggered transaction.

`--apply` is refused unless the database name is given too (`--db-name`), so a copy-paste cannot
land on production by accident. LLM calls go through the server's internal endpoint so they land in
the usage ledger; the dry run needs no server at all. The orchestration itself lives in
`ConsolidationService.run` / `dry_run_report`, shared with the admin API.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from xbrain.config import resolve_config_path  # noqa: E402
from xbrain.consolidation_service import ConsolidationError, ConsolidationService  # noqa: E402
from xbrain.db import Database  # noqa: E402
from xbrain.policy import load_policy_config  # noqa: E402


class ServerLLM:
    """Router-shaped client for the server's internal chat endpoint (ledger-recorded, task_type=bulk_ingest)."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    async def __call__(self, payload: dict[str, Any], task_type: str = "bulk_ingest") -> dict[str, Any]:
        body = dict(payload)
        body["task_type"] = task_type
        req = urllib.request.Request(
            self.base_url + "/internal/llm/v1/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never route localhost through a proxy
        try:
            with opener.open(req, timeout=180.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"internal LLM endpoint returned {exc.code}: {exc.read()[:200]!r}") from exc


def _load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _db_name(dsn: str) -> str:
    return dsn.rsplit("/", 1)[-1].split("?")[0] if "/" in dsn else dsn


def _resolve_policy_path(cli_policy: Path | None, env: dict[str, str]) -> tuple[Path, str]:
    """Resolve the policy file with the same rule as the server (``resolve_config_path``).

    An explicit ``--policy`` wins. Otherwise ``POLICY_CONFIG_PATH`` from the env file (then the
    process environment) decides, so the CLI can never silently read the repo's template copy
    while the server was pointed at a different file.
    """
    if cli_policy is not None:
        return Path(cli_policy), "--policy"
    configured = (env.get("POLICY_CONFIG_PATH") or os.environ.get("POLICY_CONFIG_PATH") or "policy.yaml").strip()
    source = "POLICY_CONFIG_PATH" if configured != "policy.yaml" else "default"
    return resolve_config_path(configured, "policy.yaml", cwd=REPO_ROOT), source


def _print_report(report: dict[str, Any]) -> None:
    stats = report["stats"]
    plan = report["plan"]
    sample = report["sample"]
    print(f"consolidation dry-run — mode={report['mode']} db={report['db']} policy(coarse={report['policy']['coarse_distance']}, "
          f"min_shared={report['policy']['min_shared_technical_tokens']}, same_session={report['policy']['allow_same_session']})")
    full = f"due ({plan['full_refresh_reason']})" if plan["full_due"] else f"fresh (last {plan['last_full_at'] or 'unknown'})"
    gate = "PAUSED by inbox backlog" if plan["paused_by_backlog"] else "would run"
    print(f"  plan: incremental since={plan['incremental_since'] or 'never'} | full refresh {full} | "
          f"stale processing={plan['reclaimable_processing']} | inbox backlog {plan['backlog_open']}/{plan['backlog_limit']} → {gate}")
    for name, s in report["scans"].items():
        print(f"  {name} scan: scanned={s['pairs_scanned']} within_coarse={s['within_coarse']} with_second_signal={s['with_signal']} "
              f"→ {s['candidates_total']} candidate(s) would be enqueued")
    print(f"  distance histogram (<=bound): {stats['distance_hist']}")
    print(f"  signals: {stats['by_signal']}")
    print(f"  calibration sample ({len(sample)} pairs, evenly spread over priority order):")
    for i, s in enumerate(sample, 1):
        print(f"   {i:2d}. d={s['distance']:.3f} {s['signals']}")
        print(f"       A[{s['left']['id']}] {s['left']['text'][:110]}")
        print(f"       B[{s['right']['id']}] {s['right']['text'][:110]}")


async def _run(args: argparse.Namespace) -> int:
    env = _load_env(args.env)
    dsn = env.get("DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if not dsn:
        print("ERROR: DATABASE_URL missing in .env", file=sys.stderr)
        return 2
    policy_path, policy_source = _resolve_policy_path(args.policy, env)
    policy = load_policy_config(policy_path).consolidation
    # first line of every log: which policy was read and the switches that drive this run's behavior
    print(f"policy: {policy_path} (resolved from {policy_source}) consolidation.enabled={policy.enabled} "
          f"auto_approve_clean={policy.auto_approve_clean}", flush=True)
    if not policy.enabled and not args.dry_run:
        print("consolidation is disabled in policy (consolidation.enabled=false); nothing to do", file=sys.stderr)
        return 0
    if not args.dry_run:
        if not args.apply:
            print("refusing to write: pass --apply --db-name <name> (dry-run is the default)", file=sys.stderr)
            return 2
        if _db_name(dsn) != args.db_name:
            print(f"refusing to write: --db-name {args.db_name!r} does not match the configured database {_db_name(dsn)!r}", file=sys.stderr)
            return 2
    db = Database(dsn)
    await db.open()
    try:
        llm = None if args.dry_run else ServerLLM(args.base_url or env.get("XBRAIN_URL") or "http://127.0.0.1:8765")
        embedder = None
        if not args.dry_run:
            # approval recomputes the merged row's embedding; without an embedder auto_approve_clean
            # fails with embedder_unavailable and every clean proposal lands in the inbox
            try:
                from xbrain.config import Settings
                from xbrain.embedder import build_embedder_from_settings

                embedder = build_embedder_from_settings(Settings(_env_file=str(args.env)))
            except Exception as exc:  # embedding config missing/unreadable → run without auto-approve
                print(f"warning: embedder unavailable ({exc}); auto-approve will be skipped", file=sys.stderr)
        svc = ConsolidationService(db, policy, llm=llm, embedder=embedder)
        if args.dry_run:
            report = await svc.dry_run_report(args.mode, sample=args.sample)  # statistics only: no run row, no queue, no watermark
            report = {"generated_at": datetime.now(timezone.utc).isoformat(), "db": _db_name(dsn), "policy": policy.to_dict(), **report}
            _print_report(report)
            if args.out:
                Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"  report written to {args.out}")
            return 0

        report = await svc.run(args.mode, force=args.force)  # the run row, the watermarks and the failure record live there
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        if report["paused_reason"]:
            print(f"paused: {report['paused_reason']} (nothing enqueued, no watermark moved)", file=sys.stderr)
        return 1 if int(report.get("errors") or 0) else 0
    finally:
        await db.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["auto", "incremental", "full"], default="incremental",
                    help="auto: incremental, plus a full scan when the last one is older than full_refresh_days (the launchd job)")
    ap.add_argument("--dry-run", action="store_true", help="read-only report (default unless --apply is given)")
    ap.add_argument("--apply", action="store_true", help="write: enqueue + worker (requires --db-name)")
    ap.add_argument("--db-name", default="", help="the database name you intend to write to; must match DATABASE_URL")
    ap.add_argument("--force", action="store_true", help="ignore the inbox backlog pause (both before enqueueing and in the worker)")
    ap.add_argument("--sample", type=int, default=30, help="calibration sample size for --dry-run")
    ap.add_argument("--out", default="", help="write the dry-run JSON report here")
    ap.add_argument("--env", type=Path, default=REPO_ROOT / ".env")
    ap.add_argument("--policy", type=Path, default=None,
                    help="policy file (default: POLICY_CONFIG_PATH from .env, resolved like the server; falls back to the repo's policy.yaml)")
    ap.add_argument("--base-url", default="", help="server base URL for the internal LLM endpoint (default XBRAIN_URL or 127.0.0.1:8765)")
    args = ap.parse_args(argv)
    if not args.apply and not args.dry_run:
        args.dry_run = True  # the safe default
    try:
        return asyncio.run(_run(args))
    except ConsolidationError as exc:  # a refused run (disabled / bad mode): already in words, no traceback needed
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary; a crash was recorded on the run row by `run`
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
