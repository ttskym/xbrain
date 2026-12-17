import Foundation

public enum DiffKind: Equatable, Sendable {
    case unchanged
    case removed
    case added
}

public struct DiffLine: Equatable, Identifiable, Sendable {
    public let id: Int
    public let kind: DiffKind
    public let text: String
    public let oldLineNumber: Int?
    public let newLineNumber: Int?

    public init(
        id: Int,
        kind: DiffKind,
        text: String,
        oldLineNumber: Int? = nil,
        newLineNumber: Int? = nil
    ) {
        self.id = id
        self.kind = kind
        self.text = text
        self.oldLineNumber = oldLineNumber
        self.newLineNumber = newLineNumber
    }
}

public struct InlineDiffSpan: Equatable, Sendable {
    public let text: String
    public let isChanged: Bool

    public init(text: String, isChanged: Bool) {
        self.text = text
        self.isChanged = isChanged
    }
}

public struct SideBySideRow: Equatable, Identifiable, Sendable {
    public let id: Int
    public let left: DiffLine?
    public let right: DiffLine?
    public let leftSpans: [InlineDiffSpan]
    public let rightSpans: [InlineDiffSpan]

    public init(
        id: Int,
        left: DiffLine?,
        right: DiffLine?,
        leftSpans: [InlineDiffSpan] = [],
        rightSpans: [InlineDiffSpan] = []
    ) {
        self.id = id
        self.left = left
        self.right = right
        self.leftSpans = leftSpans
        self.rightSpans = rightSpans
    }
}

public enum DiffDisplayItem: Equatable, Identifiable, Sendable {
    case line(DiffLine)
    case collapsed(startID: Int, count: Int)

    public var id: String {
        switch self {
        case .line(let line):
            return "line-\(line.id)"
        case .collapsed(let startID, _):
            return "collapsed-\(startID)"
        }
    }
}

public enum DiffEngine {
    /// Return counts of added, removed, and unchanged lines.
    public static func stats(from lines: [DiffLine]) -> (added: Int, removed: Int, unchanged: Int) {
        var added = 0
        var removed = 0
        var unchanged = 0
        for line in lines {
            switch line.kind {
            case .added:
                added += 1
            case .removed:
                removed += 1
            case .unchanged:
                unchanged += 1
            }
        }
        return (added, removed, unchanged)
    }

    /// Collapse runs of unchanged context lines outside `contextLines` around each change.
    public static func focusedItems(from lines: [DiffLine], contextLines: Int = 1) -> [DiffDisplayItem] {
        guard !lines.isEmpty else { return [] }
        let radius = max(0, contextLines)
        var visible = Array(repeating: false, count: lines.count)
        var hasChanges = false

        for i in lines.indices where lines[i].kind != .unchanged {
            hasChanges = true
            let lo = max(0, i - radius)
            let hi = min(lines.count - 1, i + radius)
            for j in lo...hi {
                visible[j] = true
            }
        }

        if !hasChanges {
            return [.collapsed(startID: lines[0].id, count: lines.count)]
        }

        var idx = 0
        while idx < lines.count {
            if !visible[idx] {
                var end = idx
                while end < lines.count && !visible[end] {
                    end += 1
                }
                if end - idx == 1 {
                    visible[idx] = true
                }
                idx = end
            } else {
                idx += 1
            }
        }

        var items: [DiffDisplayItem] = []
        idx = 0
        while idx < lines.count {
            if visible[idx] {
                items.append(.line(lines[idx]))
                idx += 1
            } else {
                let startID = lines[idx].id
                var count = 0
                while idx < lines.count && !visible[idx] {
                    count += 1
                    idx += 1
                }
                items.append(.collapsed(startID: startID, count: count))
            }
        }
        return items
    }

