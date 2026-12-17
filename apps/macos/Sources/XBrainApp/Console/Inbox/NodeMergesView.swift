import SwiftUI
import XBrainKit

public struct NodeMergesView: View {
    @Bindable var state: AppState
    @State private var proposals: [NodeMergeProposal] = []
    @State private var isLoading = false
    @State private var isBusy = false
    @State private var banner: (message: String, kind: InlineFeedbackBanner.Kind)?
    @State private var expandedIDs: Set<String> = []
    @State private var loadingCompareIDs: Set<String> = []
    @State private var comparisons: [String: (source: ScopeDetailResponse, target: ScopeDetailResponse)] = [:]

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.xs) {
                Spacer()

                ExplorerGhostIconButton(
                    systemName: "wand.and.stars",
                    helpText: state.t("node_merge.discover")
                ) {
                    Task { await discover() }
                }
                .disabled(isBusy || isLoading)

                if isLoading {
                    ProgressView().controlSize(.small)
                        .frame(width: 28, height: 28)
                } else {
                    ExplorerGhostIconButton(
                        systemName: "arrow.clockwise",
                        helpText: state.t("common.refresh")
                    ) {
                        Task { await load() }
                    }
                }
            }
            .padding(.horizontal, DesignTokens.Spacing.xl)
            .padding(.vertical, DesignTokens.Spacing.xs)

            if let banner {
                InlineFeedbackBanner(message: banner.message, kind: banner.kind) {
                    self.banner = nil
                }
                .padding(.horizontal, DesignTokens.Spacing.md)
                .padding(.top, DesignTokens.Spacing.sm)
            }

            if proposals.isEmpty && !isLoading {
                EmptyStateView(
                    title: state.t("node_merge.empty"),
                    systemImage: "arrow.triangle.merge"
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(DesignTokens.Surface.canvas)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                        ForEach(proposals) { proposal in
                            proposalCard(proposal)
                        }
                    }
                    .frame(maxWidth: DesignTokens.Editorial.readerWideMaxWidth, alignment: .leading)
                    .padding(DesignTokens.Spacing.lg)
                    .frame(maxWidth: .infinity, alignment: .center)
                }
                .background(DesignTokens.Surface.canvas)
            }
        }
        .background(DesignTokens.Surface.canvas)
        .task {
            await load()
        }
        .onChange(of: state.silentRefreshTick) { _, _ in
            Task { await load() }
        }
    }

    private func proposalCard(_ proposal: NodeMergeProposal) -> some View {
        let isExpanded = expandedIDs.contains(proposal.id)
        return SurfaceCard {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                HStack(spacing: 8) {
                    Text(proposal.sourcePath)
                        .font(.headline.monospaced())
                    Image(systemName: "arrow.right")
                        .foregroundStyle(.secondary)
                    Text(proposal.targetPath)
                        .font(.headline.monospaced())
                        .foregroundStyle(Color.accentColor)
                    Spacer()
                    StatusPill(
                        text: "\(state.t("node_merge.similarity")) \(Int((proposal.similarity * 100).rounded()))%",
                        color: .teal
                    )
                }

                if !proposal.reason.isEmpty {
                    Text(proposal.reason)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }

                if isExpanded {
                    comparisonGrid(for: proposal)
                }

                HStack(spacing: DesignTokens.Spacing.sm) {
                    Button {
                        toggleComparison(for: proposal)
                    } label: {
                        Label(
                            state.t("node_merge.compare_toggle"),
                            systemImage: isExpanded ? "chevron.up" : "chevron.down"
                        )
                        .font(.caption.weight(.medium))
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)

                    Spacer()

                    Button(state.t("merge.reject")) {
                        Task { await resolve(proposal, action: "reject") }
                    }
                    .buttonStyle(.bordered)
                    .disabled(isBusy)

                    Button(state.t("merge.approve")) {
                        Task { await resolve(proposal, action: "approve") }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isBusy)
                }
            }
        }
    }

    @ViewBuilder
    private func comparisonGrid(for proposal: NodeMergeProposal) -> some View {
        if loadingCompareIDs.contains(proposal.id) {
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text(state.t("common.refresh"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            .padding(.vertical, 6)
        } else if let pair = comparisons[proposal.id] {
            HStack(alignment: .top, spacing: DesignTokens.Spacing.md) {
                nodeSummaryColumn(
                    title: state.t("node_merge.compare_source"),
                    detail: pair.source,
                    accent: .orange
                )
                Divider()
                nodeSummaryColumn(
                    title: state.t("node_merge.compare_target"),
                    detail: pair.target,
                    accent: .accentColor
                )
            }
            .padding(DesignTokens.Spacing.sm)
            .background(DesignTokens.Surface.control)
            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
        }
    }

    private func nodeSummaryColumn(title: String, detail: ScopeDetailResponse, accent: Color) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(accent)

            Text(
                "\(state.t("explorer.section.truths")): \(detail.truths.count)  ·  "
                + "\(state.t("explorer.section.documents")): \(detail.documents.count)  ·  "
                + "\(state.t("explorer.section.memories")): \(detail.memories.count)"
            )
            .font(.caption2.monospacedDigit())
            .foregroundStyle(.secondary)

            ForEach(detail.truths.prefix(2)) { t in
                Text("• \(t.title)")
                    .font(.caption)
                    .lineLimit(1)
            }
            ForEach(detail.documents.prefix(2)) { d in
                Text("• \(d.title)")
                    .font(.caption)
                    .lineLimit(1)
            }
            ForEach(detail.memories.prefix(2)) { m in
                Text("• \(m.content)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func toggleComparison(for proposal: NodeMergeProposal) {
        if expandedIDs.contains(proposal.id) {
            expandedIDs.remove(proposal.id)
            return
        }
        expandedIDs.insert(proposal.id)
        guard comparisons[proposal.id] == nil else { return }
        Task {
            loadingCompareIDs.insert(proposal.id)
            defer { loadingCompareIDs.remove(proposal.id) }
            do {
                async let src = state.apiClient.fetchScopeDetail(entityPath: proposal.sourcePath)
                async let dst = state.apiClient.fetchScopeDetail(entityPath: proposal.targetPath)
                let pair = try await (src, dst)
                comparisons[proposal.id] = pair
            } catch {
                banner = (error.localizedDescription, .error)
            }
        }
    }

    private func load() async {
        isLoading = true
        defer { isLoading = false }
        do {
            proposals = try await state.apiClient.listNodeMerges(status: "pending")
            state.pendingNodeMerges = proposals.count
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func discover() async {
        isBusy = true
        defer { isBusy = false }
        do {
            let created = try await state.apiClient.discoverNodeMerges()
            await load()
            banner = (String(format: state.t("node_merge.discovered_banner"), created), .info)
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func resolve(_ proposal: NodeMergeProposal, action: String) async {
        isBusy = true
        defer { isBusy = false }
        do {
            try await state.apiClient.resolveNodeMerge(id: proposal.id, action: action)
            comparisons.removeValue(forKey: proposal.id)
            expandedIDs.remove(proposal.id)
            await load()
            await state.refreshOverview(silent: true)
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }
}
