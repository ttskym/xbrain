# xBrain

**统一 AI 认知记忆中枢（Unified AI Cognitive Memory Hub）**

> [English](README.md) | 简体中文

> Local-First · 四层认知记忆 (L0 / C1 / C2 / C3) · 原生 MCP · macOS 控制台与 QuickBar

---

## 架构概览（Architecture）

```mermaid
flowchart LR
  Clients["Claude Code / Cursor / Codex / Antigravity / Kimi CLI / xBrain.app"] -->|"MCP (HTTP) / REST"| Server["xBrain Server (FastAPI)"]
  Scanner["Session Scanner (scripts/scan_sessions.py)"] -->|"增量扫描批次"| Orchestrator["CognitiveOrchestrator"]
  Server --> Orchestrator
  Orchestrator --> L0["L0 工作现场 (TTL + 跨端接力)"]
  Orchestrator --> C1["C1 权威真值 (Truth Guard 守卫)"]
  Orchestrator --> C2["C2 无损长文档 (Markdown 原文)"]
  Orchestrator --> C3["C3 情景事实 (Mem0 + 睡眠聚类巩固)"]
  L0 & C1 & C2 & C3 --> PG[("PostgreSQL 16 + pgvector + pg_trgm")]
  Server --> Embed["Ollama / OpenAI 兼容向量模型"]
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
   - 原生支持 **Claude Code**、**Cursor**、**Antigravity**、**Codex CLI** 与 **Kimi CLI**（MCP 与规则接入），并内置后台零依赖会话采集器（`scripts/scan_sessions.py`），自动进行 `SHA256` 增量扫描与跟踪文档防漂移同步。
4. **服务商池与 Fallback 路由链**
   - 支持 OpenAI 兼容、DeepSeek、DashScope、Gemini、OpenRouter、Ollama 及自定义服务商，支持优先级自动降级、实时健康探测与用量成本账本。
5. **隐私与 Local-First 边界**
   - 凭据存于 macOS Keychain / 本地 `.env`，路径归一化为仓库相对坐标，对外端点支持按标签（`work` / `private`）自动过滤隔离。

---

## 部署模式与快速开始（Deployment & Quick Start）

xBrain 支持三种部署模式，客户端与服务端均基于同一套存储与 MCP 协议无缝协同：

### 方式一：Mac 本地一体化版（推荐，零 Docker）

适合个人单机使用，`xBrain.app` 内置 PostgreSQL 16 + `pgvector` 与 Python 服务端运行时：

1. 前往 [GitHub Releases](https://github.com/ttskym/xbrain/releases) 下载最新 `xBrain-*-macos-arm64.dmg`，拖入 `/Applications`。
2. 首次启动按引导向导配置 LLM / Embedding 模型，并一键接入本机 AI 工具（Claude Code / Cursor / Antigravity / Codex CLI / Kimi CLI）。
3. **升级方式**：应用内置 Sparkle 自动更新（菜单栏「设置 → 关于 → 检查更新」或自动后台提醒）；更新重启后内置服务端与数据库 Schema 迁移会自动完成。

### 方式二：远端服务端 Docker 部署

适合部署在 NAS / Linux 服务器 / 云主机上，供多台设备连接：

```bash
# 1) 配置环境变量
cp .env.example .env
# 编辑 .env：设置 POSTGRES_PASSWORD，并填入至少一个 LLM Provider Key

# 2) 拉取镜像并启动 PostgreSQL + xBrain Server（默认监听 127.0.0.1:8765）
docker compose up -d

# 3) 验证健康状态
curl -sf http://127.0.0.1:8765/health
```

> 所有数据库数据、`models.yaml` 与 `policy.yaml` 均持久化在 `./data` 目录中。
> 若使用宿主机 Ollama 提供 Embedding（如 `bge-m3`），请在 `.env` 中设置 `OLLAMA_BASE_URL=http://host.docker.internal:11434`。

### 方式三：远端服务端裸机部署（Mac mini / Linux）

适合在 Mac mini 或 Linux 宿主机直接以 Python `.venv` 运行（可搭配 `docker compose up -d postgres` 或本机 PostgreSQL）：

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

新开终端验证健康状态：

```bash
curl -sf http://127.0.0.1:8765/health
```

---

## 外接远端服务端方案说明与使用方法（External Server Guide）

