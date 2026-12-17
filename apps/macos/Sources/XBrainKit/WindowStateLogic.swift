import Foundation

/// The inbox categories: truth proposals, memory merges, and node merges.
public enum InboxTab: String, CaseIterable, Identifiable, Sendable {
    case truths
    case merges
    case nodeMerges

    public var id: String { rawValue }
}

/// Tracks visible regular macOS windows (Console, Settings, Onboarding) to coordinate Dock / ⌘Tab activation policy.
public struct WindowActivationTracker: Equatable, Sendable {
    public enum ActivationMode: Equatable, Sendable {
        case accessory
        case regular
    }

    public private(set) var visibleWindowIDs: Set<String> = []

    public init() {}

    public var hasVisibleWindows: Bool {
        !visibleWindowIDs.isEmpty
    }

    public var desiredActivationMode: ActivationMode {
        visibleWindowIDs.isEmpty ? .accessory : .regular
    }

    @discardableResult
    public mutating func windowDidShow(_ id: String) -> ActivationMode {
        visibleWindowIDs.insert(id)
        return desiredActivationMode
    }

    @discardableResult
    public mutating func windowWillClose(_ id: String) -> ActivationMode {
        visibleWindowIDs.remove(id)
        return desiredActivationMode
    }
}

public enum MenuBarHealthBadge: Equatable, Sendable {
    case none
    case degraded
    case offline
}

/// Pure presentation model for the menu bar status icon, avoiding false warnings during cold start.
public struct MenuBarStatusPresentation: Equatable, Sendable {
    public let badge: MenuBarHealthBadge
    public let pendingCount: Int

    public init(badge: MenuBarHealthBadge, pendingCount: Int) {
        self.badge = badge
        self.pendingCount = pendingCount
    }

    public static func resolve(overview: OverviewResponse?, connectionError: String?) -> MenuBarStatusPresentation {
        if let ov = overview {
            return MenuBarStatusPresentation(
                badge: ov.isSystemHealthy ? .none : .degraded,
                pendingCount: max(0, ov.counts.pendingReviews)
            )
        }
        if let err = connectionError?.trimmingCharacters(in: .whitespacesAndNewlines), !err.isEmpty {
            return MenuBarStatusPresentation(badge: .offline, pendingCount: 0)
        }
        return MenuBarStatusPresentation(badge: .none, pendingCount: 0)
    }
}

public enum PollingPolicy {
    public static func intervalSeconds(hasVisibleRegularWindow: Bool, isSystemSleeping: Bool) -> Int? {
        if isSystemSleeping {
            return nil
        }
        return hasVisibleRegularWindow ? 60 : 180
    }
}

/// Governance console sub-pages. The policy editor stays compiled but hidden for now (its preset
/// numbers do not match the live `policy.yaml`); re-enable by adding `.policy` back to `visibleCases`.
public enum GovernanceTab: String, CaseIterable, Identifiable, Sendable {
    case policy
    case cost
    case diagnostics

    public var id: String { rawValue }

    /// The policy sub-page stays in the codebase but is hidden for now (its preset numbers do not match the
    /// live policy; re-enable by adding `.policy` back here). A stored `.policy` selection lands on `.cost`.
    public static var visibleCases: [GovernanceTab] { [.cost, .diagnostics] }

    public static func visible(_ tab: GovernanceTab) -> GovernanceTab { tab == .policy ? .cost : tab }

    public func title(lang: AppLanguage) -> String {
        switch self {
        case .policy: return L10n.t("governance.tab.policy", lang: lang)
        case .cost: return L10n.t("governance.tab.cost", lang: lang)
        case .diagnostics: return L10n.t("governance.tab.diagnostics", lang: lang)
        }
    }
}

public enum ConsoleWindowTier: Equatable, Sendable {
    case compact
    case standard
    case wide
}

/// Content-first responsive layout budget for console split views across compact, standard, and fullscreen windows.
public struct ConsoleLayoutMetrics: Equatable, Sendable {
    public let tier: ConsoleWindowTier
    public let listMinWidth: Double
    public let listIdealWidth: Double
    public let listMaxWidth: Double
    public let readerMaxWidth: Double
    public let showListPane: Bool
    public let showPinnedTOC: Bool
    public let canPinTOC: Bool

    public static func resolve(
        containerWidth: Double,
        isFullScreen: Bool,
        isFocusMode: Bool,
        isListCollapsed: Bool,
        wantsPinnedTOC: Bool
    ) -> ConsoleLayoutMetrics {
        let tier: ConsoleWindowTier
        if containerWidth < 980 {
            tier = .compact
        } else if containerWidth >= 1440 || isFullScreen {
            tier = .wide
        } else {
            tier = .standard
        }

        let showListPane = !isFocusMode && !isListCollapsed

        let listMinWidth: Double
        let listIdealWidth: Double
        let listMaxWidth: Double
        switch tier {
        case .compact:
            listMinWidth = 188
            listIdealWidth = 204
            listMaxWidth = 232
        case .standard:
            listMinWidth = 212
            listIdealWidth = 236
            listMaxWidth = 276
        case .wide:
            listMinWidth = 216
            listIdealWidth = 240
            listMaxWidth = 284
        }

        let readerMaxWidth: Double = (isFullScreen || containerWidth >= 1440) ? 760 : 720
        let canPinTOC = !isFocusMode && containerWidth >= 1320
        let showPinnedTOC = canPinTOC && wantsPinnedTOC

        return ConsoleLayoutMetrics(
            tier: tier,
            listMinWidth: listMinWidth,
            listIdealWidth: listIdealWidth,
            listMaxWidth: listMaxWidth,
            readerMaxWidth: readerMaxWidth,
            showListPane: showListPane,
            showPinnedTOC: showPinnedTOC,
            canPinTOC: canPinTOC
        )
    }
}

