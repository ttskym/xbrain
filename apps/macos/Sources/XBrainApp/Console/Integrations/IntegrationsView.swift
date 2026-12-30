import SwiftUI
import XBrainKit

public struct IntegrationsView: View {
    @Bindable var state: AppState

    private struct DiffSheetPayload: Identifiable {
        let id = UUID()
        let kind: IntegrationTargetKind
        let previews: [ConfigFileDiffPreview]
    }

    @State private var targets: [IntegrationTargetStatus] = []
    @State private var banner: String?
    @State private var bannerKind: InlineFeedbackBanner.Kind = .info
    @State private var diffPayload: DiffSheetPayload?

    public init(state: AppState) {
        self.state = state
    }

    private var configManager: ClientConfigManager {
        ClientConfigManager(
            serverURL: state.serverURLString,
            scannerScriptPath: state.scannerScriptPath,
            rulesBlock: state.rulesBlock ?? "",
            bundledScannerURL: Bundle.main.url(forResource: "scan_sessions", withExtension: "py")
        )
    }

    private var pendingCount: Int {
        targets.filter { $0.status != .configured }.count
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                header

                if let banner {
                    InlineFeedbackBanner(message: banner, kind: bannerKind) {
                        self.banner = nil
                    }
                }

                ForEach(targets) { item in
                    targetCard(item)
                }
            }
            .padding(DesignTokens.Spacing.lg)
        }
        .onAppear { reloadTargets() }
        .task { await refreshRulesAndReload() }
        .onChange(of: state.serverURLString) { _, _ in reloadTargets() }
        .onChange(of: state.rulesBlock) { _, _ in reloadTargets() }
        .sheet(item: $diffPayload) { payload in
            IntegrationDiffSheet(
                state: state,
                targetTitle: targetTitle(payload.kind),
                previews: payload.previews
            ) {
                applyTarget(payload.kind)
            }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Text(state.t("integrations.title")).font(.title2.bold())
                Spacer()
                Button(state.t("integrations.rescan")) { Task { await refreshRulesAndReload() } }
                Button(state.t("integrations.configure_all")) { applyAll() }
                    .buttonStyle(.borderedProminent)
                    .disabled(pendingCount == 0)
            }
            HStack(spacing: 8) {
                Text(state.t("integrations.subtitle"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                Text("\(state.serverURLString)/mcp")
                    .font(.caption2.monospaced())
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Color.primary.opacity(0.05))
                    .clipShape(Capsule())
            }
        }
    }

    private func targetCard(_ item: IntegrationTargetStatus) -> some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 10) {
                    Image(systemName: targetSymbol(item.kind))
                        .font(.title3)
                        .foregroundStyle(Color.accentColor)
                        .frame(width: 24)
                    Text(targetTitle(item.kind)).font(.headline)
                    StatusPill(text: statusLabel(item.status), color: statusColor(item.status))
                    Spacer()

                    Button(state.t("integrations.preview_diff")) {
                        let previews = configManager.previewChanges(for: item.kind)
                        diffPayload = DiffSheetPayload(kind: item.kind, previews: previews)
                    }
                    .controlSize(.small)

                    if item.status != .configured {
                        Button(item.status == .needsRepair ? state.t("integrations.repair") : state.t("integrations.configure")) {
                            applyTarget(item.kind)
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                    } else {
                        Button(state.t("integrations.recheck")) { Task { await refreshRulesAndReload() } }
                            .controlSize(.small)
                    }
                }

                VStack(alignment: .leading, spacing: 3) {
                    ForEach(item.configPaths, id: \.self) { path in
                        let exists = FileManager.default.fileExists(atPath: path)
                        HStack(spacing: 6) {
                            Image(systemName: exists ? "doc.text.fill" : "doc.badge.plus")
                                .font(.caption2)
                                .foregroundStyle(exists ? .secondary : .tertiary)
                            Text(path)
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                    }
                }
            }
        }
    }

    private func reloadTargets() {
        targets = configManager.inspectAll()
    }

    private func refreshRulesAndReload() async {
        if let remote = try? await state.apiClient.fetchRulesBlock() {
            state.rulesBlock = RulesBlockSource.choose(server: remote, bundled: state.rulesBlock) ?? state.rulesBlock
        }
        reloadTargets()
    }

    private func applyTarget(_ kind: IntegrationTargetKind) {
        do {
            try configManager.applyChanges(for: kind)
            if kind == .sessionScanner {
                ensureScannerLaunchAgentLoaded()
            }
            reloadTargets()
            bannerKind = .success
            banner = String(format: state.t("integrations.applied_banner"), targetTitle(kind))
        } catch {
            bannerKind = .error
            banner = error.localizedDescription
        }
    }

    private func applyAll() {
        do {
            for item in targets where item.status != .configured {
                try configManager.applyChanges(for: item.kind)
                if item.kind == .sessionScanner {
                    ensureScannerLaunchAgentLoaded()
                }
            }
            reloadTargets()
            bannerKind = .success
            banner = state.t("integrations.applied_all_banner")
        } catch {
            bannerKind = .error
            banner = error.localizedDescription
        }
    }

    private func ensureScannerLaunchAgentLoaded() {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        let legacyPlist = home.appendingPathComponent("Library/LaunchAgents/com.homebrain.session-scan.plist").path
        let newPlist = home.appendingPathComponent("Library/LaunchAgents/dev.xbrain.scan-sessions.plist").path
        guard !fm.fileExists(atPath: legacyPlist), fm.fileExists(atPath: newPlist) else { return }
        let uid = getuid()
        Task.detached(priority: .utility) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/bin/launchctl")
            proc.arguments = ["bootstrap", "gui/\(uid)", newPlist]
            try? proc.run()
            proc.waitUntilExit()
        }
    }

    private func targetTitle(_ kind: IntegrationTargetKind) -> String {
        switch kind {
        case .claudeCode: return state.t("integrations.target.claude_code")
        case .cursor: return state.t("integrations.target.cursor")
        case .antigravity: return state.t("integrations.target.antigravity")
        case .codex: return state.t("integrations.target.codex")
        case .kimi: return state.t("integrations.target.kimi")
        case .sessionScanner: return state.t("integrations.target.session_scanner")
        }
    }

    private func targetSymbol(_ kind: IntegrationTargetKind) -> String {
        switch kind {
        case .claudeCode: return "terminal"
        case .cursor: return "cursorarrow.rays"
        case .antigravity: return "sparkles"
        case .codex: return "chevron.left.forwardslash.chevron.right"
        case .kimi: return "moon.fill"
        case .sessionScanner: return "clock.arrow.2.circlepath"
        }
    }

    private func statusLabel(_ status: IntegrationHealthStatus) -> String {
        switch status {
        case .configured: return state.t("integrations.status.configured")
        case .needsRepair: return state.t("integrations.status.needs_repair")
        case .notConfigured: return state.t("integrations.status.not_configured")
        }
    }

    private func statusColor(_ status: IntegrationHealthStatus) -> Color {
        switch status {
        case .configured: return .green
        case .needsRepair: return .orange
        case .notConfigured: return .secondary
        }
    }
}
