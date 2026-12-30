import Foundation

public enum MemoryTimelineBucket: String, CaseIterable, Equatable, Sendable {
    case today
    case yesterday
    case thisWeek
    case earlier

    public func title(lang: AppLanguage) -> String {
        switch self {
        case .today: return L10n.t("memories.timeline.today", lang: lang)
        case .yesterday: return L10n.t("memories.timeline.yesterday", lang: lang)
        case .thisWeek: return L10n.t("memories.timeline.this_week", lang: lang)
        case .earlier: return L10n.t("memories.timeline.earlier", lang: lang)
        }
    }
}

public struct MemoryTimelineSection: Identifiable, Equatable, Sendable {
    public var id: String { bucket.rawValue }
    public let bucket: MemoryTimelineBucket
    public let items: [MemoryEntry]

    public init(bucket: MemoryTimelineBucket, items: [MemoryEntry]) {
        self.bucket = bucket
        self.items = items
    }
}

public enum MemoryTimelineGrouper {
    public static func group(
        _ entries: [MemoryEntry],
        now: Date = Date(),
        calendar: Calendar = .current
    ) -> [MemoryTimelineSection] {
        var buckets: [MemoryTimelineBucket: [MemoryEntry]] = [:]
        let startOfToday = calendar.startOfDay(for: now)
        let startOfYesterday = calendar.date(byAdding: .day, value: -1, to: startOfToday) ?? startOfToday
        let startOfWeek = calendar.date(byAdding: .day, value: -6, to: startOfToday) ?? startOfToday

        for entry in entries {
            let rawDate = entry.updatedAt.isEmpty ? entry.createdAt : entry.updatedAt
            let date = parseISO8601(rawDate)
            let bucket: MemoryTimelineBucket
            if let date {
                if date >= startOfToday {
                    bucket = .today
                } else if date >= startOfYesterday {
                    bucket = .yesterday
                } else if date >= startOfWeek {
                    bucket = .thisWeek
                } else {
                    bucket = .earlier
                }
            } else {
                bucket = .earlier
            }
            buckets[bucket, default: []].append(entry)
        }

        return MemoryTimelineBucket.allCases.compactMap { b in
            guard let list = buckets[b], !list.isEmpty else { return nil }
            return MemoryTimelineSection(bucket: b, items: list)
        }
    }

    public static func topTags(from entries: [MemoryEntry], limit: Int = 12) -> [String] {
        var counts: [String: Int] = [:]
        for entry in entries {
            for tag in entry.tags {
                let clean = tag.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                if !clean.isEmpty {
                    counts[clean, default: 0] += 1
                }
            }
        }
        return counts
            .sorted { lhs, rhs in
                if lhs.value != rhs.value { return lhs.value > rhs.value }
                return lhs.key < rhs.key
            }
            .prefix(limit)
            .map(\.key)
    }

    public static func parseISO8601(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let frac = ISO8601DateFormatter()
        frac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = frac.date(from: trimmed) { return d }
        let std = ISO8601DateFormatter()
        std.formatOptions = [.withInternetDateTime]
        return std.date(from: trimmed)
    }
}

public struct SourceAgentBadgeInfo: Equatable, Sendable {
    public let label: String
    public let symbol: String

    public static func resolve(_ rawSource: String) -> SourceAgentBadgeInfo {
        let low = rawSource.lowercased()
        if low.contains("antigravity") {
            return SourceAgentBadgeInfo(label: "Antigravity", symbol: "sparkles")
        }
        if low.contains("claude") {
            return SourceAgentBadgeInfo(label: "Claude", symbol: "terminal")
        }
        if low.contains("codex") || low.contains("openai") {
            return SourceAgentBadgeInfo(label: "Codex", symbol: "chevron.left.forwardslash.chevron.right")
        }
        if low.contains("kimi") || low.contains("moonshot") {
            return SourceAgentBadgeInfo(label: "Kimi", symbol: "moon.fill")
        }
        if low.contains("cursor") {
            return SourceAgentBadgeInfo(label: "Cursor", symbol: "cursorarrow.rays")
        }
        if low.contains("quickbar") {
            return SourceAgentBadgeInfo(label: "QuickBar", symbol: "bolt.fill")
        }
        if low.contains("gemini") {
            return SourceAgentBadgeInfo(label: "Gemini", symbol: "wand.and.stars")
        }
        if low.contains("short_term") || low.contains("stm_") {
            return SourceAgentBadgeInfo(label: "L0 Promoted", symbol: "arrow.up.circle")
        }
        if low.contains("console") {
            return SourceAgentBadgeInfo(label: "Console", symbol: "macwindow")
        }
        let trimmed = rawSource.trimmingCharacters(in: .whitespacesAndNewlines)
        return SourceAgentBadgeInfo(label: trimmed.isEmpty ? "Agent" : trimmed, symbol: "cpu")
    }