public enum MarkdownSnippetFormatter {
    /// Strips common Markdown syntax into a single-line plain preview for scannable list cards.
    public static func plainPreview(_ markdown: String, maxLength: Int = 96) -> String {
        let lines = markdown.components(separatedBy: .newlines)
        var parts: [String] = []
        for raw in lines {
            var line = raw.trimmingCharacters(in: .whitespaces)
            if line.isEmpty { continue }
            if line.hasPrefix("```") { continue }
            while line.hasPrefix("#") {
                line.removeFirst()
            }
            line = line.trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("- ") || line.hasPrefix("* ") {
                line = String(line.dropFirst(2))
            } else if line.hasPrefix("> ") {
                line = String(line.dropFirst(2))
            }
            line = line
                .replacingOccurrences(of: "**", with: "")
                .replacingOccurrences(of: "__", with: "")
                .replacingOccurrences(of: "`", with: "")
            let cleaned = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if !cleaned.isEmpty {
                parts.append(cleaned)
            }
        }
        let joined = parts.joined(separator: " ")
            .split(whereSeparator: \.isWhitespace)
            .joined(separator: " ")
        guard joined.count > maxLength, maxLength > 1 else {
            return joined
        }
        let idx = joined.index(joined.startIndex, offsetBy: maxLength - 1)
        return String(joined[..<idx]) + "…"
    }
}

public enum UnifiedSearchScope: String, CaseIterable, Identifiable, Sendable {
    case all
    case documents
    case truths
    case memories
    case workingContext

    public var id: String { rawValue }

    public var l10nKey: String {
        switch self {
        case .all: return "search.scope.all"
        case .documents: return "search.scope.documents"
        case .truths: return "search.scope.truths"
        case .memories: return "search.scope.memories"
        case .workingContext: return "search.scope.working_context"
        }
    }

    public var apiChannels: [String]? {
        switch self {
        case .all: return nil
        case .documents: return ["doc"]
        case .truths: return ["truth"]
        case .memories: return ["memory"]
        case .workingContext: return ["short_term"]
        }
    }
}

public struct UnifiedSearchQuery: Equatable, Sendable {
    public let scope: UnifiedSearchScope
    public let keyword: String

    public init(scope: UnifiedSearchScope, keyword: String) {
        self.scope = scope
        self.keyword = keyword
    }
}

public enum UnifiedSearchParser {
    private static let prefixMap: [(String, UnifiedSearchScope)] = [
        ("文档", .documents), ("docs", .documents), ("doc", .documents),
        ("真值", .truths), ("事实", .truths), ("truths", .truths), ("truth", .truths),
        ("记忆", .memories), ("memories", .memories), ("memory", .memories), ("mem", .memories),
        ("工作", .workingContext), ("现场", .workingContext), ("l0", .workingContext), ("stm", .workingContext),
        ("全局", .all), ("all", .all),
    ]

    public static func detectPrefixCommit(_ raw: String) -> (scope: UnifiedSearchScope, remainder: String)? {
        let trimmedLeading = raw.drop(while: { $0.isWhitespace })
        let lower = trimmedLeading.lowercased()
        for (alias, scope) in prefixMap {
            for sep in ["：", ":"] {
                let token = alias + sep
                if lower.hasPrefix(token) {
                    let remainder = String(trimmedLeading.dropFirst(token.count))
                    return (scope, remainder)
                }
            }
        }
        return nil
    }

    public static func suggestScopes(for raw: String) -> [UnifiedSearchScope] {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !trimmed.isEmpty,
              !trimmed.contains(where: \.isWhitespace),
              !trimmed.contains(":"),
              !trimmed.contains("：")
        else { return [] }
        var matched: [UnifiedSearchScope] = []
        for (alias, scope) in prefixMap where scope != .all {
            if alias.hasPrefix(trimmed), !matched.contains(scope) {
                matched.append(scope)
            }
        }
        return matched
    }

    public static func parse(_ raw: String, explicitScope: UnifiedSearchScope = .all) -> UnifiedSearchQuery {
        if let match = detectPrefixCommit(raw) {
            return UnifiedSearchQuery(
                scope: match.scope,
                keyword: match.remainder.trimmingCharacters(in: .whitespacesAndNewlines)
            )
        }
        return UnifiedSearchQuery(
            scope: explicitScope,
            keyword: raw.trimmingCharacters(in: .whitespacesAndNewlines)
        )
    }
}

public enum MarkdownTOCTracker {
    /// Resolves the active TOC heading when off-screen headings are recycled by `LazyVStack`.
    public static func resolveActiveBlockIndex(
        tocItems: [MarkdownTOCItem],
        visibleOffsets: [Int: Double],
        currentActive: Int?,
        threshold: Double = 110
    ) -> Int? {
        guard !tocItems.isEmpty else { return nil }
        let passed = tocItems.filter { item in
            guard let y = visibleOffsets[item.blockIndex] else { return false }
            return y <= threshold
        }
        if let lastPassed = passed.last {
            return lastPassed.blockIndex
        }
        if let firstBelowIdx = tocItems.firstIndex(where: { item in
            guard let y = visibleOffsets[item.blockIndex] else { return false }
            return y > threshold
        }) {
            return firstBelowIdx > 0 ? tocItems[firstBelowIdx - 1].blockIndex : tocItems[0].blockIndex
        }
        return currentActive ?? tocItems.first?.blockIndex
    }
}
