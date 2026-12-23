# xBrain for macOS (`xBrain.app`)

> English | [简体中文](README.zh-CN.md)

Native SwiftUI + AppKit client for **xBrain** (macOS 14.0+, Apple Silicon).

---

## Features

- **Dual Runtime Modes**:
  - **Mac Local All-in-One**: Bundles PostgreSQL 16 + `pgvector` and the Python `xbrain-server` runtime inside `xBrain.app` (zero Docker required).
  - **Connect External Server**: Connect to a remote Docker or bare-metal `xbrain-server` over SSH tunnel, Tailscale/WireGuard, or HTTPS, with remote model configuration and server compatibility checks.
- **QuickBar 2.0 (`⌥Space`)**: Non-activating floating `NSPanel` for instant 4-source hybrid search (Truths / L0 / Memories / Docs), `+` quick note capture, `!` L0 context capture, `Tab` mode cycling, and full keyboard navigation.
- **Console Workspace**:
  - **Knowledge Tree & Truths (`⌘1` / `⌘3`)**: Namespace explorer, inline editing, version history, and one-click rollback.
  - **Inbox**: Truth Guard conflict review with word-level inline diffs and background Memory Merge proposals.
  - **Active Sessions (`⌘2`)**: L0 working context handoff, one-click Handoff Prompt copy, TTL extension, and settlement.
  - **Cases & Patterns / Docs (`⌘4`)**: Memory timeline + lossless Markdown reader with sticky TOC and Mermaid rendering.
  - **Integrations (`⌘5`)**: Auto-detects Claude Code, Cursor, Antigravity, Codex CLI, and the local session scanner with unified diff previews and `.bak` backups.
  - **Governance & Insights (`⌘6`)**: Truth Guard presets, policy sandbox, `CognitiveOrchestrator` quota observability, model route cost ledger, and live health probes.
- **Settings & OTA Updates (`⌘,`)**: Provider pool & fallback chain editor, Sparkle 2 automatic updates (Alpha / Stable channel), diagnostics export, and remote server upgrade guidance.

---

## Build, Test & Package

```bash
# Run XBrainKit unit tests
swift run --disable-sandbox --package-path apps/macos XBrainKitTestsRunner

# Build Release app and install to /Applications/xBrain.app
bash apps/macos/scripts/build_app.sh --install

# Package .dmg installer (output in apps/macos/dist/)
bash apps/macos/scripts/package_dmg.sh
```

### Developer ID Signing & Notarization

By default, `package_dmg.sh` uses ad-hoc signing (`CODESIGN_IDENTITY="-"`). When installing an ad-hoc build on another Mac, clear the quarantine attribute if Gatekeeper blocks it:

```bash
xattr -cr /Applications/xBrain.app
```

When you have an Apple Developer ID Application certificate and a `notarytool` Keychain profile, pass them via environment variables for full signing and notarization:

```bash
CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)" \
NOTARY_KEYCHAIN_PROFILE="xbrain-notary" \
bash apps/macos/scripts/package_dmg.sh
```
