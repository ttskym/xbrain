import SwiftUI
import XBrainKit

struct ExplorerDocumentInlineReaderView: View {
    @Bindable var state: AppState
    let summary: DocumentSummary
    let onBack: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var docDetail: DocumentDetailResponse?
    @State private var activeBlockIndex: Int?
    @State private var isLoading = true
    @State private var errorText: String?

    private func docKindColor(_ kind: String) -> Color {
        switch kind.lowercased() {
        case "roadmap": return .purple
        case "spec": return .accentColor
        case "runbook": return .orange
        default: return .teal
        }
    }

    var body: some View {
        Group {
            if isLoading && docDetail == nil {
                VStack(spacing: 10) {
                    ProgressView()
                    Text(state.t("common.loading"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(DesignTokens.Surface.canvas)
            } else if let errorText, docDetail == nil {
                VStack(spacing: DesignTokens.Spacing.md) {
                    HStack {
                        Spacer()
                        backButton
                    }
                    InlineFeedbackBanner(message: errorText, kind: .error) {
                        self.errorText = nil
                    }
                    Spacer()
                }
                .padding(DesignTokens.Spacing.xl)
                .background(DesignTokens.Surface.canvas)
            } else if let detail = docDetail {
                readerCanvas(detail)
            }
        }
        .task(id: summary.id) {
            await loadDetail()
        }
    }

    private var backButton: some View {
        ExplorerGhostIconButton(
            systemName: "xmark",
            helpText: state.t("explorer.back_to_list"),
            action: onBack
        )
    }

    private func readerCanvas(_ detail: DocumentDetailResponse) -> some View {
        let fullMarkdown = detail.content ?? detail.chunks.map(\.content).joined(separator: "\n\n")
        let tocItems = MarkdownParser.extractTOC(fullMarkdown)
        let readerWidth = DesignTokens.Editorial.readerMaxWidth

        return ScrollViewReader { proxy in
            PinnedHeaderScrollCanvas(
                maxWidth: readerWidth,
                coordinateSpaceName: "explorerDocReaderScroll"
            ) {
                heroHeader(detail, sectionCount: tocItems.count)
            } content: {
                Group {
                    if !fullMarkdown.isEmpty {
                        EditorialMarkdownView(
                            markdown: fullMarkdown,
                            constrainWidth: true,
                            maxWidth: readerWidth,
                            lang: state.language,
                            anchorPrefix: "explorer-doc-block",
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
                .padding(.trailing, !tocItems.isEmpty ? 24 : 0)
            } bodyOverlay: {
                if !tocItems.isEmpty {
                    DocumentTOCMinimapOverlay(
                        state: state,
                        items: tocItems,
                        activeBlockIndex: activeBlockIndex,
                        canPin: false,
                        onSelectBlock: { scrollToBlock($0, proxy: proxy) },
                        onPin: {}
                    )
                }
            }
            .onPreferenceChange(HeadingOffsetPreferenceKey.self) { offsets in
                let mapped = offsets.mapValues { Double($0) }
                let nextActive = MarkdownTOCTracker.resolveActiveBlockIndex(
                    tocItems: tocItems,
                    visibleOffsets: mapped,
                    currentActive: activeBlockIndex
                )
                if nextActive != activeBlockIndex { activeBlockIndex = nextActive }
            }
        }
        .background(DesignTokens.Surface.canvas)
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
                            systemName: state.isFocusMode ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                            helpText: "\(state.t("nav.focus_mode")) (⌘⇧F)"
                        ) {
                            withAnimation(.easeInOut(duration: 0.18)) { state.isFocusMode.toggle() }
                        }
                        ExplorerGhostIconButton(
                            systemName: "arrow.up.right",
                            helpText: state.t("explorer.open_in_docs")
                        ) {
                            state.openDeepLink(.document(sourcePath: detail.document.sourcePath, title: detail.document.title))
                        }
                        backButton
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
                    if !detail.document.entityPath.isEmpty {
                        NamespaceTagChip(text: detail.document.entityPath)
                    }
                    KnowledgeSourcePill(source: detail.document.source, state: state)
                    if sectionCount > 0 {
                        NamespaceTagChip(text: String(format: state.t("docs.sections_count"), sectionCount))
                    }
                    ForEach(detail.document.tags, id: \.self) { tag in
                        NamespaceTagChip(text: "#\(tag)")
                    }
                }
            }
        }
        .padding(.top, (state.isFocusMode && !state.isConsoleFullScreen) ? DesignTokens.Spacing.lg : 0)
    }

    private func scrollToBlock(_ blockIndex: Int, proxy: ScrollViewProxy) {
        activeBlockIndex = blockIndex
        let target = "explorer-doc-block-\(blockIndex)"
        if reduceMotion { proxy.scrollTo(target, anchor: .top) }
        else { withAnimation(.easeInOut(duration: 0.2)) { proxy.scrollTo(target, anchor: .top) } }
    }

    private func loadDetail() async {
        isLoading = true
        errorText = nil
        defer { isLoading = false }
        do {
            let detail = try await state.apiClient.fetchDocumentDetail(id: summary.id)
            docDetail = detail
            let md = detail.content ?? ""
            activeBlockIndex = MarkdownParser.extractTOC(md).first?.blockIndex
        } catch {
            errorText = error.localizedDescription
        }
    }
}
