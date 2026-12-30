import SwiftUI
import XBrainKit

struct ConsoleSidebarView: View {
    @Bindable var state: AppState
    let isRail: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                    navGroup(title: state.t("nav.group.by_entity"), items: ConsoleSection.entityGroup)
                    navGroup(title: state.t("nav.group.by_type"), items: ConsoleSection.typeGroup)
                    navGroup(title: state.t("nav.group.triage_ops"), items: ConsoleSection.triageOpsGroup)
                }
                .padding(.horizontal, DesignTokens.Spacing.xs)
                .padding(.top, state.isConsoleFullScreen ? 8 : 34)
                .padding(.bottom, DesignTokens.Spacing.xs)
            }

            sidebarUtilityFooter
            Divider()
            footerStatus
        }
        .frame(width: isRail ? (state.isConsoleFullScreen ? 52 : 76) : 176)
        .frame(maxHeight: .infinity)
        .background(.regularMaterial)
    }

    private func navGroup(title: String, items: [ConsoleSection]) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            if !isRail {
                Text(title)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 10)
                    .padding(.bottom, 2)
            }
            ForEach(items) { section in
                navRow(section)
            }
        }
    }

    private func navRow(_ section: ConsoleSection) -> some View {
        let isSelected = state.selectedSection == section
        return Button {
            state.selectedSection = section
        } label: {
            HStack(spacing: 8) {
                Image(systemName: section.symbol)
                    .font(.system(size: 13, weight: isSelected ? .semibold : .regular))
                    .frame(width: 18)
                    .overlay(alignment: .topTrailing) {
                        if isRail {
                            railMicroBadge(for: section)
                        }
                    }
                if !isRail {
                    Text(section.title(lang: state.language))
                        .font(.subheadline.weight(isSelected ? .semibold : .regular))
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Spacer(minLength: 4)
                    badgeView(for: section)
                }
            }
            .foregroundStyle(isSelected ? Color.accentColor : Color.primary)
            .padding(.horizontal, isRail ? 0 : 10)
            .padding(.vertical, 7)
            .frame(maxWidth: .infinity, alignment: isRail ? .center : .leading)
            .background(isSelected ? Color.accentColor.opacity(0.14) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .contentShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
        .buttonStyle(.plain)
        .help(tooltipLabel(for: section))
    }

    private func tooltipLabel(for section: ConsoleSection) -> String {
        let base = section.title(lang: state.language)
        if section == .inbox {
            let reviews = state.overview?.counts.pendingReviews ?? 0
            let merges = state.pendingMergeProposals
            if reviews > 0 && merges > 0 {
                return "\(base) (\(state.t("inbox.tab.truths")) \(reviews) · \(state.t("inbox.tab.merges")) \(merges))"
            }
        }
        if let cnt = countValue(for: section), cnt > 0 {
            return "\(base) (\(cnt))"
        }
        return base
    }

    private func countValue(for section: ConsoleSection) -> Int? {
        switch section {
        case .explorer: return state.explorerNodeCount > 0 ? state.explorerNodeCount : nil
        case .documents: return state.overview?.counts.documents
        case .truths: return state.overview?.counts.truths
        case .inbox:
            let a = state.overview?.counts.pendingReviews ?? 0
            return a + state.pendingMergeProposals
        case .workingContext: return state.overview?.counts.activeShortTermMemories
        default: return nil
        }
    }

    @ViewBuilder
    private func railMicroBadge(for section: ConsoleSection) -> some View {
        if (section == .inbox || section == .workingContext), let cnt = countValue(for: section), cnt > 0 {
            let color: Color = section == .inbox ? .orange : .teal
            Text(cnt > 99 ? "99+" : "\(cnt)")
                .font(.system(size: 9, weight: .bold, design: .rounded).monospacedDigit())
                .foregroundStyle(.white)
                .fixedSize()
                .padding(.horizontal, 4)
                .padding(.vertical, 1)
                .background(color)
                .clipShape(Capsule())
                .offset(x: 12, y: -7)
        } else if section == .governance, let c = healthDotColor {
            Circle().fill(c).frame(width: 6, height: 6).offset(x: 6, y: -4)
        }
    }

    @ViewBuilder
    private func badgeView(for section: ConsoleSection) -> some View {
        if (section == .explorer || section == .documents || section == .truths), let cnt = countValue(for: section), cnt > 0 {
            Text("\(cnt)")
                .font(.caption2.weight(.semibold).monospacedDigit())
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .background(Color.primary.opacity(0.08))
                .foregroundStyle(.secondary)
                .clipShape(Capsule())
        } else if section == .inbox {
            let reviews = state.overview?.counts.pendingReviews ?? 0
            let merges = state.pendingMergeProposals
            let total = reviews + merges
            if total > 0 {
                let tint: Color = reviews > 0 ? .orange : .purple
                Text(total > 99 ? "99+" : "\(total)")
                    .font(.caption2.weight(.semibold).monospacedDigit())
                    .lineLimit(1)
                    .fixedSize()
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(tint.opacity(0.18))
                    .foregroundStyle(tint)
                    .clipShape(Capsule())
            }
        } else if section == .workingContext, let activeL0 = state.overview?.counts.activeShortTermMemories, activeL0 > 0 {
            Text("\(activeL0)")
                .font(.caption2.weight(.semibold).monospacedDigit())
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .background(Color.teal.opacity(0.18))
                .foregroundStyle(.teal)
                .clipShape(Capsule())
        } else if section == .governance, let c = healthDotColor {
            Circle().fill(c).frame(width: 7, height: 7)
        }
    }

    private var sidebarUtilityFooter: some View {
        Group {
            if isRail {
                VStack(spacing: 2) {
                    Button {
                        state.onToggleQuickBar?()
                    } label: {
                        Image(systemName: "magnifyingglass")
                            .font(.system(size: 13))
                            .frame(width: 36, height: 28)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .focusable(false)
                    .focusEffectDisabled()
                    .foregroundStyle(.secondary)
                    .help("\(state.t("nav.command_palette")) (⌘K)")

                    sidebarToggleButton
                }
                .frame(maxWidth: .infinity)
            } else {
                HStack(spacing: 6) {
                    Button {
                        state.onToggleQuickBar?()
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "magnifyingglass")
                                .font(.system(size: 13))
                                .foregroundStyle(.secondary)
                            Text("⌘K")
                                .font(.caption2.monospaced())
                                .foregroundStyle(.tertiary)
                        }
                        .padding(.horizontal, 10)
                        .frame(height: 28)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .focusable(false)
                    .focusEffectDisabled()
                    .help("\(state.t("nav.command_palette")) (⌘K)")

                    Spacer()

                    sidebarToggleButton
                }
            }
        }
        .padding(.horizontal, DesignTokens.Spacing.xs)
        .padding(.bottom, DesignTokens.Spacing.xxs)
    }

    private var sidebarToggleButton: some View {
        Button {
            if state.isFocusMode {
                state.isFocusMode = false
            } else {
                withAnimation(.easeInOut(duration: 0.18)) {
                    state.isSidebarRail.toggle()
                }
            }
        } label: {
            Image(systemName: "sidebar.left")
                .font(.system(size: 13))
                .foregroundStyle(.secondary)
                .frame(width: isRail ? 36 : 28, height: 28)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .focusable(false)
        .focusEffectDisabled()
        .keyboardShortcut("\\", modifiers: .command)
        .help("\(state.t("nav.toggle_sidebar")) (⌘\\)")
    }

    private var footerStatus: some View {
        Group {
            if isRail {
                VStack(spacing: 8) {
                    settingsButton
                    Circle()
                        .fill(engineDotColor)
                        .frame(width: 7, height: 7)
                        .help(engineLabel)
                }
                .padding(.vertical, 8)
                .frame(maxWidth: .infinity, alignment: .center)
            } else {
                HStack(spacing: 8) {
                    Circle()
                        .fill(engineDotColor)
                        .frame(width: 7, height: 7)
                    Text(engineLabel)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                    Spacer(minLength: 4)
                    settingsButton
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private var settingsButton: some View {
        Button {
            state.openSettings()
        } label: {
            Image(systemName: "gearshape")
                .font(.system(size: 13))
                .foregroundStyle(.secondary)
                .frame(width: isRail ? 36 : 24, height: 24)
                .overlay(alignment: .topTrailing) {
                    if state.availableUpdateVersion != nil {
                        Circle()
                            .fill(Color.orange)
                            .frame(width: 6, height: 6)
                            .offset(x: isRail ? -6 : -2, y: 3)
                    }
                }
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .focusable(false)
        .focusEffectDisabled()
        .accessibilityLabel(state.t("menu.settings"))
        .help(settingsTooltip)
    }

    private var settingsTooltip: String {
        if let ver = state.availableUpdateVersion {
            return String(format: state.t("settings.about.update_available_badge"), ver)
        }
        return "\(state.t("menu.settings")) (⌘,)"
    }

    private var healthDotColor: Color? {
        guard let ov = state.overview else { return state.connectionError == nil ? nil : .red }
        return ov.isSystemHealthy ? nil : .orange
    }

    private var engineDotColor: Color {
        if let ov = state.overview {
            return ov.isSystemHealthy ? .green : .orange
        }
        return state.connectionError == nil ? .green : .red
    }

    private var engineLabel: String {
        let prefix = state.serverMode == .local ? "sidebar.local" : "sidebar.remote"
        if let ov = state.overview {
            return state.t(ov.isSystemHealthy ? "\(prefix)_online" : "\(prefix)_degraded")
        }
        return state.t(state.connectionError == nil ? "\(prefix)_online" : "\(prefix)_offline")
    }
}
