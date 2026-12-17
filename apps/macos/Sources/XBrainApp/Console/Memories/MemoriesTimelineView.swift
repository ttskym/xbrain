import AppKit
import SwiftUI
import XBrainKit

public struct MemoriesTimelineView: View {
    @Bindable var state: AppState

    @State private var searchQuery: String = ""
    @State private var kindFilter: String = ""
    @State private var memories: [MemoryEntry] = []
    @State private var cachedSections: [MemoryTimelineSection] = []
    @State private var total: Int = 0
    private let pageSize = 100
    @State private var isLoading: Bool = false
    @State private var isLoadingMore: Bool = false
    @State private var highlightedMemoryID: String?
    @State private var focusedMemory: MemoryEntry?
    @State private var banner: String?
    @State private var searchTask: Task<Void, Never>?

    public init(state: AppState) {
        self.state = state
    }

    private var effectiveQuery: String {
        let localQ = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        return localQ.isEmpty ? state.scopedQuery(for: .memories) : localQ
    }

    private var kindOptions: [(String, String)] {
        [
            ("", state.t("truths.kind.all")),
            ("cases", state.t("explorer.kind.cases")),
            ("patterns", state.t("explorer.kind.patterns")),
        ]
    }

    private func rebuildDerivedLists() {
        let nonEvents = memories.filter { $0.kind.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() != "events" }
        let source = kindFilter.isEmpty
            ? nonEvents
            : nonEvents.filter { $0.kind.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == kindFilter }
        cachedSections = MemoryTimelineGrouper.group(source)
    }

