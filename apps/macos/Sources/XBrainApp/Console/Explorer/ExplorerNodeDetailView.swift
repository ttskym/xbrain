import SwiftUI
import XBrainKit

public struct ExplorerNodeDetailView: View {
    @Bindable var state: AppState
    let selectedPath: String?
    let detail: ScopeDetailResponse?
    let isLoading: Bool
    let onRefresh: () -> Void
    let onMoveItem: (ExplorerMoveItemPayload) -> Void
    let onRenameScope: (String) -> Void
    let onDissolveScope: (String) -> Void
    let onPurgeScope: (String) -> Void

    @State private var selectedTab: ExplorerDetailTab = .truths
    @State private var activeDocumentSummary: DocumentSummary?
    @State private var events: [MemoryEntry] = []
    @State private var extraMemories: [MemoryEntry] = []
    @State private var hasMoreMemories = false
    @State private var isLoadingMoreMemories = false
    @State private var isLoadingEvents = false
    @State private var isActivatingBacklog = false
    @State private var errorBanner: String?

    private var resolvedPath: String {
        guard let detail else { return selectedPath ?? "" }
        return detail.resolvedEntityPath.isEmpty ? (selectedPath ?? "") : detail.resolvedEntityPath
    }

    public var body: some View {
        Group {
            if let detail {
                if let activeDoc = activeDocumentSummary {
                    ExplorerDocumentInlineReaderView(
                        state: state,
                        summary: activeDoc,
                        onBack: { activeDocumentSummary = nil }
                    )
                } else {
                    let nonEventMemories = detail.memories.filter { $0.kind != "events" }
                    PinnedHeaderScrollCanvas(
                        maxWidth: DesignTokens.Editorial.readerWideMaxWidth,
                        coordinateSpaceName: "explorerNodeDetailScroll"
                    ) {
                        VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                            headerSection(detail)
                            if let errorBanner {
                                InlineFeedbackBanner(message: errorBanner, kind: .error) {
                                    self.errorBanner = nil
                                }
                            }
                            tabStrip(detail: detail, nonEventMemories: nonEventMemories)
                        }
                        .padding(.top, (state.isFocusMode && !state.isConsoleFullScreen) ? DesignTokens.Spacing.lg : 0)
                    } content: {
                        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                            tabBody(detail: detail, nonEventMemories: nonEventMemories)
                        }
                        .padding(.top, DesignTokens.Spacing.sm)
                    }
                    .task(id: resolvedPath) {
                        activeDocumentSummary = nil
                        extraMemories = []
                        hasMoreMemories = detail.memoriesHasMore
                        syncDefaultTab(detail: detail, nonEventMemories: nonEventMemories)
                        await loadEvents(for: resolvedPath)
                    }
                    .onChange(of: detail.memories) { _, _ in
                        extraMemories = []
                        hasMoreMemories = detail.memoriesHasMore
                    }
                }
            } else {
                EmptyStateView(
                    title: state.t("explorer.select_node"),
                    systemImage: "point.3.connected.trianglepath.dotted"
                )
                .background(DesignTokens.Surface.canvas)
            }
        }
        .onChange(of: resolvedPath) { _, _ in
            activeDocumentSummary = nil
        }
    }

    private func headerSection(_ detail: ScopeDetailResponse) -> some View {
        HStack(spacing: DesignTokens.Spacing.sm) {
            Text(resolvedPath)
                .font(.title2.bold().monospaced())
                .textSelection(.enabled)
            Spacer()
            if isLoading {
                ProgressView().controlSize(.small)
            }
            ExplorerGhostIconButton(
                systemName: state.isFocusMode ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                helpText: "\(state.t("nav.focus_mode")) (⌘⇧F)"
            ) {
                withAnimation(.easeInOut(duration: 0.18)) { state.isFocusMode.toggle() }
            }
            if !resolvedPath.isEmpty && resolvedPath != "inbox" {
                Menu {
                    Button(state.t("explorer.action.rename")) {
                        onRenameScope(resolvedPath)
                    }
                    Button(state.t("explorer.action.dissolve")) {
                        onDissolveScope(resolvedPath)
                    }
                    Divider()
                    Button(state.t("explorer.action.purge"), role: .destructive) {
                        onPurgeScope(resolvedPath)
                    }
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
            }
        }
        .onChange(of: resolvedPath) { _, _ in
            activeDocumentSummary = nil
        }
    }

    private func tabCount(_ tab: ExplorerDetailTab, detail: ScopeDetailResponse, nonEventMemories: [MemoryEntry]) -> Int {
        switch tab {
        case .truths: return detail.truths.count
        case .documents: return detail.documents.count
        case .memories: return max(detail.memoriesTotal, nonEventMemories.count)
        case .working: return detail.shortTermMemories.count + detail.backlogItems.count
        case .events: return events.count
        }
    }

    private func tabStrip(detail: ScopeDetailResponse, nonEventMemories: [MemoryEntry]) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(ExplorerDetailTab.allCases) { tab in
                    let active = selectedTab == tab
                    let cnt = tabCount(tab, detail: detail, nonEventMemories: nonEventMemories)
                    Button {
                        selectedTab = tab
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: tab.symbol)
                                .font(.caption2)
                                .foregroundStyle(active ? tab.color : .secondary)
                            Text(tab.title(state: state))
                                .font(.caption.weight(active ? .semibold : .regular))
                            Text("\(cnt)")
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(active ? tab.color : .secondary)
                                .padding(.horizontal, 5)
                                .padding(.vertical, 1)
                                .background(active ? tab.color.opacity(0.14) : Color.primary.opacity(0.06))
                                .clipShape(Capsule())
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(active ? tab.color.opacity(0.12) : DesignTokens.Surface.control)
                        .foregroundStyle(active ? Color.primary : Color.secondary)
                        .clipShape(Capsule())
                        .overlay(
                            Capsule().stroke(active ? tab.color.opacity(0.35) : DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                        )
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .onChange(of: resolvedPath) { _, _ in
            activeDocumentSummary = nil
        }
    }

    @ViewBuilder
    private func tabBody(detail: ScopeDetailResponse, nonEventMemories: [MemoryEntry]) -> some View {
        switch selectedTab {
        case .truths:
            ExplorerTruthsGridSection(state: state, items: detail.truths, onMoveItem: onMoveItem)
        case .documents:
            ExplorerDocumentsTabSection(
                state: state,
                documents: detail.documents,
                onSelectDocument: { activeDocumentSummary = $0 },
                onMoveItem: onMoveItem
            )
        case .memories:
            let combinedMemories = nonEventMemories + extraMemories.filter { extra in
                !nonEventMemories.contains(where: { $0.id == extra.id })
            }
            ExplorerMemoriesTabSection(
                state: state,
                memories: combinedMemories,
                memoriesTotal: detail.memoriesTotal,
                hasMoreMemories: hasMoreMemories,
                isLoadingMore: isLoadingMoreMemories,
                onLoadMore: {
                    Task { await loadMoreMemories(currentCount: combinedMemories.count) }
                },
                onMoveItem: onMoveItem,
                onDeleteMemory: { mem in
                    Task { await deleteMemory(mem) }
                }
            )
        case .working:
            if detail.shortTermMemories.isEmpty && detail.backlogItems.isEmpty {
                SurfaceCard {
                    Text(state.t("explorer.empty_section"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                ExplorerWorkingStatusSection(
                    state: state,
                    sessions: detail.shortTermMemories,
                    backlogs: detail.backlogItems,
                    isActivatingBacklog: isActivatingBacklog,
                    onActivateBacklog: { id in
                        Task { await activateBacklog(id) }
                    },
                    onMoveItem: onMoveItem
                )
            }
        case .events:
            eventsTabSection
        }
    }

    private var eventsTabSection: some View {
        Group {
            if isLoadingEvents {
                ProgressView().controlSize(.small).padding(.vertical, 6)
            } else if events.isEmpty {
                SurfaceCard {
                    Text(state.t("events.empty"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                    ForEach(events) { evt in
                        SurfaceCard {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(evt.createdAt.prefix(10))
                                    .font(.caption2.monospaced())
                                    .foregroundStyle(.secondary)
                                Text(evt.content)
                                    .font(.subheadline)
                            }
                        }
                    }
                }
            }
        }
        .onChange(of: resolvedPath) { _, _ in
            activeDocumentSummary = nil
        }
    }

    private func loadMoreMemories(currentCount: Int) async {
        guard !resolvedPath.isEmpty, !isLoadingMoreMemories else { return }
        isLoadingMoreMemories = true
        defer { isLoadingMoreMemories = false }
        do {
            let page = try await state.apiClient.fetchScopeDetail(
                entityPath: resolvedPath,
                memoriesLimit: 50,
                memoriesOffset: currentCount
            )
            let newOnes = page.memories.filter { $0.kind != "events" }
            for m in newOnes where !extraMemories.contains(where: { $0.id == m.id }) {
                extraMemories.append(m)
            }
            hasMoreMemories = page.memoriesHasMore
        } catch {
            errorBanner = error.localizedDescription
        }
    }

    private func syncDefaultTab(detail: ScopeDetailResponse, nonEventMemories: [MemoryEntry]) {
        if tabCount(selectedTab, detail: detail, nonEventMemories: nonEventMemories) > 0 {
            return
        }
        let priority: [ExplorerDetailTab] = [.working, .truths, .documents, .memories, .events]
        if let first = priority.first(where: { tabCount($0, detail: detail, nonEventMemories: nonEventMemories) > 0 }) {
            selectedTab = first
        }
    }

    private func activateBacklog(_ id: String) async {
        isActivatingBacklog = true
        defer { isActivatingBacklog = false }
        do {
            try await state.apiClient.activateBacklog(id: id)
            onRefresh()
            await state.refreshOverview(silent: true)
        } catch {
            errorBanner = error.localizedDescription
        }
    }

    private func loadEvents(for scope: String) async {
        guard !scope.isEmpty else {
            events = []
            return
        }
        isLoadingEvents = true
        defer { isLoadingEvents = false }
        do {
            events = try await state.apiClient.listEvents(days: 30, scope: scope)
        } catch {
            errorBanner = error.localizedDescription
        }
    }

    private func deleteMemory(_ mem: MemoryEntry) async {
        do {
            try await state.apiClient.deleteMemory(id: mem.id)
            extraMemories.removeAll { $0.id == mem.id }
            onRefresh()
        } catch {
            errorBanner = error.localizedDescription
        }
    }
}
