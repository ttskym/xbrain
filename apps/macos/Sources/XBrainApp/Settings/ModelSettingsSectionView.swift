import SwiftUI
import XBrainKit

/// Two-layer Models & Embedding settings tab: Provider Pool (preset + custom) -> Route Chains -> Embedding.
struct ModelSettingsSectionView: View {
    @Bindable var state: AppState

    // Provider pool & editor state
    @State private var providers: [LLMProviderConfigItem] = []
    @State private var showProviderEditor: Bool = false
    @State private var presetKey: String = "openai"
    @State private var editProviderID: String = "openai"
    @State private var editBaseURL: String = "https://api.openai.com/v1"
    @State private var editAPIKey: String = ""
    @State private var editCurrency: String = "USD"

    // Route chain state
    @State private var defaultRoutes: [LLMRouteTarget] = []
    @State private var ingestRoutes: [LLMRouteTarget] = []
    @State private var separateIngest: Bool = false
    @State private var activeChainTab: Int = 0
    @State private var routeProvider: String = ""
    @State private var routeModel: String = ""
    @State private var fetchedModels: [String] = []
    @State private var llmStatus: String?
    @State private var llmOK: Bool = false
    @State private var isBusyLLM: Bool = false

    // Embedding state
    @State private var embStatus: EmbeddingStatusResponse?
    @State private var embProvider: String = "ollama"
    @State private var embBaseURL: String = "http://127.0.0.1:11434"
    @State private var embModel: String = "bge-m3"
    @State private var embAPIKey: String = ""
    @State private var embMessage: String?
    @State private var embOK: Bool = false
    @State private var isBusyEmb: Bool = false
    @State private var reembedJob: ReembedJobStatus?

    var body: some View {
        Form {
            providerPoolSection
            routeChainSection
            embeddingSection
        }
        .formStyle(.grouped)
        .task(id: state.serverURLString) { await loadAll() }
    }

