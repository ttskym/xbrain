import SwiftUI
import XBrainKit

struct UnifiedTopSearchBar: View {
    @Bindable var state: AppState
    let isCompactWindow: Bool
    @Binding var isDropdownOpen: Bool

    @FocusState private var isFocused: Bool

    var body: some View {
        HStack(spacing: 6) {
            scopeMenu

            TextField(state.t("search.placeholder.unified"), text: $state.unifiedSearchText)
                .textFieldStyle(.plain)
                .font(.caption)
                .focused($isFocused)
                .onChange(of: state.searchFocusTrigger) { _, _ in
                    isFocused = true
                    if state.parsedUnifiedSearch.scope == .all && !state.parsedUnifiedSearch.keyword.isEmpty {
                        isDropdownOpen = true
                    }
                }
                .onChange(of: state.unifiedSearchText) { _, newValue in
                    if let match = UnifiedSearchParser.detectPrefixCommit(newValue) {
                        state.activateSearchScope(match.scope)
                        state.unifiedSearchText = match.remainder
                        isDropdownOpen = false
                        return
                    }
                    let q = state.parsedUnifiedSearch
                    isDropdownOpen = (q.scope == .all && !q.keyword.isEmpty)
                }
                .onSubmit {
                    let q = state.parsedUnifiedSearch
                    if q.scope == .all && !q.keyword.isEmpty {
                        isDropdownOpen = true
                    }
                }
                .onExitCommand {
                    isDropdownOpen = false
                    isFocused = false
                }

            if !state.unifiedSearchText.isEmpty || state.unifiedSearchScope != .all {
                Button {
                    state.unifiedSearchText = ""
                    state.unifiedSearchScope = .all
                    isDropdownOpen = false
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
                .help(state.t("search.clear"))
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .frame(width: isCompactWindow ? 190 : 300)
        .background(DesignTokens.Surface.canvas.opacity(0.9))
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .stroke(isFocused ? Color.accentColor.opacity(0.6) : DesignTokens.Surface.strokeSubtle, lineWidth: 1)
        )
    }

    private var scopeMenu: some View {
        Menu {
            ForEach(UnifiedSearchScope.allCases) { scope in
                Button {
                    state.activateSearchScope(scope)
                    if scope != .all {
                        isDropdownOpen = false
                    }
                } label: {
                    HStack {
                        Text(state.t(scope.l10nKey))
                        if state.unifiedSearchScope == scope {
                            Image(systemName: "checkmark")
                        }
                    }
                }
            }
        } label: {
            if state.unifiedSearchScope == .all {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                HStack(spacing: 3) {
                    Text(state.t(state.unifiedSearchScope.l10nKey))
                        .font(.caption2.weight(.semibold))
                    Image(systemName: "chevron.down")
                        .font(.system(size: 8, weight: .semibold))
                }
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .background(Color.accentColor.opacity(0.16))
                .foregroundStyle(Color.accentColor)
                .clipShape(Capsule())
            }
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
    }
}

struct UnifiedSearchResultsDropdown: View {
    @Bindable var state: AppState
    let keyword: String
    let onDismiss: () -> Void

    @State private var results: [QuickBarResultItem] = []
    @State private var isLoading: Bool = false
    @State private var errorMessage: String?
    @State private var searchTask: Task<Void, Never>?

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: DesignTokens.Radius.lg, style: .continuous)
        VStack(alignment: .leading, spacing: 0) {
            scopeShortcutBar
            Divider()
            resultsBody
        }
        .frame(width: 460)
        .background(.regularMaterial)
        .clipShape(shape)
        .overlay(shape.stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1))
        .shadow(color: Color.black.opacity(0.2), radius: 18, y: 8)
        .padding(.top, 6)
        .task(id: keyword) {
            await performSearch(keyword)
        }
    }

