import SwiftUI
import XBrainKit

public struct ExplorerWorkspaceView: View {
    @Bindable var state: AppState

    @State private var treeNodes: [TreeNodeItem] = []
    @State private var selectedPath: String?
    @State private var detail: ScopeDetailResponse?
    @State private var filterText: String = ""
    @State private var isLoadingTree: Bool = false
    @State private var isLoadingDetail: Bool = false
    @State private var banner: String?
    @State private var moveItemPayload: ExplorerMoveItemPayload?
    @State private var renameScopePath: String?
    @State private var dissolveScopePath: String?
    @State private var purgeScopePath: String?
    @State private var showTidySheet = false

    public init(state: AppState) {
        self.state = state
    }

    private var builtTree: [ExplorerTreeNode] {
        ExplorerTreeBuilder.build(
            from: treeNodes,
            filterText: filterText,
            kindFilter: nil
        )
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
                        ExplorerTreeSidebarView(
                            state: state,
                            nodes: builtTree,
                            allRawNodes: treeNodes,
                            selectedPath: selectedPath,
                            filterText: $filterText,
                            isLoading: isLoadingTree,
                            onSelect: { selectNode($0) },
                            onOpenTidy: { showTidySheet = true },
                            onRenameScope: { renameScopePath = $0 },
                            onDissolveScope: { dissolveScopePath = $0 },
                            onPurgeScope: { purgeScopePath = $0 }
                        )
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

                    ExplorerNodeDetailView(
                        state: state,
                        selectedPath: selectedPath,
                        detail: detail,
                        isLoading: isLoadingDetail,
                        onRefresh: {
                            if let path = selectedPath {
                                Task { await loadDetail(for: path) }
                            }
                        },
                        onMoveItem: { moveItemPayload = $0 },
                        onRenameScope: { renameScopePath = $0 },
                        onDissolveScope: { dissolveScopePath = $0 },
                        onPurgeScope: { purgeScopePath = $0 }
                    )
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task {
            applyDeepLink()
            await loadTree()
        }
        .onChange(of: state.pendingDeepLink) { _, _ in
            applyDeepLink()
        }
        .onChange(of: state.silentRefreshTick) { _, _ in
            guard !showTidySheet, moveItemPayload == nil else { return }
            Task { await loadTree() }
        }
        .sheet(item: $moveItemPayload) { payload in
            ExplorerMoveItemSheet(
                state: state,
                payload: payload,
                existingPaths: treeNodes.map(\.entityPath)
            ) { targetPath in
                await performMoveItem(payload: payload, targetPath: targetPath)
            }
        }
        .sheet(isPresented: $showTidySheet) {
            ExplorerTidySheet(state: state) { result in
                banner = String(format: state.t("explorer.tidy.done_banner"), result.renamed, result.moved)
                Task {
                    await loadTree()
                    await state.refreshOverview(silent: true)
                }
            }
        }
        .sheet(isPresented: Binding(
            get: { renameScopePath != nil },
            set: { if !$0 { renameScopePath = nil } }
        )) {
            if let src = renameScopePath {
                ExplorerRenameScopeSheet(
                    state: state,
                    sourcePath: src,
                    existingPaths: treeNodes.map(\.entityPath)
                ) { targetPath in
                    await performRenameScope(sourcePath: src, targetPath: targetPath)
                }
            }
        }
        .confirmationDialog(
            state.t("explorer.dissolve.confirm_title"),
            isPresented: Binding(
                get: { dissolveScopePath != nil },
                set: { if !$0 { dissolveScopePath = nil } }
            ),
            titleVisibility: .visible
        ) {
            Button(state.t("explorer.action.dissolve"), role: .destructive) {
                if let path = dissolveScopePath {
                    dissolveScopePath = nil
                    Task { await performDeleteScope(path: path, mode: "dissolve") }
                }
            }
            Button(state.t("common.cancel"), role: .cancel) {
                dissolveScopePath = nil
            }
        } message: {
            Text(state.t("explorer.dissolve.confirm_msg"))
        }
        .confirmationDialog(
            state.t("explorer.purge.confirm_title"),
            isPresented: Binding(
                get: { purgeScopePath != nil },
                set: { if !$0 { purgeScopePath = nil } }
            ),
            titleVisibility: .visible
        ) {
            Button(state.t("explorer.action.purge"), role: .destructive) {
                if let path = purgeScopePath {
                    purgeScopePath = nil
                    Task { await performDeleteScope(path: path, mode: "purge") }
                }
            }
            Button(state.t("common.cancel"), role: .cancel) {
                purgeScopePath = nil
            }
        } message: {
            let p = purgeScopePath ?? ""
            Text(String(format: state.t("explorer.purge.confirm_msg"), p, itemCount(for: p)))
        }
    }

    private func itemCount(for path: String) -> Int {
        treeNodes.first(where: { $0.entityPath == path })?.total ?? 0
    }

    private func performMoveItem(payload: ExplorerMoveItemPayload, targetPath: String) async -> Bool {
        do {
            let resolved = try await state.apiClient.moveItem(
                itemType: payload.itemType,
                itemID: payload.itemID,
                targetEntityPath: targetPath
            )
            banner = String(format: state.t("explorer.moved_banner"), resolved)
            await loadTree()
            await state.refreshOverview(silent: true)
            return true
        } catch {
            banner = error.localizedDescription
            return false
        }
    }

    private func performRenameScope(sourcePath: String, targetPath: String) async -> Bool {
        do {
            let resolved = try await state.apiClient.renameScope(sourcePath: sourcePath, targetPath: targetPath)
            selectedPath = resolved
            banner = String(format: state.t("explorer.renamed_banner"), resolved)
            await loadTree()
            await state.refreshOverview(silent: true)
            return true
        } catch {
            banner = error.localizedDescription
            return false
        }
    }

    private func performDeleteScope(path: String, mode: String) async {
        do {
            try await state.apiClient.deleteScope(entityPath: path, mode: mode)
            if selectedPath == path || (selectedPath ?? "").hasPrefix(path + "/") {
                selectedPath = mode == "dissolve" ? "inbox" : nil
                detail = nil
            }
            banner = mode == "dissolve"
                ? state.t("explorer.dissolved_banner")
                : String(format: state.t("explorer.purged_banner"), path)
            await loadTree()
            await state.refreshOverview(silent: true)
        } catch {
            banner = error.localizedDescription
        }
    }

    private func applyDeepLink() {
        guard case let .explorer(entityPath) = state.pendingDeepLink else { return }
        state.pendingDeepLink = nil
        selectNode(entityPath)
    }

    private func selectNode(_ path: String) {
        selectedPath = path
        state.setBreadcrumb(path, monospaced: true)
        Task { await loadDetail(for: path) }
    }

    private func loadTree() async {
        isLoadingTree = true
        defer { isLoadingTree = false }
        do {
            let res = try await state.apiClient.fetchTree(depth: 4, includeActiveSessions: true)
            treeNodes = res.nodes
            state.explorerNodeCount = res.nodes.count
            if let current = selectedPath {
                await loadDetail(for: current)
            } else if let first = builtTree.first {
                selectNode(first.entityPath)
            }
        } catch {
            banner = error.localizedDescription
        }
    }

    private func loadDetail(for path: String) async {
        isLoadingDetail = true
        defer { isLoadingDetail = false }
        do {
            let loaded = try await state.apiClient.fetchScopeDetail(entityPath: path)
            detail = loaded
            state.setBreadcrumb(loaded.resolvedEntityPath, monospaced: true)
        } catch {
            banner = error.localizedDescription
        }
    }
}
