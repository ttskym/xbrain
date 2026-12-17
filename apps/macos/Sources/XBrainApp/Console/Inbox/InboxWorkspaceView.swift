import SwiftUI
import XBrainKit

public struct InboxWorkspaceView: View {
    @Bindable var state: AppState

    public init(state: AppState) {
        self.state = state
    }

    private var tabs: [(tab: InboxTab, title: String, count: Int, symbol: String, color: Color)] {
        [
            (.truths, state.t("inbox.tab.truths"), state.overview?.counts.pendingReviews ?? 0, "checkmark.seal", .orange),
            (.merges, state.t("inbox.tab.merges"), state.pendingMergeProposals, "arrow.triangle.merge", .purple),
            (.nodeMerges, state.t("inbox.tab.node_merges"), state.pendingNodeMerges, "point.3.connected.trianglepath.dotted", .accentColor),
        ]
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.sm) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(tabs, id: \.tab) { item in
                            let active = state.inboxTab == item.tab
                            Button {
                                state.inboxTab = item.tab
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: item.symbol)
                                        .font(.caption2)
                                        .foregroundStyle(active ? item.color : .secondary)
                                    Text(item.title)
                                        .font(.caption.weight(active ? .semibold : .regular))
                                    Text("\(item.count)")
                                        .font(.caption2.monospacedDigit())
                                        .foregroundStyle(active ? item.color : .secondary)
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(active ? item.color.opacity(0.16) : DesignTokens.Surface.cardTint)
                                        .clipShape(Capsule())
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(active ? item.color.opacity(0.14) : DesignTokens.Surface.control)
                                .foregroundStyle(active ? item.color : Color.primary)
                                .clipShape(Capsule())
                                .overlay(
                                    Capsule().stroke(active ? item.color.opacity(0.35) : DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                Spacer(minLength: DesignTokens.Spacing.sm)
                ExplorerGhostIconButton(
                    systemName: state.isFocusMode ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                    helpText: "\(state.t("nav.focus_mode")) (⌘⇧F)"
                ) {
                    withAnimation(.easeInOut(duration: 0.18)) { state.isFocusMode.toggle() }
                }
            }
            .padding(.horizontal, DesignTokens.Spacing.xl)
            .padding(.top, (state.isFocusMode && !state.isConsoleFullScreen) ? DesignTokens.Spacing.xl : DesignTokens.Spacing.md)
            .padding(.bottom, DesignTokens.Spacing.sm)
            .background(DesignTokens.Surface.canvas)

            Divider()

            switch state.inboxTab {
            case .truths:
                InboxReviewsView(state: state)
            case .merges:
                MergeProposalsView(state: state)
            case .nodeMerges:
                NodeMergesView(state: state)
            }
        }
        .background(DesignTokens.Surface.canvas)
    }
}
