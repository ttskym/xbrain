import SwiftUI
import XBrainKit

public struct TruthMetadataInspector: View {
    @Bindable var state: AppState
    let fact: TruthFact
    let onShowHistory: () -> Void
    let onDelete: () -> Void

    @State private var showDeleteConfirm = false

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                Text(state.t("truths.inspector.title"))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)

                metaRow(state.t("truths.inspector.version"), "v\(fact.version)")
                metaRow(state.t("truths.field.visibility"), state.t("visibility.\(fact.visibility)"))
                if !fact.source.isEmpty {
                    metaRow(state.t("truths.inspector.source"), fact.source)
                }
                if !fact.updatedAt.isEmpty {
                    metaRow(state.t("truths.inspector.updated"), XBrainFormatters.formatLocalTimestamp(fact.updatedAt))
                }

                if !fact.tags.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(state.t("truths.inspector.tags"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        ForEach(fact.tags, id: \.self) { tag in
                            NamespaceTagChip(text: "#\(tag)")
                        }
                    }
                }

                Divider()

                Button {
                    onShowHistory()
                } label: {
                    Label(state.t("truths.history"), systemImage: "clock.arrow.circlepath")
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)

                Button(role: .destructive) {
                    showDeleteConfirm = true
                } label: {
                    Label(state.t("truths.delete"), systemImage: "trash")
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
            }
            .padding(DesignTokens.Spacing.md)
        }
        .background(DesignTokens.Surface.control.opacity(0.6))
        .confirmationDialog(state.t("truths.delete"), isPresented: $showDeleteConfirm, titleVisibility: .visible) {
            Button(state.t("truths.delete"), role: .destructive) { onDelete() }
            Button(state.t("common.cancel"), role: .cancel) {}
        }
    }

    private func metaRow(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.caption2).foregroundStyle(.secondary)
            Text(value).font(.caption.monospaced()).textSelection(.enabled)
        }
    }
}
