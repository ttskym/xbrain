import CoreGraphics
import Foundation

public enum QuickBarResultSource: String, Codable, Equatable, Sendable {
    case truth
    case shortTerm
    case memory
    case document
}

public enum ConsoleDeepLink: Equatable, Sendable {
    case explorer(entityPath: String)
    case truth(key: String)
    case shortTerm(item: ShortTermMemoryItem)
    case memory(id: String, queryHint: String)
    case document(sourcePath: String, title: String?)
}

public struct QuickBarResultItem: Identifiable, Equatable, Sendable {
    public let id: String
    public let source: QuickBarResultSource
    public let title: String
    public let subtitle: String?
    public let snippet: String
    public let markdownBody: String
    public let copyPayload: String
    public let tags: [String]
    public let domainKind: String?
    public let entityPath: String?
    public let deepLink: ConsoleDeepLink

    public init(
        id: String,
        source: QuickBarResultSource,
        title: String,
        subtitle: String? = nil,
        snippet: String,
        markdownBody: String,
        copyPayload: String,
        tags: [String] = [],
        domainKind: String? = nil,
        entityPath: String? = nil,
        deepLink: ConsoleDeepLink
    ) {
        self.id = id
        self.source = source
        self.title = title
        self.subtitle = subtitle
        self.snippet = snippet
        self.markdownBody = markdownBody
        self.copyPayload = copyPayload
        self.tags = tags
        self.domainKind = domainKind
        self.entityPath = entityPath
        self.deepLink = deepLink
    }
}

public enum QuickBarResultBuilder {
    public static func build(from response: SearchResponsePayload) -> [QuickBarResultItem] {
        var items: [QuickBarResultItem] = []

        for truth in response.truths {
            items.append(
                QuickBarResultItem(
                    id: "truth:\(truth.key)",
                    source: .truth,
                    title: truth.title,
                    subtitle: truth.key,
                    snippet: compactSnippet(truth.content),
                    markdownBody: truth.content,
                    copyPayload: truth.content,
                    tags: truth.tags,
                    domainKind: truth.kind,
                    entityPath: truth.entityPath,
                    deepLink: .truth(key: truth.key)
                )
            )
        }

        for stm in response.shortTermMemories {
            let formatted = formatShortTermMarkdown(stm)
            items.append(
                QuickBarResultItem(
                    id: "stm:\(stm.scopeKey)",
                    source: .shortTerm,
                    title: stm.title,
                    subtitle: stm.scopeKey,
                    snippet: compactSnippet(stm.summary),
                    markdownBody: formatted,
                    copyPayload: formatted,
                    tags: stm.tags,
                    domainKind: stm.kind,
                    entityPath: stm.entityPath,
                    deepLink: .shortTerm(item: stm)
                )
            )
        }

        for hit in response.results {
            let isDoc = (hit.kind == "doc_chunk")
            let cleanBody = isDoc
                ? MarkdownParser.stripLeadingHeadingPath(hit.content, headingPath: hit.headingPath)
                : hit.content
            if isDoc {
                let docTitle = (hit.title?.isEmpty == false) ? hit.title! : (hit.sourcePath ?? "Document")
                let sub = hit.sourcePath ?? hit.headingPath
                items.append(
                    QuickBarResultItem(
                        id: "doc:\(hit.id)",
                        source: .document,
                        title: docTitle,
                        subtitle: sub,
                        snippet: compactSnippet(cleanBody),
                        markdownBody: cleanBody,
                        copyPayload: cleanBody,
                        tags: [],
                        domainKind: hit.domainKind ?? "resources",
                        entityPath: hit.entityPath,
                        deepLink: .document(sourcePath: hit.sourcePath ?? "", title: hit.title)
                    )
                )
            } else {
                let memTitle = firstHeadline(from: cleanBody)
                items.append(
                    QuickBarResultItem(
                        id: "mem:\(hit.id)",
                        source: .memory,
                        title: memTitle,
                        subtitle: nil,
                        snippet: compactSnippet(cleanBody),
                        markdownBody: cleanBody,
                        copyPayload: cleanBody,
                        tags: [],
                        domainKind: hit.domainKind ?? "cases",
                        entityPath: hit.entityPath,
                        deepLink: .memory(id: hit.id, queryHint: String(cleanBody.prefix(48)))
                    )
                )
            }
        }

        return items
    }

