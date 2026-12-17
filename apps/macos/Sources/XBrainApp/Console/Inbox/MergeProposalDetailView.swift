import SwiftUI
import XBrainKit

struct MergeProposalDetailView: View {
    @Bindable var state: AppState
    let proposal: MergeProposal
    @Binding var draft: String
    let isBusy: Bool
    let draftIsEdited: Bool
    let draftIsBlank: Bool
    let onDeleteSources: () -> Void
    let onReject: () -> Void
    let onApprove: () -> Void

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                Text(state.t("merge.originals")).font(.headline)
                ForEach(proposal.sources) { src in
                    VStack(alignment: .leading, spacing: 4) {
                        Text(src.text)
                            .font(.system(.body, design: .monospaced))
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        HStack(spacing: 8) {
                            Text(src.source ?? src.id)
                                .font(.caption2.monospaced())
                                .foregroundStyle(.tertiary)
                                .lineLimit(1)
                            Spacer()
                            Text(XBrainFormatters.formatLocalTimestamp(src.createdAt ?? ""))
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.tertiary)
                        }
                    }
                    .padding(DesignTokens.Spacing.sm)
                    .background(DesignTokens.Surface.cardTint, in: RoundedRectangle(cornerRadius: DesignTokens.Radius.md))
                    .overlay(RoundedRectangle(cornerRadius: DesignTokens.Radius.md).stroke(DesignTokens.Surface.strokeSubtle))
                }

                if !proposal.conflictFlags.isEmpty {
                    VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                        Text(state.t("merge.conflicts")).font(.headline).foregroundStyle(.red)
                        if let note = conflictExplanation(from: proposal.reason) {
                            Text(note)
                                .font(.callout)
                                .foregroundStyle(.primary)
                                .textSelection(.enabled)
                                .padding(.bottom, 2)
                        }
                        ForEach(proposal.conflictFlags, id: \.slot) { flag in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(flag.slot)
                                    .font(.callout.weight(.semibold))
                                    .foregroundStyle(.red)
                                ForEach(flag.values, id: \.self) { val in
                                    Text("• \(val)")
                                        .font(.callout)
                                        .foregroundStyle(.primary)
                                        .textSelection(.enabled)
                                        .padding(.leading, 8)
                                }
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(DesignTokens.Spacing.sm)
                    .background(Color.red.opacity(0.08), in: RoundedRectangle(cornerRadius: DesignTokens.Radius.md))
                }

                Divider()

                HStack(spacing: DesignTokens.Spacing.sm) {
                    Text(state.t("merge.draft")).font(.headline)
                    if draftIsEdited {
                        StatusPill(text: state.t("merge.edited"), color: .orange)
                    }
                    Spacer()
                }
                if proposal.needsDraftFromUser {
                    Text(state.t("merge.need_draft"))
                        .font(.callout)
                        .foregroundStyle(.orange)
                }
                TextEditor(text: $draft)
                    .font(.system(.body, design: .monospaced))
                    .frame(minHeight: 180, maxHeight: 320)
                    .padding(DesignTokens.Spacing.xs)
                    .scrollContentBackground(.hidden)
                    .background(DesignTokens.Surface.canvas, in: RoundedRectangle(cornerRadius: DesignTokens.Radius.md))
                    .overlay(RoundedRectangle(cornerRadius: DesignTokens.Radius.md).stroke(DesignTokens.Surface.strokeSubtle))

                HStack {
                    Spacer()
                    Button(role: .destructive) {
                        onDeleteSources()
                    } label: {
                        Text(state.t("merge.delete_sources"))
                    }
                    .disabled(isBusy)
                    Button(role: .destructive) {
                        onReject()
                    } label: {
                        Text(state.t("merge.reject"))
                    }
                    .disabled(isBusy)

                    Button {
                        onApprove()
                    } label: {
                        if isBusy { ProgressView().controlSize(.small) } else { Text(state.t("merge.approve")) }
                    }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(isBusy || draftIsBlank)
                }
            }
            .frame(maxWidth: 820, alignment: .leading)
            .padding(DesignTokens.Spacing.xl)
            .frame(maxWidth: .infinity)
        }
        .background(DesignTokens.Surface.canvas)
    }

    private func conflictExplanation(from reason: String) -> String? {
        guard let range = reason.range(of: " — ") else { return nil }
        let note = String(reason[range.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines)
        return note.isEmpty ? nil : note
    }
}
