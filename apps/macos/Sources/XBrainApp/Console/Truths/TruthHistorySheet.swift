import SwiftUI
import XBrainKit

public struct TruthHistorySheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let items: [TruthHistoryItem]
    let currentContent: String
    let onRollback: (Int) -> Void
    @State private var pendingRollbackVersion: Int?

    public var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            HStack {
                Text(state.t("truths.history")).font(.headline)
                Spacer()
                Button(state.t("common.cancel")) { dismiss() }
            }

            if items.isEmpty {
                EmptyStateView(title: state.t("truths.history.empty"), systemImage: "clock")
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                        ForEach(items) { h in
                            SurfaceCard {
                                HStack {
                                    Text("v\(h.version) — \(h.title)")
                                        .font(.subheadline.weight(.semibold))
                                    Spacer()
                                    Text(XBrainFormatters.formatLocalTimestamp(h.supersededAt))
                                        .font(.caption2.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                    Button(state.t("truths.rollback")) {
                                        pendingRollbackVersion = h.version
                                    }
                                    .buttonStyle(.bordered)
                                    .controlSize(.small)
                                }
                                if !h.reason.isEmpty {
                                    Text("\(state.t("truths.history.reason")): \(h.reason)")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                UnifiedDiffView(oldText: h.content, newText: currentContent, lang: state.language)
                            }
                        }
                    }
                }
            }
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 720, height: 520)
        .alert(
            String(format: state.t("truths.confirm.rollback.title"), pendingRollbackVersion ?? 0),
            isPresented: Binding(get: { pendingRollbackVersion != nil }, set: { if !$0 { pendingRollbackVersion = nil } }),
            presenting: pendingRollbackVersion
        ) { ver in
            Button(state.t("truths.rollback")) { onRollback(ver) }
            Button(state.t("common.cancel"), role: .cancel) {}
        } message: { ver in
            Text(String(format: state.t("truths.confirm.rollback.msg"), ver))
        }
    }
}
