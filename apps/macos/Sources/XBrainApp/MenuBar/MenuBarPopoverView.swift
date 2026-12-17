import AppKit
import XBrainKit
import SwiftUI

public struct MenuBarPopoverView: View {
    @Bindable var state: AppState
    let onClose: () -> Void

    public init(state: AppState, onClose: @escaping () -> Void) {
        self.state = state
        self.onClose = onClose
    }

    private var statusTitle: String {
        guard let ov = state.overview else { return state.t("menu.status.offline") }
        if ov.status == "ok" && !ov.alert.active {
            return state.t("menu.status.online")
        }
        return state.t("menu.status.degraded")
    }

    private var statusColor: Color {
        guard let ov = state.overview else { return .red }
        if ov.status == "ok" && !ov.alert.active { return .green }
        return .orange
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                HStack(spacing: 8) {
                    Circle().fill(statusColor).frame(width: 9, height: 9)
                    Text(statusTitle).font(.headline)
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel(String(format: state.t("a11y.menu.status"), statusTitle))
                Spacer()
                if state.isRefreshingOverview {
                    ProgressView().controlSize(.small)
                }
                Button {
                    Task { await state.refreshOverview() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(state.t("common.refresh"))
                .help(state.t("common.refresh"))
            }

            if let ov = state.overview {
                HStack(spacing: 12) {
                    healthPill(label: state.t("menu.postgres"), ok: ov.postgres == "ok")
                    healthPill(label: storageLabel(for: ov.storageBackend), ok: ov.storageOK)
                }

                let alerts = ov.alert.displayAlerts
                if ov.alert.active, !alerts.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Label(state.t("menu.active_alerts"), systemImage: "exclamationmark.triangle.fill")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(.orange)
                            Spacer()
                            Button(state.t("menu.view_details")) {
                                onClose()
                                state.openGovernance(tab: .diagnostics)
                            }
                            .buttonStyle(.borderless)
                            .font(.caption)
                        }
                        ForEach(Array(alerts.enumerated()), id: \.offset) { _, item in
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 4) {
                                    Text(item.key)
                                        .font(.caption2.monospaced().bold())
                                        .foregroundStyle(.orange)
                                    if let cnt = item.count, cnt > 1 {
                                        Text("×\(cnt)")
                                            .font(.caption2.monospaced())
                                            .foregroundStyle(.secondary)
                                    }
                                }
                                if let msg = item.message?.trimmingCharacters(in: .whitespacesAndNewlines), !msg.isEmpty {
                                    Text(msg)
                                        .font(.caption)
                                        .foregroundStyle(.primary)
                                        .lineLimit(4)
                                        .textSelection(.enabled)
                                }
                            }
                        }
                    }
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.orange.opacity(0.12))
                    .clipShape(RoundedRectangle(cornerRadius: 8))
                }

                if ov.counts.pendingReviews > 0 {
                    HStack {
                        Label(
                            "\(state.t("menu.pending_reviews")): \(ov.counts.pendingReviews)",
                            systemImage: "exclamationmark.bubble.fill"
                        )
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(.orange)
                        Spacer()
                        Button(state.t("menu.review_now")) {
                            onClose()
                            state.openConsole(section: .inbox, truthsSubTab: nil)
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                    }
                    .padding(8)
                    .background(Color.orange.opacity(0.1))
                    .clipShape(RoundedRectangle(cornerRadius: 8))
                }
            } else if let err = state.connectionError {
                Text(err)
                    .font(.caption)
                    .foregroundStyle(.red)
                    .lineLimit(3)
            }

            Divider()

            VStack(spacing: 6) {
                actionButton(title: "\(state.t("menu.open_quickbar")) (⌘K)", icon: "magnifyingglass") {
                    onClose()
                    state.onToggleQuickBar?()
                }

                actionButton(
                    title: state.isSyncingSessions ? state.t("menu.syncing") : state.t("menu.sync_sessions"),
                    icon: "arrow.triangle.2.circlepath"
                ) {
                    Task { await state.syncLocalSessions() }
                }
                .disabled(state.isSyncingSessions)

                if let syncMsg = state.lastSyncMessage, !syncMsg.isEmpty {
                    Text(syncMsg)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .lineLimit(2)
                }

                actionButton(title: state.t("menu.open_console"), icon: "macwindow") {
                    onClose()
                    state.openConsole(section: state.selectedSection, truthsSubTab: nil)
                }

                actionButton(title: "\(state.t("menu.settings")) (⌘,)", icon: "gearshape") {
                    onClose()
                    state.openSettings()
                }
            }

            Divider()

            HStack {
                if let ov = state.overview {
                    Text(String(format: state.t("menu.footer.summary"), ov.counts.truths, ov.counts.documents))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button(state.t("menu.quit")) {
                    NSApp.terminate(nil)
                }
                .buttonStyle(.borderless)
                .foregroundStyle(.secondary)
                .font(.caption)
            }
        }
        .padding(14)
        .frame(width: 330)
        .fixedSize(horizontal: false, vertical: true)
    }

    private func storageLabel(for backend: String) -> String {
        switch backend {
        case "nas": return state.t("menu.storage.nas")
        case "object_storage": return state.t("menu.storage.object")
        default: return state.t("menu.storage.local")
        }
    }

    private func healthPill(label: String, ok: Bool) -> some View {
        HStack(spacing: 5) {
            Circle().fill(ok ? Color.green : Color.red).frame(width: 7, height: 7)
            Text(label).font(.caption)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(Color.primary.opacity(0.05))
        .clipShape(Capsule())
        .accessibilityElement(children: .combine)
    }

    private func actionButton(title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack {
                Image(systemName: icon).frame(width: 18)
                Text(title)
                Spacer()
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.bordered)
        .controlSize(.regular)
    }
}
