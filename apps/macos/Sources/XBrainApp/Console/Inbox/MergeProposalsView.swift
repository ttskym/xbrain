import SwiftUI
import XBrainKit

/// Review queue for memory-merge proposals: show original entries, conflicts, and the editable merged draft.
public struct MergeProposalsView: View {
    @Bindable var state: AppState

    @State private var proposals: [MergeProposal] = []
    @State private var total: Int = 0
    @State private var isLoading: Bool = false
    @State private var selectedID: String?
    @State private var draft: String = ""
    @State private var isBusy: Bool = false
    @State private var banner: String?
    @State private var bannerIsError: Bool = false
    @State private var pendingDelete: MergeProposal?

    public init(state: AppState) {
        self.state = state
    }

    private var selected: MergeProposal? {
        proposals.first(where: { $0.id == selectedID })
    }

    private var draftIsEdited: Bool {
        guard let sel = selected else { return false }
        return draft != (sel.proposedContent ?? "")
    }

    private var draftIsBlank: Bool {
        draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    public var body: some View {
        VStack(spacing: 0) {
            if let banner {
                InlineFeedbackBanner(message: banner, kind: bannerIsError ? .error : .info, onDismiss: { self.banner = nil }, copyLabel: state.t("merge.copy"))
                    .padding(.horizontal, DesignTokens.Spacing.md)
                    .padding(.vertical, DesignTokens.Spacing.xs)
            }

            if proposals.isEmpty && !isLoading {
                EmptyStateView(
                    title: state.t("merge.empty_title"),
                    systemImage: "arrow.triangle.merge",
                    description: state.t("merge.empty_desc"),
                    actionTitle: state.t("common.refresh"),
                    action: { Task { await load(reset: true) } }
                )
            } else {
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
                            queueList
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
                            if let sel = selected {
                                MergeProposalDetailView(
                                    state: state,
                                    proposal: sel,
                                    draft: $draft,
                                    isBusy: isBusy,
                                    draftIsEdited: draftIsEdited,
                                    draftIsBlank: draftIsBlank,
                                    onDeleteSources: { pendingDelete = sel },
                                    onReject: { Task { await resolve(sel, action: "reject") } },
                                    onApprove: { Task { await resolve(sel, action: "approve") } }
                                )
                            } else {
                                EmptyStateView(title: state.t("merge.no_selection"), systemImage: "arrow.triangle.merge")
                            }
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task { await load(reset: true) }
        .onChange(of: state.silentRefreshTick) { _, _ in Task { await load(reset: true) } }
        .alert(state.t("merge.delete_sources_title"), isPresented: Binding(get: { pendingDelete != nil }, set: { if !$0 { pendingDelete = nil } })) {
            Button(state.t("merge.delete_sources_confirm"), role: .destructive) {
                if let p = pendingDelete {
                    Task { await deleteSources(p) }
                }
                pendingDelete = nil
            }
            Button(state.t("common.cancel"), role: .cancel) { pendingDelete = nil }
        } message: {
            Text(String(format: state.t("merge.delete_sources_body"), pendingDelete?.sources.count ?? 0))
        }
    }

    private var queueList: some View {
        VStack(spacing: 0) {
            RecordCardListScroll(
                ids: proposals.map(\.id),
                selectedID: selectedID,
                onSelect: { id in
                    if let p = proposals.first(where: { $0.id == id }) {
                        selectProposal(p)
                    }
                }
            ) {
                ForEach(proposals) { p in
                    SelectableRecordCard(isSelected: selectedID == p.id) {
                        selectProposal(p)
                    } content: {
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 6) {
                                StatusPill(text: state.t("merge.status.\(p.status.rawValue)"), color: statusColor(p.status))
                                Spacer()
                                Text(XBrainFormatters.formatLocalTimestamp(p.createdAt ?? ""))
                                    .font(.caption2.monospacedDigit())
                                    .foregroundStyle(.tertiary)
                            }
                            Text(p.sources.first?.text ?? p.reason)
                                .font(.subheadline.weight(.medium))
                                .lineLimit(1)
                            if !p.reason.isEmpty {
                                Text(p.reason)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }
                            HStack(spacing: 8) {
                                Text(state.t(p.signalKindLabelKey))
                                    .font(.caption2)
                                    .foregroundStyle(.tertiary)
                                if let d = p.distance {
                                    Text("d=\(String(format: "%.3f", d))")
                                        .font(.caption2.monospacedDigit())
                                        .foregroundStyle(.tertiary)
                                }
                                Spacer()
                                Text("\(p.sources.count) \(state.t("merge.sources_count"))")
                                    .font(.caption2)
                                    .foregroundStyle(.tertiary)
                            }
                        }
                    }
                    .id(p.id)
                }
            }

            if proposals.count < total {
                Divider()
                Button("\(state.t("merge.load_more")) (\(proposals.count)/\(total))") {
                    Task { await load(reset: false) }
                }
                .buttonStyle(.borderless)
                .padding(DesignTokens.Spacing.xs)
            }
        }
    }

    private func selectProposal(_ p: MergeProposal) {
        selectedID = p.id
        draft = p.proposedContent ?? ""
        state.setBreadcrumb(p.sources.first?.text ?? p.id, monospaced: false)
    }

    private func statusColor(_ status: MergeProposalStatus) -> Color {
        switch status {
        case .pending: return .blue
        case .needsDecision: return .red
        case .approved: return .green
        case .rejected: return .secondary
        case .superseded: return .gray
        }
    }

    private func load(reset: Bool) async {
        isLoading = true
        defer { isLoading = false }
        do {
            let offset = reset ? 0 : proposals.count
            let page = try await state.apiClient.listMergeProposals(status: "open", limit: 50, offset: offset)
            if reset {
                proposals = page.items
            } else {
                let existing = Set(proposals.map(\.id))
                proposals.append(contentsOf: page.items.filter { !existing.contains($0.id) })
            }
            total = page.total
            state.pendingMergeProposals = total
            if selectedID == nil || !proposals.contains(where: { $0.id == selectedID }) {
                selectedID = proposals.first?.id
            }
            if let sel = selected {
                selectProposal(sel)
            } else {
                state.setBreadcrumb(nil)
            }
        } catch {
            banner = error.localizedDescription
            bannerIsError = true
        }
    }

    private func resolve(_ p: MergeProposal, action: String) async {
        isBusy = true
        defer { isBusy = false }
        do {
            _ = try await state.apiClient.resolveMergeProposal(id: p.id, action: action, overrideContent: action == "approve" && draftIsEdited ? draft : nil)
            bannerIsError = false
            await load(reset: true)
        } catch {
            banner = error.localizedDescription
            bannerIsError = true
            if let api = error as? APIError, case .httpStatus(409, _) = api {
                if api.code == "source_archived" { banner = state.t("merge.source_archived") }
                await load(reset: true)
            }
        }
    }

    private func deleteSources(_ p: MergeProposal) async {
        isBusy = true
        defer { isBusy = false }
        do {
            _ = try await state.apiClient.deleteMergeSources(id: p.id)
            bannerIsError = false
            await load(reset: true)
        } catch {
            banner = error.localizedDescription
            bannerIsError = true
        }
    }
}
