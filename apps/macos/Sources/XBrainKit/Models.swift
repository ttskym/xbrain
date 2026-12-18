import CryptoKit
import Foundation

public struct AlertDetail: Codable, Equatable, Sendable {
    public let key: String
    public let message: String?
    public let count: Int?
    public let lastSeenAt: String?

    enum CodingKeys: String, CodingKey {
        case key, kind, message, count
        case lastSeenAt = "last_seen_at"
    }

    public init(key: String, message: String? = nil, count: Int? = nil, lastSeenAt: String? = nil) {
        self.key = key
        self.message = message
        self.count = count
        self.lastSeenAt = lastSeenAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let decodedKind = try c.decodeIfPresent(String.self, forKey: .kind)
        let decodedKey = try c.decodeIfPresent(String.self, forKey: .key)
        let resolved = [decodedKind, decodedKey]
            .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .first { !$0.isEmpty }
        self.key = resolved ?? "alert"
        self.message = try c.decodeIfPresent(String.self, forKey: .message)
        self.count = try c.decodeIfPresent(Int.self, forKey: .count)
        self.lastSeenAt = try c.decodeIfPresent(String.self, forKey: .lastSeenAt)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(key, forKey: .kind)
        try c.encodeIfPresent(message, forKey: .message)
        try c.encodeIfPresent(count, forKey: .count)
        try c.encodeIfPresent(lastSeenAt, forKey: .lastSeenAt)
    }
}

public struct AlertState: Codable, Equatable, Sendable {
    public let active: Bool
    public let activeAlerts: [AlertDetail]
    public let kind: String?
    public let message: String?
    public let count: Int?
    public let lastSeenAt: String?

    enum CodingKeys: String, CodingKey {
        case active
        case activeAlerts = "active_alerts"
        case kind, key, message, count
        case lastSeenAt = "last_seen_at"
    }

    public init(
        active: Bool = false,
        activeAlerts: [AlertDetail] = [],
        kind: String? = nil,
        message: String? = nil,
        count: Int? = nil,
        lastSeenAt: String? = nil
    ) {
        self.active = active
        self.activeAlerts = activeAlerts
        self.kind = kind
        self.message = message
        self.count = count
        self.lastSeenAt = lastSeenAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.active = (try? c.decode(Bool.self, forKey: .active)) ?? false
        self.activeAlerts = (try? c.decode([AlertDetail].self, forKey: .activeAlerts)) ?? []
        let decodedKind = try? c.decodeIfPresent(String.self, forKey: .kind)
        let decodedKey = try? c.decodeIfPresent(String.self, forKey: .key)
        self.kind = decodedKind ?? decodedKey
        self.message = try? c.decodeIfPresent(String.self, forKey: .message)
        self.count = try? c.decodeIfPresent(Int.self, forKey: .count)
        self.lastSeenAt = try? c.decodeIfPresent(String.self, forKey: .lastSeenAt)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(active, forKey: .active)
        try c.encode(activeAlerts, forKey: .activeAlerts)
        try c.encodeIfPresent(kind, forKey: .kind)
        try c.encodeIfPresent(message, forKey: .message)
        try c.encodeIfPresent(count, forKey: .count)
        try c.encodeIfPresent(lastSeenAt, forKey: .lastSeenAt)
    }

    public var displayAlerts: [AlertDetail] {
        if !activeAlerts.isEmpty { return activeAlerts }
        if active {
            return [AlertDetail(key: kind ?? "alert", message: message ?? kind ?? "Service degraded", count: count, lastSeenAt: lastSeenAt)]
        }
        return []
    }
}

public struct OverviewCounts: Codable, Equatable, Sendable {
    public let truths: Int
    public let documents: Int
    public let pendingReviews: Int
    public let activeShortTermMemories: Int

    enum CodingKeys: String, CodingKey {
        case truths
        case documents
        case pendingReviews = "pending_reviews"
        case activeShortTermMemories = "active_short_term_memories"
    }

    public init(truths: Int = 0, documents: Int = 0, pendingReviews: Int = 0, activeShortTermMemories: Int = 0) {
        self.truths = truths
        self.documents = documents
        self.pendingReviews = pendingReviews
        self.activeShortTermMemories = activeShortTermMemories
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.truths = (try? c.decode(Int.self, forKey: .truths)) ?? 0
        self.documents = (try? c.decode(Int.self, forKey: .documents)) ?? 0
        self.pendingReviews = (try? c.decode(Int.self, forKey: .pendingReviews)) ?? 0
        self.activeShortTermMemories = (try? c.decode(Int.self, forKey: .activeShortTermMemories)) ?? 0
    }
}

public struct ComponentHealthItem: Codable, Equatable, Identifiable, Sendable {
    public var id: String { key }
    public let key: String
    public let label: String
    public let kind: String
    public let status: String
    public let required: Bool
    public let detail: String

    public init(
        key: String,
        label: String,
        kind: String,
        status: String,
        required: Bool = false,
        detail: String = ""
    ) {
        self.key = key
        self.label = label
        self.kind = kind
        self.status = status
        self.required = required
        self.detail = detail
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.key = try c.decode(String.self, forKey: .key)
        self.label = (try? c.decode(String.self, forKey: .label)) ?? self.key
        self.kind = (try? c.decode(String.self, forKey: .kind)) ?? "component"
        self.status = (try? c.decode(String.self, forKey: .status)) ?? "ok"
        self.required = (try? c.decode(Bool.self, forKey: .required)) ?? false
        self.detail = (try? c.decode(String.self, forKey: .detail)) ?? ""
    }
}

public struct OverviewResponse: Codable, Equatable, Sendable {
    public let status: String
    public let postgres: String
    public let nasMounted: Bool
    public let storageBackend: String
    public let storageOK: Bool
    public let components: [ComponentHealthItem]
    public let alert: AlertState
    public let counts: OverviewCounts
    public let cost7dUSD: Double
    public let cost30dUSD: Double
    public let cost7dByCurrency: [String: Double]
    public let cost30dByCurrency: [String: Double]
    public let ownerID: String
    public let dataVersion: String
    public let serverVersion: String?
    public let apiVersion: String?

    public var isSystemHealthy: Bool {
        status == "ok" && !alert.active && storageOK
    }

    enum CodingKeys: String, CodingKey {
        case status
        case postgres
        case nasMounted = "nas_mounted"
        case storageBackend = "storage_backend"
        case storageOK = "storage_ok"
        case components
        case alert
        case counts
        case cost7dUSD = "cost_7d_usd"
        case cost30dUSD = "cost_30d_usd"
        case cost7dByCurrency = "cost_7d_by_currency"
        case cost30dByCurrency = "cost_30d_by_currency"
        case ownerID = "owner_id"
        case dataVersion = "data_version"
        case serverVersion = "server_version"
        case apiVersion = "api_version"
    }

    public init(
        status: String,
        postgres: String,
        nasMounted: Bool,
        storageBackend: String? = nil,
        storageOK: Bool? = nil,
        components: [ComponentHealthItem] = [],
        alert: AlertState,
        counts: OverviewCounts,
        cost7dUSD: Double,
        cost30dUSD: Double,
        cost7dByCurrency: [String: Double] = [:],
        cost30dByCurrency: [String: Double] = [:],
        ownerID: String,
        dataVersion: String = "",
        serverVersion: String? = nil,
        apiVersion: String? = nil
    ) {
        self.status = status
        self.postgres = postgres
        self.nasMounted = nasMounted
        self.storageBackend = storageBackend ?? (nasMounted ? "nas" : "local")
        self.storageOK = storageOK ?? nasMounted
        self.components = components
        self.alert = alert
        self.counts = counts
        self.cost7dUSD = cost7dUSD
        self.cost30dUSD = cost30dUSD
        self.cost7dByCurrency = cost7dByCurrency
        self.cost30dByCurrency = cost30dByCurrency
        self.ownerID = ownerID
        self.dataVersion = dataVersion
        self.serverVersion = serverVersion
        self.apiVersion = apiVersion
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.status = try c.decode(String.self, forKey: .status)
        self.postgres = try c.decode(String.self, forKey: .postgres)
        let nas = try c.decode(Bool.self, forKey: .nasMounted)
        self.nasMounted = nas
        self.storageBackend = (try? c.decodeIfPresent(String.self, forKey: .storageBackend)) ?? (nas ? "nas" : "local")
        self.storageOK = (try? c.decodeIfPresent(Bool.self, forKey: .storageOK)) ?? nas
        self.components = (try? c.decodeIfPresent([ComponentHealthItem].self, forKey: .components)) ?? []
        self.alert = try c.decode(AlertState.self, forKey: .alert)
        self.counts = try c.decode(OverviewCounts.self, forKey: .counts)
        self.cost7dUSD = try c.decode(Double.self, forKey: .cost7dUSD)
        self.cost30dUSD = try c.decode(Double.self, forKey: .cost30dUSD)
        self.cost7dByCurrency = (try? c.decodeIfPresent([String: Double].self, forKey: .cost7dByCurrency)) ?? [:]
        self.cost30dByCurrency = (try? c.decodeIfPresent([String: Double].self, forKey: .cost30dByCurrency)) ?? [:]
        self.ownerID = try c.decode(String.self, forKey: .ownerID)
        self.dataVersion = (try? c.decodeIfPresent(String.self, forKey: .dataVersion)) ?? ""
        self.serverVersion = try? c.decodeIfPresent(String.self, forKey: .serverVersion)
        self.apiVersion = try? c.decodeIfPresent(String.self, forKey: .apiVersion)
    }
}

