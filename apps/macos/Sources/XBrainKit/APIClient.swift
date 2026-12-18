import Foundation

public enum APIError: Error, LocalizedError, Equatable {
    case invalidURL(String)
    case httpStatus(Int, String)
    case decodingFailed(String)
    case transport(String)

    /// The `hint` a structured error body carries (e.g. 422 `truth_too_long`), if any.
    public var serverHint: String? {
        guard case .httpStatus(_, let body) = self else { return nil }
        return APIError.message(fromBody: body, preferHint: true)
    }

    /// The machine-readable `error` code of a structured body (e.g. `source_archived`, `validation_failed`).
    public var code: String? {
        guard case .httpStatus(_, let body) = self, let data = body.data(using: .utf8),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let detail = root["detail"] as? [String: Any] else { return nil }
        return detail["error"] as? String
    }

    public var errorDescription: String? {
        switch self {
        case .invalidURL(let url):
            return "Invalid URL: \(url)"
        case .httpStatus(let code, let body):
            if let message = APIError.message(fromBody: body, preferHint: false) {
                return "HTTP \(code): \(message)"
            }
            return "HTTP \(code): \(body)"
        case .decodingFailed(let msg):
            return "Decoding error: \(msg)"
        case .transport(let msg):
            return "Network error: \(msg)"
        }
    }
}

private struct TruthListWrapper: Codable { let truths: [TruthFact] }
private struct TruthSingleWrapper: Codable { let truth: TruthFact }
private struct TruthHistoryWrapper: Codable { let history: [TruthHistoryItem] }
private struct MemoryListWrapper: Codable {
    let memories: [MemoryEntry]
    let total: Int?
}

/// Pulls the human-readable message out of an error body: `{"detail": "..."}`,
/// `{"detail": {"error": ..., "hint": ...}}` or FastAPI's validation list.
extension APIError {
    static func message(fromBody body: String, preferHint: Bool) -> String? {
        guard let data = body.data(using: .utf8),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let detail = root["detail"] else { return nil }
        if let text = detail as? String { return text }
        if let dict = detail as? [String: Any] {
            if preferHint, let hint = dict["hint"] as? String, !hint.isEmpty { return hint }
            if let hint = dict["hint"] as? String, !hint.isEmpty { return hint }
            if let err = dict["error"] as? String { return err }
        }
        if let list = detail as? [[String: Any]] {
            let msgs = list.compactMap { $0["msg"] as? String }
            if !msgs.isEmpty { return msgs.joined(separator: "; ") }
        }
        return nil
    }
}
private struct DocumentListWrapper: Codable { let documents: [DocumentSummary] }
private struct ShortTermListWrapper: Codable { let short_term_memories: [ShortTermMemoryItem] }
private struct ShortTermSingleWrapper: Codable { let short_term_memory: ShortTermMemoryItem }
private struct StatusWrapper: Codable { let status: String }
private struct BulkRejectWrapper: Codable { let status: String; let rejected_count: Int }

public final class XBrainAPIClient: @unchecked Sendable {
    public var baseURLString: String
    public var adminToken: String
    private let session: URLSession

    public init(
        baseURLString: String = "http://127.0.0.1:8765",
        adminToken: String = "",
        session: URLSession = .shared
    ) {
        self.baseURLString = baseURLString
        self.adminToken = adminToken
        self.session = session
    }

    private func buildURL(path: String, queryItems: [URLQueryItem] = []) throws -> URL {
        let trimmed = baseURLString.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedBase = trimmed.hasSuffix("/") ? String(trimmed.dropLast()) : trimmed
        guard var comps = URLComponents(string: normalizedBase + path) else {
            throw APIError.invalidURL(normalizedBase + path)
        }
        let filtered = queryItems.filter { ($0.value ?? "").isEmpty == false }
        if !filtered.isEmpty {
            comps.queryItems = filtered
        }
        guard let url = comps.url else {
            throw APIError.invalidURL(normalizedBase + path)
        }
        return url
    }

