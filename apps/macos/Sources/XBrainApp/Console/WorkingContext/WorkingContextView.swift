import SwiftUI
import XBrainKit

public struct WorkingContextView: View {
    public enum StatusFilter: String, CaseIterable, Identifiable {
        case active, all, promoted, completed, expired
        public var id: String { rawValue }
    }

    @Bindable var state: AppState

    @State private var items: [ShortTermMemoryItem] = []
    @State private var filter: StatusFilter = .active
    @State private var searchQuery: String = ""
    @State private var selectedScope: String?
    @State private var isLoading: Bool = false
    @State private var banner: String?
    @State private var showGCConfirm: Bool = false

    public init(state: AppState) {
        self.state = state
    }

    private var filteredItems: [ShortTermMemoryItem] {
        let localQ = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let q = localQ.isEmpty ? state.scopedQuery(for: .workingContext).lowercased() : localQ
        guard !q.isEmpty else { return items }
        return items.filter {
            $0.scopeKey.lowercased().contains(q)
            || $0.entityPath.lowercased().contains(q)
            || $0.title.lowercased().contains(q)
            || $0.summary.lowercased().contains(q)
            || $0.tags.contains(where: { $0.lowercased().contains(q) })
        }
    }

    private var selectedItem: ShortTermMemoryItem? {
        filteredItems.first(where: { $0.scopeKey == selectedScope })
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
                        listPane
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
                        if let item = selectedItem {
                            ShortTermDetailView(
                                state: state,
                                item: item,
                                onUpdated: { updated in
                                    if let idx = items.firstIndex(where: { $0.scopeKey == updated.scopeKey }) {
                                        items[idx] = updated
                                    }
                                    Task { await state.refreshOverview(silent: true) }
                                },
                                onDeleted: {
                                    items.removeAll { $0.scopeKey == item.scopeKey }
                                    selectedScope = filteredItems.first?.scopeKey
                                    Task { await state.refreshOverview(silent: true) }
                                }
                            )
                        } else if !isLoading {
                            EmptyStateView(
                                title: state.t("stm.empty_title"),
                                systemImage: "bolt.horizontal.circle",
                                description: state.t("stm.empty_desc")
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
            await loadItems()
        }
        .onChange(of: filter) { _, _ in
            Task { await loadItems() }
        }
        .onChange(of: state.pendingDeepLink) { _, _ in
            applyDeepLink()
        }
        .onChange(of: state.silentRefreshTick) { _, _ in
            Task { await loadItems() }
        }
        .alert(state.t("stm.confirm.gc.title"), isPresented: $showGCConfirm) {
            Button(state.t("stm.run_gc")) { Task { await runGC() } }
            Button(state.t("common.cancel"), role: .cancel) {}
        } message: {
            Text(state.t("stm.confirm.gc.msg"))
        }
    }

    private var listPane: some View {
        VStack(spacing: 0) {
            ShortTermListSearchBar(
                state: state,
                searchText: $searchQuery,
                filter: $filter,
                onRunGC: { showGCConfirm = true }
            )
            if filteredItems.isEmpty && !isLoading {
                EmptyStateView(
                    title: state.t("stm.empty_title"),
                    systemImage: "bolt.horizontal.circle"
                )
            } else {
                RecordCardListScroll(
                    ids: filteredItems.map(\.scopeKey),
                    selectedID: selectedScope,
                    onSelect: { scope in
                        selectedScope = scope
                        state.setBreadcrumb(scope, monospaced: true)
                    }
                ) {
                    ForEach(filteredItems) { item in
                        SelectableRecordCard(isSelected: selectedScope == item.scopeKey) {
                            selectedScope = item.scopeKey
                            state.setBreadcrumb(item.scopeKey, monospaced: true)
                        } content: {
                            ShortTermListRowCard(state: state, item: item)
                        }
                        .id(item.scopeKey)
                    }
                }
            }
        }
    }

    private func applyDeepLink() {
        guard case let .shortTerm(item) = state.pendingDeepLink else { return }
        selectedScope = item.scopeKey
        state.pendingDeepLink = nil
    }

    private func loadItems() async {
        isLoading = true
        defer { isLoading = false }
        do {
            let includeInactive = (filter != .active)
            let statusParam: String? = (filter == .active || filter == .all) ? nil : filter.rawValue
            items = try await state.apiClient.listShortTermMemories(
                status: statusParam,
                includeInactive: includeInactive,
                limit: 100
            )
            if selectedScope == nil || !items.contains(where: { $0.scopeKey == selectedScope }) {
                selectedScope = filteredItems.first?.scopeKey
            }
            state.setBreadcrumb(selectedScope, monospaced: true)
        } catch {
            banner = error.localizedDescription
        }
    }

    private func runGC() async {
        do {
            let res = try await state.apiClient.runShortTermGC()
            banner = String(format: state.t("stm.gc_result"), res.expiredCount, res.settledCount, res.deletedCount)
            await loadItems()
            await state.refreshOverview(silent: true)
        } catch {
            banner = error.localizedDescription
        }
    }
}