public struct TruthFact: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let key: String
    public let kind: String
    public let entityPath: String
    public let title: String
    public let content: String
    public let tags: [String]
    public let visibility: String
    public let version: Int
    public let source: String
    public let updatedAt: String

    enum CodingKeys: String, CodingKey {
        case id, key, kind, title, content, tags, visibility, version, source
        case entityPath = "entity_path"
        case updatedAt = "updated_at"
    }

    public init(
        id: String = UUID().uuidString,
        key: String,
        kind: String = "entities",
        entityPath: String? = nil,
        title: String,
        content: String,
        tags: [String] = [],
        visibility: String = "private",
        version: Int = 1,
        source: String = "console",
        updatedAt: String = ""
    ) {
        self.id = id
        self.key = key
        self.kind = kind
        self.entityPath = entityPath ?? key
        self.title = title
        self.content = content
        self.tags = tags
        self.visibility = visibility
        self.version = version
        self.source = source
        self.updatedAt = updatedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        self.key = try c.decode(String.self, forKey: .key)
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "entities"
        let decodedEP = (try? c.decodeIfPresent(String.self, forKey: .entityPath)) ?? ""
        self.entityPath = decodedEP.isEmpty ? self.key : decodedEP
        self.title = (try? c.decode(String.self, forKey: .title)) ?? self.key
        self.content = (try? c.decode(String.self, forKey: .content)) ?? ""
        self.tags = (try? c.decode([String].self, forKey: .tags)) ?? []
        self.visibility = (try? c.decode(String.self, forKey: .visibility)) ?? "private"
        self.version = (try? c.decode(Int.self, forKey: .version)) ?? 1
        self.source = (try? c.decode(String.self, forKey: .source)) ?? ""
        self.updatedAt = (try? c.decode(String.self, forKey: .updatedAt)) ?? ""
    }
}

public struct TruthUpsertPayload: Codable, Equatable, Sendable {
    public let title: String
    public let content: String
    public let tags: [String]
    public let visibility: String
    public let reason: String
    public let kind: String?

    public init(title: String, content: String, tags: [String], visibility: String, reason: String, kind: String? = nil) {
        self.title = title
        self.content = content
        self.tags = tags
        self.visibility = visibility
        self.reason = reason
        self.kind = kind
    }
}

public struct TruthHistoryItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let factKey: String
    public let version: Int
    public let title: String
    public let content: String
    public let tags: [String]
    public let reason: String
    public let supersededAt: String

    enum CodingKeys: String, CodingKey {
        case id, version, title, content, tags, reason
        case factKey = "fact_key"
        case supersededAt = "superseded_at"
    }
}

/// `pending_truth_reviews.review_kind`: an update proposal merges into an existing card, a create
/// proposal is a brand-new truth key (refinement spec §5.3). Rows predate the column, so absent = update.
public enum ReviewKind: String, Codable, Equatable, Sendable {
    case update
    case create
}

public struct PendingReview: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let targetKey: String
    public let kind: String
    public let proposedContent: String
    public let evidenceSnippet: String
    public let reason: String
    public let sourceSession: String
    public let createdAt: String
    public let currentTitle: String?
    public let currentContent: String?
    public let reviewKind: ReviewKind

    enum CodingKeys: String, CodingKey {
        case id, kind, reason
        case reviewKind = "review_kind"
        case targetKey = "target_key"
        case proposedContent = "proposed_content"
        case evidenceSnippet = "evidence_snippet"
        case sourceSession = "source_session"
        case createdAt = "created_at"
        case currentTitle = "current_title"
        case currentContent = "current_content"
    }

    public init(
        id: String,
        targetKey: String,
        kind: String = "entities",
        proposedContent: String,
        evidenceSnippet: String,
        reason: String,
        sourceSession: String,
        createdAt: String,
        currentTitle: String? = nil,
        currentContent: String? = nil,
        reviewKind: ReviewKind = .update
    ) {
        self.id = id
        self.targetKey = targetKey
        self.kind = kind
        self.proposedContent = proposedContent
        self.evidenceSnippet = evidenceSnippet
        self.reason = reason
        self.sourceSession = sourceSession
        self.createdAt = createdAt
        self.currentTitle = currentTitle
        self.currentContent = currentContent
        self.reviewKind = reviewKind
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.targetKey = (try? c.decode(String.self, forKey: .targetKey)) ?? ""
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "entities"
        self.proposedContent = (try? c.decode(String.self, forKey: .proposedContent)) ?? ""
        self.evidenceSnippet = (try? c.decode(String.self, forKey: .evidenceSnippet)) ?? ""
        self.reason = (try? c.decode(String.self, forKey: .reason)) ?? ""
        self.sourceSession = (try? c.decode(String.self, forKey: .sourceSession)) ?? ""
        self.createdAt = (try? c.decode(String.self, forKey: .createdAt)) ?? ""
        self.currentTitle = try? c.decodeIfPresent(String.self, forKey: .currentTitle)
        self.currentContent = try? c.decodeIfPresent(String.self, forKey: .currentContent)
        self.reviewKind = (try? c.decodeIfPresent(ReviewKind.self, forKey: .reviewKind)) ?? .update
    }
}

public struct PendingReviewListResult: Codable, Equatable, Sendable {
    public let pending: [PendingReview]
    public let total: Int

    public init(pending: [PendingReview], total: Int? = nil) {
        self.pending = pending
        self.total = total ?? pending.count
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let items = (try? c.decode([PendingReview].self, forKey: .pending)) ?? []
        self.pending = items
        self.total = (try? c.decode(Int.self, forKey: .total)) ?? items.count
    }
}

public struct MemoryEntry: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let content: String
    public let kind: String
    public let entityPath: String
    public let tags: [String]
    public let visibility: String
    public let source: String
    public let createdAt: String
    public let updatedAt: String
    public let score: Double?

    enum CodingKeys: String, CodingKey {
        case id, content, kind, tags, visibility, source, score
        case entityPath = "entity_path"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    public init(
        id: String,
        content: String,
        kind: String = "cases",
        entityPath: String = "",
        tags: [String] = [],
        visibility: String = "private",
        source: String = "",
        createdAt: String = "",
        updatedAt: String = "",
        score: Double? = nil
    ) {
        self.id = id
        self.content = content
        self.kind = kind
        self.entityPath = entityPath
        self.tags = tags
        self.visibility = visibility
        self.source = source
        self.createdAt = createdAt
        self.updatedAt = updatedAt
        self.score = score
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.content = (try? c.decode(String.self, forKey: .content)) ?? ""
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "cases"
        self.entityPath = (try? c.decodeIfPresent(String.self, forKey: .entityPath)) ?? ""
        self.tags = (try? c.decodeIfPresent([String].self, forKey: .tags)) ?? []
        self.visibility = (try? c.decodeIfPresent(String.self, forKey: .visibility)) ?? "private"
        self.source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? ""
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
        self.score = try? c.decodeIfPresent(Double.self, forKey: .score)
    }
}

public struct MemoryCreatePayload: Codable, Equatable, Sendable {
    public let content: String
    public let tags: [String]
    public let visibility: String
    public let source: String

    public init(content: String, tags: [String] = [], visibility: String = "private", source: String = "console") {
        self.content = content
        self.tags = tags
        self.visibility = visibility
        self.source = source
    }
}

public struct DocumentSummary: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let sourcePath: String
    public let title: String
    public let docKind: String
    public let kind: String
    public let entityPath: String
    public let source: String
    public let tags: [String]
    public let visibility: String
    public let chunkCount: Int
    public let updatedAt: String

    enum CodingKeys: String, CodingKey {
        case id, title, kind, tags, visibility
        case sourcePath = "source_path"
        case docKind = "doc_kind"
        case entityPath = "entity_path"
        case source
        case chunkCount = "chunk_count"
        case updatedAt = "updated_at"
    }

    public init(
        id: String,
        sourcePath: String,
        title: String,
        docKind: String = "doc",
        kind: String = "resources",
        entityPath: String = "",
        source: String = "",
        tags: [String] = [],
        visibility: String = "private",
        chunkCount: Int = 0,
        updatedAt: String = ""
    ) {
        self.id = id
        self.sourcePath = sourcePath
        self.title = title
        self.docKind = docKind
        self.kind = kind
        self.entityPath = entityPath
        self.source = source
        self.tags = tags
        self.visibility = visibility
        self.chunkCount = chunkCount
        self.updatedAt = updatedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.sourcePath = try c.decode(String.self, forKey: .sourcePath)
        self.title = try c.decode(String.self, forKey: .title)
        self.docKind = (try? c.decodeIfPresent(String.self, forKey: .docKind)) ?? "doc"
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "resources"
        self.entityPath = (try? c.decodeIfPresent(String.self, forKey: .entityPath)) ?? ""
        self.source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? ""
        self.tags = (try? c.decode([String].self, forKey: .tags)) ?? []
        self.visibility = (try? c.decode(String.self, forKey: .visibility)) ?? "private"
        self.chunkCount = (try? c.decode(Int.self, forKey: .chunkCount)) ?? 0
        self.updatedAt = (try? c.decode(String.self, forKey: .updatedAt)) ?? ""
    }
}