    private func request<T: Decodable>(
        method: String = "GET",
        path: String,
        queryItems: [URLQueryItem] = [],
        body: Encodable? = nil
    ) async throws -> T {
        let url = try buildURL(path: path, queryItems: queryItems)
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = 30
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        let token = adminToken.trimmingCharacters(in: .whitespacesAndNewlines)
        if !token.isEmpty {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONEncoder().encode(AnyEncodable(body))
        }

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: req)
        } catch let urlErr as URLError
            where urlErr.code == .networkConnectionLost && (method == "GET" || path == "/api/v1/search") {
            var retryReq = req
            retryReq.setValue("close", forHTTPHeaderField: "Connection")
            do {
                (data, response) = try await session.data(for: retryReq)
            } catch {
                throw APIError.transport(error.localizedDescription)
            }
        } catch {
            throw APIError.transport(error.localizedDescription)
        }

        guard let http = response as? HTTPURLResponse else {
            throw APIError.transport("Non-HTTP response")
        }
        guard (200..<300).contains(http.statusCode) else {
            let text = String(data: data, encoding: .utf8) ?? ""
            throw APIError.httpStatus(http.statusCode, text)
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw APIError.decodingFailed(error.localizedDescription)
        }
    }

    private func encodePathComponent(_ raw: String) -> String {
        PathEncoding.encodeEntityPath(raw)
    }

    public func fetchHealth() async throws -> HealthResponse {
        try await request(path: "/health")
    }

    public func fetchOverview() async throws -> OverviewResponse {
        try await request(path: "/api/v1/admin/overview")
    }

    public func search(
        query: String,
        topK: Int = 8,
        channels: [String]? = nil,
        scope: String? = nil,
        kinds: [String]? = nil
    ) async throws -> SearchResponsePayload {
        try await request(
            method: "POST",
            path: "/api/v1/search",
            body: SearchRequestPayload(query: query, topK: topK, channels: channels, scope: scope, kinds: kinds)
        )
    }

    public func fetchTree(
        scope: String? = nil,
        depth: Int = 4,
        includeActiveSessions: Bool = true
    ) async throws -> TreeResponse {
        let items = [
            URLQueryItem(name: "scope", value: scope),
            URLQueryItem(name: "depth", value: String(depth)),
            URLQueryItem(name: "include_active_sessions", value: includeActiveSessions ? "true" : "false"),
        ]
        return try await request(path: "/api/v1/admin/tree", queryItems: items)
    }

    public func fetchScopeDetail(
        entityPath: String,
        kind: String? = nil,
        memoriesLimit: Int = 50,
        memoriesOffset: Int = 0
    ) async throws -> ScopeDetailResponse {
        let items = [
            URLQueryItem(name: "kind", value: kind),
            URLQueryItem(name: "memories_limit", value: String(memoriesLimit)),
            URLQueryItem(name: "memories_offset", value: String(memoriesOffset)),
        ]
        return try await request(
            path: "/api/v1/admin/scope/\(encodePathComponent(entityPath))",
            queryItems: items
        )
    }

    public func listTruths(
        prefix: String? = nil,
        tag: String? = nil,
        visibility: String? = nil,
        query: String? = nil,
        kind: String? = nil,
        scope: String? = nil
    ) async throws -> [TruthFact] {
        let items = [
            URLQueryItem(name: "prefix", value: prefix),
            URLQueryItem(name: "tag", value: tag),
            URLQueryItem(name: "visibility", value: visibility),
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "kind", value: kind),
            URLQueryItem(name: "scope", value: scope),
        ]
        let res: TruthListWrapper = try await request(path: "/api/v1/admin/truths", queryItems: items)
        return res.truths
    }

    public func upsertTruth(key: String, payload: TruthUpsertPayload, kind: String? = nil) async throws -> TruthFact {
        let effKind = payload.kind ?? kind
        let items = [URLQueryItem(name: "kind", value: effKind)]
        let res: TruthSingleWrapper = try await request(
            method: "PUT",
            path: "/api/v1/admin/truths/\(encodePathComponent(key))",
            queryItems: items,
            body: payload
        )
        return res.truth
    }

    public func deleteTruth(key: String, kind: String? = nil) async throws {
        let items = [URLQueryItem(name: "kind", value: kind)]
        let _: StatusWrapper = try await request(
            method: "DELETE",
            path: "/api/v1/admin/truths/\(encodePathComponent(key))",
            queryItems: items
        )
    }

    public func fetchTruthHistory(key: String, kind: String? = nil) async throws -> [TruthHistoryItem] {
        let items = [URLQueryItem(name: "kind", value: kind)]
        let res: TruthHistoryWrapper = try await request(
            path: "/api/v1/admin/truths/\(encodePathComponent(key))/history",
            queryItems: items
        )
        return res.history
    }

    public func rollbackTruth(key: String, version: Int, kind: String? = nil) async throws -> TruthFact {
        struct Body: Encodable { let version: Int }
        let items = [URLQueryItem(name: "kind", value: kind)]
        let res: TruthSingleWrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/truths/\(encodePathComponent(key))/rollback",
            queryItems: items,
            body: Body(version: version)
        )
        return res.truth
    }

    public func updateTruthByID(id: String, payload: TruthUpsertPayload) async throws -> TruthFact {
        let res: TruthSingleWrapper = try await request(
            method: "PUT",
            path: "/api/v1/admin/truths/by-id/\(encodePathComponent(id))",
            body: payload
        )
        return res.truth
    }

    public func deleteTruthByID(id: String) async throws {
        let _: StatusWrapper = try await request(
            method: "DELETE",
            path: "/api/v1/admin/truths/by-id/\(encodePathComponent(id))"
        )
    }

    public func listPendingReviews(
        limit: Int = 50,
        offset: Int = 0,
        targetKey: String? = nil
    ) async throws -> PendingReviewListResult {
        let items = [
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
            URLQueryItem(name: "target_key", value: targetKey),
        ]
        return try await request(path: "/api/v1/admin/reviews", queryItems: items)
    }

    public func bulkRejectReviews(
        reviewIDs: [String]? = nil,
        targetKey: String? = nil,
        legacyEmptyReasonOnly: Bool = false
    ) async throws -> Int {
        struct Body: Encodable {
            let review_ids: [String]?
            let target_key: String?
            let legacy_empty_reason_only: Bool
        }
        let res: BulkRejectWrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/reviews/bulk-reject",
            body: Body(
                review_ids: reviewIDs,
                target_key: targetKey,
                legacy_empty_reason_only: legacyEmptyReasonOnly
            )
        )
        return res.rejected_count
    }

    public func resolveReview(id: String, action: String, overrideContent: String? = nil) async throws {
        struct Body: Encodable {
            let action: String
            let override_content: String?
        }
        let _: StatusWrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/reviews/\(encodePathComponent(id))/resolve",
            body: Body(action: action, override_content: overrideContent)
        )
    }

    /// The «记忆合并» inbox: `status` is `open` (pending + needs_decision, the default), `all`, or one status.
    public func listMergeProposals(status: String = "open", limit: Int = 50, offset: Int = 0) async throws -> MergeProposalListResult {
        let items = [
            URLQueryItem(name: "status", value: status),
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
        ]
        return try await request(path: "/api/v1/admin/memory-merges", queryItems: items)
    }

    /// Approve (optionally with an edited merged text) or reject a merge proposal. The server re-validates
    /// an edited draft and answers 422/409 with a `hint` that `APIError` surfaces in its description.
    public func resolveMergeProposal(id: String, action: String, overrideContent: String? = nil) async throws -> MergeProposalResolveResult {
        struct Body: Encodable {
            let action: String
            let override_content: String?
        }
        return try await request(
            method: "POST",
            path: "/api/v1/admin/memory-merges/\(encodePathComponent(id))/resolve",
            body: Body(action: action, override_content: overrideContent)
        )
    }

    /// D7: delete ALL source memories of an open proposal for good (the only place memories are
    /// physically deleted, by hand). The proposal and any other open proposal that used one of them
    /// becomes superseded.
    public func deleteMergeSources(id: String) async throws -> MergeProposalDeleteSourcesResult {
        struct Body: Encodable {
            let confirm: String
        }
        return try await request(
            method: "POST",
            path: "/api/v1/admin/memory-merges/\(encodePathComponent(id))/delete-sources",
            body: Body(confirm: "delete")
        )
    }

    public func listMemories(query: String? = nil, tag: String? = nil, limit: Int = 100) async throws -> [MemoryEntry] {
        try await listMemoriesPage(query: query, tag: tag, limit: limit, offset: 0).memories
    }

    /// One page of the memories list plus the server-side total (so the UI can show the real count and page).
    public func listMemoriesPage(
        query: String? = nil,
        tag: String? = nil,
        id: String? = nil,
        limit: Int = 100,
        offset: Int = 0
    ) async throws -> MemoryPage {
        let items = [
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "tag", value: tag),
            URLQueryItem(name: "id", value: id),
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
        ]
        let res: MemoryListWrapper = try await request(path: "/api/v1/admin/memories", queryItems: items)
        return MemoryPage(memories: res.memories, total: res.total ?? res.memories.count)
    }

    /// The canonical client rules block straight from the server (one source; bundled copy is the fallback).
    public func fetchRulesBlock() async throws -> RulesBlockResponse {
        try await request(path: "/api/v1/admin/rules-block")
    }

    public func createMemory(_ payload: MemoryCreatePayload) async throws {
        struct AnyDict: Decodable {}
        let _: AnyDict = try await request(method: "POST", path: "/api/v1/admin/memories", body: payload)
    }

    public func deleteMemory(id: String) async throws {
        let _: StatusWrapper = try await request(
            method: "DELETE",
            path: "/api/v1/admin/memories/\(encodePathComponent(id))"
        )
    }

    public func listDocuments(tag: String? = nil, query: String? = nil) async throws -> [DocumentSummary] {
        let items = [
            URLQueryItem(name: "tag", value: tag),
            URLQueryItem(name: "q", value: query),
        ]
        let res: DocumentListWrapper = try await request(path: "/api/v1/admin/documents", queryItems: items)
        return res.documents
    }

    public func fetchDocumentDetail(id: String) async throws -> DocumentDetailResponse {
        try await request(path: "/api/v1/admin/documents/\(encodePathComponent(id))")
    }

    public func deleteDocument(id: String) async throws {
        let _: StatusWrapper = try await request(
            method: "DELETE",
            path: "/api/v1/admin/documents/\(encodePathComponent(id))"
        )
    }

    public func fetchPolicy() async throws -> PolicyConfigModel {
        try await request(path: "/api/v1/admin/policy")
    }

    public func updatePolicy(_ policy: PolicyConfigModel) async throws -> PolicyConfigModel {
        try await request(method: "PUT", path: "/api/v1/admin/policy", body: policy)
    }

    public func evaluatePolicy(cwd: String?, gitRemote: String?) async throws -> PolicyEvalResponse {
        try await request(
            method: "POST",
            path: "/api/v1/admin/policy/evaluate",
            body: PolicyEvalRequest(cwd: cwd, gitRemote: gitRemote)
        )
    }

    public func fetchLedger(days: Int = 30) async throws -> LedgerResponse {
        try await request(
            path: "/api/v1/admin/ledger",
            queryItems: [URLQueryItem(name: "days", value: String(days))]
        )
    }

    public func probeModels(provider: String? = nil, model: String? = nil) async throws -> [ModelProbeResult] {
        struct Body: Encodable {
            let provider: String?
            let model: String?
        }
        let res: ModelProbeResponse = try await request(
            method: "POST",
            path: "/api/v1/admin/models/probe",
            body: Body(provider: provider, model: model)
        )
        return res.results
    }

    public func listShortTermMemories(
        scopeKey: String? = nil,
        tag: String? = nil,
        status: String? = nil,
        includeInactive: Bool = true,
        limit: Int = 100
    ) async throws -> [ShortTermMemoryItem] {
        let items = [
            URLQueryItem(name: "scope_key", value: scopeKey),
            URLQueryItem(name: "tag", value: tag),
            URLQueryItem(name: "status", value: status),
            URLQueryItem(name: "include_inactive", value: includeInactive ? "true" : "false"),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        let res: ShortTermListWrapper = try await request(path: "/api/v1/admin/short-term", queryItems: items)
        return res.short_term_memories
    }

    public func upsertShortTermMemory(scopeKey: String, payload: ShortTermUpsertPayload) async throws -> ShortTermMemoryItem {
        let res: ShortTermSingleWrapper = try await request(
            method: "PUT",
            path: "/api/v1/admin/short-term/\(encodePathComponent(scopeKey))",
            body: payload
        )
        return res.short_term_memory
    }

    public func closeShortTermMemory(
        scopeKey: String,
        promoteToMemory: Bool = false,
        promotionNote: String = ""
    ) async throws -> ShortTermCloseResponse {
        struct Body: Encodable {
            let promote_to_memory: Bool
            let promotion_note: String
        }
        return try await request(
            method: "POST",
            path: "/api/v1/admin/short-term/\(encodePathComponent(scopeKey))/close",
            body: Body(promote_to_memory: promoteToMemory, promotion_note: promotionNote)
        )
    }

    public func extendShortTermMemory(scopeKey: String, ttlHours: Int = 72) async throws -> ShortTermMemoryItem {
        struct Body: Encodable { let ttl_hours: Int }
        let res: ShortTermSingleWrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/short-term/\(encodePathComponent(scopeKey))/extend",
            body: Body(ttl_hours: ttlHours)
        )
        return res.short_term_memory
    }

    public func deleteShortTermMemory(scopeKey: String) async throws {
        let _: StatusWrapper = try await request(
            method: "DELETE",
            path: "/api/v1/admin/short-term/\(encodePathComponent(scopeKey))"
        )
    }

    public func runShortTermGC() async throws -> ShortTermGCResponse {
        try await request(method: "POST", path: "/api/v1/admin/short-term/gc")
    }

    // MARK: - Phase 2: Aliases, Node Merges, Backlog & Events

    public func listAliases(canonicalPath: String? = nil) async throws -> [AliasItem] {
        struct Wrapper: Codable { let aliases: [AliasItem] }
        let items = [URLQueryItem(name: "canonical_path", value: canonicalPath)]
        let res: Wrapper = try await request(path: "/api/v1/admin/aliases", queryItems: items)
        return res.aliases
    }

    public func addAlias(aliasPath: String, canonicalPath: String) async throws -> AliasItem {
        struct Body: Encodable { let alias_path: String; let canonical_path: String }
        struct Wrapper: Codable { let alias: AliasItem }
        let res: Wrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/aliases",
            body: Body(alias_path: aliasPath, canonical_path: canonicalPath)
        )
        return res.alias
    }

    public func deleteAlias(aliasPath: String) async throws {
        let _: StatusWrapper = try await request(
            method: "DELETE",
            path: "/api/v1/admin/aliases/\(encodePathComponent(aliasPath))"
        )
    }

    public func listNodeMerges(status: String = "pending") async throws -> [NodeMergeProposal] {
        struct Wrapper: Codable { let proposals: [NodeMergeProposal] }
        let items = [URLQueryItem(name: "status", value: status)]
        let res: Wrapper = try await request(path: "/api/v1/admin/node-merges", queryItems: items)
        return res.proposals
    }

    public func discoverNodeMerges() async throws -> Int {
        struct Wrapper: Codable { let created: Int }
        let res: Wrapper = try await request(method: "POST", path: "/api/v1/admin/node-merges/discover")
        return res.created
    }

    public func resolveNodeMerge(id: String, action: String) async throws {
        struct Body: Encodable { let action: String; let resolved_by: String }
        struct Wrapper: Codable { let status: String }
        let _: Wrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/node-merges/\(encodePathComponent(id))/resolve",
            body: Body(action: action, resolved_by: "console")
        )
    }

    public func moveItem(itemType: String, itemID: String, targetEntityPath: String) async throws -> String {
        struct Body: Encodable {
            let item_type: String
            let item_id: String
            let target_entity_path: String
        }
        struct Wrapper: Codable { let entity_path: String }
        let res: Wrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/items/move",
            body: Body(item_type: itemType, item_id: itemID, target_entity_path: targetEntityPath)
        )
        return res.entity_path
    }

    public func renameScope(sourcePath: String, targetPath: String, recordAlias: Bool = true) async throws -> String {
        struct Body: Encodable {
            let source_path: String
            let target_path: String
            let record_alias: Bool
        }
        struct Wrapper: Codable { let target_path: String }
        let res: Wrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/scope/rename",
            body: Body(source_path: sourcePath, target_path: targetPath, record_alias: recordAlias)
        )
        return res.target_path
    }

    public func deleteScope(entityPath: String, mode: String) async throws {
        struct Body: Encodable {
            let entity_path: String
            let mode: String
        }
        struct Wrapper: Codable { let status: String }
        let _: Wrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/scope/delete",
            body: Body(entity_path: entityPath, mode: mode)
        )
    }

    public func fetchTidyPlan() async throws -> TidyPlanResponse {
        try await request(method: "POST", path: "/api/v1/admin/scope/tidy-plan")
    }

    public func applyTidyPlan(subtreeMerges: [TidySubtreeMerge], itemMoves: [TidyItemMove]) async throws -> TidyApplyResult {
        struct MergeItem: Encodable { let source_path: String; let target_path: String }
        struct MoveItem: Encodable { let item_type: String; let item_id: String; let target_path: String }
        struct Body: Encodable {
            let subtree_merges: [MergeItem]
            let item_moves: [MoveItem]
        }
        return try await request(
            method: "POST",
            path: "/api/v1/admin/scope/tidy-apply",
            body: Body(
                subtree_merges: subtreeMerges.map { MergeItem(source_path: $0.sourcePath, target_path: $0.targetPath) },
                item_moves: itemMoves.map { MoveItem(item_type: $0.itemType, item_id: $0.itemID, target_path: $0.targetPath) }
            )
        )
    }

    public func listBacklog(status: String? = nil, scope: String? = nil) async throws -> [BacklogItem] {
        struct Wrapper: Codable { let backlog_items: [BacklogItem] }
        let items = [
            URLQueryItem(name: "status", value: status),
            URLQueryItem(name: "scope", value: scope),
        ]
        let res: Wrapper = try await request(path: "/api/v1/admin/backlog", queryItems: items)
        return res.backlog_items
    }

    public func createBacklog(_ payload: BacklogCreatePayload) async throws -> BacklogItem {
        struct Wrapper: Codable { let backlog_item: BacklogItem }
        let res: Wrapper = try await request(method: "POST", path: "/api/v1/admin/backlog", body: payload)
        return res.backlog_item
    }

    public func activateBacklog(id: String) async throws {
        struct AnyDict: Decodable {}
        let _: AnyDict = try await request(method: "POST", path: "/api/v1/admin/backlog/\(encodePathComponent(id))/activate")
    }

    public func archiveBacklog(id: String) async throws {
        struct AnyDict: Decodable {}
        let _: AnyDict = try await request(method: "POST", path: "/api/v1/admin/backlog/\(encodePathComponent(id))/archive")
    }

    public func deleteBacklog(id: String) async throws {
        let _: StatusWrapper = try await request(
            method: "DELETE",
            path: "/api/v1/admin/backlog/\(encodePathComponent(id))"
        )
    }

    public func listEvents(days: Int = 30, scope: String? = nil) async throws -> [MemoryEntry] {
        struct Wrapper: Codable { let events: [MemoryEntry] }
        let items = [
            URLQueryItem(name: "days", value: String(days)),
            URLQueryItem(name: "scope", value: scope),
        ]
        let res: Wrapper = try await request(path: "/api/v1/admin/events", queryItems: items)
        return res.events
    }

    public func rollupEvents(days: Int = 7) async throws -> Int {
        struct Body: Encodable { let days: Int; let dry_run: Bool }
        struct Wrapper: Codable { let written: Int }
        let res: Wrapper = try await request(
            method: "POST",
            path: "/api/v1/admin/events/rollup",
            body: Body(days: days, dry_run: false)
        )
        return res.written
    }

    public func fetchLLMConfig() async throws -> LLMConfigSummary {
        try await request(path: "/api/v1/admin/config/llm")
    }

    public func updateLLMConfig(_ body: LLMConfigUpdateRequest) async throws -> LLMConfigSummary {
        try await request(method: "PUT", path: "/api/v1/admin/config/llm", body: body)
    }

    public func updateLLMRoutes(_ body: LLMRoutesUpdateRequest) async throws -> LLMConfigSummary {
        try await request(method: "PUT", path: "/api/v1/admin/config/llm/routes", body: body)
    }

    public func upsertLLMProvider(name: String, body: LLMProviderUpsertRequest) async throws -> LLMConfigSummary {
        let encoded = name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? name
        return try await request(method: "PUT", path: "/api/v1/admin/config/llm/providers/\(encoded)", body: body)
    }

    public func deleteLLMProvider(name: String) async throws -> LLMConfigSummary {
        let encoded = name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? name
        return try await request(method: "DELETE", path: "/api/v1/admin/config/llm/providers/\(encoded)")
    }

    public func fetchProviderModels(_ body: ProviderModelsRequest) async throws -> [String] {
        let res: ProviderModelsResponse = try await request(
            method: "POST",
            path: "/api/v1/admin/config/llm/providers/models",
            body: body
        )
        return res.models
    }

    public func testLLMConfig(_ body: LLMTestRequest) async throws -> LLMTestResponse {
        try await request(method: "POST", path: "/api/v1/admin/config/llm/test", body: body)
    }

    public func fetchEmbeddingStatus() async throws -> EmbeddingStatusResponse {
        try await request(path: "/api/v1/admin/embedding/status")
    }

    public func testEmbeddingConfig(_ body: EmbeddingConfigRequest) async throws -> EmbeddingTestResponse {
        try await request(method: "POST", path: "/api/v1/admin/embedding/test", body: body)
    }

    public func startReembed(_ body: EmbeddingConfigRequest) async throws -> ReembedJobStatus {
        try await request(method: "POST", path: "/api/v1/admin/embedding/reembed", body: body)
    }

    public func fetchReembedStatus() async throws -> ReembedJobStatus {
        try await request(path: "/api/v1/admin/embedding/reembed/status")
    }

    public func fetchDiagnosticsExportData() async throws -> Data {
        let url = try buildURL(path: "/api/v1/admin/diagnostics/export")
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 15
        if !adminToken.isEmpty {
            req.setValue("Bearer \(adminToken)", forHTTPHeaderField: "Authorization")
        }
        let (data, resp) = try await session.data(for: req)
        guard let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let body = String(data: data, encoding: .utf8) ?? ""
            throw APIError.httpStatus(code, body)
        }
        return data
    }
}

private struct AnyEncodable: Encodable {
    private let _encode: (Encoder) throws -> Void
    init(_ wrapped: Encodable) {
        self._encode = wrapped.encode
    }
    func encode(to encoder: Encoder) throws {
        try _encode(encoder)
    }
}
