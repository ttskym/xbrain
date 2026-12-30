CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS truth_facts (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    key         TEXT UNIQUE NOT NULL,
    title       TEXT NOT NULL,
    content     TEXT NOT NULL,
    tags        TEXT[] NOT NULL DEFAULT '{}',
    visibility  TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'family')),
    owner       TEXT NOT NULL DEFAULT 'default',
    version     INT NOT NULL DEFAULT 1,
    embedding   vector(1024),
    tsv         tsvector,
    source      TEXT NOT NULL DEFAULT 'mcp',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_truth_facts_emb ON truth_facts USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_truth_facts_tsv ON truth_facts USING gin (tsv);
CREATE INDEX IF NOT EXISTS idx_truth_facts_trgm ON truth_facts USING gin (content gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_truth_facts_tags ON truth_facts USING gin (tags);

CREATE TABLE IF NOT EXISTS truth_history (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    fact_key       TEXT NOT NULL,
    version        INT NOT NULL,
    title          TEXT NOT NULL,
    content        TEXT NOT NULL,
    tags           TEXT[] NOT NULL DEFAULT '{}',
    reason         TEXT NOT NULL DEFAULT '',
    superseded_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_truth_history_key ON truth_history (fact_key, version DESC);

CREATE TABLE IF NOT EXISTS media_assets (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    file_rel_path      TEXT UNIQUE NOT NULL,
    media_type         TEXT NOT NULL CHECK (media_type IN ('image', 'video', 'audio', 'pdf', 'doc')),
    sha256             TEXT NOT NULL,
    title              TEXT NOT NULL DEFAULT '',
    ocr_or_transcript  TEXT NOT NULL DEFAULT '',
    tags               TEXT[] NOT NULL DEFAULT '{}',
    visibility         TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'family')),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_path     TEXT UNIQUE NOT NULL,
    title           TEXT NOT NULL,
    content         TEXT NOT NULL DEFAULT '',
    doc_kind        TEXT NOT NULL DEFAULT 'doc' CHECK (doc_kind IN ('doc', 'spec', 'roadmap', 'runbook')),
    sha256          TEXT NOT NULL,
    tags            TEXT[] NOT NULL DEFAULT '{}',
    visibility      TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'family')),
    owner           TEXT NOT NULL DEFAULT 'default',
    media_asset_id  UUID REFERENCES media_assets(id) ON DELETE SET NULL,
    chunk_count     INT NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_documents_tags ON documents USING gin (tags);

