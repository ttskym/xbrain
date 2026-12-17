import AppKit
import SwiftUI
import XBrainKit

public enum DiffViewMode: String, CaseIterable, Identifiable {
    case unified
    case split

    public var id: String { rawValue }
}

/// Code/Markdown diff viewer with line numbers, word-level inline highlights, Unified/Split modes, and copy.
public struct UnifiedDiffView: View {
    public let oldText: String
    public let newText: String
    public let lang: AppLanguage
    public let showFullDiff: Bool

    @State private var mode: DiffViewMode = .unified
    @State private var copied: Bool = false

    public init(
        oldText: String,
        newText: String,
        lang: AppLanguage = .system,
        showFullDiff: Bool = false
    ) {
        self.oldText = oldText
        self.newText = newText
        self.lang = lang
        self.showFullDiff = showFullDiff
    }

    public var body: some View {
        let allLines = DiffEngine.diffLines(old: oldText, new: newText)
        let diffStats = DiffEngine.stats(from: allLines)
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            headerBar(stats: diffStats)
            diffCanvas(allLines: allLines, stats: diffStats)
        }
    }

    private func headerBar(stats: (added: Int, removed: Int, unchanged: Int)) -> some View {
        HStack(spacing: DesignTokens.Spacing.xs) {
            HStack(spacing: DesignTokens.Spacing.xs) {
                Text("+\(stats.added)")
                    .font(.caption.monospaced().bold())
                    .foregroundStyle(.green)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(Color.green.opacity(0.12))
                    .clipShape(Capsule())
                Text("-\(stats.removed)")
                    .font(.caption.monospaced().bold())
                    .foregroundStyle(.red)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(Color.red.opacity(0.12))
                    .clipShape(Capsule())
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(String(format: L10n.t("a11y.diff.stats", lang: lang), stats.added, stats.removed))

            Spacer()

            HStack(spacing: 6) {
                ForEach(DiffViewMode.allCases) { item in
                    let active = mode == item
                    Button {
                        mode = item
                    } label: {
                        Text(item == .unified ? L10n.t("diff.mode.unified", lang: lang) : L10n.t("diff.mode.split", lang: lang))
                            .font(.caption.weight(active ? .semibold : .regular))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4)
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
            .accessibilityLabel(L10n.t("a11y.diff.mode", lang: lang))

            ExplorerGhostIconButton(
                systemName: copied ? "checkmark" : "doc.on.doc",
                helpText: copied ? L10n.t("quickbar.copied", lang: lang) : L10n.t("diff.copy", lang: lang),
                size: 26,
                iconFont: .caption
            ) {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(newText, forType: .string)
                copied = true
            }
        }
    }

    private func diffCanvas(allLines: [DiffLine], stats: (added: Int, removed: Int, unchanged: Int)) -> some View {
        Group {
            if stats.added == 0 && stats.removed == 0 {
                Text(L10n.t("truths.no_line_changes", lang: lang))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(DesignTokens.Spacing.sm)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else if mode == .unified {
                unifiedList(allLines)
            } else {
                splitList(allLines)
            }
        }
        .background(DesignTokens.Surface.canvas)
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
        )
    }

    private func unifiedList(_ allLines: [DiffLine]) -> some View {
        let spansByID = DiffEngine.inlineSpansByLineID(for: allLines)
        let items: [DiffDisplayItem] = showFullDiff
            ? allLines.map { .line($0) }
            : DiffEngine.focusedItems(from: allLines, contextLines: 1)

        return LazyVStack(alignment: .leading, spacing: 1) {
            ForEach(items) { item in
                switch item {
                case let .line(line):
                    unifiedRow(line, spans: spansByID[line.id])
                case let .collapsed(_, count):
                    Text(String(format: L10n.t("truths.collapsed_lines", lang: lang), count))
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .center)
                        .padding(.vertical, 3)
                        .background(Color.primary.opacity(0.03))
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func unifiedRow(_ line: DiffLine, spans: [InlineDiffSpan]?) -> some View {
        let prefix = line.kind == .added ? "+" : (line.kind == .removed ? "-" : " ")
        let rowBg: Color = switch line.kind {
        case .added: Color.green.opacity(0.11)
        case .removed: Color.red.opacity(0.11)
        case .unchanged: Color.clear
        }
        let accent: Color = switch line.kind {
        case .added: .green
        case .removed: .red
        case .unchanged: .secondary
        }
        let oldStr = line.oldLineNumber.map(String.init) ?? ""
        let newStr = line.newLineNumber.map(String.init) ?? ""

        return HStack(alignment: .top, spacing: 6) {
            Text(oldStr)
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundStyle(.tertiary)
                .frame(width: 28, alignment: .trailing)
            Text(newStr)
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundStyle(.tertiary)
                .frame(width: 28, alignment: .trailing)
            Text(prefix)
                .font(.system(.caption, design: .monospaced).bold())
                .foregroundStyle(accent)
                .frame(width: 12, alignment: .center)
            Text(attributedLine(text: line.text, kind: line.kind, spans: spans))
                .font(.system(.caption, design: .monospaced))
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 2)
        .background(rowBg)
    }

    private func splitList(_ allLines: [DiffLine]) -> some View {
        let rows = DiffEngine.sideBySideRows(from: allLines)
        return LazyVStack(alignment: .leading, spacing: 1) {
            ForEach(rows) { row in
                HStack(alignment: .top, spacing: 0) {
                    splitCell(line: row.left, spans: row.leftSpans, isLeft: true)
                    Divider()
                    splitCell(line: row.right, spans: row.rightSpans, isLeft: false)
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func splitCell(line: DiffLine?, spans: [InlineDiffSpan], isLeft: Bool) -> some View {
        let bg: Color = switch line?.kind {
        case .removed: Color.red.opacity(0.10)
        case .added: Color.green.opacity(0.10)
        default: Color.clear
        }
        let num = isLeft ? line?.oldLineNumber : line?.newLineNumber
        return HStack(alignment: .top, spacing: 6) {
            Text(num.map(String.init) ?? "")
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundStyle(.tertiary)
                .frame(width: 26, alignment: .trailing)
            if let line {
                Text(attributedLine(text: line.text, kind: line.kind, spans: spans.isEmpty ? nil : spans))
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Text(" ")
                    .font(.system(.caption, design: .monospaced))
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(.horizontal, 6)
        .padding(.vertical, 2)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(bg)
    }

    private func attributedLine(text: String, kind: DiffKind, spans: [InlineDiffSpan]?) -> AttributedString {
        guard let spans, !spans.isEmpty else {
            return AttributedString(text.isEmpty ? " " : text)
        }
        var result = AttributedString()
        let highlightColor: Color = kind == .added ? Color.green.opacity(0.34) : Color.red.opacity(0.34)
        for span in spans {
            var part = AttributedString(span.text)
            if span.isChanged {
                part.backgroundColor = highlightColor
                part.font = .system(.caption, design: .monospaced).bold()
            }
            result.append(part)
        }
        return result
    }
}