public struct DocumentChunk: Codable, Equatable, Identifiable, Sendable {
    public var id: Int { chunkIndex }
    public let chunkIndex: Int
    public let headingPath: String
    public let content: String

    enum CodingKeys: String, CodingKey {
        case chunkIndex = "chunk_index"
        case headingPath = "heading_path"
        case content
    }
}

public struct DocumentDetailResponse: Codable, Equatable, Sendable {
    public let document: DocumentSummary
    public let content: String?
    public let contentSource: String?
    public let chunks: [DocumentChunk]

    enum CodingKeys: String, CodingKey {
        case document
        case content
        case contentSource = "content_source"
        case chunks
    }
}

public struct WorkspaceRuleModel: Codable, Equatable, Identifiable, Sendable {
    public var id: String { _localID }
    public var _localID: String = UUID().uuidString
    public var name: String
    public var gitHosts: [String]
    public var gitURLPatterns: [String]
    public var pathPrefixes: [String]
    public var forceTags: [String]
    public var forceVisibility: String?
    public var exemptUnlistedGitHost: Bool

    enum CodingKeys: String, CodingKey {
        case name
        case gitHosts = "git_hosts"
        case gitURLPatterns = "git_url_patterns"
        case pathPrefixes = "path_prefixes"
        case forceTags = "force_tags"
        case forceVisibility = "force_visibility"
        case exemptUnlistedGitHost = "exempt_unlisted_git_host"
    }

    public init(
        name: String,
        gitHosts: [String] = [],
        gitURLPatterns: [String] = [],
        pathPrefixes: [String] = [],
        forceTags: [String] = [],
        forceVisibility: String? = "private",
        exemptUnlistedGitHost: Bool = false
    ) {
        self.name = name
        self.gitHosts = gitHosts
        self.gitURLPatterns = gitURLPatterns
        self.pathPrefixes = pathPrefixes
        self.forceTags = forceTags
        self.forceVisibility = forceVisibility
        self.exemptUnlistedGitHost = exemptUnlistedGitHost
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.name = (try? c.decode(String.self, forKey: .name)) ?? "rule"
        self.gitHosts = (try? c.decode([String].self, forKey: .gitHosts)) ?? []
        self.gitURLPatterns = (try? c.decode([String].self, forKey: .gitURLPatterns)) ?? []
        self.pathPrefixes = (try? c.decode([String].self, forKey: .pathPrefixes)) ?? []
        self.forceTags = (try? c.decode([String].self, forKey: .forceTags)) ?? []
        self.forceVisibility = try? c.decodeIfPresent(String.self, forKey: .forceVisibility)
        self.exemptUnlistedGitHost = (try? c.decode(Bool.self, forKey: .exemptUnlistedGitHost)) ?? false
    }
}

public struct WorkspacePolicyModel: Codable, Equatable, Sendable {
    public var publicGitHosts: [String]
    public var treatUnlistedGitHostAsWork: Bool
    public var rules: [WorkspaceRuleModel]

    enum CodingKeys: String, CodingKey {
        case publicGitHosts = "public_git_hosts"
        case treatUnlistedGitHostAsWork = "treat_unlisted_git_host_as_work"
        case rules
    }

    public init(
        publicGitHosts: [String] = ["github.com", "gitlab.com", "gitee.com", "bitbucket.org", "codeberg.org"],
        treatUnlistedGitHostAsWork: Bool = true,
        rules: [WorkspaceRuleModel] = []
    ) {
        self.publicGitHosts = publicGitHosts
        self.treatUnlistedGitHostAsWork = treatUnlistedGitHostAsWork
        self.rules = rules
    }
}

public struct TruthGuardConfigModel: Codable, Equatable, Sendable {
    public var enabled: Bool
    public var vecThreshold: Double
    public var trgmThreshold: Double
    public var maxCandidates: Int

    enum CodingKeys: String, CodingKey {
        case enabled
        case vecThreshold = "vec_threshold"
        case trgmThreshold = "trgm_threshold"
        case maxCandidates = "max_candidates"
    }

    public init(enabled: Bool = true, vecThreshold: Double = 0.5, trgmThreshold: Double = 0.15, maxCandidates: Int = 3) {
        self.enabled = enabled
        self.vecThreshold = vecThreshold
        self.trgmThreshold = trgmThreshold
        self.maxCandidates = maxCandidates
    }
}

public struct PolicyConfigModel: Codable, Equatable, Sendable {
    public var workspacePolicy: WorkspacePolicyModel
    public var truthGuard: TruthGuardConfigModel

    enum CodingKeys: String, CodingKey {
        case workspacePolicy = "workspace_policy"
        case truthGuard = "truth_guard"
    }

    public init(
        workspacePolicy: WorkspacePolicyModel = WorkspacePolicyModel(),
        truthGuard: TruthGuardConfigModel = TruthGuardConfigModel()
    ) {
        self.workspacePolicy = workspacePolicy
        self.truthGuard = truthGuard
    }
}

public struct PolicyEvalRequest: Codable, Equatable, Sendable {
    public let cwd: String?
    public let gitRemote: String?

    enum CodingKeys: String, CodingKey {
        case cwd
        case gitRemote = "git_remote"
    }

    public init(cwd: String?, gitRemote: String?) {
        self.cwd = cwd
        self.gitRemote = gitRemote
    }
}

public struct PolicyEvalResponse: Codable, Equatable, Sendable {
    public let effectiveGitRemote: String
    public let forceTags: [String]
    public let forceVisibility: String
    public let matchedReasons: [String]

    enum CodingKeys: String, CodingKey {
        case effectiveGitRemote = "effective_git_remote"
        case forceTags = "force_tags"
        case forceVisibility = "force_visibility"
        case matchedReasons = "matched_reasons"
    }
}

public struct ModelLiveStatus: Codable, Equatable, Sendable {
    public let status: String
    public let lastStatusAt: String?
    public let lastError: String

    enum CodingKeys: String, CodingKey {
        case status
        case lastStatusAt = "last_status_at"
        case lastError = "last_error"
    }

    public init(status: String, lastStatusAt: String? = nil, lastError: String = "") {
        self.status = status
        self.lastStatusAt = lastStatusAt
        self.lastError = lastError
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "idle"
        self.lastStatusAt = try? c.decodeIfPresent(String.self, forKey: .lastStatusAt)
        self.lastError = (try? c.decodeIfPresent(String.self, forKey: .lastError)) ?? ""
    }
}

public struct LedgerSummaryRow: Codable, Equatable, Identifiable, Sendable {
    public var id: String { "\(provider)/\(model)/\(currency)" }
    public let provider: String
    public let model: String
    public let status: String
    public let currentStatus: String
    public let currency: String
    public let calls: Int
    public let okCalls: Int
    public let errorCalls: Int
    public let promptTokens: Int
    public let completionTokens: Int
    public let totalCostUSD: Double
    public let totalCostLocal: Double
    public let lastStatusAt: String?
    public let lastError: String
    public let isActive: Bool

    enum CodingKeys: String, CodingKey {
        case provider, model, status, currency, calls
        case currentStatus = "current_status"
        case okCalls = "ok_calls"
        case errorCalls = "error_calls"
        case promptTokens = "prompt_tokens"
        case completionTokens = "completion_tokens"
        case totalCostUSD = "total_cost_usd"
        case totalCostLocal = "total_cost_local"
        case lastStatusAt = "last_status_at"
        case lastError = "last_error"
        case isActive = "is_active"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.provider = try c.decode(String.self, forKey: .provider)
        self.model = try c.decode(String.self, forKey: .model)
        let st = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "ok"
        self.status = st
        self.currentStatus = (try? c.decodeIfPresent(String.self, forKey: .currentStatus)) ?? st
        self.currency = ((try? c.decodeIfPresent(String.self, forKey: .currency)) ?? "USD").uppercased()
        let totalCalls = try c.decode(Int.self, forKey: .calls)
        self.calls = totalCalls
        self.okCalls = (try? c.decodeIfPresent(Int.self, forKey: .okCalls)) ?? totalCalls
        self.errorCalls = (try? c.decodeIfPresent(Int.self, forKey: .errorCalls)) ?? 0
        self.promptTokens = try c.decode(Int.self, forKey: .promptTokens)
        self.completionTokens = try c.decode(Int.self, forKey: .completionTokens)
        let usd = try c.decode(Double.self, forKey: .totalCostUSD)
        self.totalCostUSD = usd
        self.totalCostLocal = (try? c.decodeIfPresent(Double.self, forKey: .totalCostLocal)) ?? usd
        self.lastStatusAt = try? c.decodeIfPresent(String.self, forKey: .lastStatusAt)
        self.lastError = (try? c.decodeIfPresent(String.self, forKey: .lastError)) ?? ""
        self.isActive = (try? c.decodeIfPresent(Bool.self, forKey: .isActive)) ?? true
    }
}

