import SwiftUI
import XBrainKit

public struct PolicyGovernanceView: View {
    @Bindable var state: AppState

    @State private var policy = PolicyConfigModel()
    @State private var publicHostsText: String = ""
    @State private var editingRuleIndex: Int?
    @State private var showRuleSheet: Bool = false
    @State private var showAdvancedGuard: Bool = false

    @State private var testCwd: String = ""
    @State private var testRemote: String = ""
    @State private var evalResult: PolicyEvalResponse?
    @State private var banner: String?

    public init(state: AppState) {
        self.state = state
    }

    private var activePreset: TruthGuardPreset {
        TruthGuardPreset.detect(from: policy.truthGuard)
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                HStack {
                    Text(state.t("governance.tab.policy")).font(.headline)
                    Spacer()
                    Button(state.t("common.refresh")) { Task { await loadPolicy() } }
                    Button(state.t("policy.save_reload")) { Task { await savePolicy() } }
                        .buttonStyle(.borderedProminent)
                }

                if let banner {
                    InlineFeedbackBanner(message: banner, kind: .info) { self.banner = nil }
                }

                truthGuardCard
                workspaceDefaultsCard
                rulesCard
                sandboxCard
            }
            .padding(DesignTokens.Spacing.lg)
        }
        .task { await loadPolicy() }
        .sheet(isPresented: $showRuleSheet) {
            PolicyRuleEditorSheet(
                state: state,
                existing: editingRuleIndex.map { policy.workspacePolicy.rules[$0] }
            ) { rule in
                if let idx = editingRuleIndex {
                    policy.workspacePolicy.rules[idx] = rule
                } else {
                    policy.workspacePolicy.rules.append(rule)
                }
            }
        }
    }

    private var truthGuardCard: some View {
        SurfaceCard(title: state.t("policy.truth_guard")) {
            VStack(alignment: .leading, spacing: 10) {
                Toggle(state.t("policy.enabled"), isOn: $policy.truthGuard.enabled)

                Text(state.t("policy.preset.title"))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)

                HStack(spacing: 8) {
                    ForEach(TruthGuardPreset.selectablePresets) { preset in
                        let selected = activePreset == preset
                        Button {
                            preset.apply(to: &policy.truthGuard)
                            if preset == .custom { showAdvancedGuard = true }
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(preset.title(lang: state.language))
                                    .font(.caption.weight(.semibold))
                                Text(preset.subtitle(lang: state.language))
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(8)
                            .background(selected ? Color.accentColor.opacity(0.14) : DesignTokens.Surface.canvas)
                            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                                    .stroke(selected ? Color.accentColor : DesignTokens.Surface.strokeSubtle, lineWidth: selected ? 1.5 : 1)
                            )
                        }
                        .buttonStyle(.plain)
                    }
                }

                DisclosureGroup(state.t("policy.advanced_params"), isExpanded: $showAdvancedGuard) {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("\(state.t("policy.vec_threshold")): \(policy.truthGuard.vecThreshold, specifier: "%.2f")")
                                .font(.callout.monospacedDigit())
                                .frame(width: 210, alignment: .leading)
                            Slider(value: $policy.truthGuard.vecThreshold, in: 0.1...0.95, step: 0.05)
                        }
                        HStack {
                            Text("\(state.t("policy.trgm_threshold")): \(policy.truthGuard.trgmThreshold, specifier: "%.2f")")
                                .font(.callout.monospacedDigit())
                                .frame(width: 210, alignment: .leading)
                            Slider(value: $policy.truthGuard.trgmThreshold, in: 0.05...0.8, step: 0.05)
                        }
                        Stepper("\(state.t("policy.max_candidates")): \(policy.truthGuard.maxCandidates)", value: $policy.truthGuard.maxCandidates, in: 1...10)
                    }
                    .padding(.top, 6)
                }
                .font(.caption.weight(.medium))
            }
        }
    }

    private var workspaceDefaultsCard: some View {
        SurfaceCard(title: state.t("policy.workspace_defaults")) {
            VStack(alignment: .leading, spacing: 10) {
                Toggle(state.t("policy.treat_unlisted"), isOn: $policy.workspacePolicy.treatUnlistedGitHostAsWork)
                TextField(state.t("policy.public_git_hosts"), text: $publicHostsText)
                    .textFieldStyle(.roundedBorder)
            }
        }
    }

    private var rulesCard: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("\(state.t("policy.rules_title")) (\(policy.workspacePolicy.rules.count))")
                        .font(.headline)
                    Spacer()
                    Button(state.t("policy.add_rule")) {
                        editingRuleIndex = nil
                        showRuleSheet = true
                    }
                }
                if policy.workspacePolicy.rules.isEmpty {
                    Text(state.t("policy.rules_empty")).font(.caption).foregroundStyle(.secondary)
                } else {
                    ForEach(Array(policy.workspacePolicy.rules.enumerated()), id: \.element.id) { idx, rule in
                        HStack {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(rule.name).font(.subheadline.bold())
                                let visText = rule.forceVisibility ?? state.t("visibility.auto")
                                Text("\(rule.forceTags.joined(separator: ", ")) · \(visText)")
                                    .font(.caption.monospaced())
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button(state.t("policy.rule.edit")) {
                                editingRuleIndex = idx
                                showRuleSheet = true
                            }
                            Button(role: .destructive) {
                                policy.workspacePolicy.rules.remove(at: idx)
                            } label: { Image(systemName: "trash") }
                            .buttonStyle(.borderless)
                            .accessibilityLabel(state.t("common.delete"))
                        }
                        .padding(8)
                        .background(DesignTokens.Surface.canvas)
                        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                    }
                }
            }
        }
    }

    private var sandboxCard: some View {
        SurfaceCard(title: state.t("policy.sandbox")) {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    TextField(state.t("policy.sandbox.cwd"), text: $testCwd).textFieldStyle(.roundedBorder)
                    TextField(state.t("policy.sandbox.remote"), text: $testRemote).textFieldStyle(.roundedBorder)
                    Button(state.t("policy.evaluate")) { Task { await evaluate() } }
                }
                if let evalResult {
                    let noneText = state.t("policy.sandbox.none")
                    VStack(alignment: .leading, spacing: 4) {
                        Text("\(state.t("policy.sandbox.effective_remote")): \(evalResult.effectiveGitRemote.isEmpty ? noneText : evalResult.effectiveGitRemote)")
                        Text("\(state.t("policy.sandbox.force_tags")): \(evalResult.forceTags.isEmpty ? noneText : evalResult.forceTags.joined(separator: ", "))")
                        Text("\(state.t("policy.sandbox.force_visibility")): \(evalResult.forceVisibility.isEmpty ? state.t("visibility.auto") : evalResult.forceVisibility)")
                        Text("\(state.t("policy.sandbox.reasons")): \(evalResult.matchedReasons.joined(separator: ", "))")
                    }
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func loadPolicy() async {
        do {
            let loaded = try await state.apiClient.fetchPolicy()
            policy = loaded
            publicHostsText = loaded.workspacePolicy.publicGitHosts.joined(separator: ", ")
        } catch { banner = error.localizedDescription }
    }

    private func savePolicy() async {
        policy.workspacePolicy.publicGitHosts = publicHostsText
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
            .filter { !$0.isEmpty }
        do {
            let saved = try await state.apiClient.updatePolicy(policy)
            policy = saved
            publicHostsText = saved.workspacePolicy.publicGitHosts.joined(separator: ", ")
            banner = state.t("policy.saved_banner")
        } catch { banner = error.localizedDescription }
    }

    private func evaluate() async {
        do {
            evalResult = try await state.apiClient.evaluatePolicy(
                cwd: testCwd.isEmpty ? nil : testCwd,
                gitRemote: testRemote.isEmpty ? nil : testRemote
            )
        } catch { banner = error.localizedDescription }
    }
}

private struct PolicyRuleEditorSheet: View {
    @Environment(\.dismiss) private var dismiss
    let state: AppState
    let existing: WorkspaceRuleModel?
    let onSave: (WorkspaceRuleModel) -> Void

    @State private var name = ""
    @State private var gitHosts = ""
    @State private var gitPatterns = ""
    @State private var pathPrefixes = ""
    @State private var forceTags = ""
    @State private var forceVisibility = "private"
    @State private var exempt = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(existing == nil ? state.t("policy.rule.add_title") : state.t("policy.rule.edit_title")).font(.headline)
            TextField(state.t("policy.rule.name"), text: $name).textFieldStyle(.roundedBorder)
            TextField(state.t("policy.rule.git_hosts"), text: $gitHosts).textFieldStyle(.roundedBorder)
            TextField(state.t("policy.rule.git_patterns"), text: $gitPatterns).textFieldStyle(.roundedBorder)
            TextField(state.t("policy.rule.path_prefixes"), text: $pathPrefixes).textFieldStyle(.roundedBorder)
            TextField(state.t("policy.rule.force_tags"), text: $forceTags).textFieldStyle(.roundedBorder)
            HStack {
                Picker(state.t("policy.rule.force_visibility"), selection: $forceVisibility) {
                    Text(state.t("visibility.private")).tag("private")
                    Text(state.t("visibility.family")).tag("family")
                    Text(state.t("visibility.auto")).tag("")
                }.frame(width: 220)
                Toggle(state.t("policy.rule.exempt_unlisted"), isOn: $exempt)
            }
            HStack {
                Spacer()
                Button(state.t("common.cancel")) { dismiss() }
                Button(state.t("common.save")) {
                    let split: (String) -> [String] = {
                        $0.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
                    }
                    onSave(WorkspaceRuleModel(
                        name: name.isEmpty ? "rule" : name,
                        gitHosts: split(gitHosts),
                        gitURLPatterns: split(gitPatterns),
                        pathPrefixes: split(pathPrefixes),
                        forceTags: split(forceTags).map { $0.lowercased() },
                        forceVisibility: forceVisibility.isEmpty ? nil : forceVisibility,
                        exemptUnlistedGitHost: exempt
                    ))
                    dismiss()
                }.buttonStyle(.borderedProminent)
            }
        }
        .padding(18)
        .frame(width: 520, height: 360)
        .onAppear {
            guard let existing else { return }
            name = existing.name
            gitHosts = existing.gitHosts.joined(separator: ", ")
            gitPatterns = existing.gitURLPatterns.joined(separator: ", ")
            pathPrefixes = existing.pathPrefixes.joined(separator: ", ")
            forceTags = existing.forceTags.joined(separator: ", ")
            forceVisibility = existing.forceVisibility ?? ""
            exempt = existing.exemptUnlistedGitHost
        }
    }
}
