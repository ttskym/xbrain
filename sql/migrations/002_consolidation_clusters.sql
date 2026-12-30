-- 2026-12-30: group merge — queue rows become clusters (member_ids), one proposal per cluster.
ALTER TABLE c3_consolidation_queue ADD COLUMN IF NOT EXISTS member_ids uuid[] NOT NULL DEFAULT '{}';
UPDATE c3_consolidation_queue SET member_ids = ARRAY[left_id, right_id]
  WHERE member_ids = '{}';