public struct LedgerFailureRow: Codable, Equatable, Identifiable, Sendable {
    public var id: String { "\(provider)-\(model)-\(createdAt)" }
    public let provider: String
    public let model: String
    public let taskType: String
    public let status: String
    public let fallbackFrom: String?
    public let latencyMs: Int
    public let errorMessage: String
    public let createdAt: String

    enum CodingKeys: String, CodingKey {
        case provider, model, status
        case taskType = "task_type"
        case fallbackFrom = "fallback_from"
        case latencyMs = "latency_ms"
        case errorMessage = "error_message"
        case createdAt = "created_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.provider = try c.decode(String.self, forKey: .provider)
        self.model = try c.decode(String.self, forKey: .model)
        self.taskType = try c.decode(String.self, forKey: .taskType)
        self.status = try c.decode(String.self, forKey: .status)
        self.fallbackFrom = try? c.decodeIfPresent(String.self, forKey: .fallbackFrom)
        self.latencyMs = (try? c.decodeIfPresent(Int.self, forKey: .latencyMs)) ?? 0
        self.errorMessage = (try? c.decodeIfPresent(String.self, forKey: .errorMessage)) ?? ""
        self.createdAt = try c.decode(String.self, forKey: .createdAt)
    }
}

public struct OrchestratorMetrics: Codable, Equatable, Sendable {
    public let dailyDate: String
    public let dailyCalls: Int
    public let dailyMaxCalls: Int
    public let quotaSkippedCalls: Int
    public let windowCalls: Int
    public let okCalls: Int
    public let errorCalls: Int
    public let promptTokens: Int
    public let completionTokens: Int
    public let totalCostUSD: Double
    public let channelHits: [String: Int]

    enum CodingKeys: String, CodingKey {
        case dailyDate = "daily_date"
        case dailyCalls = "daily_calls"
        case dailyMaxCalls = "daily_max_calls"
        case quotaSkippedCalls = "quota_skipped_calls"
        case windowCalls = "window_calls"
        case okCalls = "ok_calls"
        case errorCalls = "error_calls"
        case promptTokens = "prompt_tokens"
        case completionTokens = "completion_tokens"
        case totalCostUSD = "total_cost_usd"
        case channelHits = "channel_hits"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.dailyDate = (try? c.decodeIfPresent(String.self, forKey: .dailyDate)) ?? ""
        self.dailyCalls = (try? c.decodeIfPresent(Int.self, forKey: .dailyCalls)) ?? 0
        self.dailyMaxCalls = (try? c.decodeIfPresent(Int.self, forKey: .dailyMaxCalls)) ?? 120
        self.quotaSkippedCalls = (try? c.decodeIfPresent(Int.self, forKey: .quotaSkippedCalls)) ?? 0
        self.windowCalls = (try? c.decodeIfPresent(Int.self, forKey: .windowCalls)) ?? 0
        self.okCalls = (try? c.decodeIfPresent(Int.self, forKey: .okCalls)) ?? 0
        self.errorCalls = (try? c.decodeIfPresent(Int.self, forKey: .errorCalls)) ?? 0
        self.promptTokens = (try? c.decodeIfPresent(Int.self, forKey: .promptTokens)) ?? 0
        self.completionTokens = (try? c.decodeIfPresent(Int.self, forKey: .completionTokens)) ?? 0
        self.totalCostUSD = (try? c.decodeIfPresent(Double.self, forKey: .totalCostUSD)) ?? 0.0
        self.channelHits = (try? c.decodeIfPresent([String: Int].self, forKey: .channelHits)) ?? [:]
    }
}

public struct LedgerResponse: Codable, Equatable, Sendable {
    public let days: Int
    public let summary: [LedgerSummaryRow]
    public let recentFailures: [LedgerFailureRow]
    public let activeProviders: [String]
    public let activeRoutes: [String: [String]]
    public let modelStatuses: [String: ModelLiveStatus]
    public let orchestrator: OrchestratorMetrics?

    enum CodingKeys: String, CodingKey {
        case days, summary, orchestrator
        case recentFailures = "recent_failures"
        case activeProviders = "active_providers"
        case activeRoutes = "active_routes"
        case modelStatuses = "model_statuses"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.days = try c.decode(Int.self, forKey: .days)
        self.summary = try c.decode([LedgerSummaryRow].self, forKey: .summary)
        self.recentFailures = (try? c.decodeIfPresent([LedgerFailureRow].self, forKey: .recentFailures)) ?? []
        self.activeProviders = (try? c.decodeIfPresent([String].self, forKey: .activeProviders)) ?? []
        self.activeRoutes = (try? c.decodeIfPresent([String: [String]].self, forKey: .activeRoutes)) ?? [:]
        self.modelStatuses = (try? c.decodeIfPresent([String: ModelLiveStatus].self, forKey: .modelStatuses)) ?? [:]
        self.orchestrator = try? c.decodeIfPresent(OrchestratorMetrics.self, forKey: .orchestrator)
    }
}

public struct SearchRequestPayload: Codable, Equatable, Sendable {
    public let query: String
    public let topK: Int
    public let tags: [String]?
    public let visibilityScope: String
    public let channels: [String]?
    public let scope: String?
    public let kinds: [String]?

    enum CodingKeys: String, CodingKey {
        case query, tags, channels, scope, kinds
        case topK = "top_k"
        case visibilityScope = "visibility_scope"
    }

    public init(
        query: String,
        topK: Int = 8,
        tags: [String]? = nil,
        visibilityScope: String = "all",
        channels: [String]? = nil,
        scope: String? = nil,
        kinds: [String]? = nil
    ) {
        self.query = query
        self.topK = topK
        self.tags = tags
        self.visibilityScope = visibilityScope
        self.channels = channels
        self.scope = scope
        self.kinds = kinds
    }
}

public struct SearchHitItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let kind: String
    public let domainKind: String?
    public let entityPath: String?
    public let content: String
    public let title: String?
    public let headingPath: String?
    public let sourcePath: String?

    enum CodingKeys: String, CodingKey {
        case id, kind, content, title
        case domainKind = "domain_kind"
        case entityPath = "entity_path"
        case headingPath = "heading_path"
        case sourcePath = "source_path"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        self.kind = (try? c.decode(String.self, forKey: .kind)) ?? "memory"
        self.domainKind = try? c.decodeIfPresent(String.self, forKey: .domainKind)
        self.entityPath = try? c.decodeIfPresent(String.self, forKey: .entityPath)
        self.content = (try? c.decode(String.self, forKey: .content)) ?? ""
        self.title = try? c.decodeIfPresent(String.self, forKey: .title)
        self.headingPath = try? c.decodeIfPresent(String.self, forKey: .headingPath)
        self.sourcePath = try? c.decodeIfPresent(String.self, forKey: .sourcePath)
    }
}

public struct ShortTermSourceRef: Codable, Equatable, Sendable {
    public let agent: String
    public let host: String
    public let sessionId: String
    public let locator: String
    public let savedAt: String

    enum CodingKeys: String, CodingKey {
        case agent, host, locator
        case sessionId = "session_id"
        case savedAt = "saved_at"
    }

    public init(agent: String = "", host: String = "", sessionId: String = "", locator: String = "", savedAt: String = "") {
        self.agent = agent
        self.host = host
        self.sessionId = sessionId
        self.locator = locator
        self.savedAt = savedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.agent = (try? c.decodeIfPresent(String.self, forKey: .agent)) ?? ""
        self.host = (try? c.decodeIfPresent(String.self, forKey: .host)) ?? ""
        self.sessionId = (try? c.decodeIfPresent(String.self, forKey: .sessionId)) ?? ""
        self.locator = (try? c.decodeIfPresent(String.self, forKey: .locator)) ?? ""
        self.savedAt = (try? c.decodeIfPresent(String.self, forKey: .savedAt)) ?? ""
    }
}

public struct ShortTermMemoryItem: Codable, Equatable, Identifiable, Sendable {
    public var id: String { scopeKey }
    public let recordID: String
    public let scopeKey: String
    public let kind: String
    public let entityPath: String
    public let title: String
    public let summary: String
    public let anchors: [String]
    public let nextActions: [String]
    public let tags: [String]
    public let visibility: String
    public let sourceAgent: String
    public let sourceHost: String
    public let sourceSession: String
    public let sourceRefs: [ShortTermSourceRef]
    public let status: String
    public let ttlHours: Int
    public let expiresAt: String
    public let createdAt: String
    public let updatedAt: String

