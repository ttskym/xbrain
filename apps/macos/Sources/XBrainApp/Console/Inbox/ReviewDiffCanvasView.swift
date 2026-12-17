import SwiftUI
import XBrainKit

public struct ReviewDiffCanvasView: View {
    public enum CanvasMode: String, CaseIterable, Identifiable {
        case diff
        case preview
        case edit

        public var id: String { rawValue }
    }

    @Bindable var state: AppState
    let review: PendingReview
    @Binding var editedProposal: String
    let isBusy: Bool
    let onApprove: (String?) -> Void
    let onReject: () -> Void
    let onRejectAllForKey: (String) -> Void

    @State private var canvasMode: CanvasMode = .diff
    @State private var showFullDiff: Bool = false
    @State private var showEvidence: Bool = false

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                inlineHeader
                Divider()

                reasonCallout

                if !review.evidenceSnippet.isEmpty {
                    DisclosureGroup(state.t("truths.evidence"), isExpanded: $showEvidence) {
                        Text(review.evidenceSnippet)
                            .font(.caption.monospaced())
                            .textSelection(.enabled)
                            .padding(DesignTokens.Spacing.sm)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(DesignTokens.Surface.canvas)
                            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                    }
                    .padding(DesignTokens.Spacing.sm)
                    .background(DesignTokens.Surface.control)
                    .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous)
                            .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                    )
                }

                modeContent
            }
            .frame(maxWidth: 820, alignment: .leading)
            .padding(DesignTokens.Spacing.xl)
            .frame(maxWidth: .infinity)
        }
        .background(DesignTokens.Surface.canvas)
        .onAppear {
            canvasMode = (review.reviewKind == .create || (review.currentContent ?? "").isEmpty) ? .preview : .diff
        }
        .onChange(of: review.id) { _, _ in
            canvasMode = (review.reviewKind == .create || (review.currentContent ?? "").isEmpty) ? .preview : .diff
        }
    }

    private var localizedKind: String {
        switch review.kind {
        case "preferences": return state.t("truths.kind.preferences")
        case "profile": return state.t("truths.kind.profile")
        case "entities": return state.t("truths.kind.entities")
        default: return review.kind
        }
    }

    private func modeLabel(_ mode: CanvasMode) -> String {
        switch mode {
        case .preview: return state.t("inbox.mode.preview")
        case .diff: return state.t("inbox.mode.diff")
        case .edit: return state.t("inbox.mode.edit")
        }
    }

    private var inlineHeader: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
            HStack(alignment: .top, spacing: DesignTokens.Spacing.md) {
                VStack(alignment: .leading, spacing: 5) {
                    if let title = review.currentTitle, !title.isEmpty {
                        Text(title)
                            .font(.title2.bold())
                            .textSelection(.enabled)
                    }
                    HStack(spacing: 6) {
                        StatusPill(
                            text: state.t(review.reviewKind == .create ? "inbox.kind.create" : "inbox.kind.update"),
                            color: review.reviewKind == .create ? .accentColor : .orange
                        )
                        if review.kind != "entities" {
                            StatusPill(
                                text: localizedKind,
                                color: review.kind == "preferences" ? .orange : .purple
                            )
                        }
                        Text(review.targetKey)
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                    }
                }

                Spacer(minLength: DesignTokens.Spacing.sm)

                HStack(spacing: DesignTokens.Spacing.xs) {
                    ExplorerGhostIconButton(
                        systemName: "xmark",
                        helpText: "\(state.t("truths.reject")) (⌘⌫)",
                        isDestructive: true
                    ) {
                        onReject()
                    }
                    .keyboardShortcut(.delete, modifiers: .command)
                    .accessibilityHint(state.t("a11y.inbox.reject_hint"))
                    .disabled(isBusy)

                    ExplorerGhostIconButton(
                        systemName: "checkmark",
                        helpText: "\(state.t("truths.approve")) (⌘↩)",
                        isActive: true
                    ) {
                        onApprove(canvasMode == .edit ? editedProposal : nil)
                    }
                    .keyboardShortcut(.return, modifiers: .command)
                    .accessibilityHint(state.t("a11y.inbox.approve_hint"))
                    .disabled(isBusy)
                }
            }

            HStack(spacing: 8) {
                HStack(spacing: 6) {
                    ForEach([CanvasMode.preview, .diff, .edit]) { mode in
                        let active = canvasMode == mode
                        Button {
                            canvasMode = mode
                        } label: {
                            Text(modeLabel(mode))
                                .font(.caption.weight(active ? .semibold : .regular))
                                .padding(.horizontal, 10)
                                .padding(.vertical, 5)
                                .background(active ? Color.accentColor.opacity(0.14) : DesignTokens.Surface.control)
                                .foregroundStyle(active ? Color.accentColor : Color.primary)
                                .clipShape(Capsule())
                                .overlay(
                                    Capsule().stroke(active ? Color.accentColor.opacity(0.35) : DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
                .accessibilityLabel(state.t("a11y.inbox.canvas_mode"))

                Spacer(minLength: 8)

                if canvasMode == .diff {
                    Toggle(state.t("truths.show_full_diff"), isOn: $showFullDiff)
                        .toggleStyle(.checkbox)
                        .font(.caption)
                    Button(state.t("truths.reject_same_key"), role: .destructive) {
                        onRejectAllForKey(review.targetKey)
                    }
                    .buttonStyle(.borderless)
                    .font(.caption)
                }
            }
        }
    }

    private var reasonCallout: some View {
        let shape = RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous)
        let text = review.reason.isEmpty ? state.t("truths.legacy_warning") : "\(state.t("truths.reason")): \(review.reason)"
        return Text(text)
            .font(.callout)
            .foregroundStyle(.primary)
            .textSelection(.enabled)
            .padding(.vertical, DesignTokens.Spacing.sm)
            .padding(.trailing, DesignTokens.Spacing.md)
            .padding(.leading, DesignTokens.Spacing.md + 3)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DesignTokens.Surface.control)
            .clipShape(shape)
            .overlay(alignment: .leading) {
                Rectangle()
                    .fill(Color.orange)
                    .frame(width: 3)
            }
            .clipShape(shape)
            .overlay(shape.stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1))
    }

    @ViewBuilder
    private var modeContent: some View {
        switch canvasMode {
        case .diff:
            UnifiedDiffView(
                oldText: review.currentContent ?? "",
                newText: review.proposedContent,
                lang: state.language,
                showFullDiff: showFullDiff
            )
        case .preview:
            SurfaceCard(padding: DesignTokens.Spacing.lg) {
                EditorialMarkdownView(
                    markdown: editedProposal.isEmpty ? review.proposedContent : editedProposal,
                    constrainWidth: false,
                    lang: state.language
                )
            }
        case .edit:
            TextEditor(text: $editedProposal)
                .font(.system(.body, design: .monospaced))
                .frame(minHeight: 320)
                .padding(DesignTokens.Spacing.xs)
                .background(DesignTokens.Surface.canvas)
                .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                        .stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1)
                )
        }
    }
}
