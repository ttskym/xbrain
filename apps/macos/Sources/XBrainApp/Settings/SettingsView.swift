import AppKit
import Observation
import SwiftUI
import UniformTypeIdentifiers
import XBrainKit

public enum SettingsTab: String, CaseIterable, Identifiable, Sendable {
    case general
    case connection
    case models
    case collection
    case about

    public var id: String { rawValue }

    public var symbol: String {
        switch self {
        case .general: return "gearshape"
        case .connection: return "network"
        case .models: return "cpu"
        case .collection: return "tray.and.arrow.down"
        case .about: return "info.circle"
        }
    }

    public func title(lang: AppLanguage) -> String {
        switch self {
        case .general: return L10n.t("settings.tab.general", lang: lang)
        case .connection: return L10n.t("settings.tab.connection", lang: lang)
        case .models: return L10n.t("settings.tab.models", lang: lang)
        case .collection: return L10n.t("settings.tab.collection", lang: lang)
        case .about: return L10n.t("settings.tab.about", lang: lang)
        }
    }
}

@MainActor
@Observable
public final class SettingsTabModel {
    public var selectedTab: SettingsTab = .general

    public init(selectedTab: SettingsTab = .general) {
        self.selectedTab = selectedTab
    }
}

/// Native-style Settings window content (⌘,): General / Connection / Models / Collection / About.
public struct SettingsView: View {
    @Bindable var state: AppState
    @Bindable var tabModel: SettingsTabModel

    @State private var connStatus: String?
    @State private var connOK: Bool = false
    @State private var launchAtLogin: Bool = false
    @State private var scannerRunResult: String?
    @State private var isCheckingUpdates: Bool = false
    @State private var updateResult: UpdateCheckResult?
    @State private var toolsStatus: String?
    @State private var copiedUpgradeCmd: Bool = false

    public init(state: AppState, tabModel: SettingsTabModel) {
        self.state = state
        self.tabModel = tabModel
    }

    public var body: some View {
        Group {
            switch tabModel.selectedTab {
            case .general:
                general.frame(width: 520).fixedSize(horizontal: false, vertical: true)
            case .connection:
                connection.frame(width: 520).fixedSize(horizontal: false, vertical: true)
            case .models:
                ModelSettingsSectionView(state: state).frame(width: 560, height: 560)
            case .collection:
                collection.frame(width: 520).fixedSize(horizontal: false, vertical: true)
            case .about:
                about.frame(width: 520).fixedSize(horizontal: false, vertical: true)
            }
        }
        .onAppear {
            launchAtLogin = state.launchAtLoginEnabled
        }
    }

