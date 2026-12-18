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

    // Models & Embedding state
    @State private var llmProvider: String = "openai"
    @State private var llmBaseURL: String = "https://api.openai.com/v1"
    @State private var llmAPIKey: String = ""
    @State private var llmDefaultModel: String = "gpt-4o-mini"
    @State private var llmIngestModel: String = "gpt-4o-mini"
    @State private var llmStatus: String?
    @State private var llmOK: Bool = false
    @State private var isBusyLLM: Bool = false
    @State private var llmRoutes: [LLMRouteTarget] = []
    @State private var llmProviders: [LLMProviderConfigItem] = []

    @State private var embStatus: EmbeddingStatusResponse?
    @State private var embProvider: String = "ollama"
    @State private var embBaseURL: String = "http://127.0.0.1:11434"
    @State private var embModel: String = "bge-m3"
    @State private var embAPIKey: String = ""
    @State private var embMessage: String?
    @State private var embOK: Bool = false
    @State private var isBusyEmb: Bool = false
    @State private var reembedJob: ReembedJobStatus?

    public init(state: AppState, tabModel: SettingsTabModel) {
        self.state = state
        self.tabModel = tabModel
    }

    public var body: some View {
        Group {
            switch tabModel.selectedTab {
            case .general:
                general
            case .connection:
                connection
            case .models:
                models
            case .collection:
                collection
            case .about:
                about
            }
        }
        .frame(width: 520)
        .fixedSize(horizontal: false, vertical: true)
        .onAppear {
            launchAtLogin = state.launchAtLoginEnabled
            Task { await loadModelsAndEmbedding() }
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
                Label(String(format: state.t("settings.conn.server_outdated"), srv, cli), systemImage: "arrow.triangle.2.circlepath.circle")
                    .font(.caption)
                    .foregroundStyle(.orange)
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

    private var models: some View {
        Form {
            Section(state.t("settings.models.llm_section")) {
                Picker(state.t("settings.models.provider"), selection: $llmProvider) {
                    Text("OpenAI").tag("openai")
                    Text("DeepSeek").tag("deepseek")
                    Text("DashScope (Qwen)").tag("dashscope")
                    Text("Gemini").tag("gemini")
                    Text("OpenRouter").tag("openrouter")
                    Text("Ollama").tag("ollama")
                }
                TextField(state.t("settings.models.base_url"), text: $llmBaseURL)
                SecureField(state.t("settings.models.api_key"), text: $llmAPIKey)
                TextField(state.t("settings.models.default_model"), text: $llmDefaultModel)
                TextField(state.t("settings.models.ingest_model"), text: $llmIngestModel)
                HStack {
                    Button(state.t("settings.models.test_llm")) {
                        Task { await testLLM() }
                    }
                    .disabled(isBusyLLM)
                    Button(state.t("settings.models.save_llm")) {
                        Task { await saveLLM(asFallback: false) }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isBusyLLM)
                    Button(state.t("settings.models.save_fallback")) {
                        Task { await saveLLM(asFallback: true) }
                    }
                    .disabled(isBusyLLM)
                    if let llmStatus {
                        Text(llmStatus)
                            .font(.caption)
                            .foregroundStyle(llmOK ? .green : .orange)
                            .lineLimit(2)
                    }
                }
                if !llmRoutes.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(state.t("settings.models.fallback_chain"))
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.secondary)
                        ForEach(Array(llmRoutes.enumerated()), id: \.offset) { idx, route in
                            HStack(spacing: 8) {
                                Text(idx == 0 ? "1 \(state.t("settings.models.primary_badge"))" : "\(idx + 1) \(state.t("settings.models.fallback_badge"))")
                                    .font(.caption2.weight(.semibold))
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background((idx == 0 ? Color.accentColor : Color.secondary).opacity(0.15))
                                    .foregroundStyle(idx == 0 ? Color.accentColor : .secondary)
                                    .clipShape(Capsule())
                                Button {
                                    selectRouteForEdit(route)
                                } label: {
                                    Text("\(route.provider) / \(route.model)")
                                        .font(.caption.monospaced())
                                }
                                .buttonStyle(.plain)
                                Spacer()
                                Button {
                                    Task { await moveRoute(at: idx, delta: -1) }
                                } label: {
                                    Image(systemName: "chevron.up")
                                }
                                .buttonStyle(.borderless)
                                .disabled(isBusyLLM || idx == 0)
                                Button {
                                    Task { await moveRoute(at: idx, delta: 1) }
                                } label: {
                                    Image(systemName: "chevron.down")
                                }
                                .buttonStyle(.borderless)
                                .disabled(isBusyLLM || idx == llmRoutes.count - 1)
                                Button {
                                    Task { await removeRoute(at: idx) }
                                } label: {
                                    Image(systemName: "trash")
                                        .foregroundStyle(llmRoutes.count <= 1 ? Color.secondary.opacity(0.4) : Color.red)
                                }
                                .buttonStyle(.borderless)
                                .disabled(isBusyLLM || llmRoutes.count <= 1)
                            }
                        }
                    }
                    .padding(.top, 4)
                }
            }

            Section(state.t("settings.models.embedding_section")) {
                if let fp = embStatus?.dbFingerprint {
                    LabeledContent(state.t("settings.models.db_fingerprint")) {
                        Text("\(fp.provider) / \(fp.model) (\(fp.dims)d)")
                            .font(.caption.monospaced())
                    }
                }
                if embStatus?.matched == false {
                    Label(state.t("settings.models.mismatch_alert"), systemImage: "exclamationmark.triangle.fill")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
                Picker(state.t("settings.models.provider"), selection: $embProvider) {
                    Text("Ollama (Local)").tag("ollama")
                    Text("OpenAI Compatible").tag("openai_compatible")
                }
                TextField(state.t("settings.models.base_url"), text: $embBaseURL)
                TextField(state.t("settings.models.model_name"), text: $embModel)
                if embProvider == "openai_compatible" {
                    SecureField(state.t("settings.models.api_key"), text: $embAPIKey)
                }
                HStack {
                    Button(state.t("settings.models.test_embedding")) {
                        Task { await testEmbedding() }
                    }
                    .disabled(isBusyEmb || reembedJob?.status == "running")
                    Button(state.t("settings.models.reembed_btn")) {
                        Task { await startReembed() }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isBusyEmb || reembedJob?.status == "running")
                }
                if let job = reembedJob, job.status == "running" {
                    let total = max(1, job.total)
                    ProgressView(value: Double(job.processed), total: Double(total))
                    Text(String(format: state.t("settings.models.reembed_running"), Int64(job.processed), Int64(job.total)))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if let embMessage {
                    Text(embMessage)
                        .font(.caption)
                        .foregroundStyle(embOK ? .green : .orange)
                        .lineLimit(2)
                }
            }
        }
        .formStyle(.grouped)
    }

    private var scannerExists: Bool {
        FileManager.default.fileExists(atPath: NSString(string: state.scannerScriptPath).expandingTildeInPath)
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
    }

    private var shortVersion: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.1.0-alpha.9"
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

    private func loadModelsAndEmbedding() async {
        if let summary = try? await state.apiClient.fetchLLMConfig() {
            llmProviders = summary.providers
            llmRoutes = summary.routes["default"] ?? []
            if let primary = llmRoutes.first {
                llmProvider = primary.provider
                llmDefaultModel = primary.model
                if let prov = summary.providers.first(where: { $0.name == primary.provider }) {
                    llmBaseURL = prov.baseURL
                }
            }
            if let ingest = summary.routes["bulk_ingest"]?.first {
                llmIngestModel = ingest.model
            }
        }
        if let emb = try? await state.apiClient.fetchEmbeddingStatus() {
            embStatus = emb
            reembedJob = emb.reembed
            if let fp = emb.configuredFingerprint {
                embProvider = fp.provider
                embModel = fp.model
            }
        }
    }

    private func friendlyModelError(_ error: Error) -> String {
        if case APIError.httpStatus(404, _) = error {
            return state.t("settings.models.server_outdated_404")
        }
        return error.localizedDescription
    }

    private func testLLM() async {
        isBusyLLM = true
        defer { isBusyLLM = false }
        do {
            let res = try await state.apiClient.testLLMConfig(
                LLMTestRequest(provider: llmProvider, baseURL: llmBaseURL, apiKey: llmAPIKey, model: llmDefaultModel)
            )
            llmOK = res.ok
            llmStatus = "OK (\(Int(res.latencyMS))ms)"
        } catch {
            llmOK = false
            llmStatus = friendlyModelError(error)
        }
    }

    private func saveLLM(asFallback: Bool = false) async {
        isBusyLLM = true
        defer { isBusyLLM = false }
        do {
            let summary = try await state.apiClient.updateLLMConfig(
                LLMConfigUpdateRequest(
                    provider: llmProvider,
                    baseURL: llmBaseURL,
                    apiKey: llmAPIKey,
                    defaultModel: llmDefaultModel,
                    ingestModel: llmIngestModel,
                    asFallback: asFallback
                )
            )
            llmProviders = summary.providers
            llmRoutes = summary.routes["default"] ?? []
            llmOK = true
            llmStatus = state.t("settings.models.saved")
        } catch {
            llmOK = false
            llmStatus = friendlyModelError(error)
        }
    }

    private func selectRouteForEdit(_ route: LLMRouteTarget) {
        llmProvider = route.provider
        llmDefaultModel = route.model
        if let prov = llmProviders.first(where: { $0.name == route.provider }) {
            llmBaseURL = prov.baseURL
        }
    }

    private func moveRoute(at index: Int, delta: Int) async {
        let target = index + delta
        guard llmRoutes.indices.contains(index), llmRoutes.indices.contains(target) else { return }
        var updated = llmRoutes
        updated.swapAt(index, target)
        await persistRouteChain(updated)
    }

    private func removeRoute(at index: Int) async {
        guard llmRoutes.count > 1, llmRoutes.indices.contains(index) else { return }
        var updated = llmRoutes
        updated.remove(at: index)
        await persistRouteChain(updated)
    }

    private func persistRouteChain(_ updated: [LLMRouteTarget]) async {
        isBusyLLM = true
        defer { isBusyLLM = false }
        do {
            let summary = try await state.apiClient.updateLLMRoutes(
                LLMRoutesUpdateRequest(defaultRoutes: updated)
            )
            llmProviders = summary.providers
            llmRoutes = summary.routes["default"] ?? updated
            llmOK = true
            llmStatus = state.t("settings.models.saved")
        } catch {
            llmOK = false
            llmStatus = friendlyModelError(error)
        }
    }

    private func testEmbedding() async {
        isBusyEmb = true
        defer { isBusyEmb = false }
        do {
            let res = try await state.apiClient.testEmbeddingConfig(
                EmbeddingConfigRequest(provider: embProvider, model: embModel, baseURL: embBaseURL, apiKey: embAPIKey)
            )
            embOK = res.ok
            embMessage = "OK (\(res.dims)d, \(Int(res.latencyMS))ms)"
        } catch {
            embOK = false
            embMessage = friendlyModelError(error)
        }
    }

    private func startReembed() async {
        isBusyEmb = true
        defer { isBusyEmb = false }
        do {
            reembedJob = try await state.apiClient.startReembed(
                EmbeddingConfigRequest(provider: embProvider, model: embModel, baseURL: embBaseURL, apiKey: embAPIKey)
            )
            while reembedJob?.status == "running" {
                try? await Task.sleep(nanoseconds: 500_000_000)
                reembedJob = try await state.apiClient.fetchReembedStatus()
            }
            if reembedJob?.status == "completed" {
                embOK = true
                embMessage = String(format: state.t("settings.models.reembed_done"), Int64(reembedJob?.processed ?? 0))
                embStatus = try? await state.apiClient.fetchEmbeddingStatus()
            } else if let err = reembedJob?.error {
                embOK = false
                embMessage = err
            }
        } catch {
            embOK = false
            embMessage = error.localizedDescription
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