    public static func merge(
        semantic: [QuickBarResultItem],
        extraTruths: [TruthFact],
        extraDocs: [DocumentSummary]
    ) -> [QuickBarResultItem] {
        var out = semantic
        var seenTruthIDs = Set(semantic.filter { $0.source == .truth }.map(\.id))
        var seenDocKeys = Set(
            semantic.filter { $0.source == .document }.flatMap { item -> [String] in
                var keys: [String] = []
                if let sub = item.subtitle, !sub.isEmpty { keys.append(sub) }
                if !item.title.isEmpty { keys.append(item.title) }
                return keys
            }
        )

        for truth in extraTruths {
            let itemID = "truth:\(truth.key)"
            guard seenTruthIDs.insert(itemID).inserted else { continue }
            out.append(
                QuickBarResultItem(
                    id: itemID,
                    source: .truth,
                    title: truth.title,
                    subtitle: truth.key,
                    snippet: compactSnippet(truth.content),
                    markdownBody: truth.content,
                    copyPayload: truth.content,
                    tags: truth.tags,
                    domainKind: truth.kind,
                    entityPath: truth.entityPath,
                    deepLink: .truth(key: truth.key)
                )
            )
        }

        for doc in extraDocs {
            let alreadySeen = (!doc.sourcePath.isEmpty && seenDocKeys.contains(doc.sourcePath))
                || (!doc.title.isEmpty && seenDocKeys.contains(doc.title))
            guard !alreadySeen else { continue }
            if !doc.sourcePath.isEmpty { seenDocKeys.insert(doc.sourcePath) }
            if !doc.title.isEmpty { seenDocKeys.insert(doc.title) }
            out.append(
                QuickBarResultItem(
                    id: "doc-summary:\(doc.id)",
                    source: .document,
                    title: doc.title.isEmpty ? doc.sourcePath : doc.title,
                    subtitle: doc.sourcePath,
                    snippet: "\(doc.docKind) · \(doc.chunkCount) chunks",
                    markdownBody: "",
                    copyPayload: doc.sourcePath,
                    tags: doc.tags,
                    domainKind: doc.kind,
                    entityPath: doc.entityPath,
                    deepLink: .document(sourcePath: doc.sourcePath, title: doc.title)
                )
            )
        }

        return out
    }

    public static func formatShortTermMarkdown(_ stm: ShortTermMemoryItem) -> String {
        var lines: [String] = []
        lines.append("## \(stm.title)")
        if !stm.summary.isEmpty {
            lines.append("")
            lines.append(stm.summary)
        }
        if !stm.anchors.isEmpty {
            lines.append("")
            lines.append("### Anchors")
            for a in stm.anchors {
                lines.append("- `\(a)`")
            }
        }
        if !stm.nextActions.isEmpty {
            lines.append("")
            lines.append("### Next Actions")
            for n in stm.nextActions {
                lines.append("- [ ] \(n)")
            }
        }
        return lines.joined(separator: "\n")
    }

    private static func compactSnippet(_ raw: String) -> String {
        raw.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func firstHeadline(from raw: String) -> String {
        let clean = compactSnippet(raw)
        if clean.count <= 64 { return clean }
        return String(clean.prefix(64)) + "…"
    }
}

public struct HighlightSegment: Equatable, Sendable {
    public let text: String
    public let isMatch: Bool

