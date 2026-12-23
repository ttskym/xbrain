# xBrain for macOS（`xBrain.app`）

> [English](README.md) | 简体中文

**xBrain** 的原生 SwiftUI + AppKit 客户端（支持 macOS 14.0+，Apple Silicon）。

---

## 功能概览（Features）

- **双运行模式**：
  - **Mac 本地一体化（推荐，零 Docker）**：应用内直接打包 PostgreSQL 16 + `pgvector` 与 Python `xbrain-server` 运行时，开箱即用。
  - **外接已有服务端**：通过 SSH 隧道、Tailscale/WireGuard 或 HTTPS 连接远端 Docker / 裸机服务端，支持在客户端内直接配置远端模型路由与升级提醒引导。
- **QuickBar 2.0 (`⌥Space`)**：悬浮非抢焦点面板（`NSPanel`），支持实时四源混合检索（Truths / L0 / Memories / Docs）、`+` 快速记忆、`!` 工作现场捕获、`Tab` 模式循环与全键盘操作。
- **控制台核心模块**：
  - **知识树与权威真值（`⌘1` / `⌘3`）**：命名空间浏览、编辑、版本历史与一键回滚。
  - **收件箱（Inbox）**：Truth Guard 真值冲突词级行内 Diff 审批，以及后台记忆合并（Memory Merges）提案处理。
  - **活跃会话（`⌘2`）**：L0 跨会话接力、一键复制 Handoff Prompt、TTL 续期与结算归档。
  - **经验规律与文档（`⌘4`）**：时间轴浏览 + 带吸顶目录（Sticky TOC）与 Mermaid 渲染的长文档全文阅读器。
  - **客户端接入（`⌘5`）**：本地自动巡检 Claude Code / Cursor / Antigravity / Codex CLI / 会话采集器，支持 Unified Diff 预览与 `.bak` 自动备份一键配置。
  - **治理与洞察（`⌘6`）**：真值守卫灵敏度预设、规则沙盒、`CognitiveOrchestrator` 配额可观测性、模型路由成本账本与基础设施探针。
- **设置与自动更新（`⌘,`）**：服务商池与 Fallback 路由链管理、Sparkle 2 自动更新（Alpha / Stable 通道）、脱敏诊断包导出与远端服务端升级引导。

---

## 构建、测试与打包（Build, Test & Package）

```bash
# 运行 XBrainKit 单元测试
swift run --disable-sandbox --package-path apps/macos XBrainKitTestsRunner

# 构建 Release App 并安装到 /Applications/xBrain.app
bash apps/macos/scripts/build_app.sh --install

# 打包为 .dmg 镜像（输出至 apps/macos/dist/）
bash apps/macos/scripts/package_dmg.sh
```

### 开发者证书签名与公证（Developer ID & Notarization）

默认情况下，`package_dmg.sh` 使用 ad-hoc 签名（`CODESIGN_IDENTITY="-"`）。如果将未配置 Developer ID 证书的 `.dmg` 安装到其他 Mac，首次打开前可在终端执行：

```bash
xattr -cr /Applications/xBrain.app
```

当你获得 Apple Developer ID Application 证书与 `notarytool` Keychain Profile 后，只需传入环境变量即可完成正式签名与 Apple 公证：

```bash
CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)" \
NOTARY_KEYCHAIN_PROFILE="xbrain-notary" \
bash apps/macos/scripts/package_dmg.sh
```
