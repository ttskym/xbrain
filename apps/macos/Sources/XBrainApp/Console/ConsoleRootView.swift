import SwiftUI
import XBrainKit

public struct ConsoleRootView: View {
    @Bindable var state: AppState

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        GeometryReader { geo in
            let isCompactWindow = geo.size.width < 760
            let effectiveRail = state.isSidebarRail || isCompactWindow

            HStack(spacing: 0) {
                if !state.isFocusMode {
                    ConsoleSidebarView(state: state, isRail: effectiveRail)
                    Divider()
                }
                detailContent
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .ignoresSafeArea(.container, edges: state.isConsoleFullScreen ? [] : .top)
    }

    @ViewBuilder
    private var detailContent: some View {
        switch state.selectedSection {
        case .explorer:
            ExplorerWorkspaceView(state: state)
        case .documents:
            DocumentReaderView(state: state)
        case .truths:
            TruthsBrowserView(state: state)
        case .memories:
            MemoriesTimelineView(state: state)
        case .events:
            EventsTimelineView(state: state)
        case .inbox:
            InboxWorkspaceView(state: state)
        case .workingContext:
            WorkingContextView(state: state)
        case .backlog:
            BacklogListView(state: state)
        case .integrations:
            IntegrationsView(state: state)
        case .governance:
            GovernanceWorkspaceView(state: state)
        }
    }
}