    public var body: some View {
        VStack(spacing: 0) {
            filterToolbar

            if let banner {
                InlineFeedbackBanner(message: banner, kind: .info, onDismiss: { self.banner = nil })
                    .padding(.horizontal, DesignTokens.Spacing.md)
                    .padding(.vertical, DesignTokens.Spacing.xs)
            }

            if cachedSections.isEmpty && !isLoading {
                let hasSearchFilter = !effectiveQuery.isEmpty || !kindFilter.isEmpty
                EmptyStateView(
                    title: hasSearchFilter ? state.t("search.dropdown.empty") : state.t("memories.empty"),
                    systemImage: hasSearchFilter ? "magnifyingglass" : "brain",
                    actionTitle: hasSearchFilter ? state.t("search.clear") : state.t("memories.add"),
                    action: {
                        if hasSearchFilter {
                            searchQuery = ""
                            kindFilter = ""
                            state.unifiedSearchText = ""
                        } else {
                            state.showNewMemorySheet = true
                        }
                    }
                )
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                            if let focused = focusedMemory, !memories.contains(where: { $0.id == focused.id }) {
                                focusedMemoryBanner(focused).id(focused.id)
                            }
                            ForEach(cachedSections) { section in
                                Section {
                                    ForEach(section.items) { mem in
                                        MemoryTimelineCardView(
                                            state: state,
                                            mem: mem,
                                            isHighlighted: highlightedMemoryID == mem.id,
                                            onDelete: { Task { await deleteMemory(mem.id) } }
                                        )
                                        .id(mem.id)
                                    }
                                } header: {
                                    Text(section.bucket.title(lang: state.language))
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle(.secondary)
                                        .padding(.horizontal, 2)
                                        .padding(.top, DesignTokens.Spacing.sm)
                                }
                            }
                            if hasMore {
                                HStack(spacing: 8) {
                                    ProgressView()
                                        .controlSize(.small)
                                    Text(state.t("common.loading"))
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, DesignTokens.Spacing.md)
                                .transition(.opacity)
                                .onAppear {
                                    guard !isLoading, !isLoadingMore else { return }
                                    Task { await loadMore() }
                                }
                            }
                        }
                        .frame(maxWidth: state.isConsoleFullScreen ? DesignTokens.Editorial.readerWideMaxWidth : DesignTokens.Editorial.readerMaxWidth, alignment: .leading)
                        .padding(DesignTokens.Spacing.lg)
                        .frame(maxWidth: .infinity)
                    }
                    .background(DesignTokens.Surface.canvas)
                    .onChange(of: memories.map(\.id)) { _, ids in
                        scrollToHighlightedIfPresent(proxy: proxy, ids: ids)
                    }
                    .onChange(of: highlightedMemoryID) { _, _ in
                        scrollToHighlightedIfPresent(proxy: proxy, ids: memories.map(\.id))
                    }
                }
            }
        }
        .task {
            let deepLinkID = applyDeepLink()
            await loadMemories()
            if let deepLinkID {
                await ensureFocusedMemoryLoaded(deepLinkID)
            }
        }
        .onChange(of: state.pendingDeepLink) { _, _ in
            if let deepLinkID = applyDeepLink() {
                Task { await ensureFocusedMemoryLoaded(deepLinkID) }
            }
        }
        .onChange(of: state.scopedQuery(for: .memories)) { _, _ in
            searchTask?.cancel()
            searchTask = Task {
                try? await Task.sleep(for: .milliseconds(220))
                guard !Task.isCancelled else { return }
                await loadMemories()
            }
        }
        .onChange(of: searchQuery) { _, _ in
            searchTask?.cancel()
            searchTask = Task {
                try? await Task.sleep(for: .milliseconds(220))
                guard !Task.isCancelled else { return }
                await loadMemories()
            }
        }
        .onChange(of: kindFilter) { _, _ in
            rebuildDerivedLists()
        }
        .onChange(of: state.silentRefreshTick) { _, _ in
            guard !state.showNewMemorySheet else { return }
            Task { await loadMemories() }
        }
        .sheet(isPresented: $state.showNewMemorySheet) {
            AddMemoryModal(state: state) {
                Task { await loadMemories() }
            }
        }
    }

    private var filterToolbar: some View {
        HStack(spacing: DesignTokens.Spacing.sm) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField(state.t("memories.search_placeholder"), text: $searchQuery)
                    .textFieldStyle(.plain)
                    .font(.subheadline)
                if !searchQuery.isEmpty {
                    Button {
                        searchQuery = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.caption)
                            .foregroundStyle(.tertiary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(DesignTokens.Surface.control)
            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                    .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
            )

            Menu {
                ForEach(kindOptions, id: \.0) { id, label in
                    Button {
                        kindFilter = id
                    } label: {
                        if kindFilter == id {
                            Label(label, systemImage: "checkmark")
                        } else {
                            Text(label)
                        }
                    }
                }
            } label: {
                Image(systemName: kindFilter.isEmpty ? "line.3.horizontal.decrease.circle" : "line.3.horizontal.decrease.circle.fill")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(kindFilter.isEmpty ? .secondary : Color.accentColor)
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .help(state.t("truths.field.kind"))

            if isLoading {
                ProgressView().controlSize(.small)
            }

            if total > 0 {
                Text(String(format: state.t("memories.total"), total))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
        }
        .frame(maxWidth: state.isConsoleFullScreen ? DesignTokens.Editorial.readerWideMaxWidth : DesignTokens.Editorial.readerMaxWidth, alignment: .leading)
        .padding(.horizontal, DesignTokens.Spacing.lg)
        .padding(.vertical, DesignTokens.Spacing.sm)
        .frame(maxWidth: .infinity)
        .background(DesignTokens.Surface.canvas)
    }

    private func focusedMemoryBanner(_ focused: MemoryEntry) -> some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            HStack {
                Label(state.t("memories.focused_from_explorer"), systemImage: "scope")
                    .font(.caption.weight(.semibold)).foregroundStyle(Color.accentColor)
                Spacer()
                Button(state.t("memories.dismiss_focus")) {
                    focusedMemory = nil
                    highlightedMemoryID = nil
                }
                .buttonStyle(.borderless).font(.caption)
            }
            MemoryTimelineCardView(
                state: state,
                mem: focused,
                isHighlighted: highlightedMemoryID == focused.id,
                onDelete: { Task { await deleteMemory(focused.id) } }
            )
        }
    }

    @discardableResult
    private func applyDeepLink() -> String? {
        guard case let .memory(id, _) = state.pendingDeepLink else { return nil }
        highlightedMemoryID = id
        focusedMemory = nil
        searchQuery = ""
        state.pendingDeepLink = nil
        if !state.scopedQuery(for: .memories).isEmpty {
            state.unifiedSearchText = ""
        }
        return id
    }

    private func scrollToHighlightedIfPresent(proxy: ScrollViewProxy, ids: [String]) {
        guard let targetID = highlightedMemoryID, ids.contains(targetID) else { return }
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(60))
            withAnimation(.easeInOut(duration: 0.2)) {
                proxy.scrollTo(targetID, anchor: .center)
            }
        }
    }

    private func ensureFocusedMemoryLoaded(_ id: String) async {
        guard !memories.contains(where: { $0.id == id }) else { return }
        if let page = try? await state.apiClient.listMemoriesPage(id: id, limit: 1, offset: 0),
           let first = page.memories.first {
            focusedMemory = first
        }
    }

    private func loadMemories() async {
        isLoading = true
        defer { isLoading = false }
        let q = effectiveQuery
        do {
            let page = try await state.apiClient.listMemoriesPage(
                query: q.isEmpty ? nil : q,
                tag: nil,
                limit: pageSize,
                offset: 0
            )
            memories = page.memories
            total = page.total
            rebuildDerivedLists()
        } catch {
            banner = error.localizedDescription
        }
    }

    private var hasMore: Bool { memories.count < total }

    private func loadMore() async {
        guard !isLoading, !isLoadingMore, hasMore else { return }
        isLoadingMore = true
        defer { isLoadingMore = false }
        let q = effectiveQuery
        do {
            let page = try await state.apiClient.listMemoriesPage(
                query: q.isEmpty ? nil : q,
                tag: nil,
                limit: pageSize,
                offset: memories.count
            )
            let known = Set(memories.map(\.id))
            let newItems = page.memories.filter { !known.contains($0.id) }
            withAnimation(.easeOut(duration: 0.18)) {
                memories += newItems
                total = page.total
                rebuildDerivedLists()
            }
        } catch {
            banner = error.localizedDescription
        }
    }

    private func deleteMemory(_ id: String) async {
        do {
            try await state.apiClient.deleteMemory(id: id)
            memories.removeAll { $0.id == id }
            total = max(0, total - 1)
            rebuildDerivedLists()
        } catch {
            banner = error.localizedDescription
        }
    }
}
