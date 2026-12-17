import SwiftUI
import XBrainKit

public struct TruthsBrowserView: View {
    @Bindable var state: AppState

    @State private var truths: [TruthFact] = []
    @State private var selectedKey: String?
    @State private var pendingSelectionKey: String?
    @State private var showUnsavedAlert: Bool = false

    @State private var prefixFilter: String = ""
    @State private var kindFilter: String = ""
    @State private var visibilityFilter: String = ""
    @State private var searchQuery: String = ""
    @State private var isLoading: Bool = false
    @State private var isBusy: Bool = false
    @State private var banner: String?
    @State private var searchTask: Task<Void, Never>?

    @State private var editTitle: String = ""
    @State private var editContent: String = ""
    @State private var editTags: String = ""
    @State private var editVisibility: String = "private"
    @State private var editReason: String = ""

    private struct HistorySheetPayload: Identifiable {
        let id = UUID()
        let items: [TruthHistoryItem]
        let currentContent: String
    }

    @State private var historySheetPayload: HistorySheetPayload?

    public init(state: AppState) {
        self.state = state
    }

    private var selectedTruth: TruthFact? {
        truths.first(where: { $0.key == selectedKey })
    }

    private var hasUnsavedChanges: Bool {
        guard state.truthIsEditing, let fact = selectedTruth else { return false }
        let normTags = editTags
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
            .filter { !$0.isEmpty }
        return editTitle != fact.title
            || editContent != fact.content
            || normTags != fact.tags.map { $0.lowercased() }
            || editVisibility != fact.visibility
    }

