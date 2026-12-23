# xBrain

**统一 AI 认知记忆中枢（Unified AI Cognitive Memory Hub）**

> Local-First · 4-Layer Memory (L0 / C1 / C2 / C3) · MCP Native · macOS Console & QuickBar

---

## 架构概览（Architecture）

```mermaid
flowchart LR
  Clients["Claude Code / Cursor / Codex / Antigravity / xBrain.app"] -->|"MCP (HTTP) / REST"| Server["xBrain Server (FastAPI)"]
  Scanner["Session Scanner (scripts/scan_sessions.py)"] -->|"Incremental Batches"| Orchestrator["CognitiveOrchestrator"]
  Server --> Orchestrator
  Orchestrator --> L0["L0 Working Context (TTL + Handoff)"]
  Orchestrator --> C1["C1 Authoritative Truths (Truth Guard)"]
  Orchestrator --> C2["C2 Long-form Docs (Lossless Markdown)"]
  Orchestrator --> C3["C3 Episodic Memories (Mem0 + Sleep Consolidation)"]
  L0 & C1 & C2 & C3 --> PG[("PostgreSQL 16 + pgvector + pg_trgm")]
  Server --> Ollama["Ollama (Local Embeddings)"]
```

---

## 核心特性（Core Capabilities）

1. **四层认知存储架构（4-Layer Cognitive Memory Architecture）**
   - **L0 Working Context（工作现场）**：跨会话/跨工具任务快照（`scope_key`、无损原样 `anchors`、`next_actions`、TTL 与过期临终结算）。
   - **C1 Authoritative Truths（权威真值）**：强约束配置/端口/架构基线，支持历史版本回溯与 **Truth Guard** 冲突拦截人工审批。
   - **C2 Long-form Documents（无损长文档）**：Markdown 原文无损持久化（`documents.content`）+ 章节语义分块检索 + `Spec/Roadmap ↔ L0` 自动联动。
   - **C3 Episodic Memories（情景事实）**：基于 Mem0 + `pgvector` + `pg_trgm` + Reranker 的混合语义检索，支持夜间无损聚类合并巩固。
2. **四通道认知编排（`CognitiveOrchestrator`）**
   - 单次结构化路由调用自动分流情景记忆、真值冲突候选、L0 工作现场与候选长文档产物，内置每日调用配额与通道命中可观测性。
3. **跨客户端零配置生态（Zero-Config Multi-Client Ecosystem）**
   - 原生支持 **Claude Code**、**Cursor**、**Antigravity**、**Codex CLI** 与后台零依赖会话采集器（`scripts/scan_sessions.py`），自动进行 `SHA256` 增量扫描与跟踪文档防漂移同步。
4. **隐私与 Local-First 边界**
   - 仅保留向公网脱敏的 `scope_key` 与仓库相对路径，绝不泄露本机目录拓扑、内网地址或明文凭据；工作区策略支持基于 Git Remote / 目录前缀自动强制 `work + private`。

---

## 快速开始与部署升级（Quick Start & Deployment）

xBrain 支持三种部署与升级方式，macOS 客户端与服务端均可在同一套存储协议下无缝协同：

### 方式一：Mac 本地一体化版（推荐，零 Docker）

适合个人单机使用，客户端内置 PostgreSQL 16 + `pgvector` 与 Python 运行时：