    enum CodingKeys: String, CodingKey {
        case recordID = "id"
        case scopeKey = "scope_key"
        case kind
        case entityPath = "entity_path"
        case title, summary, anchors
        case nextActions = "next_actions"
        case tags, visibility
        case sourceAgent = "source_agent"
        case sourceHost = "source_host"
        case sourceSession = "source_session"
        case sourceRefs = "source_refs"
        case status
        case ttlHours = "ttl_hours"
        case expiresAt = "expires_at"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    public init(
        recordID: String = UUID().uuidString,
        scopeKey: String,
        kind: String = "session",
        entityPath: String? = nil,
        title: String,
        summary: String,
        anchors: [String] = [],
        nextActions: [String] = [],
        tags: [String] = [],
        visibility: String = "private",
        sourceAgent: String = "",
        sourceHost: String = "",
        sourceSession: String = "",
        sourceRefs: [ShortTermSourceRef] = [],
        status: String = "active",
        ttlHours: Int = 72,
        expiresAt: String = "",
        createdAt: String = "",
        updatedAt: String = ""
    ) {
        self.recordID = recordID
        self.scopeKey = scopeKey
        self.kind = kind
        self.entityPath = entityPath ?? scopeKey
        self.title = title
        self.summary = summary
        self.anchors = anchors
        self.nextActions = nextActions
        self.tags = tags
        self.visibility = visibility
        self.sourceAgent = sourceAgent
        self.sourceHost = sourceHost
        self.sourceSession = sourceSession
        self.sourceRefs = sourceRefs
        self.status = status
        self.ttlHours = ttlHours
        self.expiresAt = expiresAt
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.recordID = (try? c.decodeIfPresent(String.self, forKey: .recordID)) ?? UUID().uuidString
        self.scopeKey = try c.decode(String.self, forKey: .scopeKey)
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "session"
        let decodedEP = (try? c.decodeIfPresent(String.self, forKey: .entityPath)) ?? ""
        self.entityPath = decodedEP.isEmpty ? self.scopeKey : decodedEP
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? self.scopeKey
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        self.anchors = (try? c.decodeIfPresent([String].self, forKey: .anchors)) ?? []
        self.nextActions = (try? c.decodeIfPresent([String].self, forKey: .nextActions)) ?? []
        self.tags = (try? c.decodeIfPresent([String].self, forKey: .tags)) ?? []
        self.visibility = (try? c.decodeIfPresent(String.self, forKey: .visibility)) ?? "private"
        self.sourceAgent = (try? c.decodeIfPresent(String.self, forKey: .sourceAgent)) ?? ""
        self.sourceHost = (try? c.decodeIfPresent(String.self, forKey: .sourceHost)) ?? ""
        self.sourceSession = (try? c.decodeIfPresent(String.self, forKey: .sourceSession)) ?? ""
        self.sourceRefs = (try? c.decodeIfPresent([ShortTermSourceRef].self, forKey: .sourceRefs)) ?? []
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "active"
        self.ttlHours = (try? c.decodeIfPresent(Int.self, forKey: .ttlHours)) ?? 72
        self.expiresAt = (try? c.decodeIfPresent(String.self, forKey: .expiresAt)) ?? ""
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
    }
}

public struct ShortTermUpsertPayload: Codable, Equatable, Sendable {
    public let title: String
    public let summary: String
    public let anchors: [String]
    public let nextActions: [String]
    public let tags: [String]
    public let visibility: String
    public let ttlHours: Int?
    public let sourceAgent: String

    enum CodingKeys: String, CodingKey {
        case title, summary, anchors
        case nextActions = "next_actions"
        case tags, visibility
        case ttlHours = "ttl_hours"
        case sourceAgent = "source_agent"
    }

    public init(
        title: String,
        summary: String,
        anchors: [String] = [],
        nextActions: [String] = [],
        tags: [String] = [],
        visibility: String = "private",
        ttlHours: Int? = nil,
        sourceAgent: String = "quickbar"
    ) {
        self.title = title
        self.summary = summary
        self.anchors = anchors
        self.nextActions = nextActions
        self.tags = tags
        self.visibility = visibility
        self.ttlHours = ttlHours
        self.sourceAgent = sourceAgent
    }
}

public struct ShortTermCloseResponse: Codable, Equatable, Sendable {
    public let item: ShortTermMemoryItem
    public let promoted: Bool

    public init(item: ShortTermMemoryItem, promoted: Bool) {
        self.item = item
        self.promoted = promoted
    }
}

public struct ShortTermGCResponse: Codable, Equatable, Sendable {
    public let expiredCount: Int
    public let deletedCount: Int
    public let settledCount: Int

    enum CodingKeys: String, CodingKey {
        case expiredCount = "expired_count"
        case deletedCount = "deleted_count"
        case settledCount = "settled_count"
    }

    public init(expiredCount: Int = 0, deletedCount: Int = 0, settledCount: Int = 0) {
        self.expiredCount = expiredCount
        self.deletedCount = deletedCount
        self.settledCount = settledCount
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.expiredCount = (try? c.decode(Int.self, forKey: .expiredCount)) ?? 0
        self.deletedCount = (try? c.decode(Int.self, forKey: .deletedCount)) ?? 0
        self.settledCount = (try? c.decode(Int.self, forKey: .settledCount)) ?? 0
    }
}

public struct ScopeFallbackHint: Codable, Equatable, Sendable {
    public let requestedScope: String
    public let resolvedScope: String
    public let matchedPaths: [String]

    enum CodingKeys: String, CodingKey {
        case requestedScope = "requested_scope"
        case resolvedScope = "resolved_scope"
        case matchedPaths = "matched_paths"
    }

    public init(requestedScope: String, resolvedScope: String, matchedPaths: [String] = []) {
        self.requestedScope = requestedScope
        self.resolvedScope = resolvedScope
        self.matchedPaths = matchedPaths
    }
}

public struct SearchResponsePayload: Codable, Equatable, Sendable {
    public let truths: [TruthFact]
    public let shortTermMemories: [ShortTermMemoryItem]
    public let results: [SearchHitItem]
    public let pendingReviewCount: Int
    public let scopeFallbackHint: ScopeFallbackHint?

    enum CodingKeys: String, CodingKey {
        case truths
        case shortTermMemories = "short_term_memories"
        case results
        case pendingReviewCount = "pending_review_count"
        case scopeFallbackHint = "scope_fallback_hint"
    }

    public init(
        truths: [TruthFact] = [],
        shortTermMemories: [ShortTermMemoryItem] = [],
        results: [SearchHitItem] = [],
        pendingReviewCount: Int = 0,
        scopeFallbackHint: ScopeFallbackHint? = nil
    ) {
        self.truths = truths
        self.shortTermMemories = shortTermMemories
        self.results = results
        self.pendingReviewCount = pendingReviewCount
        self.scopeFallbackHint = scopeFallbackHint
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.truths = (try? c.decode([TruthFact].self, forKey: .truths)) ?? []
        self.shortTermMemories = (try? c.decode([ShortTermMemoryItem].self, forKey: .shortTermMemories)) ?? []
        self.results = (try? c.decode([SearchHitItem].self, forKey: .results)) ?? []
        self.pendingReviewCount = (try? c.decode(Int.self, forKey: .pendingReviewCount)) ?? 0
        self.scopeFallbackHint = try? c.decodeIfPresent(ScopeFallbackHint.self, forKey: .scopeFallbackHint)
    }
}

public struct TreeNodeItem: Codable, Equatable, Identifiable, Sendable {
    public var id: String { entityPath }
    public let entityPath: String
    public let depth: Int
    public let counts: [String: Int]
    public let total: Int
    public let aliases: [String]

    enum CodingKeys: String, CodingKey {
        case entityPath = "entity_path"
        case depth, counts, total, aliases
    }

    public init(entityPath: String, depth: Int = 1, counts: [String: Int] = [:], total: Int = 0, aliases: [String] = []) {
        self.entityPath = entityPath
        self.depth = depth
        self.counts = counts
        self.total = total
        self.aliases = aliases
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.entityPath = try c.decode(String.self, forKey: .entityPath)
        self.depth = (try? c.decodeIfPresent(Int.self, forKey: .depth)) ?? 1
        self.counts = (try? c.decodeIfPresent([String: Int].self, forKey: .counts)) ?? [:]
        self.total = (try? c.decodeIfPresent(Int.self, forKey: .total)) ?? 0
        self.aliases = (try? c.decodeIfPresent([String].self, forKey: .aliases)) ?? []
    }
}

public struct TreeResponse: Codable, Equatable, Sendable {
    public let scope: String
    public let depth: Int
    public let nodes: [TreeNodeItem]
    public let activeSessions: [ShortTermMemoryItem]
    public let recentEvents: [MemoryEntry]

    enum CodingKeys: String, CodingKey {
        case scope, depth, nodes
        case activeSessions = "active_sessions"
        case recentEvents = "recent_events"
    }

