import SwiftUI
import XBrainKit

struct ExplorerAliasesBar: View {
    @Bindable var state: AppState
    let aliases: [String]
    let resolvedPath: String
    let onRefresh: () -> Void
    let onError: (String) -> Void

    @State private var newAliasText = ""
    @State private var isMutating = false

    private let columns = [
        GridItem(.adaptive(minimum: 120, maximum: 260), spacing: 6, alignment: .leading)
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !aliases.isEmpty {
                LazyVGrid(columns: columns, alignment: .leading, spacing: 6) {
                    ForEach(aliases, id: \.self) { alias in
                        HStack(spacing: 4) {
                            NamespaceTagChip(text: alias)
                            Button {
                                Task { await removeAlias(alias) }
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            .buttonStyle(.plain)
                            .disabled(isMutating)
                        }
                    }
                }
            }

            HStack(spacing: 6) {
                Text(state.t("explorer.aliases"))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                TextField(state.t("explorer.aliases.add_placeholder"), text: $newAliasText)
                    .textFieldStyle(.roundedBorder)
                    .font(.caption)
                    .frame(maxWidth: 220)
                    .onSubmit {
                        Task { await addAlias() }
                    }
                Button {
                    Task { await addAlias() }
                } label: {
                    Image(systemName: "plus.circle.fill")
                        .font(.caption)
                }
                .buttonStyle(.plain)
                .disabled(isMutating || newAliasText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
    }

    private func addAlias() async {
        let alias = newAliasText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !alias.isEmpty, !resolvedPath.isEmpty else { return }
        isMutating = true
        defer { isMutating = false }
        do {
            _ = try await state.apiClient.addAlias(aliasPath: alias, canonicalPath: resolvedPath)
            newAliasText = ""
            onRefresh()
        } catch {
            onError(error.localizedDescription)
        }
    }

    private func removeAlias(_ alias: String) async {
        isMutating = true
        defer { isMutating = false }
        do {
            try await state.apiClient.deleteAlias(aliasPath: alias)
            onRefresh()
        } catch {
            onError(error.localizedDescription)
        }
    }
}
