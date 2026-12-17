import SwiftUI
import XBrainKit

public struct QuickBarResultRow: View {
    @Bindable var state: AppState
    let item: QuickBarResultItem
    let query: String
    let isSelected: Bool
    let isExpanded: Bool
    let isCopied: Bool
    let onSelect: () -> Void
    let onToggleExpand: () -> Void
    let onCopy: () -> Void

    public var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            HStack(spacing: DesignTokens.Spacing.xs) {
                sourceBadge

                Text(item.title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)

                if let ep = item.entityPath, !ep.isEmpty {
                    Text(ep)
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                } else if let subtitle = item.subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }

                Spacer(minLength: 6)

                if isCopied {
                    StatusPill(text: state.t("quickbar.copied"), color: .green, systemImage: "checkmark")
                }

                Button(action: onCopy) {
                    Image(systemName: isCopied ? "checkmark" : "doc.on.doc")
                        .font(.caption)
                        .foregroundStyle(isCopied ? .green : .secondary)
                }
                .buttonStyle(.borderless)
                .help(state.t("quickbar.copy"))

                Button(action: onToggleExpand) {
                    Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
            }

            if !isExpanded {
                highlightedSnippet
                    .font(.caption)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                ScrollView {
                    EditorialMarkdownView(
                        markdown: item.markdownBody,
                        constrainWidth: false,
                        lang: state.language
                    )
                    .padding(DesignTokens.Spacing.sm)
                }
                .frame(maxHeight: 200)
                .background(DesignTokens.Surface.canvas)
                .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                        .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                )
            }
        }
        .padding(.horizontal, DesignTokens.Spacing.sm)
        .padding(.vertical, 9)
        .background(rowBackground)
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous)
                .stroke(
                    isSelected ? Color.accentColor.opacity(0.45) : DesignTokens.Surface.strokeSubtle,
                    lineWidth: isSelected ? 1.2 : 0.8
                )
        )
        .contentShape(Rectangle())
        .onTapGesture {
            onSelect()
            onToggleExpand()
        }
    }

    @ViewBuilder
    private var sourceBadge: some View {
        switch item.source {
        case .truth:
            StatusPill(text: state.t("quickbar.source.truth"), color: .accentColor, systemImage: "checkmark.seal.fill")
        case .shortTerm:
            HStack(spacing: 5) {
                Circle()
                    .fill(Color.green)
                    .frame(width: 6, height: 6)
                Text(state.t("quickbar.source.short_term"))
                    .font(.caption2.weight(.semibold))
            }
            .foregroundStyle(.teal)
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(Color.teal.opacity(0.14))
            .clipShape(Capsule())
        case .memory:
            StatusPill(text: state.t("quickbar.source.memory"), color: .purple, systemImage: "brain.head.profile")
        case .document:
            StatusPill(text: state.t("quickbar.source.document"), color: .orange, systemImage: "doc.text.fill")
        }
    }

    private var rowBackground: Color {
        if isSelected {
            return Color.accentColor.opacity(0.11)
        }
        return DesignTokens.Surface.cardTint
    }

    private var highlightedSnippet: Text {
        let segs = QuickBarHighlighter.segments(in: item.snippet, query: query)
        if segs.isEmpty {
            return Text(item.snippet).foregroundStyle(.secondary)
        }
        return segs.reduce(Text("")) { acc, seg in
            let part = seg.isMatch
                ? Text(seg.text).bold().foregroundStyle(Color.accentColor)
                : Text(seg.text).foregroundStyle(.secondary)
            return acc + part
        }
    }
}