1. 前往 [GitHub Releases](https://github.com/ttskym/xbrain/releases) 下载最新 `xBrain-*-macos-arm64.dmg`，拖入 `/Applications`。
2. 首次启动按引导向导配置 LLM / Embedding 模型与 AI 工具接入（Claude Code / Cursor / Antigravity / Codex CLI）。
3. **升级方式**：应用内置 Sparkle 自动更新（菜单栏「设置 → 关于 → 检查更新」或自动后台提醒）；更新重启后内置服务端与数据库 Schema 迁移会自动完成。

---

<a id="remote-server-upgrade"></a>
### 方式二：远端服务端 Docker 部署与升级

适合部署在 NAS / Linux 服务器 / 云主机上，供多台设备连接：

**首次部署：**

```bash
# 1) 配置环境变量
cp .env.example .env
# 编辑 .env：设置 POSTGRES_PASSWORD，并填入至少一个 LLM Provider Key（如 DEEPSEEK_API_KEY / OPENAI_API_KEY）

# 2) 拉取镜像并启动 PostgreSQL + xBrain Server（默认监听 127.0.0.1:8765）
docker compose up -d

# 3) 验证健康状态
curl -sf http://127.0.0.1:8765/health
```

**版本升级：**

```bash
docker compose pull && docker compose up -d
```

> 所有数据库数据、`models.yaml` 与 `policy.yaml` 均持久化在 `./data` 目录中，升级镜像不会丢失配置或记忆数据。

---

### 方式三：远端服务端裸机部署与升级（Mac mini / Linux）

适合在 Mac mini 或 Linux 宿主机直接以 Python `.venv` 运行（可搭配 `docker compose up -d postgres` 或本机 PostgreSQL）：

**首次部署：**

```bash
cp .env.example .env
# 编辑 .env（POSTGRES_PASSWORD 与 DATABASE_URL 密码需保持一致）
docker compose up -d postgres

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 启动服务（默认监听 127.0.0.1:8765）
xbrain-server
```

**版本升级：**

```bash
# 默认升级到最新 release tag；可通过 --ref 指定分支或 tag
bash scripts/upgrade_server.sh

# 若配置了进程守护，可传入服务名自动重启并校验 /health：
# XBRAIN_LAUNCHD_LABEL=com.example.xbrain-server bash scripts/upgrade_server.sh
# XBRAIN_SYSTEMD_SERVICE=xbrain-server bash scripts/upgrade_server.sh
```

> 若使用本地 Ollama Embedding（如 `bge-m3`），请确保宿主机已执行 `ollama pull bge-m3`（Docker 部署时可通过 `http://host.docker.internal:11434` 访问宿主机 Ollama）。

### 接入 AI 客户端与多设备远程访问

- **AI 客户端接入（macOS）**：在 `xBrain.app` 引导向导或「客户端接入」页一键预览 Diff 并写入 Claude Code / Cursor / Antigravity / Codex CLI 配置。
- **CLI 一键接入**：使用 [`scripts/bootstrap_client.sh`](scripts/bootstrap_client.sh) 注册 MCP 端点与 `scripts/scan_sessions.py` 后台采集器。
- **多设备远程访问（可选）**：
  - **局域网 / Tailscale / WireGuard**：在 `xBrain.app` 设置中切换为「外接已有服务端」并填入内网或组网地址；
  - **标准 SSH 端口转发**：设置 `XBRAIN_SSH_HOST=<your-ssh-host>` 后运行通用隧道脚本：
    ```bash
    XBRAIN_SSH_HOST=my-server bash scripts/laptop_tunnel.sh
    ```
    默认将本地 `127.0.0.1:18765` 转发至远端 `127.0.0.1:8765`（可通过 `XBRAIN_LOCAL_PORT` / `XBRAIN_REMOTE_PORT` 覆盖）。

---

## 运行测试与产品化护栏

```bash
# 后端单元测试
MEM0_DIR=/tmp/mem0 MEM0_TELEMETRY=false .venv/bin/pytest tests -q --ignore=tests/test_consolidation_integration.py

# 产品化隐私/模板护栏检查
python3 scripts/check_product_templates.py
```

---

## macOS 原生客户端（`xBrain.app`）

详见 [`apps/macos/README.md`](apps/macos/README.md)。支持：
- **QuickBar 2.0**（全局快捷键 `⌥Space`，四源分层检索、`+` 快记、`!` L0 现场捕获、全键盘闭环）。
- **6 模块 Console IA v2**（`⌘1 收件箱` / `⌘2 工作现场` / `⌘3 权威真值` / `⌘4 记忆与文档` / `⌘5 客户端接入` / `⌘6 治理与洞察`）。
- **首次引导向导 & 一键接入 Diff 预览**（`.bak` 自动备份）。

---

## 开源协作与安全

- 贡献指南：[`CONTRIBUTING.md`](CONTRIBUTING.md)
- 安全披露：[`SECURITY.md`](SECURITY.md)
- 开源协议：[`LICENSE`](LICENSE)（Apache-2.0）