    private var general: some View {
        Form {
            Toggle(state.t("settings.launch_at_login"), isOn: Binding(
                get: { launchAtLogin },
                set: { newValue in
                    state.setLaunchAtLogin(newValue)
                    launchAtLogin = state.launchAtLoginEnabled
                }
            ))
            Picker(state.t("settings.language"), selection: $state.language) {
                Text(state.t("settings.lang.system")).tag(AppLanguage.system)
                Text("简体中文").tag(AppLanguage.zhHans)
                Text("English").tag(AppLanguage.en)
            }
            LabeledContent(state.t("settings.shortcut")) {
                KeyCapView("⌘K")
            }
            HStack {
                Button(state.t("settings.tools.export_diagnostics")) {
                    Task { await exportDiagnostics() }
                }
                if state.serverMode == .local {
                    Button(state.t("settings.tools.backup_db")) {
                        backupLocalDatabase()
                    }
                }
                Spacer()
                Button(state.t("settings.general.run_onboarding")) {
                    state.onOpenOnboarding?()
                }
            }
            if let toolsStatus, !toolsStatus.isEmpty {
                Text(toolsStatus)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
        }
        .formStyle(.grouped)
    }

    private var connection: some View {
        Form {
            Picker(state.t("settings.mode.label"), selection: Binding(
                get: { state.serverMode },
                set: { state.switchServerMode(to: $0) }
            )) {
                Text(state.t("onboarding.mode.local.title")).tag(AppServerMode.local)
                Text(state.t("onboarding.mode.remote.title")).tag(AppServerMode.remote)
            }
            TextField(state.t("settings.server_url"), text: $state.serverURLString, prompt: Text("http://127.0.0.1:8765"))
            SecureField(state.t("settings.admin_token"), text: $state.adminToken, prompt: Text(state.t("settings.optional")))

            if XBrainSecurityHelper.isNonLoopbackWithoutToken(urlString: state.serverURLString, token: state.adminToken) {
                Label(state.t("settings.security.remote_no_token_warning"), systemImage: "exclamationmark.shield")
                    .font(.caption)
                    .foregroundStyle(.orange)
            }

            if state.serverMode == .remote,
               case .serverOutdated(let srv, let cli) = state.serverCompatibility {
                VStack(alignment: .leading, spacing: 6) {
                    Label(String(format: state.t("settings.conn.server_outdated"), srv, cli), systemImage: "arrow.triangle.2.circlepath.circle")
                        .font(.caption)
                        .foregroundStyle(.orange)
                    HStack(spacing: 10) {
                        Button(copiedUpgradeCmd ? state.t("settings.conn.upgrade_cmd_copied") : state.t("settings.conn.copy_upgrade_cmd")) {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString("docker compose pull && docker compose up -d", forType: .string)
                            copiedUpgradeCmd = true
                            Task {
                                try? await Task.sleep(for: .seconds(2))
                                copiedUpgradeCmd = false
                            }
                        }
                        .controlSize(.small)
                        Link(state.t("settings.conn.upgrade_guide"), destination: URL(string: "https://github.com/ttskym/xbrain#remote-server-upgrade")!)
                            .font(.caption)
                    }
                }
            }

            HStack {
                Button(state.t("settings.test_conn")) {
                    Task { await testConnection() }
                }
                if let connStatus {
                    Label(connStatus, systemImage: connOK ? "checkmark.circle.fill" : "xmark.octagon.fill")
                        .font(.caption)
                        .foregroundStyle(connOK ? .green : .red)
                        .lineLimit(2)
                }
            }

            if state.serverMode == .local {
                Section(state.t("settings.runtime.title")) {
                    LabeledContent(state.t("settings.runtime.title")) {
                        Text(localRuntimeLabel)
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                    HStack {
                        Button(state.t("settings.runtime.start")) {
                            Task { await state.startLocalRuntimeIfNeeded() }
                        }
                        .disabled(!state.localRuntime.paths.isBundledRuntimeAvailable)
                        Button(state.t("settings.runtime.restart")) {
                            Task { await state.restartLocalRuntime() }
                        }
                        .disabled(!state.localRuntime.paths.isBundledRuntimeAvailable)
                        Button(state.t("settings.runtime.stop")) {
                            state.stopLocalRuntime()
                        }
                        Spacer()
                        Button(state.t("settings.runtime.open_logs")) {
                            NSWorkspace.shared.open(state.localRuntime.paths.logsDir)
                        }
                    }
                }
            }
        }
        .formStyle(.grouped)
    }

    private var scannerExists: Bool {
        let expanded = NSString(string: state.scannerScriptPath).expandingTildeInPath
        if FileManager.default.fileExists(atPath: expanded) {
            return true
        }
        return Bundle.main.url(forResource: "scan_sessions", withExtension: "py") != nil
    }

    private var collection: some View {
        Form {
            TextField(state.t("settings.scanner_path"), text: $state.scannerScriptPath)
            HStack {
                Label(
                    scannerExists ? state.t("settings.scanner_ok") : state.t("settings.scanner_missing"),
                    systemImage: scannerExists ? "checkmark.circle.fill" : "exclamationmark.triangle.fill"
                )
                .font(.caption)
                .foregroundStyle(scannerExists ? .green : .orange)
                Spacer()
                Button(state.isSyncingSessions ? state.t("menu.syncing") : state.t("settings.scanner_run")) {
                    Task {
                        await state.syncLocalSessions()
                        scannerRunResult = state.lastSyncMessage
                    }
                }
                .disabled(state.isSyncingSessions || !scannerExists)
            }
            if let scannerRunResult, !scannerRunResult.isEmpty {
                Text(scannerRunResult).font(.caption2).foregroundStyle(.secondary).lineLimit(3)
            }
        }
        .formStyle(.grouped)
        .onAppear {
            state.ensureBundledScannerInstalledIfNeeded()
        }
    }

    private var shortVersion: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.1.0-alpha.13"
    }

    private var versionSummary: String {
        let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "1"
        return "\(shortVersion) (\(build))"
    }

    private var about: some View {
        VStack(spacing: 14) {
            if let icon = NSApp.applicationIconImage {
                Image(nsImage: icon)
                    .resizable()
                    .interpolation(.high)
                    .frame(width: 72, height: 72)
            }
            VStack(spacing: 4) {
                Text("xBrain").font(.title2.bold())
                Text(state.t("settings.about.tagline"))
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                Text("\(state.t("settings.about.version")) \(versionSummary)")
                    .font(.caption.monospaced())
                    .foregroundStyle(.tertiary)
                    .padding(.top, 2)
            }
            Text(state.t("settings.about.privacy"))
                .font(.caption)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 16)
            Picker(state.t("settings.about.channel"), selection: $state.updateChannel) {
                Text(state.t("settings.about.channel.alpha")).tag(UpdateChannel.alpha)
                Text(state.t("settings.about.channel.stable")).tag(UpdateChannel.stable)
            }
            .pickerStyle(.segmented)
            .frame(maxWidth: 260)

            HStack(spacing: 12) {
                Button {
                    if SparkleUpdaterBridge.shared.isSparkleEnabled {
                        SparkleUpdaterBridge.shared.checkForUpdates()
                    } else {
                        Task { await checkForUpdates() }
                    }
                } label: {
                    HStack(spacing: 6) {
                        if isCheckingUpdates { ProgressView().controlSize(.small) }
                        Text(isCheckingUpdates ? state.t("settings.about.checking") : state.t("settings.about.check_updates"))
                    }
                }
                .disabled(isCheckingUpdates)

                if let repoURL = URL(string: "https://github.com/ttskym/xbrain") {
                    Link(state.t("settings.about.github"), destination: repoURL)
                        .font(.callout)
                }
            }
            updateStatusView
        }
        .padding(.vertical, 22)
        .padding(.horizontal, 20)
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    private var updateStatusView: some View {
        switch updateResult {
        case .upToDate(let current):
            Label(String(format: state.t("settings.about.up_to_date"), current), systemImage: "checkmark.circle.fill")
                .font(.caption).foregroundStyle(.green)
        case .updateAvailable(let latest, let url):
            if let url {
                Link(String(format: state.t("settings.about.update_available"), latest), destination: url)
                    .font(.caption.weight(.medium))
            } else {
                Text(String(format: state.t("settings.about.update_available"), latest))
                    .font(.caption).foregroundStyle(Color.accentColor)
            }
        case .unavailable(let reason):
            Text(String(format: state.t("settings.about.unavailable"), reason))
                .font(.caption).foregroundStyle(.secondary)
        case nil:
            EmptyView()
        }
    }

    private func checkForUpdates() async {
        isCheckingUpdates = true
        defer { isCheckingUpdates = false }
        updateResult = await UpdateChecker(channel: state.updateChannel).check(currentVersion: shortVersion)
    }

    private func testConnection() async {
        do {
            let ov = try await state.apiClient.fetchOverview()
            state.overview = ov
            connOK = true
            connStatus = "\(state.t("settings.conn.connected")): postgres=\(ov.postgres), owner=\(ov.ownerID)"
        } catch {
            connOK = false
            connStatus = "\(state.t("settings.conn.failed")): \(error.localizedDescription)"
        }
    }

    private func exportDiagnostics() async {
        do {
            let data = try await state.apiClient.fetchDiagnosticsExportData()
            let panel = NSSavePanel()
            panel.allowedContentTypes = [.json]
            panel.nameFieldStringValue = "xbrain-diagnostics.json"
            if panel.runModal() == .OK, let url = panel.url {
                try data.write(to: url)
                toolsStatus = String(format: state.t("settings.tools.diagnostics_saved"), url.lastPathComponent)
            }
        } catch {
            toolsStatus = error.localizedDescription
        }
    }

    private var localRuntimeLabel: String {
        switch state.localRuntimeState {
        case .running(let pgPort, let serverPort):
            return String(format: state.t("settings.runtime.running"), pgPort, serverPort)
        case .starting(let msg):
            return msg
        case .stopped:
            return state.t("settings.runtime.stopped")
        case .unavailable:
            return state.t("settings.runtime.unavailable")
        case .failed(let err):
            return err
        }
    }

    private func backupLocalDatabase() {
        let bundledDump = state.localRuntime.paths.pgDump.path
        let candidates = [bundledDump, "/opt/homebrew/opt/postgresql@16/bin/pg_dump", "/usr/local/bin/pg_dump"]
        guard let pgDump = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            toolsStatus = state.t("settings.tools.pg_dump_missing")
            return
        }
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.plainText]
        panel.nameFieldStringValue = "xbrain-backup.sql"
        guard panel.runModal() == .OK, let url = panel.url else { return }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pgDump)
        proc.arguments = ["-h", "127.0.0.1", "-p", "\(state.localRuntime.activePGPort)", "-U", "xbrain", "-d", "xbrain", "-f", url.path]
        var env = LocalRuntimeManager.sanitizedEnvironment()
        if let rawEnv = try? String(contentsOf: state.localRuntime.paths.envFile, encoding: .utf8) {
            for line in rawEnv.components(separatedBy: .newlines) where line.hasPrefix("POSTGRES_PASSWORD=") {
                env["PGPASSWORD"] = String(line.dropFirst("POSTGRES_PASSWORD=".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            }
        }
        proc.environment = env
        do {
            try proc.run()
            proc.waitUntilExit()
            if proc.terminationStatus == 0 {
                toolsStatus = String(format: state.t("settings.tools.backup_saved"), url.lastPathComponent)
            } else {
                toolsStatus = "pg_dump exited with status \(proc.terminationStatus)"
            }
        } catch {
            toolsStatus = error.localizedDescription
        }
    }
}
