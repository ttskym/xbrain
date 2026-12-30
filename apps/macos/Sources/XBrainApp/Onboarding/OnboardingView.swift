import SwiftUI
import XBrainKit

public struct OnboardingView: View {
    @Bindable var state: AppState
    let onClose: () -> Void

    @State private var step: Int = 0
    @State private var isTesting: Bool = false
    @State private var testResult: String?
    @State private var testOK: Bool = false
    @State private var targets: [IntegrationTargetStatus] = []
    @State private var setupMessage: String?

    // Step 2: Models & Embedding state
    @State private var llmConfiguredOnServer: Bool = false
    @State private var llmProvider: String = "openai"
    @State private var llmBaseURL: String = "https://api.openai.com/v1"
    @State private var llmAPIKey: String = ""
    @State private var llmDefaultModel: String = "gpt-4o-mini"
    @State private var llmIngestModel: String = "gpt-4o-mini"
    @State private var llmStatusMsg: String?
    @State private var llmStatusOK: Bool = false
    @State private var isTestingLLM: Bool = false

    @State private var embProvider: String = "ollama"
    @State private var embBaseURL: String = "http://127.0.0.1:11434"
    @State private var embModel: String = "bge-m3"
    @State private var embAPIKey: String = ""
    @State private var embStatusMsg: String?
    @State private var embStatusOK: Bool = false
    @State private var isTestingEmb: Bool = false

    public init(state: AppState, onClose: @escaping () -> Void) {
        self.state = state
        self.onClose = onClose
    }

    private var bundledScannerURL: URL? {
        Bundle.main.url(forResource: "scan_sessions", withExtension: "py")
    }

    private var configManager: ClientConfigManager {
        ClientConfigManager(
            serverURL: state.serverURLString,
            scannerScriptPath: state.scannerScriptPath,
            rulesBlock: state.rulesBlock ?? "",
            bundledScannerURL: bundledScannerURL
        )
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            header
            Divider()
            ScrollView {
                stepBody
                    .frame(maxWidth: .infinity, alignment: .topLeading)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            Divider()
            footer
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 680, height: 640)
        .onAppear { targets = configManager.inspectAll() }
    }

    private var header: some View {
        HStack(spacing: DesignTokens.Spacing.sm) {
            if let icon = NSApp.applicationIconImage {
                Image(nsImage: icon)
                    .resizable()
                    .frame(width: 36, height: 36)
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(state.t("onboarding.title")).font(.title3.bold())
                HStack(spacing: 8) {
                    stepPill(index: 0, title: state.t("onboarding.step0.title"))
                    stepPill(index: 1, title: state.t("onboarding.step1.title"))
                    stepPill(index: 2, title: state.t("onboarding.step_models.title"))
                    stepPill(index: 3, title: state.t("onboarding.step2.title_v2"))
                }
            }
            Spacer()
        }
    }

    private func stepPill(index: Int, title: String) -> some View {
        let active = step == index
        let done = step > index
        return Text(title)
            .font(.caption.weight(active ? .semibold : .regular))
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(active ? Color.accentColor.opacity(0.16) : (done ? Color.green.opacity(0.14) : Color.primary.opacity(0.05)))
            .foregroundStyle(active ? Color.accentColor : (done ? .green : .secondary))
            .clipShape(Capsule())
    }

    @ViewBuilder
    private var stepBody: some View {
        switch step {
        case 0:
            step0ModeSelection
        case 1:
            step1Connection
        case 2:
            step2Models
        default:
            step3IntegrationsAndReady
        }
    }