当你希望多台 Mac、CLI 工具或云端 MCP 客户端共享同一个 7×24 小时在线的记忆中枢时，可将服务端部署在远端机器（方式二或方式三），并将 `xBrain.app` 切换为**外接已有服务端**模式。

### 1. 选择安全的连接方式

| 连接方案 | 适用场景 | 配置方式 |
| --- | --- | --- |
| **SSH 本地端口转发**（推荐） | 服务端无需暴露公网端口，最安全 | 设置 `XBRAIN_SSH_HOST=my-server` 后运行 `bash scripts/laptop_tunnel.sh`（默认将本地 `127.0.0.1:18765` 转发至远端 `127.0.0.1:8765`） |
| **局域网 / Tailscale / WireGuard** | 内网直连或私有组网 VPN | 在服务端 `.env` 中配置 `ADMIN_API_TOKEN`（非回环地址务必开启 Token 鉴权），客户端填入内网或组网地址 |
| **公网 HTTPS 反向代理 + OAuth 2.0（`/mcp-external`）** | 外部云端 AI 客户端通过 HTTPS 接入 | 在 Caddy / Nginx / Cloudflare Tunnel 后配置 TLS 与 `.env` 中的 `OAUTH_*`；对外端点会自动剥离本机路径并过滤 `EXTERNAL_EXCLUDE_TAGS`（默认 `work`） |

### 2. 在 `xBrain.app` 中接入外接服务端

1. 打开 `xBrain.app` → **设置（`⌘,`）→ 连接**。
2. 将**运行模式**切换为**外接已有服务端**。
3. 填入**服务端地址**（例如使用 `laptop_tunnel.sh` 时填 `http://127.0.0.1:18765`，或填入 Tailscale / HTTPS 地址）与 **Admin Bearer Token**（`ADMIN_API_TOKEN`，自动存入 macOS Keychain）。
4. 点击**测试连接**，确认服务端连通性与版本兼容状态正常。
5. 随后可直接在 **设置 → 模型** 中远程管理服务端的服务商池、Fallback 路由链与 Embedding 配置。

### 3. 将本机 AI 工具接入远端服务端

- **通过 `xBrain.app`（推荐）**：进入 **客户端接入（`⌘5`）**，预览 Unified Diff 后点击**一键全部配置 / 修复**，即可写入 Claude Code、Cursor、Antigravity、Codex CLI 与 Kimi CLI 配置（自动 `.bak` 备份）。
- **通过 CLI**：运行 [`scripts/bootstrap_client.sh`](scripts/bootstrap_client.sh) 一键注册 MCP 端点与 `scripts/scan_sessions.py` 后台采集器。

---

<a id="remote-server-upgrade"></a>
## 版本升级指南（Upgrading）

- **Mac 本地一体化版（`xBrain.app`）**：在「设置 → 关于 → 检查更新」或通过应用内 Sparkle 自动更新完成升级。
- **远端服务端 Docker 升级**：
  ```bash
  docker compose pull && docker compose up -d
  ```
- **远端服务端裸机升级（Mac mini / Linux）**：
  ```bash
  # 默认升级到最新 release tag（可通过 --ref <tag|branch> 指定版本）
  bash scripts/upgrade_server.sh

  # 若配置了进程守护，可传入服务名自动重启并校验 /health：
  XBRAIN_LAUNCHD_LABEL=com.example.xbrain-server bash scripts/upgrade_server.sh
  XBRAIN_SYSTEMD_SERVICE=xbrain-server bash scripts/upgrade_server.sh
  ```

---

## 运行测试与产品化护栏

```bash
# 后端单元测试
MEM0_DIR=/tmp/mem0 MEM0_TELEMETRY=false .venv/bin/pytest tests -q --ignore=tests/test_consolidation_integration.py

# 产品化隐私/模板护栏检查（必须为 0 violations）
python3 scripts/check_product_templates.py
```

---

## macOS 原生客户端（`xBrain.app`）

详见 [`apps/macos/README.zh-CN.md`](apps/macos/README.zh-CN.md)（[English](apps/macos/README.md)），包含 QuickBar 2.0（`⌥Space`）、Console 模块说明、本地构建打包与 Developer ID 公证方法。

---

## 开源协作、安全与协议

- 贡献指南：[`CONTRIBUTING.md`](CONTRIBUTING.md)
- 安全披露：[`SECURITY.md`](SECURITY.md)
- 开源协议：[`LICENSE`](LICENSE)（Apache-2.0）
