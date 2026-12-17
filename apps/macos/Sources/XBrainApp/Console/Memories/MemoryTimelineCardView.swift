import AppKit
import SwiftUI
import XBrainKit

struct MemoryTimelineCardView: View {
    @Bindable var state: AppState
    let mem: MemoryEntry
    let isHighlighted: Bool
    let onDelete: () -> Void

    @State private var isHovered = false
    @State private var isCopied = false

    private var needsRichMarkdown: Bool {
        mem.content.contains("```") || mem.content.contains("\n| ") || mem.content.contains("\n# ")
    }

    private func sourceAccentColor(_ source: String) -> Color {
        let lower = source.lowercased()
        if lower.contains("claude") { return .orange }
        if lower.contains("codex") || lower.contains("openai") { return .green }
        return (lower.contains("gemini") || lower.contains("antigravity")) ? .blue : .accentColor
    }

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous)
        let ts = mem.updatedAt.isEmpty ? mem.createdAt : mem.updatedAt

        VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            HStack(spacing: DesignTokens.Spacing.xs) {
                StatusPill(
                    text: localizedKindLabel(mem.kind, state: state),
                    color: mem.kind == "patterns" ? .indigo : .purple
                )
                if !mem.entityPath.isEmpty {
                    NamespaceTagChip(text: mem.entityPath)
                }
                KnowledgeSourcePill(source: mem.source, state: state)
                Spacer(minLength: 6)
                HStack(spacing: 4) {
                    ExplorerGhostIconButton(
                        systemName: isCopied ? "checkmark" : "doc.on.doc",
                        helpText: state.t("common.copy"),
                        size: 22,
                        iconFont: .caption,
                        isActive: isCopied
                    ) {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(mem.content, forType: .string)
                        isCopied = true
                    }
                    ExplorerGhostIconButton(
                        systemName: "trash",
                        helpText: state.t("common.delete"),
                        size: 22,
                        iconFont: .caption,
                        isDestructive: true,
                        action: onDelete
                    )
                }
                .opacity(isHovered || isCopied ? 1 : 0)
                .allowsHitTesting(isHovered || isCopied)
                if !ts.isEmpty {
                    Text(XBrainFormatters.formatLocalTimestamp(ts))
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.tertiary)
                        .lineLimit(1)
                }
            }
            .frame(minHeight: 22)

            if needsRichMarkdown {
                EditorialMarkdownView(markdown: mem.content, compact: true, constrainWidth: false, lang: state.language)
            } else {
                Text(mem.content)
                    .font(.callout)
                    .foregroundStyle(.primary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if !mem.tags.isEmpty {
                HStack(spacing: 6) {
                    ForEach(mem.tags, id: \.self) { tag in
                        NamespaceTagChip(text: "#\(tag)")
                    }
                }
            }
        }
        .padding(.vertical, DesignTokens.Spacing.sm)
        .padding(.trailing, DesignTokens.Spacing.md)
        .padding(.leading, DesignTokens.Spacing.md + 3)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DesignTokens.Surface.control)
        .clipShape(shape)
        .overlay(alignment: .leading) {
            Rectangle()
                .fill(sourceAccentColor(mem.source))
                .frame(width: 3)
        }
        .clipShape(shape)
        .overlay(
            shape.stroke(
                isHighlighted ? Color.accentColor : DesignTokens.Surface.strokeSubtle,
                lineWidth: isHighlighted ? 1.5 : 1
            )
        )
        .onHover { isHovered = $0 }
    }
}
