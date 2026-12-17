import AppKit
import SwiftUI
import XBrainKit

public struct QuickBarView: View {
    @Bindable var state: AppState
    @Bindable var viewModel: QuickBarViewModel
    let onDismiss: () -> Void
    let onHeightChange: (CGFloat) -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @FocusState private var isInputFocused: Bool

    public init(
        state: AppState,
        viewModel: QuickBarViewModel,
        onDismiss: @escaping () -> Void,
        onHeightChange: @escaping (CGFloat) -> Void
    ) {
        self.state = state
        self.viewModel = viewModel
        self.onDismiss = onDismiss
        self.onHeightChange = onHeightChange
    }

    private var modeSymbol: String {
        switch viewModel.effectiveMode {
        case .search: return "magnifyingglass"
        case .quickNote: return "square.and.pencil"
        case .workingContext: return "bolt.horizontal.circle.fill"
        case .backlog: return "bookmark.fill"
        }
    }

    private var modeColor: Color {
        switch viewModel.effectiveMode {
        case .search: return .accentColor
        case .quickNote: return .orange
        case .workingContext: return .teal
        case .backlog: return .indigo
        }
    }

    private var modeLabel: String {
        switch viewModel.effectiveMode {
        case .search: return state.t("quickbar.mode.search")
        case .quickNote: return state.t("quickbar.mode.note")
        case .workingContext: return state.t("quickbar.mode.context")
        case .backlog: return state.t("quickbar.mode.backlog")
        }
    }

    private var placeholderText: String {
        switch viewModel.effectiveMode {
        case .search: return state.t("quickbar.search_placeholder")
        case .quickNote: return state.t("quickbar.note_placeholder")
        case .workingContext: return state.t("quickbar.context_placeholder")
        case .backlog: return state.t("quickbar.backlog_placeholder")
        }
    }

