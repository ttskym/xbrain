import SwiftUI
import XBrainKit

public struct IntegrationDiffSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let targetTitle: String
    let previews: [ConfigFileDiffPreview]
    let onApply: () -> Void

    public init(
        state: AppState,
        targetTitle: String,
        previews: [ConfigFileDiffPreview],
        onApply: @escaping () -> Void
    ) {
        self.state = state
        self.targetTitle = targetTitle
        self.previews = previews
        self.onApply = onApply
    }

    private var hasPendingChanges: Bool {
        previews.contains { $0.oldContent != $0.newContent }
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(state.t("integrations.diff.title")) · \(targetTitle)")
                        .font(.headline)
                    Text(state.t("integrations.diff.backup_notice"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
            }

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                    if !hasPendingChanges {
                        InlineFeedbackBanner(message: state.t("integrations.diff.no_changes"), kind: .info)
                    }
                    ForEach(previews) { item in
                        SurfaceCard {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Text(item.path)
                                        .font(.caption.monospaced().weight(.semibold))
                                        .textSelection(.enabled)
                                    Spacer()
                                    if item.oldContent == item.newContent {
                                        StatusPill(text: state.t("integrations.status.configured"), color: .green)
                                    } else {
                                        StatusPill(text: item.isNewFile ? "NEW" : "UPDATE", color: .orange)
                                    }
                                }
                                if item.oldContent != item.newContent {
                                    UnifiedDiffView(
                                        oldText: item.oldContent,
                                        newText: item.newContent,
                                        lang: state.language
                                    )
                                }
                            }
                        }
                    }
                }
            }

            Divider()

            HStack {
                Spacer()
                Button(state.t("common.cancel")) { dismiss() }
                Button(state.t("integrations.diff.apply")) {
                    onApply()
                    dismiss()
                }
                .buttonStyle(.borderedProminent)
                .disabled(!hasPendingChanges)
            }
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 760, height: 540)
    }
}
