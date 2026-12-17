# xBrain for macOS (`xBrain.app`)

Native SwiftUI + AppKit client for **xBrain** (macOS 14.0+, Apple Silicon).

---

## 功能概览（Features）

- **QuickBar 2.0 (`⌥Space`)**：悬浮非抢焦点面板（`NSPanel`），支持实时四源混合检索（Truths / L0 / Memories / Docs）、`+` 快速记忆、`!` 工作现场捕获、`Tab` 模式循环与全键盘操作。
- **Console IA v2（6 大核心模块）**：
  - `⌘1` **Inbox（收件箱）**：Truth Guard 冲突审批与词级行内 Diff 对比。
  - `⌘2` **Working Context（工作现场）**：L0 跨会话接力、一键复制 Handoff Prompt、TTL 续期与结算归档。
  - `⌘3` **Truths（权威真值）**：命名空间浏览、编辑、版本历史与一键回滚。
  - `⌘4` **Memories & Docs（记忆与文档）**：时间轴浏览 + 带吸顶目录（Sticky TOC）与 Mermaid 渲染的长文档全文阅读器。
  - `⌘5` **Integrations（客户端接入）**：本地自动巡检 Claude Code / Cursor / Antigravity / Codex / 会话采集器，支持 Unified Diff 预览与 `.bak` 自动备份一键配置。
  - `⌘6` **Governance & Insights（治理与洞察）**：真值守卫灵敏度预设（Strict / Balanced / Relaxed / Custom）、规则沙盒、CognitiveOrchestrator 配额可观测性、模型路由成本分析与基础设施探针。
- **低功耗自适应后台轮询**：Console 可见时 60s 刷新，静默常驻菜单栏（`.accessory`）时 180s 刷新，系统休眠自动暂停。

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

默认情况下，`package_dmg.sh` 使用 ad-hoc 签名（`CODESIGN_IDENTITY="-"`）。如果从未配置 Developer ID 证书的 `.dmg` 安装到其他 Mac，首次打开前可在终端执行：

```bash
xattr -cr /Applications/xBrain.app
```

当你获得 Apple Developer ID Application 证书与 `notarytool` Keychain Profile 后，只需传入环境变量即可完成正式签名与 Apple 公证：

```bash
CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)" \
NOTARY_KEYCHAIN_PROFILE="xbrain-notary" \
bash apps/macos/scripts/package_dmg.sh
```
