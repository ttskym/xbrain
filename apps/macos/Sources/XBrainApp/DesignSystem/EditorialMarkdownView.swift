import AppKit
import SwiftUI
import XBrainKit

public struct HeadingOffsetPreferenceKey: PreferenceKey {
    public static var defaultValue: [Int: CGFloat] = [:]
    public static func reduce(value: inout [Int: CGFloat], nextValue: () -> [Int: CGFloat]) {
        value.merge(nextValue(), uniquingKeysWith: { _, new in new })
    }
}

/// Editorial-grade Markdown reader: 720pt optimal measure, relaxed line spacing, zebra tables, and Mermaid diagrams.
public struct EditorialMarkdownView: View {
    public let markdown: String
    public let compact: Bool
    public let maxBlocks: Int?
    public let selectable: Bool
    public let constrainWidth: Bool
    public let maxWidth: CGFloat
    public let lang: AppLanguage
    public let anchorPrefix: String?
    public let suppressLeadingHeadingTitle: String?

    @State private var copiedCodeIndex: Int?

    public init(
        markdown: String,
        compact: Bool = false,
        maxBlocks: Int? = nil,
        selectable: Bool = true,
        constrainWidth: Bool = false,
        maxWidth: CGFloat = DesignTokens.Editorial.readerMaxWidth,
        lang: AppLanguage = .system,
        anchorPrefix: String? = nil,
        suppressLeadingHeadingTitle: String? = nil
    ) {
        self.markdown = markdown
        self.compact = compact
        self.maxBlocks = maxBlocks
        self.selectable = selectable
        self.constrainWidth = constrainWidth
        self.maxWidth = maxWidth
        self.lang = lang
        self.anchorPrefix = anchorPrefix
        self.suppressLeadingHeadingTitle = suppressLeadingHeadingTitle
    }

    public var body: some View {
        let allBlocks = MarkdownParser.parseBlocks(markdown)
        let isTruncated = maxBlocks.map { allBlocks.count > $0 } ?? false
        let visibleBlocks = maxBlocks.map { Array(allBlocks.prefix($0)) } ?? allBlocks

        let blockContent = Group {
            ForEach(Array(visibleBlocks.enumerated()), id: \.offset) { index, block in
                let rendered = Group {
                    if isDuplicateLeadingH1(block, index: index) {
                        Color.clear.frame(height: 0)
                    } else {
                        blockView(block, index: index)
                    }
                }
                if let prefix = anchorPrefix {
                    rendered.id("\(prefix)-\(index)")
                } else {
                    rendered
                }
            }
            if isTruncated {
                Text("…")
                    .font(compact ? .caption : .body)
                    .foregroundStyle(.secondary)
            }
        }

        let stack = Group {
            if compact {
                VStack(alignment: .leading, spacing: 6) {
                    blockContent
                }
            } else {
                LazyVStack(alignment: .leading, spacing: DesignTokens.Editorial.paragraphSpacing) {
                    blockContent
                }
            }
        }
        .frame(
            maxWidth: (!compact && constrainWidth) ? maxWidth : .infinity,
            alignment: .leading
        )

        if !compact && constrainWidth {
            HStack(spacing: 0) {
                Spacer(minLength: 0)
                stack
                Spacer(minLength: 0)
            }
        } else {
            stack
        }
    }

