# xBrain

**统一个人与家庭 AI 认知记忆中枢（Unified Personal & Home AI Cognitive Memory Hub）**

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

## 5 分钟快速开始（Quick Start）

### 前置依赖
- **Python 3.12+**
- **Docker**（用于运行 PostgreSQL 16 + `pgvector`）
- **Ollama**（用于本地向量 Embedding，如 `bge-m3`）

### 1. 启动数据库与本地 Embedding

```bash
# 1) 配置环境变量
cp .env.example .env
# 编辑 .env：将 <set-password> 替换为你的数据库密码（POSTGRES_PASSWORD 与 DATABASE_URL 必须一致）
# 同时填入至少一个 LLM Provider Key（如 DEEPSEEK_API_KEY / OPENAI_API_KEY，见 models.yaml）

# 2) 启动 PostgreSQL + pgvector
docker compose up -d

# 3) 拉取本地 Embedding 模型（如尚未安装 Ollama，请先安装并启动 ollama serve）
ollama pull bge-m3
```

### 2. 安装并启动服务端

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 启动服务（默认监听 127.0.0.1:8765）
xbrain-server
```

新开终端验证健康状态：

```bash
curl -sf http://127.0.0.1:8765/health
# 预期返回: {"status":"ok","postgres":"ok", ...}
```

### 3. 接入 AI 客户端与会话采集器

- **方式 A（推荐，macOS）**：构建并运行原生客户端 `xBrain.app`（详见 [`apps/macos/README.md`](apps/macos/README.md)），通过引导向导与 **Integrations** 一键预览 Diff 并写入各客户端配置。
- **方式 B（CLI）**：使用 [`scripts/bootstrap_client.sh`](scripts/bootstrap_client.sh) 一键注册 MCP 端点与 `scripts/scan_sessions.py` 后台采集器。

### 4. 多设备远程访问（可选）

如果服务端部署在家庭服务器 / NAS / 云主机上，建议通过以下任意标准方式将远端 `127.0.0.1:8765` 安全映射到本地：
- **局域网 / Tailscale / WireGuard**：直接配置内网或组网地址；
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
