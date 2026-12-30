"""P2-1a: `consolidation:` policy block (design §10) and the four consolidation tables (design §4)."""

from __future__ import annotations

from pathlib import Path

from xbrain.policy import PolicyConfig, deep_merge_policy, parse_policy_dict

ROOT = Path(__file__).resolve().parents[1]
DESIGN_DEFAULTS = {
    "enabled": True,
    "coarse_distance": 0.25,
    "min_shared_technical_tokens": 2,
    "allow_same_session": True,
    "max_lineage": 8,
    "max_clusters_per_run": 20,
    "max_llm_calls_per_run": 20,
    "max_cluster_size": 6,
    "merge_target_chars": 400,
    "merge_max_chars": 800,
    "min_confidence": 0.7,
    "queue_ttl_days": 180,
    "full_enqueue_limit": 3000,
    "inbox_backlog_limit": 20,
    "full_refresh_days": 30,
    "daily_at": "04:17",
}


def test_defaults_match_the_design() -> None:
    block = PolicyConfig.default().consolidation.to_dict()
    for key, value in DESIGN_DEFAULTS.items():
        assert block[key] == value, key
    assert block["retention"] == {"archive_count_warn": 5000, "archive_age_warn_days": 180}


def test_parse_reads_every_key_and_clamps_nonsense() -> None:
    cfg = parse_policy_dict(
        {
            "consolidation": {
                "enabled": False,
                "coarse_distance": 0.4,
                "min_shared_technical_tokens": 3,
                "allow_same_session": False,
                "max_lineage": 12,
                "max_clusters_per_run": 5,
                "max_llm_calls_per_run": 7,
                "merge_max_chars": 1500,
                "min_confidence": 0.85,
                "queue_ttl_days": 30,
                "full_enqueue_limit": 100,
                "inbox_backlog_limit": 3,
                "full_refresh_days": 7,
                "daily_at": "05:00",
                "retention": {"archive_count_warn": 100, "archive_age_warn_days": 30},
            }
        }
    )
    c = cfg.consolidation
    assert (c.enabled, c.coarse_distance, c.min_shared_technical_tokens) == (False, 0.4, 3)
    assert (c.allow_same_session, c.max_lineage, c.max_clusters_per_run, c.max_llm_calls_per_run) == (False, 12, 5, 7)
    assert (c.merge_max_chars, c.min_confidence, c.queue_ttl_days, c.full_enqueue_limit) == (1500, 0.85, 30, 100)
    assert (c.inbox_backlog_limit, c.full_refresh_days, c.daily_at) == (3, 7, "05:00")
    assert c.retention.to_dict() == {"archive_count_warn": 100, "archive_age_warn_days": 30}

    bad = parse_policy_dict({"consolidation": {"coarse_distance": 3, "max_lineage": -4, "max_clusters_per_run": 0}}).consolidation
    assert bad.coarse_distance == 1.0 and bad.max_lineage == 1 and bad.max_clusters_per_run == 1


def test_consolidation_is_a_known_block_that_round_trips_and_deep_merges() -> None:
    cfg = PolicyConfig.default()
    assert cfg.to_dict()["consolidation"]["coarse_distance"] == 0.25
    assert "consolidation" not in cfg.extra  # known now, not stashed as unknown
    merged = deep_merge_policy(cfg.to_dict(), {"consolidation": {"coarse_distance": 0.22, "retention": {"archive_count_warn": 1}}})
    assert merged["consolidation"]["coarse_distance"] == 0.22
    assert merged["consolidation"]["min_confidence"] == 0.7 and merged["consolidation"]["retention"]["archive_age_warn_days"] == 180
    assert parse_policy_dict(merged).consolidation.retention.archive_count_warn == 1


def test_policy_yaml_carries_the_block() -> None:
    text = (ROOT / "policy.yaml").read_text(encoding="utf-8")
    assert "consolidation:" in text and "coarse_distance: 0.25" in text and "max_lineage: 8" in text


def test_schema_defines_the_four_tables_idempotently() -> None:
    sql = (ROOT / "sql" / "001_init.sql").read_text(encoding="utf-8")
    for table in ("c3_consolidation_queue", "pending_memory_merges", "consolidation_runs", "consolidation_state"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql, table
    assert "uq_c3_queue_fingerprint" in sql and "uq_pending_memory_merge_cluster" in sql
    assert "WHERE status IN ('queued','processing')" in sql  # partial unique: only live queue rows
    assert "WHERE status IN ('pending','needs_decision')" in sql  # one open proposal per cluster
    # `NOT NULL NOW()` is not SQL — the integration test caught it; keep the cheap check here too
    import re

    assert not re.search(r"NOT NULL\s+NOW\(\)", sql)
    assert len(re.findall(r"timestamptz\s+NOT NULL DEFAULT NOW\(\)", sql)) >= 3
    # P2-2: bookkeeping columns (CREATE + idempotent ALTER for existing installs) and the audit table
    assert "signal_kind      text NOT NULL DEFAULT 'other'" in sql
    assert sql.count("ALTER TABLE pending_memory_merges ADD COLUMN IF NOT EXISTS") == 3
    assert "CREATE TABLE IF NOT EXISTS consolidation_audit" in sql and "'approve','reject','duplicate_exists','validation_failed'" in sql