    public init(text: String, isMatch: Bool) {
        self.text = text
        self.isMatch = isMatch
    }
}

public enum QuickBarHighlighter {
    public static func segments(in text: String, query: String) -> [HighlightSegment] {
        guard !text.isEmpty else { return [] }
        let tokens = query
            .split(whereSeparator: { $0.isWhitespace })
            .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        guard !tokens.isEmpty else {
            return [HighlightSegment(text: text, isMatch: false)]
        }

        var ranges: [Range<String.Index>] = []
        for token in tokens {
            var searchStart = text.startIndex
            while searchStart < text.endIndex,
                  let found = text.range(of: token, options: [.caseInsensitive, .diacriticInsensitive], range: searchStart..<text.endIndex) {
                ranges.append(found)
                searchStart = found.upperBound
            }
        }
        guard !ranges.isEmpty else {
            return [HighlightSegment(text: text, isMatch: false)]
        }

        ranges.sort { $0.lowerBound < $1.lowerBound }
        var merged: [Range<String.Index>] = []
        for r in ranges {
            if let last = merged.last, r.lowerBound <= last.upperBound {
                let upper = max(last.upperBound, r.upperBound)
                merged[merged.count - 1] = last.lowerBound..<upper
            } else {
                merged.append(r)
            }
        }

        var out: [HighlightSegment] = []
        var cursor = text.startIndex
        for r in merged {
            if cursor < r.lowerBound {
                out.append(HighlightSegment(text: String(text[cursor..<r.lowerBound]), isMatch: false))
            }
            out.append(HighlightSegment(text: String(text[r]), isMatch: true))
            cursor = r.upperBound
        }
        if cursor < text.endIndex {
            out.append(HighlightSegment(text: String(text[cursor..<text.endIndex]), isMatch: false))
        }
        return out
    }
}

public enum QuickBarLayoutMetrics {
    public static let width: CGFloat = 640
    public static let idleBarHeight: CGFloat = 58
    public static let scopeStripHeight: CGFloat = 34
    public static let maxPanelHeight: CGFloat = 460
    public static let footerHeight: CGFloat = 34
    public static let bannerHeight: CGFloat = 34

    public static func desiredHeight(
        mode: QuickBarMode,
        query: String,
        resultCount: Int,
        hasExpandedPreview: Bool,
        hasBanner: Bool,
        hasActiveScope: Bool = false
    ) -> CGFloat {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let extraBanner = hasBanner ? bannerHeight : 0

        if mode == .search && trimmed.isEmpty && resultCount == 0 && !hasActiveScope {
            return min(maxPanelHeight, idleBarHeight + extraBanner)
        }

        if mode != .search {
            let composerHeight: CGFloat = 210
            return min(maxPanelHeight, idleBarHeight + composerHeight + footerHeight + extraBanner)
        }

        if resultCount == 0 {
            let emptyHeight: CGFloat = 110
            return min(maxPanelHeight, idleBarHeight + scopeStripHeight + emptyHeight + footerHeight + extraBanner)
        }

        if hasExpandedPreview {
            return maxPanelHeight
        }

        let perRow: CGFloat = 76
        let listPadding: CGFloat = 24
        let computed = idleBarHeight + scopeStripHeight + listPadding + CGFloat(resultCount) * perRow + footerHeight + extraBanner
        return min(maxPanelHeight, max(idleBarHeight + scopeStripHeight + 100, computed))
    }

    public static func topAnchoredFrame(
        currentFrame: CGRect,
        anchorTopY: CGFloat,
        targetHeight: CGFloat
    ) -> CGRect {
        let h = max(idleBarHeight, min(maxPanelHeight, targetHeight))
        return CGRect(
            x: currentFrame.origin.x,
            y: anchorTopY - h,
            width: currentFrame.width,
            height: h
        )
    }
}

public enum QuickBarKeyAction: Equatable, Sendable {
    case none
    case moveUp
    case moveDown
    case cycleMode
    case submitReturn
    case openInConsole
    case togglePreview
    case dismiss
}

public enum QuickBarKeyRouter {
    public static func route(
        keyCode: UInt16,
        characters: String?,
        hasCommand: Bool,
        hasControl: Bool,
        isComposingIME: Bool,
        mode: QuickBarMode,
        isNavigatingResults: Bool,
        cursorAtEnd: Bool,
        hasSelection: Bool
    ) -> QuickBarKeyAction {
        if isComposingIME {
            return .none
        }

        switch keyCode {
        case 53: // Esc
            return .dismiss
        case 48: // Tab
            return .cycleMode
        case 126: // Up arrow
            return mode == .search ? .moveUp : .none
        case 125: // Down arrow
            return mode == .search ? .moveDown : .none
        case 36, 76: // Return / Keypad Enter
            if hasCommand {
                return .openInConsole
            }
            return .submitReturn
        case 49: // Space
            if mode == .search && isNavigatingResults && hasSelection && !hasCommand && !hasControl {
                return .togglePreview
            }
            return .none
        case 124: // Right arrow
            if mode == .search && hasSelection && (isNavigatingResults || cursorAtEnd) {
                return .togglePreview
            }
            return .none
        default:
            if hasControl && mode == .search {
                let low = (characters ?? "").lowercased()
                if low == "n" { return .moveDown }
                if low == "p" { return .moveUp }
            }
            return .none
        }
    }
}