    @ViewBuilder
    private func blockView(_ block: MarkdownBlock, index: Int) -> some View {
        switch block {
        case let .heading(level, text):
            applySelection(
                Text(styledInline(text, codeSize: headingCodeSize(level: level)))
                    .font(headingFont(level: level))
                    .frame(maxWidth: .infinity, alignment: .leading)
            )
            .padding(.top, compact ? 2 : headingTopSpacing(level: level))
            .background {
                if anchorPrefix != nil {
                    GeometryReader { geo in
                        Color.clear.preference(
                            key: HeadingOffsetPreferenceKey.self,
                            value: [index: geo.frame(in: .named("docReaderScroll")).minY]
                        )
                    }
                }
            }

        case let .paragraph(text):
            applySelection(
                Text(styledInline(text, codeSize: compact ? 11.5 : 13))
                    .font(compact ? .callout : .system(size: DesignTokens.Editorial.bodySize))
                    .lineSpacing(compact ? 2.5 : DesignTokens.Editorial.lineSpacing)
                    .frame(maxWidth: .infinity, alignment: .leading)
            )

        case let .listItem(indentLevel, marker, text):
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(marker)
                    .font(compact ? .callout : .system(size: DesignTokens.Editorial.bodySize))
                    .foregroundStyle(.secondary)
                    .frame(minWidth: marker.count > 1 ? 20 : 12, alignment: .leading)
                applySelection(
                    Text(styledInline(text, codeSize: compact ? 11.5 : 13))
                        .font(compact ? .callout : .system(size: DesignTokens.Editorial.bodySize))
                        .lineSpacing(compact ? 2.5 : DesignTokens.Editorial.lineSpacing)
                        .frame(maxWidth: .infinity, alignment: .leading)
                )
            }
            .padding(.leading, CGFloat(indentLevel) * (compact ? 12 : 18))

        case let .blockquote(text):
            HStack(alignment: .top, spacing: 10) {
                RoundedRectangle(cornerRadius: 1.5)
                    .fill(Color.accentColor.opacity(0.7))
                    .frame(width: 3)
                applySelection(
                    Text(styledInline(text, codeSize: compact ? 11 : 12.5))
                        .font(compact ? .callout : .system(size: DesignTokens.Editorial.bodySize - 0.5))
                        .foregroundStyle(.secondary)
                        .lineSpacing(compact ? 2.5 : DesignTokens.Editorial.lineSpacing)
                        .frame(maxWidth: .infinity, alignment: .leading)
                )
            }
            .padding(.horizontal, 12)
            .padding(.vertical, compact ? 5 : 8)
            .background(DesignTokens.Surface.cardTint)
            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))

        case let .codeBlock(language, code):
            if !compact, (language ?? "").lowercased() == "mermaid", MermaidParser.parse(code) != nil {
                MermaidDiagramView(source: code, lang: lang)
            } else {
                codeBlockCard(language: language, code: code, index: index)
            }

        case let .table(headers, rows):
            tableCard(headers: headers, rows: rows)

        case .divider:
            Divider().padding(.vertical, 4)
        }
    }

    private func codeBlockCard(language: String?, code: String, index: Int) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            if !compact, (language != nil || !code.isEmpty) {
                HStack {
                    Text((language ?? "code").lowercased())
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(code, forType: .string)
                        copiedCodeIndex = index
                    } label: {
                        Image(systemName: copiedCodeIndex == index ? "checkmark" : "doc.on.doc")
                            .font(.caption2)
                            .foregroundStyle(copiedCodeIndex == index ? Color.green : Color.secondary)
                    }
                    .buttonStyle(.borderless)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(DesignTokens.Surface.control)
                Divider()
            }

            ScrollView(.horizontal, showsIndicators: true) {
                applySelection(
                    Text(code.isEmpty ? " " : code)
                        .font(.system(size: compact ? 11.5 : 12.5, design: .monospaced))
                        .frame(maxWidth: .infinity, alignment: .leading)
                )
                .padding(compact ? 8 : 10)
            }
        }
        .background(DesignTokens.Surface.canvas)
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
        )
    }

    private func tableCard(headers: [String], rows: [[String]]) -> some View {
        ScrollView(.horizontal, showsIndicators: true) {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 12) {
                    ForEach(Array(headers.enumerated()), id: \.offset) { _, header in
                        applySelection(
                            Text(styledInline(header, codeSize: compact ? 11 : 12))
                                .font(compact ? .caption.bold() : .callout.bold())
                        )
                        .frame(minWidth: 90, maxWidth: .infinity, alignment: .leading)
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(DesignTokens.Surface.control)

                Divider()

                ForEach(Array(rows.enumerated()), id: \.offset) { rIdx, row in
                    HStack(spacing: 12) {
                        ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                            applySelection(
                                Text(styledInline(cell, codeSize: compact ? 11 : 12))
                                    .font(compact ? .caption : .callout)
                            )
                            .frame(minWidth: 90, maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(rIdx.isMultiple(of: 2) ? DesignTokens.Surface.canvas : DesignTokens.Surface.cardTint)
                }
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
        )
    }

    private func headingFont(level: Int) -> Font {
        if compact {
            switch level {
            case 1: return .title3.bold()
            case 2: return .headline
            default: return .subheadline.bold()
            }
        }
        switch level {
        case 1: return .system(size: 18, weight: .bold)
        case 2: return .system(size: 15.5, weight: .semibold)
        case 3: return .headline
        default: return .subheadline.weight(.semibold)
        }
    }

    private func isDuplicateLeadingH1(_ block: MarkdownBlock, index: Int) -> Bool {
        guard index == 0,
              let target = suppressLeadingHeadingTitle?.trimmingCharacters(in: .whitespacesAndNewlines),
              !target.isEmpty,
              case let .heading(1, text) = block
        else { return false }
        return text.trimmingCharacters(in: .whitespacesAndNewlines).caseInsensitiveCompare(target) == .orderedSame
    }

    private func headingTopSpacing(level: Int) -> CGFloat {
        switch level {
        case 1: return DesignTokens.Editorial.h1TopSpacing
        case 2: return DesignTokens.Editorial.h2TopSpacing
        default: return DesignTokens.Editorial.h3TopSpacing
        }
    }

    private func headingCodeSize(level: Int) -> CGFloat {
        if compact { return level == 1 ? 14 : 12.5 }
        switch level {
        case 1: return 16
        case 2: return 14
        case 3: return 13
        default: return 12
        }
    }

    @ViewBuilder
    private func applySelection<V: View>(_ view: V) -> some View {
        if selectable {
            view.textSelection(.enabled)
        } else {
            view
        }
    }
}

private func styledInline(_ text: String, codeSize: CGFloat) -> AttributedString {
    var attr = MarkdownParser.inlineAttributedString(text)
    for run in attr.runs {
        if run.inlinePresentationIntent?.contains(.code) == true {
            attr[run.range].font = .system(size: codeSize, design: .monospaced)
            attr[run.range].backgroundColor = Color.primary.opacity(0.08)
        }
    }
    return attr
}
