import SwiftUI
import XBrainKit

public struct DiagnosticsHealthView: View {
    @Bindable var state: AppState

    @State private var failureDays: Int = 1
    @State private var ledger: LedgerResponse?
    @State private var expandedRoutes: Set<String> = []
    @State private var probingHops: Set<String> = []
    @State private var isProbingAll: Bool = false
    @State private var probeFeedback: [ModelProbeResult] = []
    @State private var loadError: String?

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                if let ov = state.overview {
                    probeCards(ov)
                    if ov.alert.active, !ov.alert.displayAlerts.isEmpty { alertsBox(ov) }
                } else if let err = state.connectionError {
                    Label(err, systemImage: "wifi.exclamationmark").font(.callout).foregroundStyle(.red)
                }

                if let ledger, !ledger.activeRoutes.isEmpty {
                    RouteTopologyCard(
                        state: state,
                        ledger: ledger,
                        expandedRoutes: $expandedRoutes,
                        probingHops: probingHops,
                        isProbingAll: isProbingAll,
                        probeFeedback: $probeFeedback,
                        onProbe: runProbe
                    )
                }

                if let ledger { failuresBox(ledger) }
                if let loadError { Text(loadError).font(.caption).foregroundStyle(.secondary) }
            }
            .frame(maxWidth: DesignTokens.Editorial.readerWideMaxWidth, alignment: .leading)
            .padding(DesignTokens.Spacing.lg)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .background(DesignTokens.Surface.canvas)
        .task {
            await state.refreshOverview()
            await loadLedger()
        }
        .onChange(of: state.silentRefreshTick) { _, _ in
            Task { await loadLedger() }
        }
    }

    private func probeCards(_ ov: OverviewResponse) -> some View {
        HStack(spacing: 12) {
            probeCard(title: state.t("health.probe.server"), value: state.t("health.probe.online"), ok: true, detail: state.serverURLString)
            probeCard(title: "PostgreSQL", value: ov.postgres == "ok" ? state.t("health.probe.ok") : state.t("health.probe.error"), ok: ov.postgres == "ok", detail: "pgvector")
            probeCard(
                title: storageBackendTitle(ov.storageBackend),
                value: ov.storageBackend == "nas" ? (ov.storageOK ? state.t("health.probe.mounted") : state.t("health.probe.unmounted")) : (ov.storageOK ? state.t("health.probe.ok") : state.t("health.probe.error")),
                ok: ov.storageOK,
                detail: ov.components.first(where: { $0.key == "storage" })?.detail ?? ""
            )
            SurfaceCard(padding: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text(state.t("health.probe.sync")).font(.caption).foregroundStyle(.secondary)
                        Spacer(minLength: 4)
                        if state.isSyncingSessions {
                            ProgressView().controlSize(.mini)
                        } else {
                            ExplorerGhostIconButton(
                                systemName: "arrow.triangle.2.circlepath",
                                helpText: state.t("health.probe.sync_now")
                            ) {
                                Task { await state.syncLocalSessions() }
                            }
                        }
                    }
                    HStack(spacing: 6) {
                        Circle().fill(state.isSyncingSessions ? Color.accentColor : Color.green).frame(width: 8, height: 8)
                        Text(state.isSyncingSessions ? state.t("menu.syncing") : state.t("health.probe.ok"))
                            .font(.callout.weight(.semibold))
                    }
                    Text(state.lastSyncMessage ?? " ")
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private func storageBackendTitle(_ backend: String) -> String {
        switch backend {
        case "nas": return state.t("menu.storage.nas")
        case "object_storage": return state.t("menu.storage.object")
        default: return state.t("menu.storage.local")
        }
    }

    private func probeCard(title: String, value: String, ok: Bool, detail: String) -> some View {
        SurfaceCard(padding: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.caption).foregroundStyle(.secondary)
                HStack(spacing: 6) {
                    Circle().fill(ok ? Color.green : Color.red).frame(width: 8, height: 8)
                    Text(value).font(.callout.weight(.semibold))
                }
                Text(detail.isEmpty ? " " : detail).font(.caption2.monospaced()).foregroundStyle(.secondary).lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func alertsBox(_ ov: OverviewResponse) -> some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 8) {
                Label(state.t("health.active_alerts"), systemImage: "exclamationmark.triangle.fill")
                    .font(.headline).foregroundStyle(.orange)
                ForEach(Array(ov.alert.displayAlerts.enumerated()), id: \.offset) { idx, item in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 8) {
                            Text(item.key).font(.callout.monospaced().bold()).foregroundStyle(.orange)
                            Spacer()
                            if let seen = item.lastSeenAt, !seen.isEmpty {
                                Text(XBrainFormatters.formatLocalTimestamp(seen)).font(.caption2.monospaced()).foregroundStyle(.secondary)
                            }
                        }
                        if let msg = item.message?.trimmingCharacters(in: .whitespacesAndNewlines), !msg.isEmpty {
                            Text(msg).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                        }
                    }
                    if idx < ov.alert.displayAlerts.count - 1 { Divider() }
                }
            }
        }
    }

    private func failuresBox(_ ledger: LedgerResponse) -> some View {
        let activeProvs = Set(ledger.activeProviders)
        let visible = ledger.recentFailures.filter { f in
            !XBrainFormatters.providerInfo(f.provider, lang: state.language).isLegacy && (activeProvs.isEmpty || activeProvs.contains(f.provider))
        }
        return SurfaceCard {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(state.t("health.failures.title")).font(.headline)
                    Spacer()
                    Picker("", selection: $failureDays) {
                        Text("24h").tag(1)
                        Text("7d").tag(7)
                    }.pickerStyle(.segmented).frame(width: 110).onChange(of: failureDays) { _, _ in Task { await loadLedger() } }
                }
                if visible.isEmpty {
                    Label(state.t("health.failures.empty"), systemImage: "checkmark.circle.fill").font(.caption).foregroundStyle(.green)
                } else {
                    ForEach(Array(visible.enumerated()), id: \.offset) { idx, f in
                        let pInfo = XBrainFormatters.providerInfo(f.provider, lang: state.language)
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 6) {
                                Text(XBrainFormatters.formatLocalTimestamp(f.createdAt)).font(.caption2.monospaced()).foregroundStyle(.secondary)
                                Text("\(pInfo.title) (\(f.model))").font(.caption.weight(.medium))
                                if f.latencyMs > 0 { Text("\(f.latencyMs)ms").font(.caption2.monospaced()).foregroundStyle(.secondary) }
                            }
                            if !f.errorMessage.isEmpty {
                                Text(f.errorMessage).font(.system(.caption2, design: .monospaced)).foregroundStyle(.red.opacity(0.9)).lineLimit(3)
                            }
                        }
                        if idx < visible.count - 1 { Divider() }
                    }
                }
            }
        }
    }

    private func runProbe(provider: String?, model: String?) async {
        let singleHop = (provider != nil && model != nil) ? "\(provider!)/\(model!)" : nil
        if let singleHop { probingHops.insert(singleHop) } else { isProbingAll = true }
        defer { if let singleHop { probingHops.remove(singleHop) } else { isProbingAll = false } }
        do {
            probeFeedback = try await state.apiClient.probeModels(provider: provider, model: model)
            loadError = nil
            await state.refreshOverview(silent: true)
            await loadLedger()
        } catch { loadError = error.localizedDescription }
    }

    private func loadLedger() async {
        do {
            ledger = try await state.apiClient.fetchLedger(days: failureDays)
            loadError = nil
        } catch { loadError = error.localizedDescription }
    }
}
