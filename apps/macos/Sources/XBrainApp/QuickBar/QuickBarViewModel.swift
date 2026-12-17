import AppKit
import Foundation
import Observation
import XBrainKit

@MainActor
@Observable
public final class QuickBarViewModel {
    public let state: AppState

    public var inputText: String = ""
    public var mode: QuickBarMode = .search
    public var searchScope: UnifiedSearchScope = .all
    public var isLoading: Bool = false
    public var results: [QuickBarResultItem] = []
    public var selectedIndex: Int = 0
    public var isNavigatingResults: Bool = false
    public var expandedItemID: String?
    public var copiedItemID: String?
    public var bannerMessage: String?
    public var bannerIsError: Bool = false

    private var searchTask: Task<Void, Never>?

    public init(state: AppState) {
        self.state = state
    }

    public var parsedIntent: QuickInputIntent {
        QuickInputParser.parse(inputText, mode: mode)
    }

    public var effectiveMode: QuickBarMode {
        switch parsedIntent {
        case .search: return .search
        case .quickNote: return .quickNote
        case .workingContext: return .workingContext
        case .backlog: return .backlog
        }
    }

    public var selectedItem: QuickBarResultItem? {
        guard !results.isEmpty, results.indices.contains(selectedIndex) else { return nil }
        return results[selectedIndex]
    }

    public var suggestedScopes: [UnifiedSearchScope] {
        guard effectiveMode == .search, searchScope == .all else { return [] }
        return UnifiedSearchParser.suggestScopes(for: inputText)
    }

    public var isExpandedPanel: Bool {
        let trimmed = inputText.trimmingCharacters(in: .whitespacesAndNewlines)
        return effectiveMode != .search || searchScope != .all || !trimmed.isEmpty || !results.isEmpty || bannerMessage != nil
    }

    public var desiredPanelHeight: CGFloat {
        QuickBarLayoutMetrics.desiredHeight(
            mode: effectiveMode,
            query: inputText,
            resultCount: results.count,
            hasExpandedPreview: expandedItemID != nil,
            hasBanner: bannerMessage != nil,
            hasActiveScope: searchScope != .all || !suggestedScopes.isEmpty
        )
    }

    public func onInputChanged(_ newValue: String) {
        bannerMessage = nil
        bannerIsError = false
        expandedItemID = nil
        copiedItemID = nil
        isNavigatingResults = false
        if effectiveMode == .search, let match = UnifiedSearchParser.detectPrefixCommit(newValue) {
            searchScope = match.scope
            inputText = match.remainder
            scheduleSearchIfNeeded(match.remainder)
            return
        }
        scheduleSearchIfNeeded(newValue)
    }

    public func selectScope(_ scope: UnifiedSearchScope, clearMatchedPrefix: Bool = false) {
        searchScope = scope
        if clearMatchedPrefix && UnifiedSearchParser.suggestScopes(for: inputText).contains(scope) {
            inputText = ""
        }
        scheduleSearchIfNeeded(inputText)
    }

    public func cycleMode() {
        let nextMode = effectiveMode.next
        let stripped = QuickInputParser.stripModePrefix(inputText)
        mode = nextMode
        if stripped != inputText {
            inputText = stripped
        }
        bannerMessage = nil
        bannerIsError = false
        expandedItemID = nil
        isNavigatingResults = false
        if nextMode == .search {
            scheduleSearchIfNeeded(inputText)
        } else {
            searchTask?.cancel()
            results = []
            selectedIndex = 0
        }
    }

    public func moveSelection(delta: Int) {
        guard !results.isEmpty else { return }
        isNavigatingResults = true
        let next = max(0, min(results.count - 1, selectedIndex + delta))
        selectedIndex = next
    }

    public func selectItem(at index: Int) {
        guard results.indices.contains(index) else { return }
        selectedIndex = index
        isNavigatingResults = true
    }

    public func togglePreviewForSelected() {
        guard let item = selectedItem else { return }
        expandedItemID = (expandedItemID == item.id) ? nil : item.id
    }