    public var body: some View {
        VStack(spacing: 0) {
            searchHeader

            if viewModel.isExpandedPanel {
                Divider()
                    .overlay(DesignTokens.Surface.strokeSubtle)

                if let msg = viewModel.bannerMessage {
                    InlineFeedbackBanner(
                        message: msg,
                        kind: viewModel.bannerIsError ? .error : .success,
                        onDismiss: { viewModel.bannerMessage = nil }
                    )
                    .padding(.horizontal, DesignTokens.Spacing.sm)
                    .padding(.vertical, DesignTokens.Spacing.xxs)
                }

                switch viewModel.parsedIntent {
                case .search(let query):
                    scopeFilterStrip
                    Divider()
                        .overlay(DesignTokens.Surface.strokeSubtle)
                    searchResultsBody(query: query)
                case .quickNote(let content, let tags):
                    composerBody(content: content, scopeKey: nil, tags: tags, isContext: false)
                case .workingContext(let content, let scopeKey, let tags):
                    composerBody(content: content, scopeKey: scopeKey, tags: tags, isContext: true)
                case .backlog(let title, let entityPath, let tags):
                    composerBody(content: title, scopeKey: entityPath, tags: tags, isContext: true)
                }

                Divider()
                    .overlay(DesignTokens.Surface.strokeSubtle)
                footerBar
            }
        }
        .frame(width: QuickBarLayoutMetrics.width)
        .frame(maxHeight: .infinity, alignment: .top)
        .background {
            if reduceTransparency {
                DesignTokens.Surface.control
            } else {
                VisualEffectBackground(material: .popover, blendingMode: .behindWindow, state: .active)
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.lg, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.lg, style: .continuous)
                .stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1)
        )
        .onAppear {
            isInputFocused = true
            onHeightChange(viewModel.desiredPanelHeight)
        }
        .onChange(of: state.quickBarActivationID) { _, _ in
            isInputFocused = true
            onHeightChange(viewModel.desiredPanelHeight)
        }
        .onChange(of: viewModel.inputText) { _, newValue in
            viewModel.onInputChanged(newValue)
            onHeightChange(viewModel.desiredPanelHeight)
        }
        .onChange(of: viewModel.desiredPanelHeight) { _, newHeight in
            onHeightChange(newHeight)
        }
    }

    private var searchHeader: some View {
        HStack(spacing: DesignTokens.Spacing.sm) {
            Image(systemName: modeSymbol)
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(modeColor)
                .frame(width: 20)

            if viewModel.effectiveMode == .search && viewModel.searchScope != .all {
                Button {
                    viewModel.selectScope(.all)
                } label: {
                    HStack(spacing: 3) {
                        Text(state.t(viewModel.searchScope.l10nKey))
                        Image(systemName: "xmark")
                            .font(.system(size: 8, weight: .bold))
                    }
                    .font(.caption.weight(.semibold))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Color.accentColor.opacity(0.16))
                    .foregroundStyle(Color.accentColor)
                    .clipShape(Capsule())
                }
                .buttonStyle(.plain)
            }

            TextField(placeholderText, text: $viewModel.inputText)
                .textFieldStyle(.plain)
                .font(.system(size: 16))
                .focused($isInputFocused)

            if viewModel.isLoading {
                ProgressView().controlSize(.small)
            }

            Button {
                viewModel.cycleMode()
            } label: {
                HStack(spacing: 5) {
                    Text(modeLabel)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(modeColor)
                    KeyCapView("Tab")
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(modeColor.opacity(0.12))
                .clipShape(Capsule())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(state.t("a11y.quickbar.mode_button"))
            .accessibilityHint(state.t("a11y.quickbar.mode_hint"))
        }
        .padding(.horizontal, DesignTokens.Spacing.md)
        .frame(height: QuickBarLayoutMetrics.idleBarHeight)
    }

    private var scopeFilterStrip: some View {
        let suggested = viewModel.suggestedScopes
        let orderedScopes: [UnifiedSearchScope] = suggested.isEmpty
            ? UnifiedSearchScope.allCases
            : suggested + UnifiedSearchScope.allCases.filter { !suggested.contains($0) }
        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 4) {
                ForEach(orderedScopes) { scope in
                    let isSuggested = suggested.contains(scope)
                    let isSelected = viewModel.searchScope == scope
                    Button {
                        viewModel.selectScope(scope, clearMatchedPrefix: isSuggested)
                    } label: {
                        Text(isSuggested ? "\(state.t(scope.l10nKey))：" : state.t(scope.l10nKey))
                            .font(.caption2.weight((isSuggested || isSelected) ? .semibold : .medium))
                            .padding(.horizontal, 9)
                            .padding(.vertical, 4)
                            .background((isSuggested || isSelected) ? Color.accentColor.opacity(0.16) : Color.primary.opacity(0.05))
                            .foregroundStyle((isSuggested || isSelected) ? Color.accentColor : .secondary)
                            .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, DesignTokens.Spacing.md)
        }
        .frame(height: QuickBarLayoutMetrics.scopeStripHeight)
    }

    private func searchResultsBody(query: String) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                    if viewModel.results.isEmpty && !viewModel.isLoading {
                        Text(query.isEmpty ? state.t("quickbar.empty") : state.t("quickbar.no_results"))
                            .font(.callout)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .center)
                            .padding(.vertical, 36)
                    }

                    ForEach(Array(viewModel.results.enumerated()), id: \.element.id) { idx, item in
                        QuickBarResultRow(
                            state: state,
                            item: item,
                            query: query,
                            isSelected: idx == viewModel.selectedIndex,
                            isExpanded: viewModel.expandedItemID == item.id,
                            isCopied: viewModel.copiedItemID == item.id,
                            onSelect: { viewModel.selectItem(at: idx) },
                            onToggleExpand: {
                                viewModel.selectItem(at: idx)
                                viewModel.togglePreviewForSelected()
                            },
                            onCopy: {
                                viewModel.copyItem(item, dismissAfter: false, onDismiss: onDismiss)
                            }
                        )
                        .id(item.id)
                    }
                }
                .padding(DesignTokens.Spacing.sm)
            }
            .onChange(of: viewModel.selectedIndex) { _, newIdx in
                guard viewModel.results.indices.contains(newIdx) else { return }
                let targetID = viewModel.results[newIdx].id
                if reduceMotion {
                    proxy.scrollTo(targetID, anchor: .center)
                } else {
                    withAnimation(.snappy(duration: 0.18)) {
                        proxy.scrollTo(targetID, anchor: .center)
                    }
                }
            }
        }
        .frame(maxHeight: .infinity)
    }

    private func composerBody(content: String, scopeKey: String?, tags: [String], isContext: Bool) -> some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
            if let scopeKey {
                HStack(spacing: DesignTokens.Spacing.xs) {
                    StatusPill(text: state.t("quickbar.mode.context"), color: .teal)
                    Text(scopeKey)
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                    Spacer()
                }
            }

            ScrollView {
                if content.isEmpty {
                    Text(isContext ? state.t("quickbar.context_placeholder") : state.t("quickbar.note_placeholder"))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    EditorialMarkdownView(markdown: content, constrainWidth: false, lang: state.language)
                }
            }
            .padding(DesignTokens.Spacing.sm)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(DesignTokens.Surface.canvas)
            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                    .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
            )

            if !tags.isEmpty {
                HStack(spacing: 6) {
                    ForEach(tags, id: \.self) { tag in
                        NamespaceTagChip(text: "#\(tag)", tint: modeColor)
                    }
                }
            }
        }
        .padding(DesignTokens.Spacing.sm)
        .frame(maxHeight: .infinity)
    }

    private var footerBar: some View {
        HStack(spacing: DesignTokens.Spacing.md) {
            if viewModel.effectiveMode == .search {
                footerHint("↑↓", state.t("quickbar.footer.navigate"))
                footerHint("Space/→", state.t("quickbar.footer.preview"))
                footerHint("↩", state.t("quickbar.footer.copy"))
                footerHint("⌘↩", state.t("quickbar.footer.open_console"))
            } else {
                footerHint("↩", state.t("common.save"))
                footerHint("Tab", state.t("quickbar.footer.cycle_mode"))
            }
            Spacer()
            footerHint("Esc", state.t("common.cancel"))
        }
        .padding(.horizontal, DesignTokens.Spacing.md)
        .frame(height: QuickBarLayoutMetrics.footerHeight)
        .background {
            if reduceTransparency {
                DesignTokens.Surface.canvas
            } else {
                Rectangle().fill(.ultraThinMaterial)
            }
        }
    }

    private func footerHint(_ keys: String, _ label: String) -> some View {
        HStack(spacing: 4) {
            KeyCapView(keys)
            Text(label)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
    }
}
