import SwiftUI
import XBrainKit

public struct MemoriesSectionView: View {
    @Bindable var state: AppState
    @State private var eventsRefreshToken = 0
    @State private var eventsRollupToken = 0

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.sm) {
                Picker("", selection: $state.memoriesSubTab) {
                    Text(state.t("memories.tab.cases")).tag(0)
                    Text(state.t("memories.tab.events")).tag(1)
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 320)

                Spacer()

                if state.memoriesSubTab == 1 {
                    ExplorerGhostIconButton(
                        systemName: "sparkles",
                        helpText: state.t("events.rollup")
                    ) {
                        eventsRollupToken += 1
                    }

                    ExplorerGhostIconButton(
                        systemName: "arrow.clockwise",
                        helpText: state.t("common.refresh")
                    ) {
                        eventsRefreshToken += 1
                    }
                }
            }
            .padding(.horizontal, DesignTokens.Spacing.md)
            .padding(.vertical, DesignTokens.Spacing.sm)
            .background(DesignTokens.Surface.canvas)

            Divider()

            if state.memoriesSubTab == 0 {
                MemoriesTimelineView(state: state)
            } else {
                EventsTimelineView(
                    state: state,
                    refreshToken: eventsRefreshToken,
                    rollupToken: eventsRollupToken
                )
            }
        }
        .background(DesignTokens.Surface.canvas)
    }
}
