---
name: xbrain-macos-ui
description: Use when building, refactoring, or reviewing any SwiftUI or AppKit code in apps/macos/ to enforce xBrain's DesignSystem, window lifecycle, typography, i18n, and privacy guardrails.
---

# xBrain macOS UI Engineering Skill

Before editing any file under `apps/macos/`, read `apps/macos/DESIGN.md` and follow every rule:

1. **Reuse `DesignSystem`**: Use `DesignTokens`, `SurfaceCard`, `StatusPill`, `NamespaceTagChip`, `EmptyStateView`, `InlineFeedbackBanner`, `KeyCapView`, `UnifiedDiffView`, `MermaidDiagramView`, and `EditorialMarkdownView` instead of hand-rolling raw `GroupBox` cards or custom spacing.
2. **Material Boundary**: Keep `.regularMaterial`/`.ultraThinMaterial` on sidebars/toolbars/QuickBar shells only; use solid `DesignTokens.Surface.canvas` / `.control` for all text, diffs, and tables.
3. **100% `L10n` Coverage**: Add every new UI string to `XBrainKit/Localization.swift` in both `zh` and `en`, and verify with `XBrainKitTestsRunner`.
4. **350-Line View Cap**: Keep SwiftUI `View` files `< 350` lines; place pure logic/parsers/models in `XBrainKit` with deterministic tests in `XBrainKitTestsRunner`.
5. **Verification Gate**: Always run `XBrainKitTestsRunner` and `apps/macos/scripts/build_app.sh` before reporting completion.