    public init(
        scope: String = "",
        depth: Int = 2,
        nodes: [TreeNodeItem] = [],
        activeSessions: [ShortTermMemoryItem] = [],
        recentEvents: [MemoryEntry] = []
    ) {
        self.scope = scope
        self.depth = depth
        self.nodes = nodes
        self.activeSessions = activeSessions
        self.recentEvents = recentEvents
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.scope = (try? c.decodeIfPresent(String.self, forKey: .scope)) ?? ""
        self.depth = (try? c.decodeIfPresent(Int.self, forKey: .depth)) ?? 2
        self.nodes = (try? c.decodeIfPresent([TreeNodeItem].self, forKey: .nodes)) ?? []
        self.activeSessions = (try? c.decodeIfPresent([ShortTermMemoryItem].self, forKey: .activeSessions)) ?? []
        self.recentEvents = (try? c.decodeIfPresent([MemoryEntry].self, forKey: .recentEvents)) ?? []
    }
}

public struct ScopeDetailResponse: Codable, Equatable, Sendable {
    public let entityPath: String
    public let resolvedEntityPath: String
    public let aliases: [String]
    public let truths: [TruthFact]
    public let documents: [DocumentSummary]
    public let shortTermMemories: [ShortTermMemoryItem]
    public let backlogItems: [BacklogItem]
    public let memories: [MemoryEntry]
    public let memoriesTotal: Int
    public let memoriesHasMore: Bool

    enum CodingKeys: String, CodingKey {
        case entityPath = "entity_path"
        case resolvedEntityPath = "resolved_entity_path"
        case aliases, truths, documents
        case shortTermMemories = "short_term_memories"
        case backlogItems = "backlog_items"
        case memories
        case memoriesTotal = "memories_total"
        case memoriesHasMore = "memories_has_more"
    }

    public init(
        entityPath: String,
        resolvedEntityPath: String? = nil,
        aliases: [String] = [],
        truths: [TruthFact] = [],
        documents: [DocumentSummary] = [],
        shortTermMemories: [ShortTermMemoryItem] = [],
        backlogItems: [BacklogItem] = [],
        memories: [MemoryEntry] = [],
        memoriesTotal: Int? = nil,
        memoriesHasMore: Bool = false
    ) {
        self.entityPath = entityPath
        self.resolvedEntityPath = resolvedEntityPath ?? entityPath
        self.aliases = aliases
        self.truths = truths
        self.documents = documents
        self.shortTermMemories = shortTermMemories
        self.backlogItems = backlogItems
        self.memories = memories
        self.memoriesTotal = memoriesTotal ?? memories.count
        self.memoriesHasMore = memoriesHasMore
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.entityPath = (try? c.decodeIfPresent(String.self, forKey: .entityPath)) ?? ""
        let resolved = (try? c.decodeIfPresent(String.self, forKey: .resolvedEntityPath)) ?? ""
        self.resolvedEntityPath = resolved.isEmpty ? self.entityPath : resolved
        self.aliases = (try? c.decodeIfPresent([String].self, forKey: .aliases)) ?? []
        self.truths = (try? c.decodeIfPresent([TruthFact].self, forKey: .truths)) ?? []
        self.documents = (try? c.decodeIfPresent([DocumentSummary].self, forKey: .documents)) ?? []
        self.shortTermMemories = (try? c.decodeIfPresent([ShortTermMemoryItem].self, forKey: .shortTermMemories)) ?? []
        self.backlogItems = (try? c.decodeIfPresent([BacklogItem].self, forKey: .backlogItems)) ?? []
        let decodedMemories = (try? c.decodeIfPresent([MemoryEntry].self, forKey: .memories)) ?? []
        self.memories = decodedMemories
        self.memoriesTotal = (try? c.decodeIfPresent(Int.self, forKey: .memoriesTotal)) ?? decodedMemories.count
        self.memoriesHasMore = (try? c.decodeIfPresent(Bool.self, forKey: .memoriesHasMore)) ?? false
    }
}

public struct AliasItem: Codable, Equatable, Identifiable, Sendable {
    public var id: String { aliasPath }
    public let aliasPath: String
    public let canonicalPath: String
    public let createdAt: String

    enum CodingKeys: String, CodingKey {
        case aliasPath = "alias_path"
        case canonicalPath = "canonical_path"
        case createdAt = "created_at"
    }

    public init(aliasPath: String, canonicalPath: String, createdAt: String = "") {
        self.aliasPath = aliasPath
        self.canonicalPath = canonicalPath
        self.createdAt = createdAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.aliasPath = try c.decode(String.self, forKey: .aliasPath)
        self.canonicalPath = try c.decode(String.self, forKey: .canonicalPath)
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
    }
}

public struct NodeMergeProposal: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let sourcePath: String
    public let targetPath: String
    public let reason: String
    public let similarity: Double
    public let signals: [String]
    public let status: String
    public let sourceCounts: [String: Int]
    public let targetCounts: [String: Int]
    public let createdAt: String

    enum CodingKeys: String, CodingKey {
        case id, reason, similarity, signals, status
        case sourcePath = "source_path"
        case targetPath = "target_path"
        case sourceCounts = "source_counts"
        case targetCounts = "target_counts"
        case createdAt = "created_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.sourcePath = try c.decode(String.self, forKey: .sourcePath)
        self.targetPath = try c.decode(String.self, forKey: .targetPath)
        self.reason = (try? c.decodeIfPresent(String.self, forKey: .reason)) ?? ""
        self.similarity = (try? c.decodeIfPresent(Double.self, forKey: .similarity)) ?? 0.0
        self.signals = (try? c.decodeIfPresent([String].self, forKey: .signals)) ?? []
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "pending"
        self.sourceCounts = (try? c.decodeIfPresent([String: Int].self, forKey: .sourceCounts)) ?? [:]
        self.targetCounts = (try? c.decodeIfPresent([String: Int].self, forKey: .targetCounts)) ?? [:]
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
    }
}

public struct BacklogItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let entityPath: String
    public let title: String
    public let summary: String
    public let anchors: [String]
    public let status: String
    public let remindAfter: String?
    public let visibility: String
    public let createdAt: String
    public let updatedAt: String

    enum CodingKeys: String, CodingKey {
        case id, title, summary, anchors, status, visibility
        case entityPath = "entity_path"
        case remindAfter = "remind_after"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.entityPath = (try? c.decodeIfPresent(String.self, forKey: .entityPath)) ?? "inbox"
        self.title = try c.decode(String.self, forKey: .title)
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        self.anchors = (try? c.decodeIfPresent([String].self, forKey: .anchors)) ?? []
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "deferred"
        self.remindAfter = try? c.decodeIfPresent(String.self, forKey: .remindAfter)
        self.visibility = (try? c.decodeIfPresent(String.self, forKey: .visibility)) ?? "private"
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
    }
}

public struct BacklogCreatePayload: Codable, Equatable, Sendable {
    public let title: String
    public let summary: String
    public let entityPath: String
    public let anchors: [String]
    public let remindAfter: String?
    public let visibility: String

    enum CodingKeys: String, CodingKey {
        case title, summary, anchors, visibility
        case entityPath = "entity_path"
        case remindAfter = "remind_after"
    }

    public init(
        title: String,
        summary: String = "",
        entityPath: String = "inbox",
        anchors: [String] = [],
        remindAfter: String? = nil,
        visibility: String = "private"
    ) {
        self.title = title
        self.summary = summary
        self.entityPath = entityPath
        self.anchors = anchors
        self.remindAfter = remindAfter
        self.visibility = visibility
    }
}

public struct HealthResponse: Codable, Equatable, Sendable {
    public let status: String
    public let postgres: String
    public let nasMounted: Bool

    enum CodingKeys: String, CodingKey {
        case status, postgres
        case nasMounted = "nas_mounted"
    }
}

public struct ModelProbeResult: Codable, Equatable, Identifiable, Sendable {
    public var id: String { "\(provider)/\(model)" }
    public let provider: String
    public let model: String
    public let ok: Bool
    public let status: String
    public let latencyMs: Int
    public let errorMessage: String

    enum CodingKeys: String, CodingKey {
        case provider, model, ok, status
        case latencyMs = "latency_ms"
        case errorMessage = "error_message"
    }

    public init(
        provider: String,
        model: String,
        ok: Bool,
        status: String,
        latencyMs: Int = 0,
        errorMessage: String = ""
    ) {
        self.provider = provider
        self.model = model
        self.ok = ok
        self.status = status
        self.latencyMs = latencyMs
        self.errorMessage = errorMessage
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.provider = try c.decode(String.self, forKey: .provider)
        self.model = try c.decode(String.self, forKey: .model)
        self.ok = (try? c.decode(Bool.self, forKey: .ok)) ?? false
        self.status = (try? c.decode(String.self, forKey: .status)) ?? (self.ok ? "ok" : "degraded")
        self.latencyMs = (try? c.decode(Int.self, forKey: .latencyMs)) ?? 0
        self.errorMessage = (try? c.decode(String.self, forKey: .errorMessage)) ?? ""
    }
}

