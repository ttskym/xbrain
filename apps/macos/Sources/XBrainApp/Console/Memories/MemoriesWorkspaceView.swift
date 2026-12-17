import SwiftUI
import XBrainKit

public struct MemoriesWorkspaceView: View {
    @Bindable var state: AppState
    @State private var subTab: Int = 0

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.sm) {
                Picker("", selection: $subTab) {
                    Text(state.t("memories.tab")).tag(0)
                    Text(state.t("docs.tab")).tag(1)
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 280)

                Spacer()
            }
            .padding(.horizontal, DesignTokens.Spacing.md)
            .padding(.vertical, DesignTokens.Spacing.sm)

            Divider()

            if subTab == 0 {
                MemoriesTimelineView(state: state)
            } else {
                DocumentReaderView(state: state)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear { applyDeepLinkTab() }
        .onChange(of: state.pendingDeepLink) { _, _ in
            applyDeepLinkTab()
        }
    }

    private func applyDeepLinkTab() {
        guard let link = state.pendingDeepLink else { return }
        switch link {
        case .memory:
            subTab = 0
        case .document:
            subTab = 1
        default:
            break
        }
    }
}