    public var body: some View {
        VStack(spacing: 0) {
            if let banner {
                InlineFeedbackBanner(message: banner, kind: .info, onDismiss: { self.banner = nil })
                    .padding(.horizontal, DesignTokens.Spacing.md)
                    .padding(.vertical, DesignTokens.Spacing.xs)
            }

            GeometryReader { geo in
                let metrics = ConsoleLayoutMetrics.resolve(
                    containerWidth: Double(geo.size.width),
                    isFullScreen: state.isConsoleFullScreen,
                    isFocusMode: state.isFocusMode,
                    isListCollapsed: state.isListCollapsed,
                    wantsPinnedTOC: false
                )
                HStack(spacing: 0) {
                    if metrics.showListPane {
                        leftListPane(tier: metrics.tier)
                            .frame(width: CGFloat(metrics.listIdealWidth))
                            .frame(maxHeight: .infinity)
                        Divider()
                    } else if !state.isFocusMode {
                        CollapsedListExpandRail(helpText: state.t("nav.toggle_list")) {
                            withAnimation(.easeInOut(duration: 0.18)) {
                                state.isListCollapsed = false
                            }
                        }
                    }

                    Group {
                        if let fact = selectedTruth {
                            TruthReaderAndEditorView(
                                state: state,
                                fact: fact,
                                isEditing: $state.truthIsEditing,
                                editTitle: $editTitle,
                                editContent: $editContent,
                                editTags: $editTags,
                                editVisibility: $editVisibility,
                                editReason: $editReason,
                                isBusy: isBusy,
                                onSave: { Task { await saveSelected() } },
                                onShowHistory: { Task { await loadHistory(key: fact.key) } },
                                onDelete: { Task { await deleteSelected() } }
                            )
                        } else if !isLoading {
                            EmptyStateView(
                                title: state.t("truths.no_truths"),
                                systemImage: "checkmark.seal",
                                actionTitle: state.t("truths.new"),
                                action: { state.showNewTruthSheet = true }
                            )
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task {
            applyDeepLink()
            await loadTruths()
        }
        .onChange(of: state.pendingDeepLink) { _, _ in
            applyDeepLink()
        }
        .onChange(of: state.silentRefreshTick) { _, _ in
            guard !state.truthIsEditing, !state.showNewTruthSheet else { return }
            Task { await loadTruths() }
        }
        .onChange(of: prefixFilter) { _, _ in Task { await loadTruths() } }
        .onChange(of: kindFilter) { _, _ in Task { await loadTruths() } }
        .onChange(of: visibilityFilter) { _, _ in Task { await loadTruths() } }
        .onChange(of: state.scopedQuery(for: .truths)) { _, _ in
            searchTask?.cancel()
            searchTask = Task {
                try? await Task.sleep(for: .milliseconds(220))
                guard !Task.isCancelled else { return }
                await loadTruths()
            }
        }
        .onChange(of: searchQuery) { _, _ in
            searchTask?.cancel()
            searchTask = Task {
                try? await Task.sleep(for: .milliseconds(220))
                guard !Task.isCancelled else { return }
                await loadTruths()
            }
        }
        .sheet(isPresented: $state.showNewTruthSheet) {
            NewTruthModal(state: state) { created in
                Task {
                    await loadTruths()
                    selectTruth(created)
                }
            }
        }
        .sheet(item: $historySheetPayload) { payload in
            TruthHistorySheet(state: state, items: payload.items, currentContent: payload.currentContent) { ver in
                Task { await rollbackSelected(version: ver) }
            }
        }
        .confirmationDialog(state.t("markdown.unsaved"), isPresented: $showUnsavedAlert, titleVisibility: .visible) {
            Button(state.t("truths.save")) {
                Task {
                    await saveSelected()
                    if let next = pendingSelectionKey, let fact = truths.first(where: { $0.key == next }) {
                        selectTruth(fact)
                    }
                    pendingSelectionKey = nil
                }
            }
            Button(state.t("common.cancel"), role: .destructive) {
                state.truthIsEditing = false
                if let next = pendingSelectionKey, let fact = truths.first(where: { $0.key == next }) {
                    selectTruth(fact)
                }
                pendingSelectionKey = nil
            }
        }
    }

    private func leftListPane(tier: ConsoleWindowTier) -> some View {
        VStack(spacing: 0) {
            TruthListSearchBar(state: state, searchText: $searchQuery, kindFilter: $kindFilter)
            ZStack(alignment: .bottomTrailing) {
                RecordCardListScroll(
                    ids: truths.map(\.key),
                    selectedID: selectedKey,
                    onSelect: { handleSelection($0) }
                ) {
                    ForEach(truths) { fact in
                        SelectableRecordCard(isSelected: selectedKey == fact.key) {
                            handleSelection(fact.key)
                        } content: {
                            TruthListRowCard(state: state, fact: fact, compact: tier == .compact)
                        }
                        .id(fact.key)
                    }
                }

            Button {
                state.showNewTruthSheet = true
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.primary)
                    .frame(width: 28, height: 28)
                    .background(.regularMaterial)
                    .clipShape(Circle())
                    .overlay(Circle().stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1))
                    .shadow(color: Color.black.opacity(0.14), radius: 6, y: 2)
            }
            .buttonStyle(.plain)
            .padding(12)
            .help("\(state.t("truths.new")) (⌘N)")
            }
        }
    }

    private func handleSelection(_ newKey: String) {
        guard newKey != selectedKey else { return }
        if hasUnsavedChanges {
            pendingSelectionKey = newKey
            showUnsavedAlert = true
        } else if let fact = truths.first(where: { $0.key == newKey }) {
            selectTruth(fact)
        }
    }

    private func selectTruth(_ fact: TruthFact) {
        selectedKey = fact.key
        editTitle = fact.title
        editContent = fact.content
        editTags = fact.tags.joined(separator: ", ")
        editVisibility = fact.visibility
        editReason = ""
        state.truthIsEditing = false
        state.setBreadcrumb(fact.key, monospaced: true)
    }

    private func applyDeepLink() {
        guard case let .truth(key) = state.pendingDeepLink else { return }
        selectedKey = key
        state.pendingDeepLink = nil
    }

    private func loadTruths() async {
        isLoading = true
        defer { isLoading = false }
        let localQ = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        let q = localQ.isEmpty ? state.scopedQuery(for: .truths) : localQ
        do {
            truths = try await state.apiClient.listTruths(
                prefix: prefixFilter.isEmpty ? nil : prefixFilter,
                visibility: visibilityFilter.isEmpty ? nil : visibilityFilter,
                query: q.isEmpty ? nil : q,
                kind: kindFilter.isEmpty ? nil : kindFilter
            )
            if q.isEmpty && kindFilter.isEmpty && prefixFilter.isEmpty && visibilityFilter.isEmpty {
                state.updateCounts(truths: truths.count)
            }
            if let key = selectedKey, let match = truths.first(where: { $0.key == key }) {
                if !state.truthIsEditing { selectTruth(match) }
            } else if let first = truths.first {
                selectTruth(first)
            }
        } catch {
            banner = error.localizedDescription
        }
    }

    private func saveSelected() async {
        guard let key = selectedKey else { return }
        let curKind = selectedTruth?.kind
        isBusy = true
        defer { isBusy = false }
        let tags = editTags.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.filter { !$0.isEmpty }
        do {
            let saved = try await state.apiClient.upsertTruth(
                key: key,
                payload: TruthUpsertPayload(title: editTitle, content: editContent, tags: tags, visibility: editVisibility, reason: editReason, kind: curKind),
                kind: curKind
            )
            banner = "\(saved.key) → v\(saved.version)"
            state.truthIsEditing = false
            await loadTruths()
        } catch {
            banner = error.localizedDescription
        }
    }

    private func deleteSelected() async {
        guard let key = selectedKey else { return }
        let curKind = selectedTruth?.kind
        isBusy = true
        defer { isBusy = false }
        do {
            try await state.apiClient.deleteTruth(key: key, kind: curKind)
            selectedKey = nil
            await loadTruths()
        } catch {
            banner = error.localizedDescription
        }
    }

    private func loadHistory(key: String) async {
        let curKind = selectedTruth?.kind
        do {
            let loaded = try await state.apiClient.fetchTruthHistory(key: key, kind: curKind)
            historySheetPayload = HistorySheetPayload(
                items: loaded,
                currentContent: selectedTruth?.content ?? ""
            )
        } catch {
            banner = error.localizedDescription
        }
    }

    private func rollbackSelected(version: Int) async {
        guard let key = selectedKey else { return }
        let curKind = selectedTruth?.kind
        do {
            let saved = try await state.apiClient.rollbackTruth(key: key, version: version, kind: curKind)
            historySheetPayload = nil
            banner = "Rolled back \(saved.key) to v\(version) → v\(saved.version)"
            await loadTruths()
        } catch {
            banner = error.localizedDescription
        }
    }
}