public struct ModelProbeResponse: Codable, Equatable, Sendable {
    public let results: [ModelProbeResult]
}

// MARK: - Memories page (B-R3: the list carries the real total instead of silently capping at 100)

public struct MemoryPage: Codable, Equatable, Sendable {
    public let memories: [MemoryEntry]
    public let total: Int

    public init(memories: [MemoryEntry], total: Int) {
        self.memories = memories
        self.total = total
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let items = (try? c.decode([MemoryEntry].self, forKey: .memories)) ?? []
        self.memories = items
        self.total = (try? c.decode(Int.self, forKey: .total)) ?? items.count
    }

    enum CodingKeys: String, CodingKey { case memories, total }
}

// MARK: - Rules block single source (served by GET /api/v1/admin/rules-block; bundled copy as fallback)

public struct RulesBlockResponse: Codable, Equatable, Sendable {
    public let content: String
    public let sha256: String

    public init(content: String, sha256: String) {
        self.content = content
        self.sha256 = sha256
    }
}

/// Picks the rules block a client may write into AI-client configs. Never returns a block that is not
/// anchor-bounded, so a stale or tampered source can never blank a user's `CLAUDE.md`.
public enum RulesBlockSource {
    public static func choose(server: RulesBlockResponse?, bundled: String?) -> String? {
        if let server, isUsable(server.content), XBrainChecksum.sha256Hex(server.content) == server.sha256.lowercased() {
            return server.content
        }
        if let bundled, isUsable(bundled) {
            return bundled
        }
        return nil
    }

    public static func isUsable(_ block: String) -> Bool {
        block.contains("<!-- XBRAIN:START -->") && block.contains("<!-- XBRAIN:END -->")
    }
}

public enum XBrainChecksum {
    public static func sha256Hex(_ text: String) -> String {
        SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
    }
}

// MARK: - Memory merge proposals (P2-3: the «记忆合并» inbox category)

/// One original memory behind a merge proposal (the server sends a ≤300-char excerpt).
public struct MergeProposalSource: Codable, Equatable, Sendable, Identifiable {
    public let id: String
    public let text: String
    public let source: String?
    public let createdAt: String?

    enum CodingKeys: String, CodingKey { case id, text, source, createdAt = "created_at" }

    public init(id: String, text: String, source: String? = nil, createdAt: String? = nil) {
        self.id = id
        self.text = text
        self.source = source
        self.createdAt = createdAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        text = (try? c.decode(String.self, forKey: .text)) ?? ""
        source = try? c.decodeIfPresent(String.self, forKey: .source)
        createdAt = try? c.decodeIfPresent(String.self, forKey: .createdAt)
    }
}

/// A slot with contradictory values (e.g. port 8765 vs 8766). Decoded leniently: `values` may be an
/// array or a single string, and malformed entries are skipped instead of failing the whole card.
public struct MergeConflictFlag: Codable, Equatable, Sendable {
    public let slot: String
    public let values: [String]

    public init(slot: String, values: [String]) {
        self.slot = slot
        self.values = values
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        slot = (try? c.decode(String.self, forKey: .slot)) ?? ""
        if let list = try? c.decode([String].self, forKey: .values) {
            values = list
        } else if let one = try? c.decode(String.self, forKey: .values) {
            values = [one]
        } else {
            values = []
        }
    }

    enum CodingKeys: String, CodingKey { case slot, values }
}

/// A conflict-flag array element that may be junk (`"not-a-dict"`, a number); junk is dropped, not fatal.
private struct LenientFlag: Decodable {
    let flag: MergeConflictFlag?

    init(from decoder: Decoder) throws {
        flag = try? MergeConflictFlag(from: decoder)
    }
}

public enum MergeProposalStatus: String, Codable, Equatable, Sendable {
    case pending
    case needsDecision = "needs_decision"
    case approved
    case rejected
    /// Closed without a merge: a source was archived by another merge, deleted by the user (D7), or vanished.
    case superseded
}

public struct MergeProposal: Codable, Equatable, Sendable, Identifiable {
    public let id: String
    public let status: MergeProposalStatus
    public let reason: String
    public let proposedContent: String?
    public let conflictFlags: [MergeConflictFlag]
    public let sourceIDs: [String]
    public let distance: Double?
    public let signals: [String]
    public let signalKind: String
    public let runID: String?
    public let mergedMemoryID: String?
    public let createdAt: String?
    public let resolvedAt: String?
    public let resolvedBy: String?
    public let sources: [MergeProposalSource]

    enum CodingKeys: String, CodingKey {
        case id, status, reason, signals, sources
        case proposedContent = "proposed_content"
        case conflictFlags = "conflict_flags"
        case sourceIDs = "source_ids"
        case distance
        case signalKind = "signal_kind"
        case runID = "run_id"
        case mergedMemoryID = "merged_memory_id"
        case createdAt = "created_at"
        case resolvedAt = "resolved_at"
        case resolvedBy = "resolved_by"
    }

    /// True when the server supplied nothing to approve — the user must write the merged text first.
    public var needsDraftFromUser: Bool { (proposedContent ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    /// Localization key of the signal that let this pair in (`merge.signal.<kind>`).
    public var signalKindLabelKey: String { "merge.signal.\(signalKind)" }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        status = (try? c.decode(MergeProposalStatus.self, forKey: .status)) ?? .pending
        reason = (try? c.decode(String.self, forKey: .reason)) ?? ""
        proposedContent = try? c.decodeIfPresent(String.self, forKey: .proposedContent)
        conflictFlags = (try? c.decode([LenientFlag].self, forKey: .conflictFlags))?.compactMap(\.flag) ?? []
        sourceIDs = (try? c.decode([String].self, forKey: .sourceIDs)) ?? []
        distance = try? c.decodeIfPresent(Double.self, forKey: .distance)
        if let list = try? c.decode([String].self, forKey: .signals) {
            signals = list
        } else if let one = try? c.decode(String.self, forKey: .signals) {  // a single signal may arrive as a plain string
            signals = one.isEmpty ? [] : [one]
        } else {
            signals = []
        }
        signalKind = (try? c.decode(String.self, forKey: .signalKind)) ?? "other"
        runID = try? c.decodeIfPresent(String.self, forKey: .runID)
        mergedMemoryID = try? c.decodeIfPresent(String.self, forKey: .mergedMemoryID)
        createdAt = try? c.decodeIfPresent(String.self, forKey: .createdAt)
        resolvedAt = try? c.decodeIfPresent(String.self, forKey: .resolvedAt)
        resolvedBy = try? c.decodeIfPresent(String.self, forKey: .resolvedBy)
        sources = (try? c.decode([MergeProposalSource].self, forKey: .sources)) ?? []
    }
}

public struct MergeProposalListResult: Codable, Equatable, Sendable {
    public let items: [MergeProposal]
    public let total: Int

    public init(items: [MergeProposal], total: Int) {
        self.items = items
        self.total = total
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (try? c.decode([MergeProposal].self, forKey: .items)) ?? []
        total = (try? c.decode(Int.self, forKey: .total)) ?? items.count
    }

    enum CodingKeys: String, CodingKey { case items, total }
}

public struct MergeProposalResolveResult: Codable, Equatable, Sendable {
    public let status: String
    public let mergedMemoryID: String?
    public let archivedSourceIDs: [String]
    public let idempotent: Bool

    enum CodingKeys: String, CodingKey {
        case status, idempotent
        case mergedMemoryID = "merged_memory_id"
        case archivedSourceIDs = "archived_source_ids"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = (try? c.decode(String.self, forKey: .status)) ?? ""
        mergedMemoryID = try? c.decodeIfPresent(String.self, forKey: .mergedMemoryID)
        archivedSourceIDs = (try? c.decode([String].self, forKey: .archivedSourceIDs)) ?? []
        idempotent = (try? c.decode(Bool.self, forKey: .idempotent)) ?? false
    }
}

/// D7 (proposal-level): all source memories of a proposal were deleted; sources that had already
/// vanished are reported in `missingSourceIDs` so the user is never told a deletion happened twice.
public struct MergeProposalDeleteSourcesResult: Codable, Equatable, Sendable {
    public let status: String
    public let deletedSourceIDs: [String]
    public let missingSourceIDs: [String]
    public let supersededProposalIDs: [String]

    enum CodingKeys: String, CodingKey {
        case status
        case deletedSourceIDs = "deleted_source_ids"
        case missingSourceIDs = "missing_source_ids"
        case supersededProposalIDs = "superseded_proposal_ids"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = (try? c.decode(String.self, forKey: .status)) ?? ""
        deletedSourceIDs = (try? c.decode([String].self, forKey: .deletedSourceIDs)) ?? []
        missingSourceIDs = (try? c.decode([String].self, forKey: .missingSourceIDs)) ?? []
        supersededProposalIDs = (try? c.decode([String].self, forKey: .supersededProposalIDs)) ?? []
    }
}

public struct TidySubtreeMerge: Codable, Equatable, Identifiable, Sendable {
    public var id: String { "\(sourcePath)->\(targetPath)" }
    public let sourcePath: String
    public let targetPath: String
    public let itemCount: Int
    public let reason: String

