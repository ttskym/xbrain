import Foundation

public struct MarkdownTOCItem: Identifiable, Equatable, Sendable {
    public var id: Int { blockIndex }
    public let blockIndex: Int
    public let level: Int
    public let title: String

    public init(blockIndex: Int, level: Int, title: String) {
        self.blockIndex = blockIndex
        self.level = level
        self.title = title
    }
}

public enum MarkdownBlock: Equatable, Sendable {
    case heading(level: Int, text: String)
    case paragraph(text: String)
    case listItem(indentLevel: Int, marker: String, text: String)
    case codeBlock(language: String?, code: String)
    case blockquote(text: String)
    case table(headers: [String], rows: [[String]])
    case divider
}

public enum MarkdownParser {
    public static func extractTOC(_ markdown: String, maxLevel: Int = 3) -> [MarkdownTOCItem] {
        let blocks = parseBlocks(markdown)
        var items: [MarkdownTOCItem] = []
        for (idx, block) in blocks.enumerated() {
            if case let .heading(level, text) = block, level <= maxLevel {
                let clean = text
                    .replacingOccurrences(of: "`", with: "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if !clean.isEmpty {
                    items.append(MarkdownTOCItem(blockIndex: idx, level: level, title: clean))
                }
            }
        }
        return items
    }
    public static func parseBlocks(_ markdown: String) -> [MarkdownBlock] {
        let normalized = markdown
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        let lines = normalized.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        var blocks: [MarkdownBlock] = []
        var i = 0

        while i < lines.count {
            let line = lines[i]
            if isBlank(line) {
                i += 1
                continue
            }

            if let fence = parseFenceOpen(line) {
                var codeLines: [String] = []
                i += 1
                while i < lines.count {
                    if isFenceClose(lines[i], char: fence.char, minLength: fence.length) {
                        i += 1
                        break
                    }
                    codeLines.append(lines[i])
                    i += 1
                }
                blocks.append(.codeBlock(language: fence.language, code: codeLines.joined(separator: "\n")))
                continue
            }

            if i + 1 < lines.count, let headers = parseTableHeaders(line, delimiterLine: lines[i + 1]) {
                i += 2
                var rows: [[String]] = []
                while i < lines.count {
                    let rowLine = lines[i]
                    if isBlank(rowLine)
                        || !containsUnescapedPipe(rowLine)
                        || parseFenceOpen(rowLine) != nil
                        || isHorizontalRule(rowLine)
                        || parseHeading(rowLine) != nil
                        || isBlockquoteLine(rowLine)
                        || parseListStart(rowLine) != nil
                    {
                        break
                    }
                    var cells = splitTableRow(rowLine)
                    if cells.count < headers.count {
                        cells.append(contentsOf: Array(repeating: "", count: headers.count - cells.count))
                    } else if cells.count > headers.count {
                        cells = Array(cells.prefix(headers.count))
                    }
                    rows.append(cells)
                    i += 1
                }
                blocks.append(.table(headers: headers, rows: rows))
                continue
            }

            if isHorizontalRule(line) {
                blocks.append(.divider)
                i += 1
                continue
            }

            if let heading = parseHeading(line) {
                blocks.append(.heading(level: heading.level, text: heading.text))
                i += 1
                continue
            }

            if isBlockquoteLine(line) {
                var quoteLines: [String] = []
                while i < lines.count, isBlockquoteLine(lines[i]) {
                    quoteLines.append(stripBlockquotePrefix(lines[i]))
                    i += 1
                }
                blocks.append(.blockquote(text: quoteLines.joined(separator: "\n")))
                continue
            }

            if let item = parseListStart(line) {
                var itemText = item.text
                i += 1
                while i < lines.count {
                    let next = lines[i]
                    if isBlank(next) {
                        break
                    }
                    if leadingSpacesExpanded(next) >= 2,
                       parseListStart(next) == nil,
                       parseFenceOpen(next) == nil,
                       !isHorizontalRule(next),
                       parseHeading(next) == nil,
                       !isBlockquoteLine(next),
                       !(i + 1 < lines.count && parseTableHeaders(next, delimiterLine: lines[i + 1]) != nil)
                    {
                        let trimmed = next.trimmingCharacters(in: .whitespaces)
                        if itemText.isEmpty {
                            itemText = trimmed
                        } else {
                            itemText += "\n" + trimmed
                        }
                        i += 1
                    } else {
                        break
                    }
                }
                blocks.append(.listItem(indentLevel: item.indentLevel, marker: item.marker, text: itemText))
                continue
            }

            var paraLines: [String] = [line.trimmingCharacters(in: .whitespaces)]
            i += 1
            while i < lines.count {
                let next = lines[i]
                if isBlank(next)
                    || parseFenceOpen(next) != nil
                    || isHorizontalRule(next)
                    || parseHeading(next) != nil
                    || isBlockquoteLine(next)
                    || parseListStart(next) != nil
                    || (i + 1 < lines.count && parseTableHeaders(next, delimiterLine: lines[i + 1]) != nil)
                {
                    break
                }
                paraLines.append(next.trimmingCharacters(in: .whitespaces))
                i += 1
            }
            blocks.append(.paragraph(text: paraLines.joined(separator: "\n")))
        }

        return blocks
    }

