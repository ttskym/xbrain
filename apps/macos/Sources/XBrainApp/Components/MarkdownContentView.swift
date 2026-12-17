import SwiftUI
import XBrainKit

public struct InlineMarkdownText: View {
    public let text: String
    public let font: Font
    public let codeSize: CGFloat
    public let lineLimit: Int?
    public let selectable: Bool

    public init(
        text: String,
        font: Font = .caption,
        codeSize: CGFloat = 11,
        lineLimit: Int? = nil,
        selectable: Bool = false
    ) {
        self.text = text
        self.font = font
        self.codeSize = codeSize
        self.lineLimit = lineLimit
        self.selectable = selectable
    }

    public var body: some View {
        let styled = styledAttributedString(text, codeSize: codeSize)
        applySelection(
            Text(styled)
                .font(font)
                .lineLimit(lineLimit)
        )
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

public struct MarkdownContentView: View {
    public let markdown: String
    public let compact: Bool
    public let maxBlocks: Int?
    public let selectable: Bool
    public let constrainWidth: Bool
    public let lang: AppLanguage

    public init(
        markdown: String,
        compact: Bool = false,
        maxBlocks: Int? = nil,
        selectable: Bool = true,
        constrainWidth: Bool = false,
        lang: AppLanguage = .system
    ) {
        self.markdown = markdown
        self.compact = compact
        self.maxBlocks = maxBlocks
        self.selectable = selectable
        self.constrainWidth = constrainWidth
        self.lang = lang
    }

    public var body: some View {
        EditorialMarkdownView(
            markdown: markdown,
            compact: compact,
            maxBlocks: maxBlocks,
            selectable: selectable,
            constrainWidth: constrainWidth,
            lang: lang
        )
    }
}

private func styledAttributedString(_ text: String, codeSize: CGFloat) -> AttributedString {
    var attr = MarkdownParser.inlineAttributedString(text)
    for run in attr.runs {
        if run.inlinePresentationIntent?.contains(.code) == true {
            attr[run.range].font = .system(size: codeSize, design: .monospaced)
            attr[run.range].backgroundColor = Color.primary.opacity(0.08)
        }
    }
    return attr
}
