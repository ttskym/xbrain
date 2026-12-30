# xBrain

**Unified AI Cognitive Memory Hub**

> English | [简体中文](README.zh-CN.md)

> Local-First · 4-Layer Memory (L0 / C1 / C2 / C3) · MCP Native · macOS Console & QuickBar

---

## Architecture Overview

```mermaid
flowchart LR
  Clients["Claude Code / Cursor / Codex / Antigravity / Kimi CLI / xBrain.app"] -->|"MCP (HTTP) / REST"| Server["xBrain Server (FastAPI)"]
  Scanner["Session Scanner (scripts/scan_sessions.py)"] -->|"Incremental Batches"| Orchestrator["CognitiveOrchestrator"]
  Server --> Orchestrator
  Orchestrator --> L0["L0 Working Context (TTL + Handoff)"]
  Orchestrator --> C1["C1 Authoritative Truths (Truth Guard)"]
  Orchestrator --> C2["C2 Long-form Docs (Lossless Markdown)"]
  Orchestrator --> C3["C3 Episodic Memories (Mem0 + Sleep Consolidation)"]
  L0 & C1 & C2 & C3 --> PG[("PostgreSQL 16 + pgvector + pg_trgm")]
  Server --> Embed["Ollama / OpenAI-Compatible Embeddings"]
```

---

## Core Capabilities

1. **4-Layer Cognitive Memory Architecture**
   - **L0 Working Context**: Cross-session and cross-agent task snapshots (`scope_key`, verbatim `anchors`, `next_actions`, TTL, and expiration settlement).
   - **C1 Authoritative Truths**: High-precision configuration, port, and architecture baselines with version history, rollback, and **Truth Guard** conflict approval.
   - **C2 Long-form Documents**: Lossless Markdown storage (`documents.content`), section-level semantic chunking, and automatic `Spec/Roadmap ↔ L0` linking.
   - **C3 Episodic Memories**: Hybrid semantic retrieval (Mem0 + `pgvector` + `pg_trgm` + optional Reranker) with lossless background clustering and consolidation.
2. **4-Channel `CognitiveOrchestrator`**
   - A single structured routing call classifies episodic memories, truth conflict candidates, L0 working contexts, and candidate long-form documents with daily call quotas and per-channel observability.
3. **Zero-Config Multi-Client Ecosystem**
   - Native integration for **Claude Code**, **Cursor**, **Antigravity**, **Codex CLI**, and **Kimi CLI** (MCP & rules), plus an incremental `SHA256` background session scanner (`scripts/scan_sessions.py`) and tracked-document drift sync.
4. **Model Provider Pool & Fallback Routing**
   - Configure multiple LLM providers (OpenAI-compatible, DeepSeek, DashScope, Gemini, OpenRouter, Ollama, or custom endpoints) with priority fallback chains and live health/cost tracking.
5. **Privacy & Local-First Boundary**
   - Keeps credentials in macOS Keychain / local `.env`, normalizes paths to repo-relative coordinates, and enforces workspace privacy rules (`work` / `private`) on external endpoints.

---

## Deployment Modes & Quick Start

xBrain supports three deployment modes sharing the exact same storage and MCP protocol:

### Option 1: macOS All-in-One App (Recommended, Zero Docker)

Best for single-Mac personal use. `xBrain.app` bundles PostgreSQL 16 + `pgvector` and the Python server runtime:

1. Download the latest `xBrain-*-macos-arm64.dmg` from [GitHub Releases](https://github.com/ttskym/xbrain/releases) and drag `xBrain.app` into `/Applications`.
2. Follow the first-run onboarding wizard to configure your LLM / Embedding providers and connect your AI tools (Claude Code, Cursor, Antigravity, Codex CLI, Kimi CLI).
3. **Upgrades**: Built-in Sparkle OTA updates automatically upgrade both the app and the bundled server/database schema.

### Option 2: Remote Server via Docker

Best for running an always-on hub on a NAS, Linux server, or cloud VM:

```bash
# 1) Configure environment variables
cp .env.example .env
# Edit .env: set POSTGRES_PASSWORD and at least one LLM Provider API key

# 2) Pull images and start PostgreSQL + xBrain Server (listens on 127.0.0.1:8765)
docker compose up -d

# 3) Verify health
curl -sf http://127.0.0.1:8765/health
```

> All PostgreSQL data, `models.yaml`, and `policy.yaml` persist under `./data`.
> If using host Ollama for embeddings (e.g. `bge-m3`), set `OLLAMA_BASE_URL=http://host.docker.internal:11434` in `.env`.

### Option 3: Remote Server Bare-Metal (Mac mini / Linux)

Best for running `xbrain-server` directly in a Python `.venv` on Mac mini or Linux (paired with Docker Postgres or native PostgreSQL + `pgvector`):

```bash
cp .env.example .env
# Edit .env (POSTGRES_PASSWORD and DATABASE_URL password must match)
docker compose up -d postgres

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Start server (default 127.0.0.1:8765)
xbrain-server
```

Verify in another terminal:

```bash
curl -sf http://127.0.0.1:8765/health
```

---

## External / Remote Server Guide (Overview & Usage)

If you want multiple Macs, CLI agents, or cloud MCP clients to share a single 24×7 memory hub, deploy `xbrain-server` remotely (Option 2 or Option 3 above) and connect `xBrain.app` in **Connect External Server** mode.

### 1. Choose a Secure Connectivity Pattern

| Pattern | Best For | Setup |
| --- | --- | --- |
| **SSH Local Port Forwarding** (Recommended) | Zero exposed ports on the server; works over any SSH-reachable host | `XBRAIN_SSH_HOST=my-server bash scripts/laptop_tunnel.sh` (forwards `127.0.0.1:18765` → remote `127.0.0.1:8765`) |
| **LAN / Tailscale / WireGuard** | Private mesh VPN or trusted home/office network | Bind or proxy to your VPN interface and set `ADMIN_API_TOKEN` in `.env` (never expose without a token on non-loopback interfaces) |
| **Public HTTPS + OAuth 2.0 (`/mcp-external`)** | Cloud AI clients connecting over HTTPS | Put `xbrain-server` behind TLS (Caddy / Nginx / Cloudflare Tunnel) and set `OAUTH_*` variables in `.env`; local paths are scrubbed and `EXTERNAL_EXCLUDE_TAGS` (default `work`) are filtered automatically |

### 2. Connect `xBrain.app` to Your External Server

1. Open `xBrain.app` → **Settings (`⌘,`) → Connection**.
2. Switch **Run Mode** to **Connect External Server**.
3. Enter **Server URL** (e.g. `http://127.0.0.1:18765` when using `laptop_tunnel.sh`, or your Tailscale/HTTPS URL) and paste your **Admin Bearer Token** (`ADMIN_API_TOKEN`, stored in macOS Keychain).
4. Click **Test Connection** to verify database and server compatibility.
5. Open **Settings → Models** to manage the remote server's LLM provider pool, fallback chain, and embedding configuration directly from the Mac app.

### 3. Wire Local AI Clients to the Remote Server

- **Via `xBrain.app` (Recommended)**: Open **Integrations (`⌘5`)**, review the unified diff, and click **Configure / Repair All** to write MCP endpoints and routing rules into Claude Code, Cursor, Antigravity, Codex CLI, and Kimi CLI (automatic `.bak` backups).
- **Via CLI**: Run [`scripts/bootstrap_client.sh`](scripts/bootstrap_client.sh) to register the MCP endpoint and background session scanner (`scripts/scan_sessions.py`).

---

<a id="remote-server-upgrade"></a>
## Upgrading

- **macOS All-in-One (`xBrain.app`)**: Use **Settings → About → Check for Updates** (or automatic Sparkle OTA notifications).
- **Remote Docker Server**:
  ```bash
  docker compose pull && docker compose up -d
  ```
- **Remote Bare-Metal Server (Mac mini / Linux)**:
  ```bash
  # Upgrades to the latest release tag by default (use --ref <tag|branch> to override)
  bash scripts/upgrade_server.sh

  # Optional: automatically restart launchd (macOS) or systemd (Linux) and verify /health
  XBRAIN_LAUNCHD_LABEL=com.example.xbrain-server bash scripts/upgrade_server.sh
  XBRAIN_SYSTEMD_SERVICE=xbrain-server bash scripts/upgrade_server.sh
  ```

---

## Testing & Productization Guard

```bash
# Python unit tests
MEM0_DIR=/tmp/mem0 MEM0_TELEMETRY=false .venv/bin/pytest tests -q --ignore=tests/test_consolidation_integration.py

# Productization privacy/template guard (must report 0 violations)
python3 scripts/check_product_templates.py
```

---

## macOS Native Client (`xBrain.app`)

See [`apps/macos/README.md`](apps/macos/README.md) ([简体中文](apps/macos/README.zh-CN.md)) for architecture, QuickBar 2.0 (`⌥Space`), Console modules, build commands, and Developer ID notarization.

---

## Contributing, Security & License

- Contributing: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Security Policy: [`SECURITY.md`](SECURITY.md)
- License: [`LICENSE`](LICENSE) (Apache-2.0)