    public func copyItem(_ item: QuickBarResultItem, dismissAfter: Bool, onDismiss: @escaping () -> Void) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(item.copyPayload, forType: .string)
        copiedItemID = item.id
        if dismissAfter {
            Task { @MainActor in
                try? await Task.sleep(for: .milliseconds(160))
                onDismiss()
            }
        }
    }

    public func handleKeyAction(_ action: QuickBarKeyAction, onDismiss: @escaping () -> Void) {
        switch action {
        case .none:
            break
        case .dismiss:
            onDismiss()
        case .cycleMode:
            cycleMode()
        case .moveUp:
            moveSelection(delta: -1)
        case .moveDown:
            moveSelection(delta: 1)
        case .togglePreview:
            togglePreviewForSelected()
        case .submitReturn:
            handleReturn(onDismiss: onDismiss)
        case .openInConsole:
            handleCommandReturn(onDismiss: onDismiss)
        }
    }

    public func handleReturn(onDismiss: @escaping () -> Void) {
        switch parsedIntent {
        case .search:
            if let item = selectedItem {
                copyItem(item, dismissAfter: true, onDismiss: onDismiss)
            }
        case .quickNote(let content, let tags):
            submitQuickNote(content: content, tags: tags)
        case .workingContext(let content, let scopeKey, let tags):
            submitWorkingContext(content: content, scopeKey: scopeKey, tags: tags)
        case .backlog(let title, let entityPath, _):
            submitBacklog(title: title, entityPath: entityPath)
        }
    }

    public func handleCommandReturn(onDismiss: @escaping () -> Void) {
        switch parsedIntent {
        case .search:
            guard let item = selectedItem else { return }
            onDismiss()
            state.openDeepLink(item.deepLink)
        case .quickNote(let content, let tags):
            submitQuickNote(content: content, tags: tags)
        case .workingContext(let content, let scopeKey, let tags):
            submitWorkingContext(content: content, scopeKey: scopeKey, tags: tags)
        case .backlog(let title, let entityPath, _):
            submitBacklog(title: title, entityPath: entityPath)
        }
    }

    private func scheduleSearchIfNeeded(_ text: String) {
        searchTask?.cancel()
        guard case let .search(query) = QuickInputParser.parse(text, mode: mode) else {
            return
        }
        guard !query.isEmpty else {
            results = []
            selectedIndex = 0
            isLoading = false
            return
        }
        searchTask = Task {
            try? await Task.sleep(for: .milliseconds(200))
            guard !Task.isCancelled else { return }
            isLoading = true
            defer { isLoading = false }
            let scope = searchScope
            let parsedScope = QuickBarScopeParser.extractScopePrefix(query)
            let effectiveQuery = parsedScope.query
            let effectiveEntityScope = parsedScope.scope
            let needTruths = (scope == .all || scope == .truths)
            let needDocs = (scope == .all || scope == .documents) && effectiveEntityScope == nil
            async let semanticTask = state.apiClient.search(
                query: effectiveQuery,
                topK: 10,
                channels: scope.apiChannels,
                scope: effectiveEntityScope
            )
            async let truthsTask: [TruthFact] = needTruths ? ((try? await state.apiClient.listTruths(query: effectiveQuery, scope: effectiveEntityScope)) ?? []) : []
            async let docsTask: [DocumentSummary] = needDocs ? ((try? await state.apiClient.listDocuments(query: effectiveQuery)) ?? []) : []

            var semanticItems: [QuickBarResultItem] = []
            var semanticError: Error?
            do {
                let res = try await semanticTask
                semanticItems = Self.filterResults(QuickBarResultBuilder.build(from: res), scope: scope)
            } catch {
                semanticError = error
            }
            let extraTruths = Array((await truthsTask).prefix(6))
            let extraDocs = Array((await docsTask).prefix(6))
            guard !Task.isCancelled else { return }

            let merged = QuickBarResultBuilder.merge(semantic: semanticItems, extraTruths: extraTruths, extraDocs: extraDocs)
            results = merged
            selectedIndex = 0
            if merged.isEmpty, let semanticError {
                bannerMessage = semanticError.localizedDescription
                bannerIsError = true
            }
        }
    }

    private static func filterResults(_ items: [QuickBarResultItem], scope: UnifiedSearchScope) -> [QuickBarResultItem] {
        switch scope {
        case .all: return items
        case .documents: return items.filter { $0.source == .document }
        case .truths: return items.filter { $0.source == .truth }
        case .memories: return items.filter { $0.source == .memory }
        case .workingContext: return items.filter { $0.source == .shortTerm }
        }
    }

    private func submitQuickNote(content: String, tags: [String]) {
        guard !content.isEmpty, !isLoading else { return }
        isLoading = true
        Task {
            defer { isLoading = false }
            do {
                try await state.apiClient.createMemory(
                    MemoryCreatePayload(content: content, tags: tags, visibility: "private", source: "quickbar")
                )
                inputText = ""
                mode = .search
                bannerIsError = false
                bannerMessage = state.t("quickbar.saved")
            } catch {
                bannerIsError = true
                bannerMessage = error.localizedDescription
            }
        }
    }

    private func submitWorkingContext(content: String, scopeKey: String, tags: [String]) {
        guard !content.isEmpty, !isLoading else { return }
        isLoading = true
        Task {
            defer { isLoading = false }
            do {
                let existingList = try await state.apiClient.listShortTermMemories(
                    scopeKey: scopeKey,
                    status: "active",
                    includeInactive: false,
                    limit: 5
                )
                let existing = existingList.first(where: { $0.scopeKey == scopeKey })
                let mergedSummary: String
                let title: String
                let anchors: [String]
                let nextActions: [String]
                let mergedTags: [String]

                if let existing {
                    let prefix = existing.summary.trimmingCharacters(in: .whitespacesAndNewlines)
                    mergedSummary = prefix.isEmpty ? "• \(content)" : "\(prefix)\n• \(content)"
                    title = existing.title
                    anchors = existing.anchors
                    nextActions = existing.nextActions
                    mergedTags = Array(Set(existing.tags + tags)).sorted()
                } else {
                    mergedSummary = content
                    title = String(content.prefix(60))
                    anchors = []
                    nextActions = []
                    mergedTags = tags
                }

                let payload = ShortTermUpsertPayload(
                    title: title,
                    summary: mergedSummary,
                    anchors: anchors,
                    nextActions: nextActions,
                    tags: mergedTags,
                    visibility: "private",
                    sourceAgent: "quickbar"
                )
                _ = try await state.apiClient.upsertShortTermMemory(scopeKey: scopeKey, payload: payload)
                inputText = ""
                mode = .search
                bannerIsError = false
                bannerMessage = state.t("quickbar.context_saved")
            } catch {
                bannerIsError = true
                bannerMessage = error.localizedDescription
            }
        }
    }

    private func submitBacklog(title: String, entityPath: String) {
        guard !title.isEmpty, !isLoading else { return }
        isLoading = true
        Task {
            defer { isLoading = false }
            do {
                _ = try await state.apiClient.createBacklog(
                    BacklogCreatePayload(title: title, entityPath: entityPath)
                )
                inputText = ""
                mode = .search
                bannerIsError = false
                bannerMessage = state.t("quickbar.backlog_saved")
                await state.refreshOverview(silent: true)
            } catch {
                bannerIsError = true
                bannerMessage = error.localizedDescription
            }
        }
    }
}
