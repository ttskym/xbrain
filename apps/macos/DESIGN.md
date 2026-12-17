# xBrain macOS UI Design Guardrails (`apps/macos`)

> Synthesized from Apple macOS Human Interface Guidelines, Mario Guzman's desktop layout discipline, and `macos-app-design` productivity craft.

## 1. Window Architecture & Activation Policy
- **Full-Height Sidebar & Unified Toolbar**: Main console windows use `[.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]` with `.toolbarStyle = .unified` and frame autosave (`xBrainConsoleWindow`).
- **Multi-Window Dock Coordination**: Never call `NSApp.setActivationPolicy(.accessory)` directly inside a single window's `windowWillClose`. Route all regular windows through `WindowCoordinator`.
- **Zero-Focus-Stealing QuickBar**: `QuickBar` uses `.nonactivatingPanel` + `orderFrontRegardless()` + `makeKey()` — **never** `NSApp.activate`.
- **Adaptive Settings**: `Settings` uses `NSToolbar` (`.preference` style) and top-anchored height resizing respecting `accessibilityDisplayShouldReduceMotion`.

## 2. Three-Tier Canvas & Material Boundary Iron Law
- **Translucent Materials** (`.regularMaterial` / `.ultraThinMaterial`): Strictly reserved for sidebars, toolbars, QuickBar shell, and transient popovers.
- **Solid High-Contrast Content Surfaces**: Markdown readers, diffs, rule tables, and cost ledgers **must** use `DesignTokens.Surface.canvas` (`.textBackgroundColor`) and `DesignTokens.Surface.control` (`.controlBackgroundColor`) with `1px` `DesignTokens.Surface.strokeSubtle` borders. Never stack translucent materials behind long-form text.
- **No `GroupBox` Nesting**: Prefer `SurfaceCard` and generous spacing (`DesignTokens.Spacing`) over legacy nested `GroupBox` frames.

## 3. Editorial Typography & Data Alignment
- Long-form readers (`EditorialMarkdownView`) constrain line measure to `720pt` (`DesignTokens.Editorial.readerMaxWidth`) with `14.5pt` body text and `6.5pt` line spacing.
- All truth keys, file paths, diff lines, token counts, and currency values **must** use monospaced fonts or `.monospacedDigit()`.

## 4. Code Quality, i18n & Privacy
- **View Complexity Cap**: Keep new/refactored SwiftUI `View` files under **350 lines**; keep pure parsing/diff/networking logic in `XBrainKit` with unit tests in `XBrainKitTestsRunner`.
- **100% Bilingual (`L10n`)**: Zero hardcoded user-facing English or Chinese literals in `XBrainApp`. Every key must exist in both `zhHans` and `en` and pass `testLocalizationCompleteness`.
- **Commercial Privacy**: Never embed personal usernames, local absolute paths, private LAN IPs, or private domains in source code, fixtures, or defaults.