    enum CodingKeys: String, CodingKey {
        case reason
        case sourcePath = "source_path"
        case targetPath = "target_path"
        case itemCount = "item_count"
    }

    public init(sourcePath: String, targetPath: String, itemCount: Int = 0, reason: String = "") {
        self.sourcePath = sourcePath
        self.targetPath = targetPath
        self.itemCount = itemCount
        self.reason = reason
    }
}

public struct TidyItemMove: Codable, Equatable, Identifiable, Sendable {
    public var id: String { "\(itemType):\(itemID)" }
    public let itemType: String
    public let itemID: String
    public let title: String
    public let currentPath: String
    public let targetPath: String
    public let reason: String

    enum CodingKeys: String, CodingKey {
        case title, reason
        case itemType = "item_type"
        case itemID = "item_id"
        case currentPath = "current_path"
        case targetPath = "target_path"
    }

    public init(
        itemType: String,
        itemID: String,
        title: String,
        currentPath: String = "inbox",
        targetPath: String,
        reason: String = ""
    ) {
        self.itemType = itemType
        self.itemID = itemID
        self.title = title
        self.currentPath = currentPath
        self.targetPath = targetPath
        self.reason = reason
    }
}

public struct TidyPlanResponse: Codable, Equatable, Sendable {
    public let subtreeMerges: [TidySubtreeMerge]
    public let itemMoves: [TidyItemMove]
    public let totalActions: Int

    enum CodingKeys: String, CodingKey {
        case subtreeMerges = "subtree_merges"
        case itemMoves = "item_moves"
        case totalActions = "total_actions"
    }
}

public enum AppServerMode: String, CaseIterable, Codable, Sendable {
    case local
    case remote
}

public enum XBrainSecurityHelper {
    public static func isNonLoopbackWithoutToken(urlString: String, token: String) -> Bool {
        guard token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        let trimmed = urlString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed), let host = url.host?.lowercased(), !host.isEmpty else {
            return false
        }
        return host != "127.0.0.1" && host != "localhost" && host != "::1"
    }
}

public struct LLMProviderConfigItem: Codable, Equatable, Identifiable, Sendable {
    public var id: String { name }
    public let name: String
    public let baseURL: String
    public let apiKeyEnv: String
    public let hasKey: Bool
    public let maskedKey: String
    public let currency: String

    enum CodingKeys: String, CodingKey {
        case name, currency
        case baseURL = "base_url"
        case apiKeyEnv = "api_key_env"
        case hasKey = "has_key"
        case maskedKey = "masked_key"
    }
}

public struct LLMRouteTarget: Codable, Equatable, Sendable {
    public let provider: String
    public let model: String

    public init(provider: String, model: String) {
        self.provider = provider
        self.model = model
    }
}

public struct LLMConfigSummary: Codable, Equatable, Sendable {
    public let configured: Bool
    public let providers: [LLMProviderConfigItem]
    public let routes: [String: [LLMRouteTarget]]
}

public struct LLMConfigUpdateRequest: Codable, Equatable, Sendable {
    public let provider: String
    public let baseURL: String
    public let apiKey: String
    public let defaultModel: String
    public let ingestModel: String
    public let asFallback: Bool

    enum CodingKeys: String, CodingKey {
        case provider
        case baseURL = "base_url"
        case apiKey = "api_key"
        case defaultModel = "default_model"
        case ingestModel = "ingest_model"
        case asFallback = "as_fallback"
    }

    public init(
        provider: String,
        baseURL: String,
        apiKey: String = "",
        defaultModel: String,
        ingestModel: String = "",
        asFallback: Bool = false
    ) {
        self.provider = provider
        self.baseURL = baseURL
        self.apiKey = apiKey
        self.defaultModel = defaultModel
        self.ingestModel = ingestModel
        self.asFallback = asFallback
    }
}

public struct LLMRoutesUpdateRequest: Codable, Equatable, Sendable {
    public let defaultRoutes: [LLMRouteTarget]
    public let bulkIngestRoutes: [LLMRouteTarget]?
    public let syncBulkIngest: Bool

    enum CodingKeys: String, CodingKey {
        case defaultRoutes = "default"
        case bulkIngestRoutes = "bulk_ingest"
        case syncBulkIngest = "sync_bulk_ingest"
    }

    public init(
        defaultRoutes: [LLMRouteTarget],
        bulkIngestRoutes: [LLMRouteTarget]? = nil,
        syncBulkIngest: Bool = false
    ) {
        self.defaultRoutes = defaultRoutes
        self.bulkIngestRoutes = bulkIngestRoutes
        self.syncBulkIngest = syncBulkIngest
    }
}

public struct LLMProviderUpsertRequest: Codable, Equatable, Sendable {
    public let baseURL: String
    public let apiKey: String
    public let currency: String
    public let proxy: String?

    enum CodingKeys: String, CodingKey {
        case baseURL = "base_url"
        case apiKey = "api_key"
        case currency, proxy
    }

    public init(baseURL: String, apiKey: String = "", currency: String = "USD", proxy: String? = nil) {
        self.baseURL = baseURL
        self.apiKey = apiKey
        self.currency = currency
        self.proxy = proxy
    }
}

public struct ProviderModelsRequest: Codable, Equatable, Sendable {
    public let provider: String
    public let baseURL: String
    public let apiKey: String

    enum CodingKeys: String, CodingKey {
        case provider
        case baseURL = "base_url"
        case apiKey = "api_key"
    }

    public init(provider: String = "", baseURL: String = "", apiKey: String = "") {
        self.provider = provider
        self.baseURL = baseURL
        self.apiKey = apiKey
    }
}

public struct ProviderModelsResponse: Codable, Equatable, Sendable {
    public let models: [String]
}

public struct LLMTestRequest: Codable, Equatable, Sendable {
    public let provider: String
    public let baseURL: String
    public let apiKey: String
    public let model: String

    enum CodingKeys: String, CodingKey {
        case provider, model
        case baseURL = "base_url"
        case apiKey = "api_key"
    }

    public init(provider: String = "", baseURL: String, apiKey: String = "", model: String) {
        self.provider = provider
        self.baseURL = baseURL
        self.apiKey = apiKey
        self.model = model
    }
}

public struct LLMTestResponse: Codable, Equatable, Sendable {
    public let ok: Bool
    public let model: String
    public let latencyMS: Double

    enum CodingKeys: String, CodingKey {
        case ok, model
        case latencyMS = "latency_ms"
    }
}

public struct EmbeddingFingerprint: Codable, Equatable, Sendable {
    public let provider: String
    public let model: String
    public let dims: Int
}

public struct ReembedTableProgress: Codable, Equatable, Sendable {
    public let total: Int
    public let processed: Int
}

public struct ReembedJobStatus: Codable, Equatable, Sendable {
    public let status: String
    public let target: EmbeddingFingerprint?
    public let total: Int
    public let processed: Int
    public let byTable: [String: ReembedTableProgress]?
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case status, target, total, processed, error
        case byTable = "by_table"
    }
}

public struct EmbeddingStatusResponse: Codable, Equatable, Sendable {
    public let configuredFingerprint: EmbeddingFingerprint?
    public let dbFingerprint: EmbeddingFingerprint?
    public let matched: Bool
    public let writeBlockedReason: String?
    public let vectorCounts: [String: Int]?
    public let reembed: ReembedJobStatus

    enum CodingKeys: String, CodingKey {
        case matched, reembed
        case configuredFingerprint = "configured_fingerprint"
        case dbFingerprint = "db_fingerprint"
        case writeBlockedReason = "write_blocked_reason"
        case vectorCounts = "vector_counts"
    }
}

public struct EmbeddingConfigRequest: Codable, Equatable, Sendable {
    public let provider: String
    public let model: String
    public let baseURL: String
    public let apiKey: String
    public let dims: Int

    enum CodingKeys: String, CodingKey {
        case provider, model, dims
        case baseURL = "base_url"
        case apiKey = "api_key"
    }

    public init(provider: String, model: String, baseURL: String = "", apiKey: String = "", dims: Int = 1024) {
        self.provider = provider
        self.model = model
        self.baseURL = baseURL
        self.apiKey = apiKey
        self.dims = dims
    }
}

public struct EmbeddingTestResponse: Codable, Equatable, Sendable {
    public let ok: Bool
    public let dims: Int
    public let latencyMS: Double
    public let fingerprint: EmbeddingFingerprint

    enum CodingKeys: String, CodingKey {
        case ok, dims, fingerprint
        case latencyMS = "latency_ms"
    }
}

public struct TidyApplyResult: Codable, Equatable, Sendable {
    public let renamed: Int
    public let moved: Int
    public let errors: [String]
}
