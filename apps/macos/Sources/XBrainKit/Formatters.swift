import Foundation

public enum XBrainFormatters {
    public static func formatLocalTimestamp(_ raw: String?, timeZone: TimeZone = .current) -> String {
        guard let raw else { return "" }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }

        var candidate = trimmed
        if candidate.count >= 19 {
            let idx10 = candidate.index(candidate.startIndex, offsetBy: 10)
            if candidate[idx10] == " " {
                candidate.replaceSubrange(idx10...idx10, with: "T")
            }
        }

        let isoFrac = ISO8601DateFormatter()
        isoFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]

        let isoBasic = ISO8601DateFormatter()
        isoBasic.formatOptions = [.withInternetDateTime]

        guard let date = isoFrac.date(from: candidate) ?? isoBasic.date(from: candidate) else {
            return trimmed
        }

        let out = DateFormatter()
        out.locale = Locale(identifier: "en_US_POSIX")
        out.timeZone = timeZone
        out.dateFormat = "yyyy-MM-dd HH:mm:ss"
        return out.string(from: date)
    }

    public static func formatCurrency(_ amount: Double, currency: String) -> String {
        let code = currency.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        switch code {
        case "CNY", "RMB":
            return String(format: "¥%.4f", amount)
        case "USD", "":
            return String(format: "$%.4f", amount)
        default:
            return String(format: "%@ %.4f", code, amount)
        }
    }

    public static func formatCostSummary(byCurrency: [String: Double], fallbackUSD: Double) -> String {
        var normalized: [String: Double] = [:]
        for (rawKey, val) in byCurrency {
            let code = rawKey.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            let key = code.isEmpty ? "USD" : code
            normalized[key, default: 0.0] += val
        }

        guard !normalized.isEmpty else {
            return formatCurrency(fallbackUSD, currency: "USD")
        }

        let sortedKeys = normalized.keys.sorted { a, b in
            let rank: (String) -> Int = { code in
                if code == "CNY" { return 0 }
                if code == "USD" { return 1 }
                return 2
            }
            let ra = rank(a)
            let rb = rank(b)
            return ra != rb ? ra < rb : a < b
        }

        let nonZero = sortedKeys.compactMap { code -> String? in
            let val = normalized[code] ?? 0.0
            guard abs(val) > 1e-9 else { return nil }
            return formatCurrency(val, currency: code)
        }
        if !nonZero.isEmpty {
            return nonZero.joined(separator: " + ")
        }
        if let first = sortedKeys.first {
            return formatCurrency(0.0, currency: first)
        }
        return formatCurrency(fallbackUSD, currency: "USD")
    }

    public static func formatTokens(_ count: Int) -> String {
        if count <= 0 { return "0" }
        if count < 1_000 { return "\(count)" }
        if count < 1_000_000 {
            return String(format: "%.1fK", Double(count) / 1_000.0)
        }
        return String(format: "%.2fM", Double(count) / 1_000_000.0)
    }

    public static func formatTokenPair(prompt: Int, completion: Int) -> String {
        if prompt == 0 && completion == 0 { return "—" }
        return "\(formatTokens(prompt)) / \(formatTokens(completion))"
    }

    public struct ProviderDisplayInfo: Equatable, Sendable {
        public let title: String
        public let detail: String
        public let isLegacy: Bool
    }

    public static func providerInfo(_ provider: String, lang: AppLanguage) -> ProviderDisplayInfo {
        let isEn = lang.resolvedEnglish
        switch provider {
        case "qwen_plan":
            return ProviderDisplayInfo(
                title: isEn ? "Qwen Plan" : "通义套餐",
                detail: isEn ? "Subscription channel (primary)" : "通义包月套餐通道（现役主力）",
                isLegacy: false
            )
        case "qwen_api":
            return ProviderDisplayInfo(
                title: isEn ? "Qwen API" : "通义按量 API",
                detail: isEn ? "DashScope pay-as-you-go" : "阿里云 DashScope 按量计费通道",
                isLegacy: false
            )
        case "deepseek_api":
            return ProviderDisplayInfo(
                title: isEn ? "DeepSeek API" : "DeepSeek 官方 API",
                detail: isEn ? "Pay-as-you-go CNY fallback" : "按量计费通道（人民币结算，现役备选）",
                isLegacy: false
            )
        case "mimo_api":
            return ProviderDisplayInfo(
                title: isEn ? "MiMo API" : "小米 MiMo API",
                detail: isEn ? "Fallback channel" : "按量/额度通道（现役兜底）",
                isLegacy: false
            )
        case "gemini_api":
            return ProviderDisplayInfo(
                title: isEn ? "Gemini API" : "Gemini API",
                detail: isEn ? "Google AI (USD, budget-capped)" : "Google AI 通道（美元结算，带预算熔断）",
                isLegacy: false
            )
        case "deepseek":
            return ProviderDisplayInfo(
                title: isEn ? "DeepSeek (Legacy)" : "DeepSeek（旧版命名）",
                detail: isEn ? "Retired before 11/28 refactor; replaced by deepseek_api" : "11/28 路由架构升级前的旧通道，已停用并由 deepseek_api 替代",
                isLegacy: true
            )
        case "mimo":
            return ProviderDisplayInfo(
                title: isEn ? "MiMo (Legacy)" : "MiMo（旧版命名）",
                detail: isEn ? "Retired before 11/28 refactor; replaced by mimo_api" : "11/28 路由架构升级前的旧通道，已停用并由 mimo_api 替代",
                isLegacy: true
            )
        case "local_ollama":
            return ProviderDisplayInfo(
                title: isEn ? "Local Ollama (Retired)" : "本地 Ollama（已停用）",
                detail: isEn ? "Removed from chat routes; embeddings only" : "已从聊天提炼路由移除（慢/JSON 不稳），仅保留本地向量模型",
                isLegacy: true
            )
        default:
            return ProviderDisplayInfo(title: provider, detail: "", isLegacy: false)
        }
    }

    public enum BillingKind: String, Equatable, Sendable {
        case plan, metered, quota
    }

    /// Classify a provider channel by billing unit (subscription plan / pay-as-you-go / quota).
    public static func billingKind(_ provider: String) -> BillingKind {
        let p = provider.lowercased()
        if p.hasSuffix("_plan") { return .plan }
        if p.hasPrefix("mimo") { return .quota }
        return .metered
    }

    public static func billingTitle(_ kind: BillingKind, lang: AppLanguage) -> String {
        let isEn = lang.resolvedEnglish
        switch kind {
        case .plan: return isEn ? "Plan" : "套餐"
        case .metered: return isEn ? "Metered" : "按量"
        case .quota: return isEn ? "Quota" : "额度"
        }
    }

    public struct RouteDisplayInfo: Equatable, Sendable {
        public let title: String
        public let purpose: String
    }

    public static func routeInfo(_ routeName: String, lang: AppLanguage) -> RouteDisplayInfo {
        let isEn = lang.resolvedEnglish
        switch routeName {
        case "default":
            return RouteDisplayInfo(
                title: isEn ? "Memory Extraction" : "日常记忆提炼",
                purpose: isEn ? "Session memory distillation & synthesis (quality first)" : "会话记忆提取与核心总结（质量优先）"
            )
        case "bulk_ingest":
            return RouteDisplayInfo(
                title: isEn ? "Triage & Truth Guard" : "分拣与真值守卫",
                purpose: isEn ? "Session filtering, tagging & truth conflict check (speed first)" : "会话价值过滤、自动打标与真值冲突核查（速度优先）"
            )
        case "sensitive":
            return RouteDisplayInfo(
                title: isEn ? "Sensitive Route" : "敏感隐私路由",
                purpose: isEn ? "Local-only processing" : "仅限本地模型处理"
            )
        default:
            return RouteDisplayInfo(title: routeName, purpose: "")
        }
    }

    public struct StatusDisplayInfo: Equatable, Sendable {
        public let title: String
        public let hint: String
    }

    public static func statusInfo(_ status: String, lang: AppLanguage) -> StatusDisplayInfo {
        let isEn = lang.resolvedEnglish
        switch status {
        case "ok":
            return StatusDisplayInfo(
                title: isEn ? "Healthy" : "正常",
                hint: isEn ? "Latest call succeeded; currently healthy" : "最近一次调用成功，当前运行健康"
            )
        case "alert":
            return StatusDisplayInfo(
                title: isEn ? "Alert" : "运行告警",
                hint: isEn ? "Active runtime failure alert" : "当前存在活跃故障告警"
            )
        case "degraded":
            return StatusDisplayInfo(
                title: isEn ? "Last Failed" : "上次异常",
                hint: isEn ? "Most recent call failed; not yet verified recovered" : "最近一次调用失败，之后尚未再次成功验证恢复"
            )
        case "idle":
            return StatusDisplayInfo(
                title: isEn ? "Standby" : "待命",
                hint: isEn ? "No calls yet; standing by" : "尚无调用记录，作为备选通道待命中"
            )
        case "retired":
            return StatusDisplayInfo(
                title: isEn ? "Retired" : "已停用",
                hint: isEn ? "Removed from active routes" : "已从当前现役路由移除的历史通道"
            )
        case "fallback_error":
            return StatusDisplayInfo(
                title: isEn ? "Fallback Err" : "失败降级",
                hint: isEn
                    ? "Provider timed out, returned invalid JSON, or errored; router fell back"
                    : "该通道超时、返回非法 JSON 或 HTTP 报错，路由器自动切往下一个备选通道"
            )
        case "budget_skipped":
            return StatusDisplayInfo(
                title: isEn ? "Budget Skip" : "预算熔断",
                hint: isEn
                    ? "Skipped due to daily/monthly budget limit"
                    : "超出日/月预算上限，路由器自动跳过该通道"
            )
        default:
            return StatusDisplayInfo(title: status, hint: "")
        }
    }
}