    /// Strict whitelist for UI display: AI clients + local Console/QuickBar.
    /// Legacy system values (`review_approve`, `nas_sync`, `console_rollback`, `short_term_promote`, etc.) and empty strings return `nil`.
    public static func resolveDisplay(_ rawSource: String) -> SourceAgentBadgeInfo? {
        let low = rawSource.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !low.isEmpty else { return nil }
        if low.contains("antigravity") {
            return SourceAgentBadgeInfo(label: "Antigravity", symbol: "sparkles")
        }
        if low.contains("claude") {
            return SourceAgentBadgeInfo(label: "Claude Code", symbol: "terminal")
        }
        if low.contains("codex") || low.contains("openai") {
            return SourceAgentBadgeInfo(label: "Codex", symbol: "chevron.left.forwardslash.chevron.right")
        }
        if low.contains("kimi") || low.contains("moonshot") {
            return SourceAgentBadgeInfo(label: "Kimi CLI", symbol: "moon.fill")
        }
        if low.contains("cursor") {
            return SourceAgentBadgeInfo(label: "Cursor", symbol: "cursorarrow.rays")
        }
        if low.contains("gemini") {
            return SourceAgentBadgeInfo(label: "Gemini App", symbol: "wand.and.stars")
        }
        if low == "quickbar" || low.contains("quickbar") {
            return SourceAgentBadgeInfo(label: "QuickBar", symbol: "bolt.fill")
        }
        if low == "console" || low == "admin" {
            return SourceAgentBadgeInfo(label: "console", symbol: "macwindow")
        }
        if low == "mcp" {
            return SourceAgentBadgeInfo(label: "mcp", symbol: "cpu")
        }
        return nil
    }
}

public struct ShortTermTTLStatus: Equatable, Sendable {
    public let hoursLeft: Int
    public let isExpired: Bool
    public let fractionRemaining: Double

    public init(hoursLeft: Int, isExpired: Bool, fractionRemaining: Double) {
        self.hoursLeft = hoursLeft
        self.isExpired = isExpired
        self.fractionRemaining = fractionRemaining
    }
}

public enum ShortTermFormatter {
    public static func remainingTTL(
        expiresAt: String,
        ttlHours: Int,
        now: Date = Date()
    ) -> ShortTermTTLStatus {
        guard let exp = MemoryTimelineGrouper.parseISO8601(expiresAt) else {
            return ShortTermTTLStatus(hoursLeft: max(0, ttlHours), isExpired: false, fractionRemaining: 1.0)
        }
        let secs = exp.timeIntervalSince(now)
        if secs <= 0 {
            return ShortTermTTLStatus(hoursLeft: 0, isExpired: true, fractionRemaining: 0.0)
        }
        let hours = Int(ceil(secs / 3600.0))
        let totalSecs = Double(max(1, ttlHours)) * 3600.0
        let frac = min(1.0, max(0.0, secs / totalSecs))
        return ShortTermTTLStatus(hoursLeft: hours, isExpired: false, fractionRemaining: frac)
    }

    public static func buildHandoffPrompt(_ item: ShortTermMemoryItem) -> String {
        var lines: [String] = []
        lines.append("Continue working on xBrain L0 Working Context `\(item.scopeKey)`: \(item.title)")
        if !item.summary.isEmpty {
            lines.append("")
            lines.append("Summary:")
            lines.append(item.summary)
        }
        if !item.anchors.isEmpty {
            lines.append("")
            lines.append("Verbatim Anchors:")
            for anchor in item.anchors {
                lines.append("- `\(anchor)`")
            }
        }
        if !item.nextActions.isEmpty {
            lines.append("")
            lines.append("Next Actions:")
            for action in item.nextActions {
                lines.append("- [ ] \(action)")
            }
        }
        return lines.joined(separator: "\n")
    }
}

public enum TruthGuardPreset: String, CaseIterable, Identifiable, Sendable {
    case strict
    case balanced
    case relaxed
    case custom

    public var id: String { rawValue }

    public static var selectablePresets: [TruthGuardPreset] {
        [.strict, .balanced, .relaxed, .custom]
    }

    public func title(lang: AppLanguage) -> String {
        switch self {
        case .strict: return L10n.t("policy.preset.strict", lang: lang)
        case .balanced: return L10n.t("policy.preset.balanced", lang: lang)
        case .relaxed: return L10n.t("policy.preset.relaxed", lang: lang)
        case .custom: return L10n.t("policy.preset.custom", lang: lang)
        }
    }

    public func subtitle(lang: AppLanguage) -> String {
        switch self {
        case .strict: return L10n.t("policy.preset.strict_desc", lang: lang)
        case .balanced: return L10n.t("policy.preset.balanced_desc", lang: lang)
        case .relaxed: return L10n.t("policy.preset.relaxed_desc", lang: lang)
        case .custom: return L10n.t("policy.preset.custom_desc", lang: lang)
        }
    }

    public static func detect(from config: TruthGuardConfigModel) -> TruthGuardPreset {
        let eps = 0.005
        if abs(config.vecThreshold - 0.40) < eps && abs(config.trgmThreshold - 0.10) < eps {
            return .strict
        }
        if abs(config.vecThreshold - 0.50) < eps && abs(config.trgmThreshold - 0.15) < eps {
            return .balanced
        }
        if abs(config.vecThreshold - 0.65) < eps && abs(config.trgmThreshold - 0.25) < eps {
            return .relaxed
        }
        return .custom
    }

    public func apply(to config: inout TruthGuardConfigModel) {
        switch self {
        case .strict:
            config.vecThreshold = 0.40
            config.trgmThreshold = 0.10
        case .balanced:
            config.vecThreshold = 0.50
            config.trgmThreshold = 0.15
        case .relaxed:
            config.vecThreshold = 0.65
            config.trgmThreshold = 0.25
        case .custom:
            break
        }
    }
}