    private var step0ModeSelection: some View {
        SurfaceCard(title: state.t("onboarding.step0.title")) {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                Text(state.t("onboarding.step0.desc"))
                    .font(.callout)
                    .foregroundStyle(.secondary)

                modeCard(
                    mode: .local,
                    icon: "macstudio",
                    title: state.t("onboarding.mode.local.title"),
                    desc: state.t("onboarding.mode.local.desc")
                )
                modeCard(
                    mode: .remote,
                    icon: "network",
                    title: state.t("onboarding.mode.remote.title"),
                    desc: state.t("onboarding.mode.remote.desc")
                )
            }
        }
    }

    private func modeCard(mode: AppServerMode, icon: String, title: String, desc: String) -> some View {
        let selected = state.serverMode == mode
        return Button {
            state.serverMode = mode
            if mode == .local {
                state.serverURLString = "http://127.0.0.1:8765"
            }
        } label: {
            HStack(spacing: DesignTokens.Spacing.md) {
                Image(systemName: icon)
                    .font(.title2)
                    .foregroundStyle(selected ? Color.accentColor : .secondary)
                    .frame(width: 32)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.callout.weight(.semibold)).foregroundStyle(.primary)
                    Text(desc).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(selected ? Color.accentColor : .secondary)
            }
            .padding(DesignTokens.Spacing.md)
            .background(selected ? Color.accentColor.opacity(0.08) : Color.primary.opacity(0.03))
            .overlay(
                RoundedRectangle(cornerRadius: 10)
                    .stroke(selected ? Color.accentColor : Color.primary.opacity(0.1), lineWidth: 1)
            )
            .clipShape(RoundedRectangle(cornerRadius: 10))
        }
        .buttonStyle(.plain)
    }

    private var step1Connection: some View {
        SurfaceCard(title: state.t("onboarding.step1.title")) {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                Text(state.t("onboarding.step1.desc"))
                    .font(.callout)
                    .foregroundStyle(.secondary)

                if state.serverMode == .local {
                    HStack(spacing: DesignTokens.Spacing.sm) {
                        Text("\(state.t("settings.runtime.title")): \(localRuntimeLabel)")
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.secondary)
                        Spacer()
                        if state.localRuntime.paths.isBundledRuntimeAvailable {
                            Button(state.t("settings.runtime.start")) {
                                Task {
                                    await state.startLocalRuntimeIfNeeded()
                                    await runConnectionTest()
                                }
                            }
                            .buttonStyle(.bordered)
                            .disabled(isTesting)
                        }
                    }
                }

                TextField(state.t("settings.server_url"), text: $state.serverURLString, prompt: Text("http://127.0.0.1:8765"))
                    .textFieldStyle(.roundedBorder)
                SecureField(state.t("settings.admin_token"), text: $state.adminToken, prompt: Text(state.t("settings.optional")))
                    .textFieldStyle(.roundedBorder)

                if XBrainSecurityHelper.isNonLoopbackWithoutToken(urlString: state.serverURLString, token: state.adminToken) {
                    Label(state.t("settings.security.remote_no_token_warning"), systemImage: "exclamationmark.shield")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }

                HStack(spacing: DesignTokens.Spacing.sm) {
                    Button {
                        Task { await runConnectionTest() }
                    } label: {
                        HStack(spacing: 6) {
                            if isTesting { ProgressView().controlSize(.small) }
                            Text(state.t("onboarding.step1.test"))
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isTesting)

                    if let testResult {
                        Label(testResult, systemImage: testOK ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .font(.caption)
                            .foregroundStyle(testOK ? .green : .orange)
                            .lineLimit(2)
                    }
                }
            }
        }
    }

    private var step2Models: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            if state.serverMode == .remote && llmConfiguredOnServer {
                Label(state.t("onboarding.remote_configured_hint"), systemImage: "checkmark.seal.fill")
                    .font(.caption)
                    .foregroundStyle(.green)
            }

            SurfaceCard(title: state.t("settings.models.llm_section")) {
                VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                    Picker(state.t("settings.models.provider"), selection: $llmProvider) {
                        Text("OpenAI").tag("openai")
                        Text("DeepSeek").tag("deepseek")
                        Text("DashScope (Qwen)").tag("dashscope")
                        Text("Gemini").tag("gemini")
                        Text("OpenRouter").tag("openrouter")
                        Text("Ollama (Local)").tag("ollama")
                    }
                    .onChange(of: llmProvider) { _, newVal in
                        applyLLMPreset(newVal)
                    }

                    TextField(state.t("settings.models.base_url"), text: $llmBaseURL)
                        .textFieldStyle(.roundedBorder)
                    SecureField(state.t("settings.models.api_key"), text: $llmAPIKey)
                        .textFieldStyle(.roundedBorder)
                    HStack {
                        TextField(state.t("settings.models.default_model"), text: $llmDefaultModel)
                            .textFieldStyle(.roundedBorder)
                        TextField(state.t("settings.models.ingest_model"), text: $llmIngestModel)
                            .textFieldStyle(.roundedBorder)
                    }
                    HStack {
                        Button(state.t("settings.models.test_llm")) {
                            Task { await testLLM() }
                        }
                        .disabled(isTestingLLM)

                        Button(state.t("settings.models.save_llm")) {
                            Task { await saveLLM() }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(isTestingLLM)

                        if let llmStatusMsg {
                            Text(llmStatusMsg)
                                .font(.caption)
                                .foregroundStyle(llmStatusOK ? .green : .orange)
                                .lineLimit(2)
                        }
                    }
                }
            }

            SurfaceCard(title: state.t("settings.models.embedding_section")) {
                VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                    Picker(state.t("settings.models.provider"), selection: $embProvider) {
                        Text("Ollama (Local)").tag("ollama")
                        Text("OpenAI Compatible").tag("openai_compatible")
                    }
                    .onChange(of: embProvider) { _, newVal in
                        if newVal == "ollama" {
                            embBaseURL = "http://127.0.0.1:11434"
                            if embModel.isEmpty || embModel.hasPrefix("text-embedding") { embModel = "bge-m3" }
                        } else {
                            if embBaseURL.contains("11434") { embBaseURL = "https://api.openai.com/v1" }
                            if embModel == "bge-m3" { embModel = "text-embedding-3-small" }
                        }
                    }

                    TextField(state.t("settings.models.base_url"), text: $embBaseURL)
                        .textFieldStyle(.roundedBorder)
                    HStack {
                        TextField(state.t("settings.models.model_name"), text: $embModel)
                            .textFieldStyle(.roundedBorder)
                        if embProvider == "openai_compatible" {
                            SecureField("API Key", text: $embAPIKey)
                                .textFieldStyle(.roundedBorder)
                        }
                    }
                    HStack {
                        Button(state.t("settings.models.test_embedding")) {
                            Task { await testEmbedding() }
                        }
                        .disabled(isTestingEmb)

                        Button(state.t("settings.models.save_embedding")) {
                            Task { await saveEmbedding() }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(isTestingEmb)

                        if let embStatusMsg {
                            Text(embStatusMsg)
                                .font(.caption)
                                .foregroundStyle(embStatusOK ? .green : .orange)
                                .lineLimit(2)
                        }
                    }
                }
            }
        }
    }

    private var step3IntegrationsAndReady: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            SurfaceCard(title: state.t("onboarding.step2.title_v2")) {
                VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                    Text(state.t("onboarding.step2.desc"))
                        .font(.callout)
                        .foregroundStyle(.secondary)

                    ForEach(targets) { item in
                        HStack {
                            Text(targetTitle(item.kind))
                                .font(.callout.weight(.medium))
                            Spacer()
                            StatusPill(
                                text: statusLabel(item.status),
                                color: statusColor(item.status)
                            )
                        }
                        .padding(.vertical, 2)
                    }

                    HStack {
                        Button(state.t("integrations.configure_all")) {
                            applyAllIntegrations()
                        }
                        .buttonStyle(.borderedProminent)
                        Button(state.t("integrations.rescan")) {
                            targets = configManager.inspectAll()
                        }
                    }

                    if let setupMessage {
                        Text(setupMessage)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            SurfaceCard(title: state.t("onboarding.step3.title_v2")) {
                HStack {
                    Text(state.t("onboarding.step3.desc"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button(state.t("onboarding.try_quickbar")) {
                        completeOnboarding()
                        state.onToggleQuickBar?()
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
    }

    private var footer: some View {
        HStack {
            Button(state.t("onboarding.skip")) {
                completeOnboarding()
            }
            .buttonStyle(.borderless)
            .foregroundStyle(.secondary)

            Spacer()

            if step > 0 {
                Button(state.t("onboarding.back")) { step -= 1 }
            }
            if step < 3 {
                Button(state.t("onboarding.next")) {
                    if step == 1 {
                        Task { await loadServerModelState() }
                    }
                    if step == 2 {
                        targets = configManager.inspectAll()
                    }
                    step += 1
                }
                .buttonStyle(.borderedProminent)
            } else {
                Button(state.t("onboarding.finish")) {
                    completeOnboarding()
                    state.openConsole(section: .documents, truthsSubTab: nil)
                }
                .buttonStyle(.borderedProminent)
            }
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
        case .unavailable(let reason):
            return reason
        case .failed(let err):
            return err
        }
    }

    private func completeOnboarding() {
        UserDefaults.standard.set(true, forKey: "xb_onboarding_completed")
        onClose()
    }

    private func runConnectionTest() async {
        isTesting = true
        defer { isTesting = false }
        do {
            let ov = try await state.apiClient.fetchOverview()
            state.overview = ov
            state.connectionError = nil
            testOK = true
            testResult = String(format: state.t("onboarding.step1.connected"), "postgres=\(ov.postgres), owner=\(ov.ownerID)")
            await loadServerModelState()
        } catch {
            testOK = false
            testResult = error.localizedDescription
        }
    }

    private func loadServerModelState() async {
        if let summary = try? await state.apiClient.fetchLLMConfig() {
            llmConfiguredOnServer = summary.configured
            if let primary = summary.routes["default"]?.first {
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
        if let emb = try? await state.apiClient.fetchEmbeddingStatus(),
           let fp = emb.configuredFingerprint {
            embProvider = fp.provider
            embModel = fp.model
        }
    }

    private func applyLLMPreset(_ prov: String) {
        switch prov {
        case "openai":
            llmBaseURL = "https://api.openai.com/v1"
            llmDefaultModel = "gpt-4o-mini"
            llmIngestModel = "gpt-4o-mini"
        case "deepseek":
            llmBaseURL = "https://api.deepseek.com/v1"
            llmDefaultModel = "deepseek-chat"
            llmIngestModel = "deepseek-chat"
        case "dashscope":
            llmBaseURL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
            llmDefaultModel = "qwen-plus"
            llmIngestModel = "qwen-turbo"
        case "gemini":
            llmBaseURL = "https://generativelanguage.googleapis.com/v1beta/openai/"
            llmDefaultModel = "gemini-2.5-flash-lite"
            llmIngestModel = "gemini-2.5-flash-lite"
        case "openrouter":
            llmBaseURL = "https://openrouter.ai/api/v1"
            llmDefaultModel = "openai/gpt-4o-mini"
            llmIngestModel = "openai/gpt-4o-mini"
        case "ollama":
            llmBaseURL = "http://127.0.0.1:11434/v1"
            llmDefaultModel = "qwen2.5:14b"
            llmIngestModel = "qwen2.5:7b"
        default:
            break
        }
    }

    private func testLLM() async {
        isTestingLLM = true
        defer { isTestingLLM = false }
        do {
            let res = try await state.apiClient.testLLMConfig(
                LLMTestRequest(provider: llmProvider, baseURL: llmBaseURL, apiKey: llmAPIKey, model: llmDefaultModel)
            )
            llmStatusOK = res.ok
            llmStatusMsg = "OK (\(Int(res.latencyMS))ms)"
        } catch {
            llmStatusOK = false
            llmStatusMsg = error.localizedDescription
        }
    }

    private func saveLLM() async {
        isTestingLLM = true
        defer { isTestingLLM = false }
        do {
            let summary = try await state.apiClient.updateLLMConfig(
                LLMConfigUpdateRequest(
                    provider: llmProvider,
                    baseURL: llmBaseURL,
                    apiKey: llmAPIKey,
                    defaultModel: llmDefaultModel,
                    ingestModel: llmIngestModel
                )
            )
            llmConfiguredOnServer = summary.configured
            llmStatusOK = true
            llmStatusMsg = state.t("settings.models.saved")
        } catch {
            llmStatusOK = false
            llmStatusMsg = error.localizedDescription
        }
    }

    private func testEmbedding() async {
        isTestingEmb = true
        defer { isTestingEmb = false }
        do {
            let res = try await state.apiClient.testEmbeddingConfig(
                EmbeddingConfigRequest(provider: embProvider, model: embModel, baseURL: embBaseURL, apiKey: embAPIKey)
            )
            embStatusOK = res.ok
            embStatusMsg = "OK (\(res.dims)d, \(Int(res.latencyMS))ms)"
        } catch {
            embStatusOK = false
            embStatusMsg = error.localizedDescription
        }
    }

    private func saveEmbedding() async {
        isTestingEmb = true
        defer { isTestingEmb = false }
        do {
            var job = try await state.apiClient.startReembed(
                EmbeddingConfigRequest(provider: embProvider, model: embModel, baseURL: embBaseURL, apiKey: embAPIKey)
            )
            while job.status == "running" {
                try? await Task.sleep(nanoseconds: 400_000_000)
                job = try await state.apiClient.fetchReembedStatus()
            }
            if job.status == "completed" {
                embStatusOK = true
                embStatusMsg = state.t("settings.models.saved")
            } else if let err = job.error {
                embStatusOK = false
                embStatusMsg = err
            }
        } catch {
            embStatusOK = false
            embStatusMsg = error.localizedDescription
        }
    }

    private func applyAllIntegrations() {
        do {
            for kind in IntegrationTargetKind.allCases {
                try configManager.applyChanges(for: kind)
            }
            targets = configManager.inspectAll()
            setupMessage = state.t("integrations.applied_all_banner")
        } catch {
            setupMessage = error.localizedDescription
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
