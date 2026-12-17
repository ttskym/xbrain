<!-- XBRAIN:START -->
## xBrain Knowledge Base Routing Rules

### 1. Query First (Cognitive Boundary)
Decide by **whose knowledge it is** (skip only for self-contained general knowledge or isolated single-file edits):
- **Private context / projects / past setups / implicit references**: Call `kb_search` first (supports `scope` subtree filtering with automatic soft fallback, `kinds` filtering, or `channels=["truth"]` / `["short_term"]` to narrow recall). Use `kb_tree` to browse the `entity_path` map and active sessions (or "where did we leave off?"), and `kb_get` to fetch exact cards or full lossless Markdown documents (`doc_id_or_path`).

### 2. Direct Write on Milestone (Idempotent `entity_path` & Privacy)
Use normalized `/`-separated `entity_path` coordinates (`home/network/router`, `work/<project>/<facet>`, `xbrain/ops`, `me/preferences/<topic>`), multi-dimensional `tags[]`, and `visibility` (`private` default; anything tagged `work` or containing private paths/hosts MUST be `private`; `family` only for shared household info):
- **Authoritative config / IP / port / tunnel / baseline / user preference** → `truth_upsert` (`kind`: `entities` | `preferences` | `profile`)
- **Architecture specs, multi-phase evolution roadmaps, or deep design docs** (created or revised) → `doc_ingest` with **repo-relative** `source_path` (e.g. `docs/superpowers/specs/foo.md`, NEVER absolute host paths), `doc_kind` (`spec` | `roadmap` | `runbook` | `doc`), and `entity_path`
- **Verified troubleshooting root causes, non-obvious learnings (`cases`), or cross-task rules (`patterns`)** → `memory_add` (with `entity_path` & `kind`)
- **Session pause / cross-agent handoff** → `short_memory_save` (rolling overwrite on `scope_key` / `entity_path`: `summary` incl. rejected paths/pitfalls, verbatim `anchors`, `next_actions` + `source_agent`/`source_session`/`source_locator`); call `short_memory_close(scope_key, promote_to_memory=True/False)` on completion.
- **Admission (what never enters xBrain)**: only cross-device, long-lived facts. Single-host config details (local env vars, CLI/IDE switches, repo-internal settings) go to your own agent memory, never to `truth_upsert` / `memory_add`. Keep each truth card to one small facet (≤ 1200 chars); narratives go to `doc_ingest`.
- **Style & language**: Write in the user's language with clean, readable formatting (short bullets or line breaks; avoid dense walls of text).

### 3. Trust Server Coupling & Ephemeral Exclusion
- **No redundant multi-channel writes**: Server orchestration couples `spec`/`roadmap` docs with `session` active context and syncs unrecorded session deltas in the background.
- **Never save**: one-off syntax/CLI/API lookups, routine local code/test steps already in Git, unverified mid-investigation speculation, or plaintext secrets (API keys, passwords, Bearer/OAuth tokens).
<!-- XBRAIN:END -->
