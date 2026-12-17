import SwiftUI
import XBrainKit

public struct GovernanceWorkspaceView: View {
    @Bindable var state: AppState
    @State private var costDays: Int = 7

    public init(state: AppState) {
        self.state = state
    }

    private var healthStatusText: String {
        guard let ov = state.overview else { return state.t("menu.status.offline") }
        return ov.isSystemHealthy ? state.t("health.summary_ok") : state.t("health.status_degraded")
    }

    private var healthStatusColor: Color {
        guard let ov = state.overview else { return .red }
        return ov.isSystemHealthy ? .green : .orange
    }

    private func tabMeta(_ tab: GovernanceTab) -> (symbol: String, color: Color) {
        switch tab {
        case .cost: return ("chart.bar", .accentColor)
        case .diagnostics: return ("waveform.path.ecg", healthStatusColor)
        case .policy: return ("shield", .purple)
        }
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.sm) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(GovernanceTab.visibleCases) { tab in
                            let active = state.governanceSubTab == tab
                            let meta = tabMeta(tab)
                            Button {
                                state.governanceSubTab = tab
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: meta.symbol)
                                        .font(.caption2)
                                        .foregroundStyle(active ? meta.color : .secondary)
                                    Text(tab.title(lang: state.language))
                                        .font(.caption.weight(active ? .semibold : .regular))
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(active ? meta.color.opacity(0.14) : DesignTokens.Surface.control)
                                .foregroundStyle(active ? meta.color : Color.primary)
                                .clipShape(Capsule())
                                .overlay(
                                    Capsule().stroke(active ? meta.color.opacity(0.35) : DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                Spacer(minLength: DesignTokens.Spacing.sm)
                StatusPill(text: healthStatusText, color: healthStatusColor)
                if state.governanceSubTab == .cost {
                    Menu {
                        Button("24h") { costDays = 1 }
                        Button("7d") { costDays = 7 }
                        Button("30d") { costDays = 30 }
                    } label: {
                        HStack(spacing: 4) {
                            Text(costDays == 1 ? "24h" : "\(costDays)d")
                                .font(.caption.monospacedDigit().weight(.medium))
                            Image(systemName: "chevron.down")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(DesignTokens.Surface.control)
                        .clipShape(Capsule())
                        .overlay(Capsule().stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1))
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                }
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

            Group {
                switch state.governanceSubTab {
                case .policy:
                    PolicyGovernanceView(state: state)
                case .cost:
                    ModelCostInsightsView(state: state, days: costDays)
                case .diagnostics:
                    DiagnosticsHealthView(state: state)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(DesignTokens.Surface.canvas)
    }
}
