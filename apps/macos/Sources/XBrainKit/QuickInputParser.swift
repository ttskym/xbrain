import Foundation

public enum QuickBarMode: String, CaseIterable, Equatable, Sendable {
    case search
    case quickNote
    case workingContext
    case backlog

    public var next: QuickBarMode {
        switch self {
        case .search: return .quickNote
        case .quickNote: return .workingContext
        case .workingContext: return .backlog
        case .backlog: return .search
        }
    }
}

public enum QuickInputIntent: Equatable, Sendable {
    case search(query: String)
    case quickNote(content: String, tags: [String])
    case workingContext(content: String, scopeKey: String, tags: [String])
    case backlog(title: String, entityPath: String, tags: [String])
}

public enum QuickInputParser {
    /// Strip leading `+`, `>`, `!`, or `?` mode prefix when cycling modes.
    public static func stripModePrefix(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let first = trimmed.first, first == "+" || first == ">" || first == "!" || first == "?" else {
            return trimmed
        }
        return String(trimmed.dropFirst()).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Parse QuickBar input using an explicit `QuickBarMode` or `+`/`>`/`!`/`?` prefixes.
    public static func parse(_ raw: String, mode: QuickBarMode = .search) -> QuickInputIntent {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        let isPrefixNote = trimmed.hasPrefix("+") || trimmed.hasPrefix(">")
        let isPrefixContext = trimmed.hasPrefix("!")
        let isPrefixBacklog = trimmed.hasPrefix("?")

        let effectiveMode: QuickBarMode
        if isPrefixContext {
            effectiveMode = .workingContext
        } else if isPrefixBacklog {
            effectiveMode = .backlog
        } else if isPrefixNote {
            effectiveMode = .quickNote
        } else {
            effectiveMode = mode
        }

        if effectiveMode == .search {
            return .search(query: trimmed)
        }

        let body = (isPrefixNote || isPrefixContext || isPrefixBacklog)
            ? String(trimmed.dropFirst()).trimmingCharacters(in: .whitespacesAndNewlines)
            : trimmed

        let tokens = body.split(whereSeparator: { $0.isWhitespace })
        var rawHashtags: [String] = []
        var keptTokens: [String] = []

        for token in tokens {
            let s = String(token)
            if s.hasPrefix("#"), s.count > 1 {
                let rawTag = String(s.dropFirst())
                    .trimmingCharacters(in: CharacterSet.punctuationCharacters)
                    .lowercased()
                if !rawTag.isEmpty {
                    if !rawHashtags.contains(rawTag) {
                        rawHashtags.append(rawTag)
                    }
                    continue
                }
            }
            keptTokens.append(s)
        }

        let cleanContent = keptTokens.joined(separator: " ").trimmingCharacters(in: .whitespacesAndNewlines)
        if effectiveMode == .quickNote {
            return .quickNote(content: cleanContent, tags: rawHashtags)
        }
        if effectiveMode == .backlog {
            let entityPath = rawHashtags.first ?? "inbox"
            let remainingTags = Array(rawHashtags.dropFirst())
            return .backlog(title: cleanContent, entityPath: entityPath, tags: remainingTags)
        }

        var scopeKey = "quick.capture"
        var finalTags: [String] = []
        var foundScope = false

        for tag in rawHashtags {
            if !foundScope && (tag.contains(".") || tag.contains(":")) {
                scopeKey = tag
                foundScope = true
                for part in tag.split(whereSeparator: { $0 == "." || $0 == ":" }) {
                    let p = String(part).trimmingCharacters(in: .whitespacesAndNewlines)
                    if !p.isEmpty && !finalTags.contains(p) {
                        finalTags.append(p)
                    }
                }
            } else if !finalTags.contains(tag) {
                finalTags.append(tag)
            }
        }
        if !foundScope, let firstTag = rawHashtags.first {
            scopeKey = firstTag
        }

        return .workingContext(content: cleanContent, scopeKey: scopeKey, tags: finalTags)
    }

    /// Backward-compatible convenience overload.
    public static func parse(_ raw: String, forceNoteMode: Bool) -> QuickInputIntent {
        parse(raw, mode: forceNoteMode ? .quickNote : .search)
    }
}