    /// Compute a line-by-line LCS diff between `old` and `new` with 1-based line numbers.
    public static func diffLines(old: String, new: String) -> [DiffLine] {
        let oldLines = old.isEmpty ? [] : old.components(separatedBy: "\n")
        let newLines = new.isEmpty ? [] : new.components(separatedBy: "\n")
        let m = oldLines.count
        let n = newLines.count

        if m == 0 && n == 0 {
            return []
        }
        if m == 0 {
            return newLines.enumerated().map {
                DiffLine(id: $0.offset, kind: .added, text: $0.element, oldLineNumber: nil, newLineNumber: $0.offset + 1)
            }
        }
        if n == 0 {
            return oldLines.enumerated().map {
                DiffLine(id: $0.offset, kind: .removed, text: $0.element, oldLineNumber: $0.offset + 1, newLineNumber: nil)
            }
        }

        var dp = Array(repeating: Array(repeating: 0, count: n + 1), count: m + 1)
        for i in stride(from: m - 1, through: 0, by: -1) {
            for j in stride(from: n - 1, through: 0, by: -1) {
                if oldLines[i] == newLines[j] {
                    dp[i][j] = 1 + dp[i + 1][j + 1]
                } else {
                    dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
                }
            }
        }

        var result: [DiffLine] = []
        result.reserveCapacity(m + n)
        var i = 0
        var j = 0
        var idCounter = 0
        while i < m && j < n {
            if oldLines[i] == newLines[j] {
                result.append(DiffLine(id: idCounter, kind: .unchanged, text: oldLines[i], oldLineNumber: i + 1, newLineNumber: j + 1))
                i += 1
                j += 1
            } else if dp[i + 1][j] >= dp[i][j + 1] {
                result.append(DiffLine(id: idCounter, kind: .removed, text: oldLines[i], oldLineNumber: i + 1, newLineNumber: nil))
                i += 1
            } else {
                result.append(DiffLine(id: idCounter, kind: .added, text: newLines[j], oldLineNumber: nil, newLineNumber: j + 1))
                j += 1
            }
            idCounter += 1
        }
        while i < m {
            result.append(DiffLine(id: idCounter, kind: .removed, text: oldLines[i], oldLineNumber: i + 1, newLineNumber: nil))
            i += 1
            idCounter += 1
        }
        while j < n {
            result.append(DiffLine(id: idCounter, kind: .added, text: newLines[j], oldLineNumber: nil, newLineNumber: j + 1))
            j += 1
            idCounter += 1
        }
        return result
    }

    /// Compute word/token-level inline diff spans for a single modified line pair.
    public static func inlineDiff(oldLine: String, newLine: String) -> (oldSpans: [InlineDiffSpan], newSpans: [InlineDiffSpan]) {
        if oldLine == newLine {
            let span = oldLine.isEmpty ? [] : [InlineDiffSpan(text: oldLine, isChanged: false)]
            return (span, span)
        }
        let oldTokens = tokenizeForInlineDiff(oldLine)
        let newTokens = tokenizeForInlineDiff(newLine)

        var prefix = 0
        while prefix < oldTokens.count && prefix < newTokens.count && oldTokens[prefix] == newTokens[prefix] {
            prefix += 1
        }

        var suffix = 0
        while suffix < (oldTokens.count - prefix) && suffix < (newTokens.count - prefix)
            && oldTokens[oldTokens.count - 1 - suffix] == newTokens[newTokens.count - 1 - suffix]
        {
            suffix += 1
        }

        let oldMid = Array(oldTokens[prefix..<(oldTokens.count - suffix)])
        let newMid = Array(newTokens[prefix..<(newTokens.count - suffix)])

        var oldMidChanged = Array(repeating: true, count: oldMid.count)
        var newMidChanged = Array(repeating: true, count: newMid.count)

        let om = oldMid.count
        let nm = newMid.count
        if om > 0 && nm > 0 && om * nm <= 16_000 {
            var dp = Array(repeating: Array(repeating: 0, count: nm + 1), count: om + 1)
            for i in stride(from: om - 1, through: 0, by: -1) {
                for j in stride(from: nm - 1, through: 0, by: -1) {
                    if oldMid[i] == newMid[j] {
                        dp[i][j] = 1 + dp[i + 1][j + 1]
                    } else {
                        dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
                    }
                }
            }
            var i = 0
            var j = 0
            while i < om && j < nm {
                if oldMid[i] == newMid[j] {
                    oldMidChanged[i] = false
                    newMidChanged[j] = false
                    i += 1
                    j += 1
                } else if dp[i + 1][j] >= dp[i][j + 1] {
                    i += 1
                } else {
                    j += 1
                }
            }
        }

        let prefixSpans = prefix > 0 ? [InlineDiffSpan(text: oldTokens[0..<prefix].joined(), isChanged: false)] : []
        let suffixSpans = suffix > 0 ? [InlineDiffSpan(text: oldTokens[(oldTokens.count - suffix)..<oldTokens.count].joined(), isChanged: false)] : []

        func buildSpans(_ tokens: [String], _ changed: [Bool]) -> [InlineDiffSpan] {
            var all = prefixSpans
            for (tok, isChg) in zip(tokens, changed) {
                all.append(InlineDiffSpan(text: tok, isChanged: isChg))
            }
            all.append(contentsOf: suffixSpans)
            return coalesceSpans(all)
        }

        return (buildSpans(oldMid, oldMidChanged), buildSpans(newMid, newMidChanged))
    }

