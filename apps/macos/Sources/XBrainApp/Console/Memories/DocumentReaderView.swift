import SwiftUI
import XBrainKit

public struct DocumentReaderView: View {
    @Bindable var state: AppState
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var documents: [DocumentSummary] = []
    @State private var selectedDocID: String?
    @State private var docDetail: DocumentDetailResponse?
    @State private var activeBlockIndex: Int?
    @State private var isLoading: Bool = false
    @State private var banner: String?
    @State private var searchTask: Task<Void, Never>?
    @State private var pendingDeleteDocID: String?
    @State private var searchQuery: String = ""
    @State private var kindFilter: String = ""

    private var filteredDocuments: [DocumentSummary] {
        guard !kindFilter.isEmpty else { return documents }
        return documents.filter { $0.docKind.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == kindFilter }
    }

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        GeometryReader { geo in
            let metrics = ConsoleLayoutMetrics.resolve(
                containerWidth: Double(geo.size.width),
                isFullScreen: state.isConsoleFullScreen,
                isFocusMode: state.isFocusMode,
                isListCollapsed: state.isListCollapsed,
                wantsPinnedTOC: state.isDocTOCPinned
            )
            HStack(spacing: 0) {
                if metrics.showListPane {
                    leftDocList(tier: metrics.tier)
                        .frame(width: CGFloat(metrics.listIdealWidth))
                        .frame(maxHeight: .infinity)
                    Divider()
                } else if !state.isFocusMode {
                    CollapsedListExpandRail(helpText: state.t("nav.toggle_list")) {
                        withAnimation(.easeInOut(duration: 0.18)) { state.isListCollapsed = false }
                    }
                }

                Group {
                    if let detail = docDetail {
                        readerCanvas(detail, metrics: metrics)
                    } else if !isLoading {
                        EmptyStateView(title: state.t("docs.tab"), systemImage: "doc.richtext", description: state.t("docs.empty"))
                    } else {
                        ProgressView(state.t("common.loading"))
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .task {
            await loadDocuments()
            await applyDeepLink()
        }
        .onChange(of: state.pendingDeepLink) { _, _ in
            Task { await applyDeepLink() }
        }
        .onChange(of: state.silentRefreshTick) { _, _ in Task { await loadDocuments() } }
        .onChange(of: state.scopedQuery(for: .documents)) { _, _ in
            searchTask?.cancel()
            searchTask = Task {
                try? await Task.sleep(for: .milliseconds(220))
                guard !Task.isCancelled else { return }
                await loadDocuments()
            }
        }
        .onChange(of: searchQuery) { _, _ in
            searchTask?.cancel()
            searchTask = Task {
                try? await Task.sleep(for: .milliseconds(220))
                guard !Task.isCancelled else { return }
                await loadDocuments()
            }
        }
        .alert(
            state.t("docs.confirm.delete.title"),
            isPresented: Binding(get: { pendingDeleteDocID != nil }, set: { if !$0 { pendingDeleteDocID = nil } }),
            presenting: pendingDeleteDocID
        ) { docID in
            Button(state.t("common.delete"), role: .destructive) { Task { await deleteDoc(docID) } }
            Button(state.t("common.cancel"), role: .cancel) {}
        } message: { _ in
            Text(state.t("docs.confirm.delete.msg"))
        }
    }

    private func leftDocList(tier: ConsoleWindowTier) -> some View {
        let items = filteredDocuments
        return VStack(spacing: 0) {
            DocumentListSearchBar(state: state, searchText: $searchQuery, kindFilter: $kindFilter)
            if items.isEmpty && !isLoading {
                EmptyStateView(title: state.t("docs.tab"), systemImage: "doc.richtext", description: state.t("docs.empty"))
            } else {
                RecordCardListScroll(
                    ids: items.map(\.id),
                    selectedID: selectedDocID,
                    onSelect: { id in
                        selectedDocID = id
                        Task { await loadDetail(id) }
                    }
                ) {
                    ForEach(items) { doc in
                        SelectableRecordCard(isSelected: selectedDocID == doc.id) {
                            selectedDocID = doc.id
                            Task { await loadDetail(doc.id) }
                        } content: {
                            DocumentListRowCard(state: state, doc: doc, compact: tier == .compact)
                        }
                        .id(doc.id)
                    }
                }
            }
        }
    }

    private func readerCanvas(_ detail: DocumentDetailResponse, metrics: ConsoleLayoutMetrics) -> some View {
        let fullMarkdown = detail.content ?? ""
        let tocItems = MarkdownParser.extractTOC(fullMarkdown)

        return ScrollViewReader { proxy in
            VStack(spacing: 0) {
                if let banner {
                    InlineFeedbackBanner(message: banner, kind: .info, onDismiss: { self.banner = nil })
                        .padding(.horizontal, DesignTokens.Spacing.md)
                        .padding(.vertical, DesignTokens.Spacing.xs)
                }

                HStack(spacing: 0) {
                    PinnedHeaderScrollCanvas(
                        maxWidth: CGFloat(metrics.readerMaxWidth),
                        coordinateSpaceName: "docReaderScroll"
                    ) {
                        heroHeader(detail, sectionCount: tocItems.count)
                    } content: {
                        Group {
                            if !state.docShowRawChunks, !fullMarkdown.isEmpty {
                                let renderedMarkdown = filteredMarkdownIfNeeded(fullMarkdown)
                                EditorialMarkdownView(
                                    markdown: renderedMarkdown,
                                    constrainWidth: true,
                                    maxWidth: CGFloat(metrics.readerMaxWidth),
                                    lang: state.language,
                                    anchorPrefix: state.docFindText.isEmpty ? "doc-block" : nil,
                                    suppressLeadingHeadingTitle: detail.document.title
                                )
                            } else {
                                LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                                    ForEach(detail.chunks) { chunk in
                                        SurfaceCard(title: "#\(chunk.chunkIndex + 1) \(chunk.headingPath)") {
                                            Text(chunk.content)
                                                .font(.system(.callout, design: .monospaced))
                                                .textSelection(.enabled)
                                        }
                                    }
                                }
                            }
                        }
                        .padding(.trailing, (!state.docShowRawChunks && !tocItems.isEmpty && !metrics.showPinnedTOC) ? 24 : 0)
                    } bodyOverlay: {
                        if !state.docShowRawChunks && !tocItems.isEmpty && !metrics.showPinnedTOC {
                            DocumentTOCMinimapOverlay(
                                state: state,
                                items: tocItems,
                                activeBlockIndex: activeBlockIndex,
                                canPin: metrics.canPinTOC,
                                onSelectBlock: { scrollToBlock($0, proxy: proxy) },
                                onPin: { state.isDocTOCPinned = true }
                            )
                        }
                    }
                    .onPreferenceChange(HeadingOffsetPreferenceKey.self) { offsets in
                        updateActiveHeading(offsets: offsets, tocItems: tocItems)
                    }

                    if !state.docShowRawChunks && !tocItems.isEmpty && metrics.showPinnedTOC {
                        Divider()
                        DocumentTOCView(
                            state: state,
                            items: tocItems,
                            activeBlockIndex: activeBlockIndex,
                            onSelectBlock: { scrollToBlock($0, proxy: proxy) },
                            onUnpin: { state.isDocTOCPinned = false }
                        )
                        .frame(width: 192)
                    }
                }
            }
        }
    }

    private func heroHeader(_ detail: DocumentDetailResponse, sectionCount: Int) -> some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            HStack(alignment: .top, spacing: DesignTokens.Spacing.md) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(detail.document.title)
                        .font(.title.bold())
                        .textSelection(.enabled)
                    Text(detail.document.sourcePath)
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
                Spacer(minLength: DesignTokens.Spacing.sm)
                VStack(alignment: .trailing, spacing: 5) {
                    HStack(spacing: DesignTokens.Spacing.xs) {
                        ExplorerGhostIconButton(
                            systemName: state.docShowRawChunks ? "doc.richtext" : "square.stack.3d.up",
                            helpText: state.t(state.docShowRawChunks ? "markdown.rendered" : "markdown.raw_chunks"),
                            isActive: state.docShowRawChunks
                        ) {
                            state.docShowRawChunks.toggle()
                        }
                        ExplorerGhostIconButton(
                            systemName: state.isFocusMode ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                            helpText: "\(state.t("nav.focus_mode")) (⌘⇧F)"
                        ) {
                            withAnimation(.easeInOut(duration: 0.18)) { state.isFocusMode.toggle() }
                        }
                        ExplorerGhostIconButton(
                            systemName: "trash",
                            helpText: state.t("common.delete"),
                            isDestructive: true
                        ) {
                            pendingDeleteDocID = detail.document.id
                        }
                    }
                    if !detail.document.updatedAt.isEmpty {
                        Text(XBrainFormatters.formatLocalTimestamp(detail.document.updatedAt))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.tertiary)
                    }
                }
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    StatusPill(
                        text: localizedDocKindLabel(detail.document.docKind, state: state),
                        color: docKindColor(detail.document.docKind)
                    )
                    StatusPill(
                        text: state.t("visibility.\(detail.document.visibility)"),
                        color: detail.document.visibility == "family" ? .green : .secondary,
                        systemImage: detail.document.visibility == "family" ? "house" : "lock"
                    )
                    if !detail.document.entityPath.isEmpty {
                        NamespaceTagChip(text: detail.document.entityPath)
                    }
                    KnowledgeSourcePill(source: detail.document.source, state: state)
                    if sectionCount > 0 {
                        NamespaceTagChip(text: String(format: state.t("docs.sections_count"), sectionCount))
                    }
                    if !detail.document.tags.isEmpty {
                        Divider().frame(height: 12)
                    }
                    ForEach(detail.document.tags, id: \.self) { tag in
                        NamespaceTagChip(text: "#\(tag)")
                    }
                }
            }
        }
        .padding(.top, (state.isFocusMode && !state.isConsoleFullScreen) ? DesignTokens.Spacing.lg : 0)
    }

    private func updateActiveHeading(offsets: [Int: CGFloat], tocItems: [MarkdownTOCItem]) {
        let mapped = offsets.mapValues { Double($0) }
        let nextActive = MarkdownTOCTracker.resolveActiveBlockIndex(
            tocItems: tocItems,
            visibleOffsets: mapped,
            currentActive: activeBlockIndex
        )
        if nextActive != activeBlockIndex { activeBlockIndex = nextActive }
    }

    private func scrollToBlock(_ blockIndex: Int, proxy: ScrollViewProxy) {
        activeBlockIndex = blockIndex
        let target = "doc-block-\(blockIndex)"
        if reduceMotion { proxy.scrollTo(target, anchor: .top) }
        else { withAnimation(.easeInOut(duration: 0.2)) { proxy.scrollTo(target, anchor: .top) } }
    }

    private func filteredMarkdownIfNeeded(_ markdown: String) -> String {
        let q = state.docFindText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return markdown }
        let matched = markdown.split(separator: "\n").filter { $0.lowercased().contains(q) }
        return matched.isEmpty ? markdown : matched.map(String.init).joined(separator: "\n\n")
    }

    private func docKindColor(_ kind: String) -> Color {
        switch kind.lowercased() {
        case "roadmap": return .purple
        case "spec": return .accentColor
        case "runbook": return .orange
        default: return .teal
        }
    }

    private func applyDeepLink() async {
        guard case let .document(sourcePath, title) = state.pendingDeepLink else { return }
        state.pendingDeepLink = nil
        if documents.isEmpty { await loadDocuments() }
        if let match = documents.first(where: { $0.sourcePath == sourcePath || ($0.title == title && title != nil) }) {
            selectedDocID = match.id
            await loadDetail(match.id)
        }
    }

    private func loadDocuments() async {
        isLoading = true
        defer { isLoading = false }
        let localQ = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        let q = localQ.isEmpty ? state.scopedQuery(for: .documents) : localQ
        do {
            documents = try await state.apiClient.listDocuments(query: q.isEmpty ? nil : q)
            if q.isEmpty {
                state.updateCounts(documents: documents.count)
            }
            if selectedDocID == nil { selectedDocID = documents.first?.id }
            if let sid = selectedDocID, docDetail?.document.id != sid { await loadDetail(sid) }
        } catch { banner = error.localizedDescription }
    }

    private func loadDetail(_ id: String) async {
        do {
            let detail = try await state.apiClient.fetchDocumentDetail(id: id)
            docDetail = detail
            activeBlockIndex = MarkdownParser.extractTOC(detail.content ?? "").first?.blockIndex
            state.setBreadcrumb(detail.document.title, monospaced: false)
        } catch { banner = error.localizedDescription }
    }

    private func deleteDoc(_ id: String) async {
        do {
            try await state.apiClient.deleteDocument(id: id)
            selectedDocID = nil; docDetail = nil; state.setBreadcrumb(nil)
            await loadDocuments()
        } catch { banner = error.localizedDescription }
    }
}