CREATE TABLE IF NOT EXISTS doc_chunks (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id   UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index   INT NOT NULL,
    heading_path  TEXT NOT NULL DEFAULT '',
    content       TEXT NOT NULL,
    embedding     vector(1024),
    tsv           tsvector,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_doc_chunks_doc ON doc_chunks (document_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_doc_chunks_emb ON doc_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_doc_chunks_tsv ON doc_chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS idx_doc_chunks_trgm ON doc_chunks USING gin (content gin_trgm_ops);

CREATE TABLE IF NOT EXISTS session_watermarks (
    source_host       TEXT NOT NULL,
    agent_type        TEXT NOT NULL CHECK (length(btrim(agent_type)) > 0),
    session_id        TEXT NOT NULL,
    file_path         TEXT NOT NULL,
    last_line_offset  INT NOT NULL DEFAULT 0,
    last_sha256       TEXT NOT NULL DEFAULT '',
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (source_host, agent_type, session_id)
);

CREATE TABLE IF NOT EXISTS pending_truth_reviews (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    target_key        TEXT NOT NULL,
    proposed_content  TEXT NOT NULL,
    evidence_snippet  TEXT NOT NULL,
    reason            TEXT NOT NULL DEFAULT '',
    source_session    TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS llm_usage_ledger (
    id                 BIGSERIAL PRIMARY KEY,
    provider           TEXT NOT NULL,
    model              TEXT NOT NULL,
    task_type          TEXT NOT NULL,
    prompt_tokens      INT NOT NULL DEFAULT 0,
    cached_tokens      INT NOT NULL DEFAULT 0,
    completion_tokens  INT NOT NULL DEFAULT 0,
    cost_usd           NUMERIC(10, 6) NOT NULL DEFAULT 0,
    cost_local         NUMERIC(10, 6) NOT NULL DEFAULT 0,
    currency           TEXT NOT NULL DEFAULT 'USD',
    latency_ms         INT NOT NULL DEFAULT 0,
    status             TEXT NOT NULL,
    fallback_from      TEXT,
    error_message      TEXT NOT NULL DEFAULT '',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ledger_provider_time ON llm_usage_ledger (provider, created_at DESC);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash  TEXT PRIMARY KEY,
    token_type  TEXT NOT NULL CHECK (token_type IN ('access', 'refresh')),
    client_id   TEXT NOT NULL,
    scope       TEXT NOT NULL DEFAULT 'mcp',
    expires_at  TIMESTAMPTZ NOT NULL,
    revoked     BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_oauth_tokens_expires ON oauth_tokens (expires_at);

-- Idempotent migrations for existing databases
ALTER TABLE session_watermarks DROP CONSTRAINT IF EXISTS session_watermarks_agent_type_check;
ALTER TABLE pending_truth_reviews ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS short_term_memories (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_key       TEXT UNIQUE NOT NULL,
    title           TEXT NOT NULL,
    summary         TEXT NOT NULL,
    anchors         JSONB NOT NULL DEFAULT '[]'::jsonb,
    next_actions    JSONB NOT NULL DEFAULT '[]'::jsonb,
    tags            TEXT[] NOT NULL DEFAULT '{}',
    visibility      TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'family')),
    owner           TEXT NOT NULL DEFAULT 'default',
    source_agent    TEXT NOT NULL DEFAULT '',
    source_host     TEXT NOT NULL DEFAULT '',
    source_session  TEXT NOT NULL DEFAULT '',
    source_refs     JSONB NOT NULL DEFAULT '[]'::jsonb,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'promoted', 'expired')),
    ttl_hours       INT NOT NULL DEFAULT 72 CHECK (ttl_hours > 0),
    expires_at      TIMESTAMPTZ NOT NULL,
    embedding       vector(1024),
    tsv             tsvector,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_stm_status_expires ON short_term_memories (status, expires_at DESC, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_stm_tags ON short_term_memories USING gin (tags);
CREATE INDEX IF NOT EXISTS idx_stm_emb ON short_term_memories USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_stm_tsv ON short_term_memories USING gin (tsv);
CREATE INDEX IF NOT EXISTS idx_stm_trgm ON short_term_memories USING gin (summary gin_trgm_ops);

ALTER TABLE short_term_memories ADD COLUMN IF NOT EXISTS source_refs JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE llm_usage_ledger ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'USD';
ALTER TABLE llm_usage_ledger ADD COLUMN IF NOT EXISTS cost_local NUMERIC(10, 6);
ALTER TABLE llm_usage_ledger ADD COLUMN IF NOT EXISTS error_message TEXT NOT NULL DEFAULT '';
UPDATE llm_usage_ledger SET cost_local = cost_usd WHERE cost_local IS NULL;
UPDATE llm_usage_ledger SET currency = 'CNY' WHERE currency = 'USD' AND cost_usd = 0 AND provider IN ('qwen_plan', 'qwen_api', 'mimo', 'mimo_api');
UPDATE llm_usage_ledger
   SET cost_local = ROUND(cost_usd * 7.2, 6),
       currency = 'CNY'
 WHERE currency = 'USD'
   AND provider IN ('deepseek', 'deepseek_api');
ALTER TABLE llm_usage_ledger ALTER COLUMN cost_local SET DEFAULT 0;

ALTER TABLE documents ADD COLUMN IF NOT EXISTS content TEXT NOT NULL DEFAULT '';
ALTER TABLE documents ADD COLUMN IF NOT EXISTS doc_kind TEXT NOT NULL DEFAULT 'doc'
    CHECK (doc_kind IN ('doc', 'spec', 'roadmap', 'runbook'));

-- B-R5 (§10.1 D1): requests without explicit_writes are rejected (400); the hit is kept so
-- `migrate_four_channel.py audit` can report any device still on the old scanner protocol.
CREATE TABLE IF NOT EXISTS legacy_client_hits (
    source_host  TEXT NOT NULL,
    agent_type   TEXT NOT NULL,
    session_id   TEXT NOT NULL,
    hits         INT NOT NULL DEFAULT 1,
    first_seen   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (source_host, agent_type, session_id)
);

-- B-R4 (§5.3): create-proposal reviews carry their own metadata; existing rows default to 'update'.
ALTER TABLE pending_truth_reviews ADD COLUMN IF NOT EXISTS review_kind TEXT NOT NULL DEFAULT 'update'
    CHECK (review_kind IN ('update', 'create'));
ALTER TABLE pending_truth_reviews ADD COLUMN IF NOT EXISTS proposed_title TEXT NOT NULL DEFAULT '';
ALTER TABLE pending_truth_reviews ADD COLUMN IF NOT EXISTS proposed_tags TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE pending_truth_reviews ADD COLUMN IF NOT EXISTS proposed_visibility TEXT NOT NULL DEFAULT 'private';

-- B-R2 (§3.5): per-session router failure counter so a permanently failing batch is
-- abandoned (and alerted) instead of blocking the watermark forever.
ALTER TABLE session_watermarks ADD COLUMN IF NOT EXISTS fail_count INT NOT NULL DEFAULT 0;
ALTER TABLE session_watermarks ADD COLUMN IF NOT EXISTS fail_key TEXT NOT NULL DEFAULT '';
ALTER TABLE session_watermarks ADD COLUMN IF NOT EXISTS fail_reason TEXT NOT NULL DEFAULT '';

-- B-R1: the exact-dedup index (idx_mem0_norm_hash) lives on the mem0 table, which mem0ai creates on
-- first use; MemService._ensure_mem0_indexes creates it after mem0 initialises. The table name is the
-- single constant xbrain.config.MEM0_COLLECTION_NAME (brand-rename Stage B), so it is not repeated here.

-- ============================================================================
-- P2 C3 sleep consolidation (design 2026-12-05-c3-sleep-consolidation-design.md §4)
-- ============================================================================

-- Candidate queue: pairs only; full/incremental scans only enqueue, the worker consumes.
CREATE TABLE IF NOT EXISTS c3_consolidation_queue (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    fingerprint   text NOT NULL,               -- sha256 of the sorted pair of memory ids
    left_id       uuid NOT NULL,
    right_id      uuid NOT NULL,
    member_ids    uuid[] NOT NULL DEFAULT '{}', -- cluster members (2026-12-30: group merge; legacy pair rows backfilled)
    distance      real NOT NULL,
    signals       jsonb NOT NULL DEFAULT '[]', -- shared tokens / same session / shared numbers etc.
    priority      real NOT NULL,               -- distance - recency + attempts penalty (lower = first)
    status        text NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued','processing','done','skipped','expired','failed')),
    attempts      int NOT NULL DEFAULT 0,
    last_error    text NOT NULL DEFAULT '',
    enqueued_at   timestamptz NOT NULL DEFAULT NOW(),
    processed_at  timestamptz
);
-- only live rows are unique per pair: a pair may be re-enqueued after it was done/expired/skipped
CREATE UNIQUE INDEX IF NOT EXISTS uq_c3_queue_fingerprint
    ON c3_consolidation_queue (fingerprint) WHERE status IN ('queued','processing');

-- Merge / decision proposals, kept entirely separate from the truth review inbox
CREATE TABLE IF NOT EXISTS pending_memory_merges (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cluster_key      text NOT NULL,            -- pair fingerprint
    source_ids       uuid[] NOT NULL,
    proposed_content text NOT NULL DEFAULT '',
    reason           text NOT NULL DEFAULT '', -- '', conflict:..., low_confidence, too_long, lineage_exceeded, no_content, duplicate_exists:<id>
    conflict_flags   jsonb NOT NULL DEFAULT '[]',
    distance         real,                     -- P2-2: candidate distance / signals, for the D2 bookkeeping
    signals          jsonb NOT NULL DEFAULT '[]',
    signal_kind      text NOT NULL DEFAULT 'other'
                     CHECK (signal_kind IN ('token_and_session','token_only','same_session_only','other')),
    status           text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','needs_decision','approved','rejected','superseded')),
    run_id           uuid,
    merged_memory_id uuid,
    created_at       timestamptz NOT NULL DEFAULT NOW(),
    resolved_at      timestamptz,
    resolved_by      text NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_memory_merge_cluster
    ON pending_memory_merges (cluster_key) WHERE status IN ('pending','needs_decision');

-- Run log / watermarks
CREATE TABLE IF NOT EXISTS consolidation_runs (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    mode          text NOT NULL CHECK (mode IN ('auto','incremental','full','manual')),
    dry_run       boolean NOT NULL DEFAULT false,
    status        text NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running','done','failed','aborted')),
    scanned       int NOT NULL DEFAULT 0,
    enqueued      int NOT NULL DEFAULT 0,
    processed     int NOT NULL DEFAULT 0,
    proposals     int NOT NULL DEFAULT 0,
    llm_calls     int NOT NULL DEFAULT 0,
    errors        int NOT NULL DEFAULT 0,
    started_at    timestamptz NOT NULL DEFAULT NOW(),
    finished_at   timestamptz,
    detail        jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS consolidation_state (
    key   text PRIMARY KEY,
    value jsonb NOT NULL
);  -- last_incremental_at / last_full_at / last_success_at

-- P2-2: existing installs get the bookkeeping columns idempotently
ALTER TABLE pending_memory_merges ADD COLUMN IF NOT EXISTS distance real;
ALTER TABLE pending_memory_merges ADD COLUMN IF NOT EXISTS signals jsonb NOT NULL DEFAULT '[]';
ALTER TABLE pending_memory_merges ADD COLUMN IF NOT EXISTS signal_kind text NOT NULL DEFAULT 'other';
-- ALTER ADD COLUMN cannot add CHECK IF NOT EXISTS; add the constraint only when it is missing
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'pending_memory_merges_signal_kind_check'
                   AND conrelid = 'pending_memory_merges'::regclass) THEN
        ALTER TABLE pending_memory_merges ADD CONSTRAINT pending_memory_merges_signal_kind_check
            CHECK (signal_kind IN ('token_and_session','token_only','same_session_only','other'));
    END IF;
END $$;

-- Approval / rejection audit (design §6 step 8); one row per resolve attempt that changed anything
CREATE TABLE IF NOT EXISTS consolidation_audit (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    proposal_id      uuid NOT NULL,
    action           text NOT NULL CHECK (action IN ('approve','reject','duplicate_exists','validation_failed','superseded','source_deleted')),
    merged_memory_id uuid,
    source_ids       uuid[] NOT NULL DEFAULT '{}',
    operator         text NOT NULL DEFAULT '',
    run_id           uuid,
    detail           jsonb NOT NULL DEFAULT '{}',
    created_at       timestamptz NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_consolidation_audit_proposal ON consolidation_audit (proposal_id, created_at);

-- P2-3 rework: `superseded` (D7 + overlapping proposals). A CHECK cannot be altered in place, so
-- existing installs get the wider constraint swapped in idempotently.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'pending_memory_merges_status_check'
               AND conrelid = 'pending_memory_merges'::regclass
               AND pg_get_constraintdef(oid) NOT LIKE '%superseded%') THEN
        ALTER TABLE pending_memory_merges DROP CONSTRAINT pending_memory_merges_status_check;
        ALTER TABLE pending_memory_merges ADD CONSTRAINT pending_memory_merges_status_check
            CHECK (status IN ('pending','needs_decision','approved','rejected','superseded'));
    END IF;
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'consolidation_audit_action_check'
               AND conrelid = 'consolidation_audit'::regclass
               AND pg_get_constraintdef(oid) NOT LIKE '%source_deleted%') THEN
        ALTER TABLE consolidation_audit DROP CONSTRAINT consolidation_audit_action_check;
        ALTER TABLE consolidation_audit ADD CONSTRAINT consolidation_audit_action_check
            CHECK (action IN ('approve','reject','duplicate_exists','validation_failed','superseded','source_deleted'));
    END IF;
END $$;

-- ============================================================================
-- Phase 1A: Unified Memory Domain Model (2026-12-11-unified-memory-domain-model-design.md)
-- ============================================================================

CREATE TABLE IF NOT EXISTS entity_aliases (
    alias_path     TEXT PRIMARY KEY,
    canonical_path TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_entity_aliases_canonical ON entity_aliases (canonical_path);

-- C1 truth_facts: upgrade from key UNIQUE to UNIQUE (kind, entity_path)
ALTER TABLE truth_facts DROP CONSTRAINT IF EXISTS truth_facts_key_key;
ALTER TABLE truth_facts ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'entities';
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'truth_facts_kind_check'
          AND conrelid = 'truth_facts'::regclass
    ) THEN
        ALTER TABLE truth_facts ADD CONSTRAINT truth_facts_kind_check
            CHECK (kind IN ('profile', 'entities', 'preferences'));
    END IF;
END $$;
ALTER TABLE truth_facts ADD COLUMN IF NOT EXISTS entity_path TEXT NOT NULL DEFAULT '';
UPDATE truth_facts SET entity_path = key WHERE entity_path = '';
CREATE UNIQUE INDEX IF NOT EXISTS uq_truth_facts_kind_entity_path ON truth_facts (kind, entity_path);
CREATE INDEX IF NOT EXISTS idx_truth_facts_entity_path ON truth_facts (entity_path text_pattern_ops);
CREATE INDEX IF NOT EXISTS idx_truth_facts_kind_entity_path ON truth_facts (kind, entity_path text_pattern_ops);

ALTER TABLE truth_history ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'entities';
CREATE INDEX IF NOT EXISTS idx_truth_history_kind_key ON truth_history (kind, fact_key, version DESC);

ALTER TABLE pending_truth_reviews ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'entities';

-- C2 documents: fixed kind = 'resources' + entity_path
ALTER TABLE documents ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'resources';
ALTER TABLE documents ADD COLUMN IF NOT EXISTS entity_path TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_documents_entity_path ON documents (entity_path text_pattern_ops);

-- Working short_term_memories: fixed kind = 'session' + entity_path
ALTER TABLE short_term_memories ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'session';
ALTER TABLE short_term_memories ADD COLUMN IF NOT EXISTS entity_path TEXT NOT NULL DEFAULT '';
UPDATE short_term_memories SET entity_path = scope_key WHERE entity_path = '';
CREATE INDEX IF NOT EXISTS idx_stm_entity_path ON short_term_memories (entity_path text_pattern_ops);

-- ============================================================================
-- Phase 2: Automated Governance, Backlog & Activity Events
-- ============================================================================

CREATE TABLE IF NOT EXISTS pending_node_merges (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_path   TEXT NOT NULL,
    target_path   TEXT NOT NULL,
    reason        TEXT NOT NULL DEFAULT '',
    similarity    REAL NOT NULL DEFAULT 0.0,
    signals       JSONB NOT NULL DEFAULT '[]'::jsonb,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at   TIMESTAMPTZ,
    resolved_by   TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_node_merge_pair
    ON pending_node_merges (LEAST(source_path, target_path), GREATEST(source_path, target_path))
    WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS backlog_items (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_path   TEXT NOT NULL DEFAULT 'inbox',
    title         TEXT NOT NULL,
    summary       TEXT NOT NULL DEFAULT '',
    anchors       JSONB NOT NULL DEFAULT '[]'::jsonb,
    status        TEXT NOT NULL DEFAULT 'deferred' CHECK (status IN ('deferred', 'triggered', 'activated', 'archived')),
    remind_after  DATE,
    visibility    TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'family')),
    owner         TEXT NOT NULL DEFAULT 'default',
    embedding     vector(1024),
    tsv           tsvector,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_backlog_status_remind ON backlog_items (status, remind_after);
CREATE INDEX IF NOT EXISTS idx_backlog_entity_path ON backlog_items (entity_path text_pattern_ops);
CREATE INDEX IF NOT EXISTS idx_backlog_emb ON backlog_items USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_backlog_tsv ON backlog_items USING gin (tsv);

CREATE TABLE IF NOT EXISTS router_activity_log (
    id            BIGSERIAL PRIMARY KEY,
    session_id    TEXT NOT NULL,
    source_host   TEXT NOT NULL DEFAULT '',
    worth_saving  BOOLEAN NOT NULL DEFAULT FALSE,
    tags          TEXT[] NOT NULL DEFAULT '{}',
    reason        TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_router_activity_created ON router_activity_log (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_router_activity_session ON router_activity_log (session_id, created_at DESC);

ALTER TABLE documents ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT '';
ALTER TABLE truth_history ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT '';