    @ViewBuilder
    private var resultsBody: some View {
        if isLoading && results.isEmpty {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text(state.t("common.loading"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            .padding(DesignTokens.Spacing.md)
        } else if let errorMessage, results.isEmpty {
            Label(errorMessage, systemImage: "exclamationmark.triangle")
                .font(.caption)
                .foregroundStyle(.orange)
                .padding(DesignTokens.Spacing.md)
        } else if results.isEmpty {
            Text(state.t("search.dropdown.empty"))
                .font(.caption)
                .foregroundStyle(.secondary)
                .padding(DesignTokens.Spacing.md)
        } else {
            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(results) { item in
                        Button {
                            onDismiss()
                            state.openDeepLink(item.deepLink)
                        } label: {
                            HStack(spacing: DesignTokens.Spacing.sm) {
                                Image(systemName: sourceSymbol(item.source))
                                    .font(.caption)
                                    .foregroundStyle(Color.accentColor)
                                    .frame(width: 18)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(item.title)
                                        .font(.subheadline.weight(.medium))
                                        .foregroundStyle(.primary)
                                        .lineLimit(1)
                                    let sub = item.subtitle ?? item.snippet
                                    if !sub.isEmpty {
                                        Text(sub)
                                            .font(.caption.monospaced())
                                            .foregroundStyle(.secondary)
                                            .lineLimit(1)
                                    }
                                }
                                Spacer()
                                StatusPill(text: sourceLabel(item.source), color: .secondary)
                            }
                            .padding(.horizontal, DesignTokens.Spacing.sm)
                            .padding(.vertical, 7)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(DesignTokens.Spacing.xs)
            }
            .frame(maxHeight: 340)
        }
    }

    private var scopeShortcutBar: some View {
        let suggested = UnifiedSearchParser.suggestScopes(for: keyword)
        let baseScopes: [UnifiedSearchScope] = [.documents, .truths, .memories, .workingContext]
        let orderedScopes = suggested.isEmpty
            ? baseScopes
            : suggested + baseScopes.filter { !suggested.contains($0) }
        return HStack(spacing: 6) {
            ForEach(orderedScopes) { scope in
                let isSuggested = suggested.contains(scope)
                Button {
                    state.activateSearchScope(scope)
                    if isSuggested {
                        state.unifiedSearchText = ""
                    }
                    onDismiss()
                } label: {
                    Text(String(format: state.t("search.dropdown.filter_in"), state.t(scope.l10nKey)))
                        .font(.caption2.weight(isSuggested ? .semibold : .regular))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(isSuggested ? Color.accentColor.opacity(0.16) : DesignTokens.Surface.control)
                        .foregroundStyle(isSuggested ? Color.accentColor : .secondary)
                        .clipShape(Capsule())
                }
                .buttonStyle(.plain)
            }
            Spacer()
        }
        .padding(.horizontal, DesignTokens.Spacing.sm)
        .padding(.vertical, DesignTokens.Spacing.xs)
    }

    private func performSearch(_ query: String) async {
        searchTask?.cancel()
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            results = []
            return
        }
        searchTask = Task {
            try? await Task.sleep(for: .milliseconds(200))
            guard !Task.isCancelled else { return }
            isLoading = true
            errorMessage = nil
            defer { isLoading = false }
            async let semanticTask = state.apiClient.search(query: trimmed, topK: 10)
            async let truthsTask: [TruthFact] = (try? await state.apiClient.listTruths(query: trimmed)) ?? []
            async let docsTask: [DocumentSummary] = (try? await state.apiClient.listDocuments(query: trimmed)) ?? []

            var semanticItems: [QuickBarResultItem] = []
            var semanticError: Error?
            do {
                let res = try await semanticTask
                semanticItems = QuickBarResultBuilder.build(from: res)
            } catch {
                semanticError = error
            }
            let extraTruths = Array((await truthsTask).prefix(6))
            let extraDocs = Array((await docsTask).prefix(6))
            guard !Task.isCancelled else { return }

            let merged = QuickBarResultBuilder.merge(semantic: semanticItems, extraTruths: extraTruths, extraDocs: extraDocs)
            results = merged
            if merged.isEmpty, let semanticError {
                errorMessage = semanticError.localizedDescription
            }
        }
    }

    private func sourceSymbol(_ source: QuickBarResultSource) -> String {
        switch source {
        case .document: return "doc.richtext"
        case .truth: return "checkmark.seal"
        case .memory: return "brain"
        case .shortTerm: return "bolt.horizontal.circle"
        }
    }

    private func sourceLabel(_ source: QuickBarResultSource) -> String {
        switch source {
        case .document: return state.t("search.scope.documents")
        case .truth: return state.t("search.scope.truths")
        case .memory: return state.t("search.scope.memories")
        case .shortTerm: return state.t("search.scope.working_context")
        }
    }
}