    private var providerPoolSection: some View {
        Section(state.t("settings.models.providers_pool")) {
            ForEach(providers) { prov in
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(prov.name).font(.callout.weight(.medium))
                            Text(prov.hasKey ? state.t("settings.models.key_ready") : state.t("settings.models.key_missing"))
                                .font(.caption2)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1)
                                .background((prov.hasKey ? Color.green : Color.orange).opacity(0.15))
                                .foregroundStyle(prov.hasKey ? .green : .orange)
                                .clipShape(Capsule())
                        }
                        Text(prov.baseURL).font(.caption.monospaced()).foregroundStyle(.secondary).lineLimit(1)
                    }
                    Spacer()
                    Button { openEditor(for: prov) } label: { Image(systemName: "pencil") }
                        .buttonStyle(.borderless)
                    Button { Task { await removeProvider(prov.name) } } label: {
                        Image(systemName: "trash").foregroundStyle(.red)
                    }
                    .buttonStyle(.borderless)
                    .disabled(isBusyLLM)
                }
            }

            Button(state.t("settings.models.add_provider")) {
                presetKey = "custom"
                editProviderID = ""
                editBaseURL = ""
                editAPIKey = ""
                editCurrency = "USD"
                showProviderEditor.toggle()
            }

            if showProviderEditor {
                Picker(state.t("settings.models.preset"), selection: $presetKey) {
                    Text("OpenAI").tag("openai")
                    Text("DeepSeek").tag("deepseek")
                    Text("DashScope (Qwen)").tag("dashscope")
                    Text("SiliconFlow").tag("siliconflow")
                    Text("Gemini").tag("gemini")
                    Text("OpenRouter").tag("openrouter")
                    Text("Ollama (Local)").tag("ollama")
                    Text(state.t("settings.models.custom_preset")).tag("custom")
                }
                .onChange(of: presetKey) { _, val in applyPreset(val) }

                TextField(state.t("settings.models.provider_id"), text: $editProviderID)
                TextField(state.t("settings.models.base_url"), text: $editBaseURL)
                SecureField(state.t("settings.models.api_key"), text: $editAPIKey)
                Picker(state.t("settings.models.currency"), selection: $editCurrency) {
                    Text("USD").tag("USD")
                    Text("CNY").tag("CNY")
                }
                HStack {
                    Button(state.t("settings.models.save_provider")) { Task { await saveProvider() } }
                        .buttonStyle(.borderedProminent)
                        .disabled(isBusyLLM || editProviderID.trimmingCharacters(in: .whitespaces).isEmpty)
                    Spacer()
                }
            }
        }
    }

    private var isEditingIngest: Bool { separateIngest && activeChainTab == 1 }

    private var routeChainSection: some View {
        Section(state.t("settings.models.route_chain")) {
            Toggle(state.t("settings.models.separate_ingest"), isOn: $separateIngest)
                .onChange(of: separateIngest) { _, on in
                    if !on {
                        activeChainTab = 0
                        ingestRoutes = defaultRoutes
                        Task { await persistRoutes() }
                    }
                }

            if separateIngest {
                Picker("", selection: $activeChainTab) {
                    Text(state.t("settings.models.chain_default")).tag(0)
                    Text(state.t("settings.models.chain_ingest")).tag(1)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
            }

            routeListView(routes: isEditingIngest ? ingestRoutes : defaultRoutes, isIngest: isEditingIngest)

            if !providers.isEmpty {
                Picker(state.t("settings.models.provider"), selection: $routeProvider) {
                    ForEach(providers) { p in Text(p.name).tag(p.name) }
                }
            }
            HStack(spacing: 8) {
                TextField(state.t("settings.models.model_name"), text: $routeModel)
                if !fetchedModels.isEmpty {
                    Menu {
                        ForEach(fetchedModels, id: \.self) { m in Button(m) { routeModel = m } }
                    } label: { Image(systemName: "chevron.down.circle") }
                    .menuStyle(.borderlessButton)
                    .frame(width: 24)
                }
                Button { Task { await fetchModels() } } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .buttonStyle(.borderless)
                .help(state.t("settings.models.fetch_models"))
                .disabled(isBusyLLM || routeProvider.isEmpty)
            }
            HStack {
                Button(state.t("settings.models.test_llm")) { Task { await testRouteCandidate() } }
                    .disabled(isBusyLLM || routeProvider.isEmpty || routeModel.isEmpty)
                Button(state.t("settings.models.add_to_current_chain")) { Task { await appendRoute(toIngest: isEditingIngest) } }
                    .buttonStyle(.borderedProminent)
                    .disabled(isBusyLLM || routeProvider.isEmpty || routeModel.isEmpty)
                if let llmStatus {
                    Text(llmStatus).font(.caption).foregroundStyle(llmOK ? .green : .orange).lineLimit(2)
                }
            }
        }
    }

    private func routeListView(routes: [LLMRouteTarget], isIngest: Bool) -> some View {
        ForEach(Array(routes.enumerated()), id: \.offset) { idx, route in
            HStack(spacing: 8) {
                Text(idx == 0 ? "1 \(state.t("settings.models.primary_badge"))" : "\(idx + 1) \(state.t("settings.models.fallback_badge"))")
                    .font(.caption2.weight(.semibold))
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background((idx == 0 ? Color.accentColor : Color.secondary).opacity(0.15))
                    .foregroundStyle(idx == 0 ? Color.accentColor : .secondary)
                    .clipShape(Capsule())
                Button {
                    routeProvider = route.provider
                    routeModel = route.model
                } label: {
                    Text("\(route.provider) / \(route.model)").font(.caption.monospaced())
                }
                .buttonStyle(.plain)
                Spacer()
                Button { Task { await moveRoute(at: idx, delta: -1, isIngest: isIngest) } } label: { Image(systemName: "chevron.up") }
                    .buttonStyle(.borderless)
                    .disabled(isBusyLLM || idx == 0)
                Button { Task { await moveRoute(at: idx, delta: 1, isIngest: isIngest) } } label: { Image(systemName: "chevron.down") }
                    .buttonStyle(.borderless)
                    .disabled(isBusyLLM || idx == routes.count - 1)
                Button { Task { await removeRoute(at: idx, isIngest: isIngest) } } label: {
                    Image(systemName: "trash").foregroundStyle(routes.count <= 1 ? Color.secondary.opacity(0.4) : Color.red)
                }
                .buttonStyle(.borderless)
                .disabled(isBusyLLM || routes.count <= 1)
            }
        }
    }

    private var embeddingSection: some View {
        Section(state.t("settings.models.embedding_section")) {
            if let fp = embStatus?.dbFingerprint {
                LabeledContent(state.t("settings.models.db_fingerprint")) {
                    Text("\(fp.provider) / \(fp.model) (\(fp.dims)d)").font(.caption.monospaced())
                }
            }
            if embStatus?.matched == false {
                Label(state.t("settings.models.mismatch_alert"), systemImage: "exclamationmark.triangle.fill")
                    .font(.caption).foregroundStyle(.orange)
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
                Button(state.t("settings.models.test_embedding")) { Task { await testEmbedding() } }
                    .disabled(isBusyEmb || reembedJob?.status == "running")
                Button(state.t("settings.models.reembed_btn")) { Task { await startReembed() } }
                    .buttonStyle(.borderedProminent)
                    .disabled(isBusyEmb || reembedJob?.status == "running")
            }
            if let job = reembedJob, job.status == "running" {
                ProgressView(value: Double(job.processed), total: Double(max(1, job.total)))
                Text(String(format: state.t("settings.models.reembed_running"), Int64(job.processed), Int64(job.total)))
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let embMessage {
                Text(embMessage).font(.caption).foregroundStyle(embOK ? .green : .orange).lineLimit(2)
            }
        }
    }

    // MARK: - Actions

    private func loadAll() async {
        providers = []
        defaultRoutes = []
        ingestRoutes = []
        fetchedModels = []
        embStatus = nil
        llmStatus = nil
        embMessage = nil
        do {
            let summary = try await state.apiClient.fetchLLMConfig()
            applySummary(summary)
        } catch {
            llmOK = false
            llmStatus = friendlyError(error)
        }
        if let emb = try? await state.apiClient.fetchEmbeddingStatus() {
            embStatus = emb
            reembedJob = emb.reembed
            if let fp = emb.configuredFingerprint { embProvider = fp.provider; embModel = fp.model }
        }
    }

    private func applySummary(_ summary: LLMConfigSummary) {
        providers = summary.providers
        defaultRoutes = summary.routes["default"] ?? []
        ingestRoutes = summary.routes["bulk_ingest"] ?? defaultRoutes
        separateIngest = !ingestRoutes.isEmpty && ingestRoutes != defaultRoutes
        if routeProvider.isEmpty || !providers.contains(where: { $0.name == routeProvider }) {
            routeProvider = defaultRoutes.first?.provider ?? providers.first?.name ?? ""
        }
        if routeModel.isEmpty { routeModel = defaultRoutes.first?.model ?? "" }
    }

    private func openEditor(for prov: LLMProviderConfigItem) {
        presetKey = "custom"
        editProviderID = prov.name
        editBaseURL = prov.baseURL
        editAPIKey = ""
        editCurrency = prov.currency
        showProviderEditor = true
    }

    private func applyPreset(_ key: String) {
        let presets: [String: (String, String, String)] = [
            "openai": ("openai", "https://api.openai.com/v1", "USD"),
            "deepseek": ("deepseek", "https://api.deepseek.com/v1", "CNY"),
            "dashscope": ("dashscope", "https://dashscope.aliyuncs.com/compatible-mode/v1", "CNY"),
            "siliconflow": ("siliconflow", "https://api.siliconflow.cn/v1", "CNY"),
            "gemini": ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/", "USD"),
            "openrouter": ("openrouter", "https://openrouter.ai/api/v1", "USD"),
            "ollama": ("ollama", "http://127.0.0.1:11434/v1", "USD"),
        ]
        if let (pid, url, cur) = presets[key] { editProviderID = pid; editBaseURL = url; editCurrency = cur }
    }

    private func saveProvider() async {
        isBusyLLM = true; defer { isBusyLLM = false }
        do {
            let pid = editProviderID.trimmingCharacters(in: .whitespacesAndNewlines)
            let summary = try await state.apiClient.upsertLLMProvider(
                name: pid, body: LLMProviderUpsertRequest(baseURL: editBaseURL, apiKey: editAPIKey, currency: editCurrency)
            )
            applySummary(summary)
            routeProvider = pid
            showProviderEditor = false
            llmOK = true; llmStatus = state.t("settings.models.saved")
        } catch { llmOK = false; llmStatus = friendlyError(error) }
    }

    private func removeProvider(_ name: String) async {
        isBusyLLM = true; defer { isBusyLLM = false }
        do {
            let summary = try await state.apiClient.deleteLLMProvider(name: name)
            applySummary(summary)
            llmOK = true; llmStatus = state.t("settings.models.saved")
        } catch { llmOK = false; llmStatus = friendlyError(error) }
    }

    private func fetchModels() async {
        isBusyLLM = true; defer { isBusyLLM = false }
        do {
            fetchedModels = try await state.apiClient.fetchProviderModels(ProviderModelsRequest(provider: routeProvider))
            if let first = fetchedModels.first, routeModel.isEmpty { routeModel = first }
            llmOK = true; llmStatus = "\(fetchedModels.count) models"
        } catch { llmOK = false; llmStatus = friendlyError(error) }
    }

    private func testRouteCandidate() async {
        isBusyLLM = true; defer { isBusyLLM = false }
        do {
            let base = providers.first(where: { $0.name == routeProvider })?.baseURL ?? ""
            let res = try await state.apiClient.testLLMConfig(LLMTestRequest(provider: routeProvider, baseURL: base, model: routeModel))
            llmOK = res.ok; llmStatus = "OK (\(Int(res.latencyMS))ms)"
        } catch { llmOK = false; llmStatus = friendlyError(error) }
    }

    private func appendRoute(toIngest: Bool) async {
        let entry = LLMRouteTarget(provider: routeProvider, model: routeModel.trimmingCharacters(in: .whitespacesAndNewlines))
        if toIngest {
            if !ingestRoutes.contains(entry) { ingestRoutes.append(entry) }
        } else {
            if !defaultRoutes.contains(entry) { defaultRoutes.append(entry) }
            if !separateIngest { ingestRoutes = defaultRoutes }
        }
        await persistRoutes()
    }

    private func moveRoute(at index: Int, delta: Int, isIngest: Bool) async {
        var list = isIngest ? ingestRoutes : defaultRoutes
        let target = index + delta
        guard list.indices.contains(index), list.indices.contains(target) else { return }
        list.swapAt(index, target)
        if isIngest { ingestRoutes = list } else { defaultRoutes = list; if !separateIngest { ingestRoutes = list } }
        await persistRoutes()
    }

    private func removeRoute(at index: Int, isIngest: Bool) async {
        var list = isIngest ? ingestRoutes : defaultRoutes
        guard list.count > 1, list.indices.contains(index) else { return }
        list.remove(at: index)
        if isIngest { ingestRoutes = list } else { defaultRoutes = list; if !separateIngest { ingestRoutes = list } }
        await persistRoutes()
    }

    private func persistRoutes() async {
        isBusyLLM = true; defer { isBusyLLM = false }
        do {
            let summary = try await state.apiClient.updateLLMRoutes(
                LLMRoutesUpdateRequest(
                    defaultRoutes: defaultRoutes,
                    bulkIngestRoutes: separateIngest ? ingestRoutes : nil,
                    syncBulkIngest: !separateIngest
                )
            )
            applySummary(summary)
            llmOK = true; llmStatus = state.t("settings.models.saved")
        } catch { llmOK = false; llmStatus = friendlyError(error) }
    }

    private func testEmbedding() async {
        isBusyEmb = true; defer { isBusyEmb = false }
        do {
            let res = try await state.apiClient.testEmbeddingConfig(
                EmbeddingConfigRequest(provider: embProvider, model: embModel, baseURL: embBaseURL, apiKey: embAPIKey)
            )
            embOK = res.ok; embMessage = "OK (\(res.dims)d, \(Int(res.latencyMS))ms)"
        } catch { embOK = false; embMessage = friendlyError(error) }
    }

    private func startReembed() async {
        isBusyEmb = true; defer { isBusyEmb = false }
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
            } else if let err = reembedJob?.error { embOK = false; embMessage = err }
        } catch { embOK = false; embMessage = error.localizedDescription }
    }

    private func friendlyError(_ error: Error) -> String {
        if case APIError.httpStatus(404, _) = error { return state.t("settings.models.server_outdated_404") }
        return error.localizedDescription
    }
}
