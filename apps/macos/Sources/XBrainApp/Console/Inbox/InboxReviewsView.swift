import SwiftUI
import XBrainKit

public struct InboxReviewsView: View {
    @Bindable var state: AppState

    @State private var reviews: [PendingReview] = []
    @State private var totalReviews: Int = 0
    @State private var isLoading: Bool = false
    @State private var selectedID: String?
    @State private var editedProposal: String = ""
    @State private var isBusy: Bool = false
    @State private var banner: String?
    @State private var showBulkLegacyConfirm: Bool = false
    @State private var showBulkLoadedConfirm: Bool = false

    public init(state: AppState) {
        self.state = state
    }

    private var selectedReview: PendingReview? {
        reviews.first(where: { $0.id == selectedID })
    }

    public var body: some View {
        VStack(spacing: 0) {
            if let banner {
                InlineFeedbackBanner(message: banner, kind: .info, onDismiss: { self.banner = nil })
                    .padding(.horizontal, DesignTokens.Spacing.md)
                    .padding(.vertical, DesignTokens.Spacing.xs)
            }

            if reviews.isEmpty && !isLoading {
                EmptyStateView(
                    title: state.t("inbox.zero_title"),
                    systemImage: "tray",
                    description: state.t("inbox.zero_desc"),
                    actionTitle: state.t("common.refresh"),
                    action: { Task { await loadReviews(reset: true) } }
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
                            if let rev = selectedReview {
                                ReviewDiffCanvasView(
                                    state: state,
                                    review: rev,
                                    editedProposal: $editedProposal,
                                    isBusy: isBusy,
                                    onApprove: { content in Task { await resolve(rev, action: "approve", overrideContent: content) } },
                                    onReject: { Task { await resolve(rev, action: "reject", overrideContent: nil) } },
                                    onRejectAllForKey: { key in Task { await bulkReject(targetKey: key) } }
                                )
                            } else {
                                EmptyStateView(title: state.t("truths.pending_queue"), systemImage: "doc.text.magnifyingglass")
                            }
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task { await loadReviews(reset: true) }
        .onChange(of: state.silentRefreshTick) { _, _ in Task { await loadReviews(reset: true) } }
        .confirmationDialog(state.t("truths.bulk_reject_legacy"), isPresented: $showBulkLegacyConfirm, titleVisibility: .visible) {
            Button(state.t("truths.bulk_reject_legacy"), role: .destructive) {
                Task { await bulkReject(legacyOnly: true) }
            }
            Button(state.t("common.cancel"), role: .cancel) {}
        }
        .confirmationDialog("\(state.t("truths.bulk_reject_loaded")) (\(reviews.count))", isPresented: $showBulkLoadedConfirm, titleVisibility: .visible) {
            Button("\(state.t("truths.bulk_reject_loaded")) (\(reviews.count))", role: .destructive) {
                Task { await bulkReject(reviewIDs: reviews.map(\.id)) }
            }
            Button(state.t("common.cancel"), role: .cancel) {}
        }
    }

    private var queueList: some View {
        VStack(spacing: 0) {
            RecordCardListScroll(
                ids: reviews.map(\.id),
                selectedID: selectedID,
                onSelect: { id in
                    if let rev = reviews.first(where: { $0.id == id }) {
                        selectReview(rev)
                    }
                }
            ) {
                ForEach(reviews) { rev in
                    SelectableRecordCard(isSelected: selectedID == rev.id) {
                        selectReview(rev)
                    } content: {
                        VStack(alignment: .leading, spacing: 5) {
                            HStack(spacing: 6) {
                                StatusPill(
                                    text: state.t(rev.reviewKind == .create ? "inbox.kind.create" : "inbox.kind.update"),
                                    color: rev.reviewKind == .create ? .accentColor : .orange
                                )
                                .fixedSize()
                                if rev.kind != "entities" {
                                    StatusPill(
                                        text: localizedTruthKind(rev.kind),
                                        color: rev.kind == "preferences" ? .orange : .purple
                                    )
                                    .fixedSize()
                                }
                                Spacer(minLength: 4)
                            }
                            if let title = rev.currentTitle, !title.isEmpty {
                                Text(title)
                                    .font(.subheadline.weight(.semibold))
                                    .lineLimit(1)
                                Text(rev.targetKey)
                                    .font(.caption.monospaced())
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            } else {
                                Text(rev.targetKey)
                                    .font(.subheadline.monospaced().weight(.semibold))
                                    .lineLimit(1)
                            }
                            if !rev.reason.isEmpty {
                                Text(rev.reason)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }
                            Text(XBrainFormatters.formatLocalTimestamp(rev.createdAt))
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.tertiary)
                                .lineLimit(1)
                        }
                    }
                    .id(rev.id)
                }
            }

            if reviews.count < totalReviews {
                Divider()
                Button("\(state.t("truths.load_more")) (\(reviews.count)/\(totalReviews))") {
                    Task { await loadReviews(reset: false) }
                }
                .buttonStyle(.borderless)
                .padding(DesignTokens.Spacing.xs)
            }
        }
    }

    private func localizedTruthKind(_ kind: String) -> String {
        switch kind {
        case "preferences": return state.t("truths.kind.preferences")
        case "profile": return state.t("truths.kind.profile")
        case "entities": return state.t("truths.kind.entities")
        default: return kind
        }
    }

    private func selectReview(_ rev: PendingReview) {
        selectedID = rev.id
        editedProposal = rev.proposedContent
        state.setBreadcrumb(rev.targetKey, monospaced: true)
    }

    private func loadReviews(reset: Bool) async {
        isLoading = true
        defer { isLoading = false }
        do {
            let offset = reset ? 0 : reviews.count
            let page = try await state.apiClient.listPendingReviews(limit: 50, offset: offset)
            if reset {
                reviews = page.pending
            } else {
                let existing = Set(reviews.map(\.id))
                reviews.append(contentsOf: page.pending.filter { !existing.contains($0.id) })
            }
            totalReviews = page.total
            state.updateCounts(pendingReviews: page.total)
            if selectedID == nil || !reviews.contains(where: { $0.id == selectedID }) {
                selectedID = reviews.first?.id
            }
            if let sel = selectedReview {
                selectReview(sel)
            } else {
                state.setBreadcrumb(nil)
            }
        } catch {
            banner = error.localizedDescription
        }
    }

    private func resolve(_ rev: PendingReview, action: String, overrideContent: String?) async {
        isBusy = true
        defer { isBusy = false }
        do {
            try await state.apiClient.resolveReview(id: rev.id, action: action, overrideContent: overrideContent)
            reviews.removeAll { $0.id == rev.id }
            totalReviews = max(0, totalReviews - 1)
            state.updateCounts(pendingReviews: totalReviews)
            selectedID = reviews.first?.id
            if let sel = selectedReview {
                selectReview(sel)
            } else {
                state.setBreadcrumb(nil)
            }
            if reviews.isEmpty && totalReviews > 0 {
                await loadReviews(reset: true)
            }
        } catch {
            banner = error.localizedDescription
        }
    }

    private func bulkReject(reviewIDs: [String]? = nil, targetKey: String? = nil, legacyOnly: Bool = false) async {
        isBusy = true
        defer { isBusy = false }
        do {
            let count = try await state.apiClient.bulkRejectReviews(
                reviewIDs: reviewIDs,
                targetKey: targetKey,
                legacyEmptyReasonOnly: legacyOnly
            )
            banner = "Rejected \(count) item(s)"
            await loadReviews(reset: true)
        } catch {
            banner = error.localizedDescription
        }
    }
}
