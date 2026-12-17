import SwiftUI
import XBrainKit

public struct CommandPaletteSheet: View {
    private struct CommandEntry: Identifiable {
        let id: String
        let title: String
        let subtitle: String?
        let symbol: String
        let action: () -> Void
    }

    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState

    @State private var query: String = ""
    @State private var truths: [TruthFact] = []
    @State private var shortTerms: [ShortTermMemoryItem] = []

    public init(state: AppState) {
        self.state = state
    }

    private var entries: [CommandEntry] {
        var list: [CommandEntry] = []

        for section in ConsoleSection.allCases {
            list.append(
                CommandEntry(
                    id: "sec:\(section.rawValue)",
                    title: section.title(lang: state.language),
                    subtitle: "⌘\(ConsoleSection.allCases.firstIndex(of: section).map { $0 + 1 } ?? 1)",
                    symbol: section.symbol
                ) {
                    state.openConsole(section: section, truthsSubTab: nil)
                }
            )
        }

        list.append(
            CommandEntry(
                id: "act:sync",
                title: state.t("cmdk.action.sync"),
                subtitle: nil,
                symbol: "arrow.triangle.2.circlepath"
            ) {
                Task { await state.syncLocalSessions() }
            }
        )
        list.append(
            CommandEntry(
                id: "act:onboarding",
                title: state.t("cmdk.action.onboarding"),
                subtitle: nil,
                symbol: "sparkles.rectangle.stack"
            ) {
                state.onOpenOnboarding?()
            }
        )
        list.append(
            CommandEntry(
                id: "act:settings",
                title: state.t("cmdk.action.settings"),
                subtitle: "⌘,",
                symbol: "gearshape"
            ) {
                state.openSettings()
            }
        )

        for t in truths {
            list.append(
                CommandEntry(id: "truth:\(t.key)", title: t.title, subtitle: t.key, symbol: "checkmark.seal") {
                    state.openDeepLink(.truth(key: t.key))
                }
            )
        }

        for stm in shortTerms {
            list.append(
                CommandEntry(id: "stm:\(stm.scopeKey)", title: stm.title, subtitle: stm.scopeKey, symbol: "bolt.horizontal.circle") {
                    state.openDeepLink(.shortTerm(item: stm))
                }
            )
        }

        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return list }
        return list.filter {
            $0.title.lowercased().contains(q) || ($0.subtitle?.lowercased().contains(q) ?? false)
        }
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.sm) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(.secondary)
                TextField(state.t("cmdk.placeholder"), text: $query)
                    .textFieldStyle(.plain)
                    .font(.system(size: 15))
                    .onSubmit {
                        if let first = entries.first {
                            first.action()
                            dismiss()
                        }
                    }
                KeyCapView("Esc")
            }
            .padding(DesignTokens.Spacing.md)

            Divider()

            if entries.isEmpty {
                EmptyStateView(title: state.t("cmdk.empty"), systemImage: "magnifyingglass")
                    .frame(height: 240)
            } else {
                List(entries) { entry in
                    Button {
                        entry.action()
                        dismiss()
                    } label: {
                        HStack {
                            Label(entry.title, systemImage: entry.symbol)
                            Spacer()
                            if let sub = entry.subtitle {
                                Text(sub)
                                    .font(.caption.monospaced())
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .padding(.vertical, 3)
                }
                .listStyle(.inset)
                .frame(height: 300)
            }
        }
        .frame(width: 520)
        .task {
            truths = (try? await state.apiClient.listTruths()) ?? []
            shortTerms = (try? await state.apiClient.listShortTermMemories(includeInactive: false, limit: 30)) ?? []
        }
    }
}
