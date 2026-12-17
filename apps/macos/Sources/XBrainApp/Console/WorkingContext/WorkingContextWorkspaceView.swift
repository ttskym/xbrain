import SwiftUI
import XBrainKit

public struct WorkingContextWorkspaceView: View {
    @Bindable var state: AppState

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.sm) {
                Picker("", selection: $state.workingContextSubTab) {
                    Text(state.t("stm.tab.active")).tag(0)
                    Text(state.t("stm.tab.backlog")).tag(1)
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 320)
                Spacer()
            }
            .padding(.horizontal, DesignTokens.Spacing.md)
            .padding(.vertical, DesignTokens.Spacing.sm)
            .background(DesignTokens.Surface.canvas)

            Divider()

            if state.workingContextSubTab == 0 {
                WorkingContextView(state: state)
            } else {
                BacklogListView(state: state)
            }
        }
        .background(DesignTokens.Surface.canvas)
    }
}