    /// Map diff line IDs to inline spans for paired removed/added lines in unified mode.
    public static func inlineSpansByLineID(for lines: [DiffLine]) -> [Int: [InlineDiffSpan]] {
        var map: [Int: [InlineDiffSpan]] = [:]
        var idx = 0
        while idx < lines.count {
            if lines[idx].kind == .removed {
                var removedRun: [DiffLine] = []
                while idx < lines.count && lines[idx].kind == .removed {
                    removedRun.append(lines[idx])
                    idx += 1
                }
                var addedRun: [DiffLine] = []
                while idx < lines.count && lines[idx].kind == .added {
                    addedRun.append(lines[idx])
                    idx += 1
                }
                let pairCount = min(removedRun.count, addedRun.count)
                for p in 0..<pairCount {
                    let (oldSpans, newSpans) = inlineDiff(oldLine: removedRun[p].text, newLine: addedRun[p].text)
                    map[removedRun[p].id] = oldSpans
                    map[addedRun[p].id] = newSpans
                }
            } else {
                idx += 1
            }
        }
        return map
    }

    /// Pair contiguous removed/added hunks into side-by-side comparison rows with inline spans.
    public static func sideBySideRows(from lines: [DiffLine]) -> [SideBySideRow] {
        var rows: [SideBySideRow] = []
        var idx = 0
        var rowID = 0

        while idx < lines.count {
            let line = lines[idx]
            if line.kind == .unchanged {
                rows.append(SideBySideRow(id: rowID, left: line, right: line))
                rowID += 1
                idx += 1
            } else if line.kind == .removed {
                var removedRun: [DiffLine] = []
                while idx < lines.count && lines[idx].kind == .removed {
                    removedRun.append(lines[idx])
                    idx += 1
                }
                var addedRun: [DiffLine] = []
                while idx < lines.count && lines[idx].kind == .added {
                    addedRun.append(lines[idx])
                    idx += 1
                }
                let maxCount = max(removedRun.count, addedRun.count)
                for k in 0..<maxCount {
                    let l = k < removedRun.count ? removedRun[k] : nil
                    let r = k < addedRun.count ? addedRun[k] : nil
                    let spans: ([InlineDiffSpan], [InlineDiffSpan]) = if let l, let r {
                        inlineDiff(oldLine: l.text, newLine: r.text)
                    } else {
                        ([], [])
                    }
                    rows.append(SideBySideRow(id: rowID, left: l, right: r, leftSpans: spans.0, rightSpans: spans.1))
                    rowID += 1
                }
            } else {
                rows.append(SideBySideRow(id: rowID, left: nil, right: line))
                rowID += 1
                idx += 1
            }
        }
        return rows
    }

    private static func tokenizeForInlineDiff(_ text: String) -> [String] {
        var tokens: [String] = []
        let scalars = Array(text.unicodeScalars)
        var i = 0

        func isWordScalar(_ s: UnicodeScalar) -> Bool {
            (s.value >= 48 && s.value <= 57) // 0-9
                || (s.value >= 65 && s.value <= 90) // A-Z
                || (s.value >= 97 && s.value <= 122) // a-z
                || s == "_" || s == "." || s == "-"
        }

        func isSpaceScalar(_ s: UnicodeScalar) -> Bool {
            s == " " || s == "\t"
        }

        while i < scalars.count {
            let s = scalars[i]
            if isWordScalar(s) {
                var end = i + 1
                while end < scalars.count && isWordScalar(scalars[end]) {
                    end += 1
                }
                tokens.append(String(String.UnicodeScalarView(scalars[i..<end])))
                i = end
            } else if isSpaceScalar(s) {
                var end = i + 1
                while end < scalars.count && isSpaceScalar(scalars[end]) {
                    end += 1
                }
                tokens.append(String(String.UnicodeScalarView(scalars[i..<end])))
                i = end
            } else {
                tokens.append(String(s))
                i += 1
            }
        }
        return tokens
    }

    private static func coalesceSpans(_ spans: [InlineDiffSpan]) -> [InlineDiffSpan] {
        var out: [InlineDiffSpan] = []
        for span in spans where !span.text.isEmpty {
            if let last = out.last, last.isChanged == span.isChanged {
                out[out.count - 1] = InlineDiffSpan(text: last.text + span.text, isChanged: last.isChanged)
            } else {
                out.append(span)
            }
        }
        return out
    }
}