    public static func escapeNonAutolinkAngles(_ text: String) -> String {
        guard text.contains("<") else { return text }

        let chars = Array(text)
        var result = String()
        result.reserveCapacity(text.count + 8)

        var i = 0
        var activeBacktickLength: Int?

        while i < chars.count {
            let ch = chars[i]

            if ch == "`" {
                var runEnd = i
                while runEnd < chars.count && chars[runEnd] == "`" {
                    runEnd += 1
                }
                let runLength = runEnd - i
                if let active = activeBacktickLength {
                    if runLength == active {
                        activeBacktickLength = nil
                    }
                } else if hasMatchingBacktickRun(chars, from: runEnd, length: runLength) {
                    activeBacktickLength = runLength
                }
                result.append(contentsOf: chars[i..<runEnd])
                i = runEnd
                continue
            }

            if activeBacktickLength == nil, ch == "<" {
                let alreadyEscaped = i > 0 && chars[i - 1] == "\\"
                if !alreadyEscaped && !isAutolinkStart(chars, from: i + 1) {
                    result.append("\\<")
                    i += 1
                    continue
                }
            }

            result.append(ch)
            i += 1
        }

        return result
    }

    public static func inlineAttributedString(_ text: String) -> AttributedString {
        let escaped = escapeNonAutolinkAngles(text)
        let options = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .inlineOnlyPreservingWhitespace
        )
        if let parsed = try? AttributedString(markdown: escaped, options: options) {
            return parsed
        }
        return AttributedString(text)
    }

    public static func stripLeadingHeadingPath(_ text: String, headingPath: String? = nil) -> String {
        let normalized = text
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")

        if let hp = headingPath, !hp.isEmpty {
            let prefix = "[\(hp)]\n"
            if normalized.hasPrefix(prefix) {
                return String(normalized.dropFirst(prefix.count))
            }
        }

        if normalized.hasPrefix("["), let newlineIdx = normalized.firstIndex(of: "\n") {
            let firstLine = normalized[..<newlineIdx]
            if firstLine.hasSuffix("]") && firstLine.contains(" > ") {
                let afterNewline = normalized.index(after: newlineIdx)
                return String(normalized[afterNewline...])
            }
        }

        return normalized
    }

    // MARK: - Helpers

    private static func isBlank(_ line: String) -> Bool {
        line.trimmingCharacters(in: .whitespaces).isEmpty
    }

    private static func leadingSpacesExpanded(_ line: String) -> Int {
        var count = 0
        for ch in line {
            if ch == " " {
                count += 1
            } else if ch == "\t" {
                count += 4
            } else {
                break
            }
        }
        return count
    }

    private static func stripUpToThreeLeadingSpaces(_ line: String) -> Substring {
        var idx = line.startIndex
        var spaces = 0
        while idx < line.endIndex && spaces < 3 && line[idx] == " " {
            idx = line.index(after: idx)
            spaces += 1
        }
        return line[idx...]
    }

    private static func parseFenceOpen(_ line: String) -> (char: Character, length: Int, language: String?)? {
        let trimmedStart = stripUpToThreeLeadingSpaces(line)
        guard let first = trimmedStart.first, first == "`" || first == "~" else {
            return nil
        }
        var count = 0
        var idx = trimmedStart.startIndex
        while idx < trimmedStart.endIndex && trimmedStart[idx] == first {
            count += 1
            idx = trimmedStart.index(after: idx)
        }
        guard count >= 3 else { return nil }
        let info = String(trimmedStart[idx...]).trimmingCharacters(in: .whitespaces)
        if first == "`" && info.contains("`") {
            return nil
        }
        let lang = info.split(separator: " ").first.map(String.init)
        return (first, count, (lang?.isEmpty == false) ? lang : nil)
    }

    private static func isFenceClose(_ line: String, char: Character, minLength: Int) -> Bool {
        let trimmedStart = stripUpToThreeLeadingSpaces(line)
        var count = 0
        var idx = trimmedStart.startIndex
        while idx < trimmedStart.endIndex && trimmedStart[idx] == char {
            count += 1
            idx = trimmedStart.index(after: idx)
        }
        guard count >= minLength else { return false }
        return trimmedStart[idx...].trimmingCharacters(in: .whitespaces).isEmpty
    }

    private static func isHorizontalRule(_ line: String) -> Bool {
        let trimmedStart = stripUpToThreeLeadingSpaces(line)
        let trimmed = trimmedStart.trimmingCharacters(in: .whitespaces)
        guard trimmed.count >= 3, let first = trimmed.first, first == "-" || first == "*" || first == "_" else {
            return false
        }
        return trimmed.allSatisfy { $0 == first }
    }

    private static func parseHeading(_ line: String) -> (level: Int, text: String)? {
        let trimmedStart = stripUpToThreeLeadingSpaces(line)
        var level = 0
        var idx = trimmedStart.startIndex
        while idx < trimmedStart.endIndex && trimmedStart[idx] == "#" {
            level += 1
            idx = trimmedStart.index(after: idx)
        }
        guard (1...6).contains(level) else { return nil }
        if idx < trimmedStart.endIndex {
            guard trimmedStart[idx] == " " || trimmedStart[idx] == "\t" else { return nil }
        }
        var text = String(trimmedStart[idx...]).trimmingCharacters(in: .whitespaces)
        if let stripped = stripTrailingHeadingHashes(text) {
            text = stripped
        }
        return (level, text)
    }

    private static func stripTrailingHeadingHashes(_ text: String) -> String? {
        guard text.hasSuffix("#") else { return nil }
        var end = text.endIndex
        while end > text.startIndex {
            let prev = text.index(before: end)
            if text[prev] == "#" {
                end = prev
            } else {
                break
            }
        }
        if end == text.startIndex {
            return ""
        }
        let before = text.index(before: end)
        if text[before] == " " || text[before] == "\t" {
            return String(text[..<before]).trimmingCharacters(in: .whitespaces)
        }
        return nil
    }

    private static func isBlockquoteLine(_ line: String) -> Bool {
        let trimmedStart = stripUpToThreeLeadingSpaces(line)
        return trimmedStart.first == ">"
    }

    private static func stripBlockquotePrefix(_ line: String) -> String {
        let trimmedStart = stripUpToThreeLeadingSpaces(line)
        guard trimmedStart.first == ">" else { return line }
        var idx = trimmedStart.index(after: trimmedStart.startIndex)
        if idx < trimmedStart.endIndex && trimmedStart[idx] == " " {
            idx = trimmedStart.index(after: idx)
        }
        return String(trimmedStart[idx...])
    }

    private static func parseListStart(_ line: String) -> (indentLevel: Int, marker: String, text: String)? {
        let spaces = leadingSpacesExpanded(line)
        let indentLevel = min(spaces / 2, 6)
        let trimmed = line.drop(while: { $0 == " " || $0 == "\t" })
        guard let first = trimmed.first else { return nil }

        if first == "-" || first == "*" || first == "+" {
            let afterBullet = trimmed.index(after: trimmed.startIndex)
            guard afterBullet < trimmed.endIndex, trimmed[afterBullet] == " " || trimmed[afterBullet] == "\t" else {
                return nil
            }
            let content = String(trimmed[trimmed.index(after: afterBullet)...])
                .trimmingCharacters(in: .whitespaces)

            if content.hasPrefix("[ ] ") || content == "[ ]" {
                let body = content.count > 4 ? String(content.dropFirst(4)) : ""
                return (indentLevel, "☐", body)
            }
            if content.hasPrefix("[x] ") || content.hasPrefix("[X] ") || content == "[x]" || content == "[X]" {
                let body = content.count > 4 ? String(content.dropFirst(4)) : ""
                return (indentLevel, "☑", body)
            }
            return (indentLevel, indentLevel == 0 ? "•" : "◦", content)
        }

        if first.isNumber {
            var idx = trimmed.startIndex
            while idx < trimmed.endIndex && trimmed[idx].isNumber {
                idx = trimmed.index(after: idx)
            }
            guard idx < trimmed.endIndex, trimmed[idx] == "." || trimmed[idx] == ")" else {
                return nil
            }
            let afterDelim = trimmed.index(after: idx)
            guard afterDelim < trimmed.endIndex, trimmed[afterDelim] == " " || trimmed[afterDelim] == "\t" else {
                return nil
            }
            let marker = String(trimmed[..<afterDelim])
            let content = String(trimmed[trimmed.index(after: afterDelim)...])
                .trimmingCharacters(in: .whitespaces)
            return (indentLevel, marker, content)
        }

        return nil
    }

    private static func containsUnescapedPipe(_ line: String) -> Bool {
        var prevBackslash = false
        for ch in line {
            if ch == "|" && !prevBackslash {
                return true
            }
            prevBackslash = (ch == "\\") && !prevBackslash
        }
        return false
    }

    private static func parseTableHeaders(_ headerLine: String, delimiterLine: String) -> [String]? {
        guard containsUnescapedPipe(headerLine), containsUnescapedPipe(delimiterLine) else {
            return nil
        }
        let delimCells = splitTableRow(delimiterLine)
        guard !delimCells.isEmpty else { return nil }
        for cell in delimCells {
            guard isValidDelimiterCell(cell) else { return nil }
        }
        let headers = splitTableRow(headerLine)
        guard headers.count == delimCells.count else { return nil }
        return headers
    }

    private static func isValidDelimiterCell(_ cell: String) -> Bool {
        var s = cell.trimmingCharacters(in: .whitespaces)
        guard !s.isEmpty else { return false }
        if s.hasPrefix(":") { s.removeFirst() }
        if s.hasSuffix(":") { s.removeLast() }
        return s.count >= 2 && s.allSatisfy { $0 == "-" }
    }

    private static func splitTableRow(_ line: String) -> [String] {
        var trimmed = line.trimmingCharacters(in: .whitespaces)
        if trimmed.hasPrefix("|") {
            trimmed.removeFirst()
        }
        if trimmed.hasSuffix("|") && !trimmed.hasSuffix("\\|") {
            trimmed.removeLast()
        }

        var cells: [String] = []
        var current = String()
        var prevBackslash = false

        for ch in trimmed {
            if prevBackslash {
                if ch == "|" {
                    current.append("|")
                } else {
                    current.append("\\")
                    current.append(ch)
                }
                prevBackslash = false
            } else if ch == "\\" {
                prevBackslash = true
            } else if ch == "|" {
                cells.append(current.trimmingCharacters(in: .whitespaces))
                current = String()
            } else {
                current.append(ch)
            }
        }
        if prevBackslash {
            current.append("\\")
        }
        cells.append(current.trimmingCharacters(in: .whitespaces))
        return cells
    }

    private static func hasMatchingBacktickRun(_ chars: [Character], from start: Int, length: Int) -> Bool {
        var i = start
        while i < chars.count {
            if chars[i] == "`" {
                var runEnd = i
                while runEnd < chars.count && chars[runEnd] == "`" {
                    runEnd += 1
                }
                if runEnd - i == length {
                    return true
                }
                i = runEnd
            } else {
                i += 1
            }
        }
        return false
    }

    private static func isAutolinkStart(_ chars: [Character], from start: Int) -> Bool {
        let prefixes = ["http://", "https://", "mailto:"]
        for prefix in prefixes {
            let pChars = Array(prefix)
            guard start + pChars.count <= chars.count else { continue }
            var matched = true
            for offset in 0..<pChars.count {
                if chars[start + offset].lowercased() != String(pChars[offset]) {
                    matched = false
                    break
                }
            }
            if matched {
                return true
            }
        }
        return false
    }
}
