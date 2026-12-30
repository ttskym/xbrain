import Foundation
import XBrainKit

private func expect(_ condition: @autoclosure () -> Bool, _ message: String) {
    if !condition() {
        fputs("FAIL: \(message)\n", stderr)
        exit(1)
    }
}

private final class MockURLProtocol: URLProtocol {
    static var handler: ((URLRequest) throws -> (Int, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = MockURLProtocol.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (status, data) = try handler(request)
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

/// URLSession hands upload data to the protocol as a stream, not as `httpBody`; drain it.
private func requestBody(_ req: URLRequest) -> String {
    if let data = req.httpBody {
        return String(data: data, encoding: .utf8) ?? ""
    }
    guard let stream = req.httpBodyStream else { return "" }
    stream.open()
    defer { stream.close() }
    var data = Data()
    let bufSize = 4096
    let buf = UnsafeMutablePointer<UInt8>.allocate(capacity: bufSize)
    defer { buf.deallocate() }
    while stream.hasBytesAvailable {
        let n = stream.read(buf, maxLength: bufSize)
        if n <= 0 { break }
        data.append(buf, count: n)
    }
    return String(data: data, encoding: .utf8) ?? ""
}

func testBillingKind() {
    expect(XBrainFormatters.billingKind("qwen_plan") == .plan, "qwen_plan is plan billing")
    expect(XBrainFormatters.billingKind("deepseek_api") == .metered, "deepseek_api is metered")
    expect(XBrainFormatters.billingKind("qwen_api") == .metered, "qwen_api is metered")
    expect(XBrainFormatters.billingKind("mimo_api") == .quota, "mimo_api is quota")
    expect(XBrainFormatters.billingTitle(.plan, lang: .zhHans) == "套餐", "plan title zh")
    expect(L10n.t("nav.cost", lang: .en) == "Usage & Cost", "nav.cost en")
    expect(L10n.t("nav.health", lang: .en) == "System Health", "nav.health renamed")
    print("PASS: testBillingKind")
}

func testDiffEngine() {
    let lines = DiffEngine.diffLines(old: "line1\nline2\nline3", new: "line1\nline2-edited\nline3\nline4")
    expect(lines.contains(where: { $0.kind == .unchanged && $0.text == "line1" }), "diff keeps line1")
    expect(lines.contains(where: { $0.kind == .removed && $0.text == "line2" }), "diff removes line2")
    expect(lines.contains(where: { $0.kind == .added && $0.text == "line2-edited" }), "diff adds line2-edited")
    expect(lines.contains(where: { $0.kind == .added && $0.text == "line4" }), "diff adds line4")

    let stats = DiffEngine.stats(from: lines)
    expect(stats.added == 2 && stats.removed == 1 && stats.unchanged == 2, "diff stats count added/removed/unchanged")

    let longOld = (1...12).map { "row-\($0)" }.joined(separator: "\n")
    let longNew = (1...12).map { $0 == 6 ? "row-6-updated" : "row-\($0)" }.joined(separator: "\n")
    let longDiff = DiffEngine.diffLines(old: longOld, new: longNew)
    let focused = DiffEngine.focusedItems(from: longDiff, contextLines: 1)
    expect(focused.contains(where: { if case .collapsed(_, let c) = $0 { return c == 4 } else { return false } }), "collapses leading unchanged prefix")
    expect(focused.contains(where: { if case .collapsed(_, let c) = $0 { return c == 5 } else { return false } }), "collapses trailing unchanged suffix")
    expect(focused.contains(where: { if case .line(let l) = $0 { return l.text == "row-5" } else { return false } }), "keeps 1 context line before")
    expect(focused.contains(where: { if case .line(let l) = $0 { return l.text == "row-7" } else { return false } }), "keeps 1 context line after")
    print("PASS: testDiffEngine")
}

func testQuickInputParser() {
    expect(QuickInputParser.parse("  router vlan  ") == .search(query: "router vlan"), "search intent")
    let note = QuickInputParser.parse("+ Replace water filter #Home #maintenance #home ")
    expect(note == .quickNote(content: "Replace water filter", tags: ["home", "maintenance"]), "quick note tags")
    let forced = QuickInputParser.parse("Use dark mode #UI", forceNoteMode: true)
    expect(forced == .quickNote(content: "Use dark mode", tags: ["ui"]), "forced note mode")
    print("PASS: testQuickInputParser")
}

func testLocalizationAndSecretStore() {
    expect(L10n.t("app.name", lang: .zhHans) == "xBrain", "zh-Hans app name")
    expect(L10n.t("menu.quit", lang: .en) == "Quit xBrain", "en quit title")
    expect(L10n.t("nav.truths", lang: .zhHans) == "权威真值", "zh-Hans title")
    expect(L10n.t("nav.truths", lang: .en) == "Truths", "en title")
    let store = InMemorySecretStore()
    store.saveSecret("tok-123", account: "admin_token")
    expect(store.loadSecret(account: "admin_token") == "tok-123", "secret saved")
    store.saveSecret("", account: "admin_token")
    expect(store.loadSecret(account: "admin_token").isEmpty, "secret cleared")
    print("PASS: testLocalizationAndSecretStore")
}

func testLegacyDefaultsMigration() {
    let targetSuite = "dev.xbrain.test.target.\(UUID().uuidString)"
    let legacySuite = "dev.xbrain.test.legacy.\(UUID().uuidString)"
    let target = UserDefaults(suiteName: targetSuite)!
    let legacy = UserDefaults(suiteName: legacySuite)!
    defer {
        target.removePersistentDomain(forName: targetSuite)
        legacy.removePersistentDomain(forName: legacySuite)
    }

    legacy.set("http://127.0.0.1:19999", forKey: "hb_server_url")
    legacy.set("en", forKey: "hb_language")
    target.set("cmd_shift_m", forKey: "xb_hotkey_preset")

    LegacyDefaultsMigrator.migrateIfNeeded(target: target, legacySuiteName: legacySuite)

    expect(target.string(forKey: "xb_server_url") == "http://127.0.0.1:19999", "migrates legacy server url")
    expect(target.string(forKey: "xb_language") == "en", "migrates legacy language")
    expect(target.string(forKey: "xb_hotkey_preset") == "cmd_shift_m", "does not overwrite existing xb_ key")
    expect(target.bool(forKey: LegacyDefaultsMigrator.migrationMarkerKey), "sets migration marker")
    print("PASS: testLegacyDefaultsMigration")
}

func testAPIClientStubs() async throws {
    let config = URLSessionConfiguration.ephemeral
    config.protocolClasses = [MockURLProtocol.self]
    let session = URLSession(configuration: config)
    let client = XBrainAPIClient(baseURLString: "http://127.0.0.1:18765/", adminToken: "secret-abc", session: session)

    MockURLProtocol.handler = { req in
        expect(req.value(forHTTPHeaderField: "Authorization") == "Bearer secret-abc", "bearer header injected")
        if req.url?.path == "/api/v1/admin/overview" {
            let json = """
            {
              "status": "ok",
              "postgres": "ok",
              "nas_mounted": true,
              "alert": {"active": false, "active_alerts": []},
              "counts": {"truths": 12, "documents": 5, "pending_reviews": 2},
              "cost_7d_usd": 0.42,
              "cost_30d_usd": 1.88,
              "owner_id": "default"
            }
            """.data(using: .utf8)!
            return (200, json)
        }
        if req.url?.path == "/api/v1/admin/reviews" {
            expect(req.url?.query?.contains("limit=50") == true, "reviews query contains limit=50")
            expect(req.url?.query?.contains("offset=0") == true, "reviews query contains offset=0")
            let json = """
            {
              "pending": [
                {
                  "id": "rev-1",
                  "target_key": "home.net",
                  "proposed_content": "new",
                  "evidence_snippet": "ev",
                  "reason": "updated",
                  "source_session": "mac:s1",
                  "created_at": "2026-12-01",
                  "current_title": "Net",
                  "current_content": "old"
                }
              ],
              "total": 1299
            }
            """.data(using: .utf8)!
            return (200, json)
        }
        if req.url?.path == "/api/v1/admin/reviews/bulk-reject" {
            let json = "{\"status\":\"rejected\",\"rejected_count\":1298}".data(using: .utf8)!
            return (200, json)
        }
        if req.url?.path == "/api/v1/admin/reviews/rev-1/resolve" {
            let json = "{\"status\":\"approved\"}".data(using: .utf8)!
            return (200, json)
        }
        if req.url?.path == "/api/v1/admin/models/probe" {
            let json = """
            {
              "results": [
                {
                  "provider": "deepseek_api",
                  "model": "deepseek-chat",
                  "ok": true,
                  "status": "ok",
                  "latency_ms": 185,
                  "error_message": ""
                }
              ]
            }
            """.data(using: .utf8)!
            return (200, json)
        }
        return (404, Data())
    }

    let overview = try await client.fetchOverview()
    expect(overview.counts.truths == 12 && overview.counts.pendingReviews == 2, "overview decoded")
    let revPage = try await client.listPendingReviews(limit: 50, offset: 0)
    expect(revPage.total == 1299 && revPage.pending.count == 1, "paginated reviews decoded")
    let bulkCount = try await client.bulkRejectReviews(legacyEmptyReasonOnly: true)
    expect(bulkCount == 1298, "bulk reject count decoded")
    try await client.resolveReview(id: "rev-1", action: "approve", overrideContent: "edited")
    let probed = try await client.probeModels(provider: "deepseek_api", model: "deepseek-chat")
    expect(probed.count == 1 && probed[0].ok && probed[0].latencyMs == 185, "probeModels decoded")

    do {
        _ = try await client.listTruths()
        expect(false, "expected 404 to throw")
    } catch let err as APIError {
        expect(err == .httpStatus(404, ""), "404 mapped to APIError.httpStatus")
    }
    print("PASS: testAPIClientStubs")
}

func testMarkdownParser() throws {
    let md = """
    # Main Heading
    ## Sub Heading ##

    First line
    second line

    ---

    > Quoted line 1
    > Quoted line 2

    - Top item
      continuation line
      - Nested bullet
    1. First ordered
    2) Second ordered
    - [ ] Open task
    - [x] Done task

    ```swift
    # Not a heading
    - Not a list
    let x = 1
    ```

    | Key | Value |
    | :--- | ---: |
    | a\\|b | `code` |
    """

    let blocks = MarkdownParser.parseBlocks(md)
    expect(blocks.contains(.heading(level: 1, text: "Main Heading")), "parses h1")
    expect(blocks.contains(.heading(level: 2, text: "Sub Heading")), "parses h2 with trailing hashes")
    expect(blocks.contains(.paragraph(text: "First line\nsecond line")), "parses paragraph")
    expect(blocks.contains(.divider), "parses horizontal rule")
    expect(blocks.contains(.blockquote(text: "Quoted line 1\nQuoted line 2")), "parses blockquote")
    expect(blocks.contains(.listItem(indentLevel: 0, marker: "•", text: "Top item\ncontinuation line")), "parses bullet with continuation")
    expect(blocks.contains(.listItem(indentLevel: 1, marker: "◦", text: "Nested bullet")), "parses nested bullet")
    expect(blocks.contains(.listItem(indentLevel: 0, marker: "1.", text: "First ordered")), "parses 1. ordered")
    expect(blocks.contains(.listItem(indentLevel: 0, marker: "2)", text: "Second ordered")), "parses 2) ordered")
    expect(blocks.contains(.listItem(indentLevel: 0, marker: "☐", text: "Open task")), "parses open task")
    expect(blocks.contains(.listItem(indentLevel: 0, marker: "☑", text: "Done task")), "parses done task")
    expect(blocks.contains(.codeBlock(language: "swift", code: "# Not a heading\n- Not a list\nlet x = 1")), "parses fenced code block verbatim")
    expect(blocks.contains(.table(headers: ["Key", "Value"], rows: [["a|b", "`code`"]])), "parses GFM table with escaped pipe")

    let escaped = MarkdownParser.escapeNonAutolinkAngles("Bearer <token> and provider_degraded:<provider> and <https://example.com> and `<tag>`")
    expect(escaped.contains("Bearer \\<token>"), "escapes <token>")
    expect(escaped.contains("provider_degraded:\\<provider>"), "escapes <provider>")
    expect(escaped.contains("<https://example.com>"), "preserves https autolink")
    expect(escaped.contains("`<tag>`"), "preserves inline code angle brackets")

    let inline = String(MarkdownParser.inlineAttributedString("Use `Bearer <token>` or provider_degraded:<provider>").characters)
    expect(inline.contains("<token>") && inline.contains("<provider>"), "inlineAttributedString preserves angle bracket text")

    let stripped = MarkdownParser.stripLeadingHeadingPath("[Doc Title > Section]\nBody text", headingPath: "Doc Title > Section")
    expect(stripped == "Body text", "strips matching heading path prefix")
    let heuristicStripped = MarkdownParser.stripLeadingHeadingPath("[Doc Title > Section]\nBody text")
    expect(heuristicStripped == "Body text", "heuristically strips heading path prefix")
    let linkUntouched = MarkdownParser.stripLeadingHeadingPath("[docs](https://example.com)\nBody")
    expect(linkUntouched == "[docs](https://example.com)\nBody", "leaves markdown links untouched")

    let hitJSON = """
    {"id":"h1","kind":"doc_chunk","content":"[T > S]\\nHello","title":"T","heading_path":"T > S","source_path":"tech/t.md"}
    """.data(using: .utf8)!
    let decodedHit = try JSONDecoder().decode(SearchHitItem.self, from: hitJSON)
    expect(decodedHit.headingPath == "T > S", "decodes SearchHitItem.headingPath")

    print("PASS: testMarkdownParser")
}

func testAlertDecoding() throws {
    let decoder = JSONDecoder()

    // 1. Real backend AlertManager.status() payload using `kind` and `last_seen_at`
    let backendJSON = """
    {
      "active": true,
      "kind": "llm_all_failed",
      "message": "All LLM providers failed: mimo_api HTTP 402",
      "count": 3,
      "last_seen_at": "2026-12-01T09:14:01.275096+00:00",
      "active_alerts": [
        {
          "active": true,
          "kind": "llm_all_failed",
          "message": "All LLM providers failed: mimo_api HTTP 402",
          "count": 3,
          "last_seen_at": "2026-12-01T09:14:01.275096+00:00"
        }
      ]
    }
    """.data(using: .utf8)!
    let backendAlert = try decoder.decode(AlertState.self, from: backendJSON)
    expect(backendAlert.active == true, "alert active")
    expect(backendAlert.activeAlerts.count == 1, "decodes active_alerts with kind")
    expect(backendAlert.activeAlerts[0].key == "llm_all_failed", "maps kind to key")
    expect(backendAlert.activeAlerts[0].count == 3, "decodes count")
    expect(backendAlert.activeAlerts[0].lastSeenAt == "2026-12-01T09:14:01.275096+00:00", "decodes last_seen_at")
    expect(backendAlert.displayAlerts.count == 1, "displayAlerts returns activeAlerts")

    // 2. Legacy `key` field still decodes
    let legacyJSON = """
    {
      "active": true,
      "active_alerts": [
        { "key": "legacy_alert", "message": "legacy msg", "count": 1 }
      ]
    }
    """.data(using: .utf8)!
    let legacyAlert = try decoder.decode(AlertState.self, from: legacyJSON)
    expect(legacyAlert.activeAlerts.count == 1 && legacyAlert.activeAlerts[0].key == "legacy_alert", "legacy key field decodes")

    // 3. Top-level fallback when active_alerts is empty
    let topLevelOnlyJSON = """
    {
      "active": true,
      "kind": "provider_degraded:qwen_plan",
      "message": "timeout",
      "active_alerts": []
    }
    """.data(using: .utf8)!
    let topAlert = try decoder.decode(AlertState.self, from: topLevelOnlyJSON)
    expect(topAlert.displayAlerts.count == 1, "displayAlerts synthesizes fallback when active_alerts empty")
    expect(topAlert.displayAlerts[0].key == "provider_degraded:qwen_plan", "fallback uses top-level kind")
    expect(topAlert.displayAlerts[0].message == "timeout", "fallback uses top-level message")

    print("PASS: testAlertDecoding")
}

func testFormattersAndMultiCurrency() throws {
    let gmt8 = TimeZone(secondsFromGMT: 8 * 3600)!
    let est = TimeZone(secondsFromGMT: -5 * 3600)!
    expect(
        XBrainFormatters.formatLocalTimestamp("2026-12-01T09:14:01.270134Z", timeZone: gmt8) == "2026-12-01 17:14:01",
        "converts fractional UTC timestamp to GMT+8"
    )
    expect(
        XBrainFormatters.formatLocalTimestamp("2026-12-01T09:14:01+00:00", timeZone: est) == "2026-12-01 04:14:01",
        "converts non-fractional UTC timestamp to GMT-5"
    )
    expect(
        XBrainFormatters.formatLocalTimestamp("2026-12-01", timeZone: gmt8) == "2026-12-01",
        "passes through date-only strings"
    )

    expect(XBrainFormatters.formatCurrency(0.125, currency: "CNY") == "¥0.1250", "formats CNY")
    expect(XBrainFormatters.formatCurrency(0.125, currency: "USD") == "$0.1250", "formats USD")
    expect(
        XBrainFormatters.formatCostSummary(byCurrency: ["USD": 0.0076, "CNY": 0.1234], fallbackUSD: 0.02) == "¥0.1234 + $0.0076",
        "formats combined CNY + USD summary"
    )
    expect(
        XBrainFormatters.formatCostSummary(byCurrency: ["CNY": 0.0], fallbackUSD: 0.0) == "¥0.0000",
        "formats zero CNY summary"
    )

    let ledgerJSON = """
    {
      "days": 7,
      "active_providers": ["qwen_plan", "deepseek_api"],
      "active_routes": {
        "default": ["qwen_plan/qwen3.8-max", "deepseek_api/deepseek-chat"]
      },
      "model_statuses": {
        "qwen_plan/qwen3.8-max": {
          "status": "ok",
          "last_status_at": "2026-12-01T10:00:00Z",
          "last_error": ""
        }
      },
      "summary": [
        {
          "provider": "deepseek_api",
          "model": "deepseek-chat",
          "status": "ok",
          "current_status": "degraded",
          "currency": "CNY",
          "calls": 4,
          "ok_calls": 3,
          "error_calls": 1,
          "prompt_tokens": 1000,
          "completion_tokens": 200,
          "total_cost_usd": 0.05,
          "total_cost_local": 0.36,
          "last_status_at": "2026-12-01T09:14:01Z",
          "last_error": "invalid JSON",
          "is_active": true
        },
        {
          "provider": "legacy_openai",
          "model": "gpt-4o-mini",
          "status": "ok",
          "calls": 1,
          "prompt_tokens": 100,
          "completion_tokens": 20,
          "total_cost_usd": 0.01
        }
      ],
      "recent_failures": [
        {
          "provider": "qwen_plan",
          "model": "qwen3.8-max",
          "task_type": "default",
          "status": "fallback_error",
          "fallback_from": null,
          "latency_ms": 25095,
          "error_message": "qwen_plan ReadTimeout",
          "created_at": "2026-12-01T09:14:01Z"
        }
      ]
    }
    """.data(using: .utf8)!
    let decoded = try JSONDecoder().decode(LedgerResponse.self, from: ledgerJSON)
    expect(decoded.summary.count == 2, "decodes both ledger rows")
    expect(decoded.summary[0].currency == "CNY" && decoded.summary[0].totalCostLocal == 0.36, "decodes CNY local cost")
    expect(decoded.summary[0].currentStatus == "degraded" && decoded.summary[0].okCalls == 3 && decoded.summary[0].errorCalls == 1, "decodes live current_status and ok/error counts")
    expect(decoded.summary[0].lastError == "invalid JSON", "decodes last_error")
    expect(decoded.summary[0].isActive == true, "decodes is_active")
    expect(decoded.summary[1].currency == "USD" && decoded.summary[1].totalCostLocal == 0.01, "falls back to USD for legacy row")
    expect(decoded.activeProviders == ["qwen_plan", "deepseek_api"], "decodes active_providers")
    expect(decoded.activeRoutes["default"]?.count == 2, "decodes active_routes")
    expect(decoded.modelStatuses["qwen_plan/qwen3.8-max"]?.status == "ok", "decodes model_statuses")
    expect(decoded.recentFailures.first?.errorMessage == "qwen_plan ReadTimeout", "decodes failure error_message")

    expect(XBrainFormatters.routeInfo("default", lang: .zhHans).title == "日常记忆提炼", "formats default route title")
    expect(XBrainFormatters.routeInfo("bulk_ingest", lang: .zhHans).title == "分拣与真值守卫", "formats bulk_ingest route title")
    expect(XBrainFormatters.statusInfo("ok", lang: .zhHans).title == "正常", "formats ok status")
    expect(XBrainFormatters.statusInfo("alert", lang: .zhHans).title == "运行告警", "formats alert status")
    expect(XBrainFormatters.statusInfo("degraded", lang: .zhHans).title == "上次异常", "formats degraded status")
    expect(XBrainFormatters.statusInfo("idle", lang: .zhHans).title == "待命", "formats idle status")
    expect(XBrainFormatters.statusInfo("retired", lang: .zhHans).title == "已停用", "formats retired status")

    expect(XBrainFormatters.formatTokens(0) == "0", "formats 0 tokens")
    expect(XBrainFormatters.formatTokens(850) == "850", "formats <1k tokens")
    expect(XBrainFormatters.formatTokens(49_692) == "49.7K", "formats K tokens")
    expect(XBrainFormatters.formatTokens(1_856_415) == "1.86M", "formats M tokens")
    expect(XBrainFormatters.formatTokenPair(prompt: 0, completion: 0) == "—", "formats empty token pair")
    expect(XBrainFormatters.providerInfo("deepseek", lang: .zhHans).isLegacy == true, "marks legacy deepseek")
    expect(XBrainFormatters.providerInfo("deepseek_api", lang: .zhHans).isLegacy == false, "marks active deepseek_api")

    print("PASS: testFormattersAndMultiCurrency")
}

func testWindowActivationAndMenuBarStatus() throws {
    // 1. WindowActivationTracker: multi-window Dock policy coordination
    var tracker = WindowActivationTracker()
    expect(tracker.desiredActivationMode == .accessory, "starts in accessory mode")
    expect(tracker.visibleWindowIDs.isEmpty, "starts with no visible windows")

    expect(tracker.windowDidShow("console") == .regular, "opening console switches to regular")
    expect(tracker.windowDidShow("settings") == .regular, "opening settings keeps regular")
    expect(tracker.windowWillClose("console") == .regular, "closing console while settings open keeps regular")
    expect(tracker.visibleWindowIDs == ["settings"], "settings remains tracked")
    expect(tracker.windowWillClose("settings") == .accessory, "closing last window returns to accessory")

    expect(tracker.windowDidShow("settings") == .regular, "opening settings alone switches to regular")
    expect(tracker.windowWillClose("settings") == .accessory, "closing standalone settings returns to accessory")

    // 2. MenuBarStatusPresentation: cold start vs offline vs local healthy vs NAS unmounted vs LLM alert
    let coldStart = MenuBarStatusPresentation.resolve(overview: nil, connectionError: nil)
    expect(coldStart.badge == .none && coldStart.pendingCount == 0, "cold start shows no warning badge")

    let offline = MenuBarStatusPresentation.resolve(overview: nil, connectionError: "Connection refused")
    expect(offline.badge == .offline && offline.pendingCount == 0, "connection error shows offline badge")

    let localHealthy = OverviewResponse(
        status: "ok",
        postgres: "ok",
        nasMounted: false,
        storageBackend: "local",
        storageOK: true,
        components: [
            ComponentHealthItem(key: "storage", label: "Local Mirror Storage", kind: "local", status: "ok", required: false, detail: "Local mirror active")
        ],
        alert: AlertState(),
        counts: OverviewCounts(truths: 5, documents: 2, pendingReviews: 3),
        cost7dUSD: 0,
        cost30dUSD: 0,
        ownerID: "default"
    )
    expect(localHealthy.isSystemHealthy == true, "local storage mode is healthy without NAS")
    let localStatus = MenuBarStatusPresentation.resolve(overview: localHealthy, connectionError: nil)
    expect(localStatus.badge == .none && localStatus.pendingCount == 3, "local healthy has no warning badge and preserves pendingCount")

    let nasDown = OverviewResponse(
        status: "degraded",
        postgres: "ok",
        nasMounted: false,
        storageBackend: "nas",
        storageOK: false,
        alert: AlertState(),
        counts: OverviewCounts(),
        cost7dUSD: 0,
        cost30dUSD: 0,
        ownerID: "default"
    )
    expect(nasDown.isSystemHealthy == false, "nas mode with storageOK=false is not healthy")
    expect(MenuBarStatusPresentation.resolve(overview: nasDown, connectionError: nil).badge == .degraded, "nas down shows degraded badge")

    let llmAlert = OverviewResponse(
        status: "ok",
        postgres: "ok",
        nasMounted: false,
        storageBackend: "local",
        storageOK: true,
        alert: AlertState(active: true, kind: "llm_all_failed", message: "timeout"),
        counts: OverviewCounts(),
        cost7dUSD: 0,
        cost30dUSD: 0,
        ownerID: "default"
    )
    expect(MenuBarStatusPresentation.resolve(overview: llmAlert, connectionError: nil).badge == .degraded, "active LLM alert shows degraded badge")

    // 3. OverviewResponse B-Phase 1 JSON decoding
    let bPhase1JSON = """
    {
      "status": "ok",
      "postgres": "ok",
      "nas_mounted": false,
      "storage_backend": "local",
      "storage_ok": true,
      "components": [
        {
          "key": "storage",
          "label": "Local Mirror Storage",
          "kind": "local",
          "status": "ok",
          "required": false,
          "detail": "Local mirror active"
        }
      ],
      "alert": {"active": false, "active_alerts": []},
      "counts": {"truths": 1, "documents": 2, "pending_reviews": 0},
      "cost_7d_usd": 0.0,
      "cost_30d_usd": 0.0,
      "owner_id": "default"
    }
    """.data(using: .utf8)!
    let decodedOV = try JSONDecoder().decode(OverviewResponse.self, from: bPhase1JSON)
    expect(decodedOV.storageBackend == "local", "decodes storage_backend")
    expect(decodedOV.storageOK == true, "decodes storage_ok")
    expect(decodedOV.components.count == 1 && decodedOV.components[0].key == "storage", "decodes components")
    expect(decodedOV.isSystemHealthy == true, "decoded local overview isSystemHealthy")

    // 4. Phase 1 Localization keys
    expect(L10n.t("settings.tab.about", lang: .zhHans) == "关于", "about tab zh-Hans")
    expect(L10n.t("settings.tab.about", lang: .en) == "About", "about tab en")
    expect(L10n.t("menu.storage.local", lang: .zhHans) == "本地存储", "local storage zh-Hans")
    expect(L10n.t("menu.about", lang: .en) == "About xBrain", "about menu en")

    print("PASS: testWindowActivationAndMenuBarStatus")
}

func testWordLevelInlineDiffAndLineNumbers() throws {
    let lines = DiffEngine.diffLines(old: "a\nport: 8765\nc", new: "a\nport: 8766\nc\nd")
    expect(lines.count == 5, "5 diff lines")
    expect(lines[0].oldLineNumber == 1 && lines[0].newLineNumber == 1, "unchanged line 1")
    expect(lines[1].kind == .removed && lines[1].oldLineNumber == 2 && lines[1].newLineNumber == nil, "removed line 2")
    expect(lines[2].kind == .added && lines[2].oldLineNumber == nil && lines[2].newLineNumber == 2, "added line 2")
    expect(lines[3].oldLineNumber == 3 && lines[3].newLineNumber == 3, "unchanged line 3")
    expect(lines[4].kind == .added && lines[4].oldLineNumber == nil && lines[4].newLineNumber == 4, "added line 4")

    let (oldSpans, newSpans) = DiffEngine.inlineDiff(
        oldLine: "server port 8765 on 192.0.2.1",
        newLine: "server port 8766 on 192.0.2.20"
    )
    expect(oldSpans.map(\.text).joined() == "server port 8765 on 192.0.2.1", "old spans reconstruct original line")
    expect(newSpans.map(\.text).joined() == "server port 8766 on 192.0.2.20", "new spans reconstruct new line")
    expect(oldSpans.contains(where: { !$0.isChanged && $0.text.contains("server port ") }), "common prefix unchanged")
    expect(oldSpans.contains(where: { $0.isChanged && $0.text == "8765" }), "old port highlighted")
    expect(newSpans.contains(where: { $0.isChanged && $0.text == "8766" }), "new port highlighted")
    expect(oldSpans.contains(where: { $0.isChanged && $0.text == "192.0.2.1" }), "old ip highlighted")
    expect(newSpans.contains(where: { $0.isChanged && $0.text == "192.0.2.20" }), "new ip highlighted")

    let (cjkOld, cjkNew) = DiffEngine.inlineDiff(oldLine: "生产端口 8765（旧）", newLine: "生产端口 8766（新）")
    expect(cjkOld.first?.isChanged == false && cjkOld.first?.text.contains("生产端口") == true, "CJK prefix unchanged")
    expect(cjkNew.contains(where: { $0.isChanged && $0.text.contains("8766") }), "CJK changed port highlighted")

    let splitRows = DiffEngine.sideBySideRows(from: lines)
    expect(splitRows.count == 4, "pairs removed+added into 1 split row")
    expect(splitRows[1].left?.text == "port: 8765" && splitRows[1].right?.text == "port: 8766", "split row pairs modified line")
    expect(splitRows[1].leftSpans.contains(where: { $0.isChanged && $0.text == "8765" }), "split row attaches left inline spans")
    expect(splitRows[1].rightSpans.contains(where: { $0.isChanged && $0.text == "8766" }), "split row attaches right inline spans")
    expect(splitRows[3].left == nil && splitRows[3].right?.text == "d", "trailing added line has nil left")

    print("PASS: testWordLevelInlineDiffAndLineNumbers")
}

func testMermaidParser() throws {
    let flowchartSrc = """
    flowchart TD
        subgraph Edge["Local Edge"]
            A["AI Client"]
            B("MCP Gateway")
        end
        C{"Truth Guard"}
        A -->|kb_search| B
        B --> C
    """
    guard let parsedFlow = MermaidParser.parse(flowchartSrc),
          case let .flowchart(flow) = parsedFlow else {
        expect(false, "parses flowchart")
        return
    }
    expect(flow.direction == .topDown, "parses TD direction")
    expect(flow.subgraphs.count == 1 && flow.subgraphs[0].title == "Local Edge", "parses subgraph")
    expect(flow.nodes.count == 3, "parses 3 nodes")
    expect(flow.nodes.first(where: { $0.id == "A" })?.label == "AI Client", "parses A label")
    expect(flow.nodes.first(where: { $0.id == "C" })?.shape == .diamond, "parses C diamond shape")
    expect(flow.edges.count == 2, "parses 2 edges")
    expect(flow.edges[0].label == "kb_search", "parses edge label")

    let seqSrc = """
    sequenceDiagram
        participant C as Client
        participant S as xBrain Server
        C->>S: kb_search(query)
        S-->>C: truths + L0 + docs
    """
    guard let parsedSeq = MermaidParser.parse(seqSrc),
          case let .sequence(seq) = parsedSeq else {
        expect(false, "parses sequenceDiagram")
        return
    }
    expect(seq.participants.count == 2, "parses 2 participants")
    expect(seq.participants[1].label == "xBrain Server", "parses participant alias")
    expect(seq.messages.count == 2, "parses 2 messages")
    expect(seq.messages[0].dashed == false && seq.messages[1].dashed == true, "parses solid vs dashed arrows")

    expect(MermaidParser.parse("not a mermaid diagram") == nil, "returns nil for unsupported text")
    print("PASS: testMermaidParser")
}

func testDocumentDetailLosslessDecoding() throws {
    let json = """
    {
      "document": {
        "id": "doc-1",
        "source_path": "docs/superpowers/specs/arch.md",
        "title": "Architecture",
        "doc_kind": "spec",
        "tags": ["xbrain"],
        "visibility": "private",
        "chunk_count": 2,
        "updated_at": "2026-12-02T00:00:00Z"
      },
      "content": "# Full Markdown\\n\\nBody",
      "content_source": "db",
      "chunks": [
        {"chunk_index": 0, "heading_path": "Architecture", "content": "Body"}
      ]
    }
    """.data(using: .utf8)!
    let detail = try JSONDecoder().decode(DocumentDetailResponse.self, from: json)
    expect(detail.content == "# Full Markdown\n\nBody", "decodes top-level lossless content")
    expect(detail.contentSource == "db", "decodes content_source")
    expect(detail.document.docKind == "spec", "decodes doc_kind")
    print("PASS: testDocumentDetailLosslessDecoding")
}

func testLocalizationCompleteness() throws {
    let keys = L10n.allKeys
    expect(keys.count >= 120, "L10n has >= 120 keys (got \(keys.count))")
    for key in keys {
        guard let pair = L10n.entry(for: key) else {
            expect(false, "missing entry for \(key)")
            continue
        }
        expect(!pair.zh.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, "zh non-empty for \(key)")
        expect(!pair.en.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, "en non-empty for \(key)")
    }
    for requiredKey in [
        "policy.truth_guard",
        "policy.workspace_defaults",
        "visibility.private",
        "visibility.family",
        "menu.view",
        "diff.mode.unified",
        "diff.mode.split",
        "quickbar.mode.context",
        "quickbar.context_placeholder",
        "quickbar.context_saved",
        "quickbar.footer.copy",
        "quickbar.footer.open_console",
        "quickbar.footer.preview",
        "quickbar.source.truth",
        "quickbar.source.short_term",
        "quickbar.source.memory",
        "quickbar.source.document",
        "stm.copy_handoff",
        "nav.inbox",
        "nav.working_context",
        "inbox.zero_title",
        "inbox.mode.diff",
        "inbox.mode.preview",
        "inbox.mode.edit",
        "stm.extend_72h",
        "stm.close_promote",
        "stm.run_gc",
        "truths.inspector.title",
        "docs.toc.title",
        "memories.timeline.today",
        "memories.timeline.yesterday",
        "memories.timeline.this_week",
        "memories.timeline.earlier",
        "cmdk.placeholder",
    ] {
        expect(L10n.t(requiredKey, lang: .zhHans) != requiredKey, "zh has \(requiredKey)")
        expect(L10n.t(requiredKey, lang: .en) != requiredKey, "en has \(requiredKey)")
    }
    print("PASS: testLocalizationCompleteness")
}

func testMarkdownTOCExtraction() {
    let md = """
    # Architecture Overview

    Intro paragraph.

    ## Core Subsystems

    ```bash
    # This is a bash comment, not a heading
    ## Also not a heading
    ```

    ### Four Channels

    #### Deep Subheading Ignored

    ## Evolution Roadmap
    """
    let toc = MarkdownParser.extractTOC(md)
    expect(toc.count == 4, "extracts 4 H1-H3 headings (got \(toc.count))")
    expect(toc[0].level == 1 && toc[0].title == "Architecture Overview" && toc[0].blockIndex == 0, "H1 blockIndex 0")
    expect(toc[1].level == 2 && toc[1].title == "Core Subsystems" && toc[1].blockIndex == 2, "H2 blockIndex 2")
    expect(toc[2].level == 3 && toc[2].title == "Four Channels" && toc[2].blockIndex == 4, "H3 blockIndex 4")
    expect(toc[3].level == 2 && toc[3].title == "Evolution Roadmap" && toc[3].blockIndex == 6, "H2 blockIndex 6")

    expect(
        MarkdownTOCTracker.resolveActiveBlockIndex(tocItems: toc, visibleOffsets: [0: -300, 2: 40, 4: 260], currentActive: 0) == 2,
        "picks last heading that passed threshold"
    )
    expect(
        MarkdownTOCTracker.resolveActiveBlockIndex(tocItems: toc, visibleOffsets: [6: 220], currentActive: 2) == 4,
        "infers preceding heading when earlier headings are recycled by LazyVStack"
    )
    expect(
        MarkdownTOCTracker.resolveActiveBlockIndex(tocItems: toc, visibleOffsets: [:], currentActive: 4) == 4,
        "preserves currentActive when no headings are currently materialized"
    )
    expect(
        MarkdownTOCTracker.resolveActiveBlockIndex(tocItems: toc, visibleOffsets: [0: 180], currentActive: nil) == 0,
        "picks first heading when first heading itself is below threshold"
    )
    print("PASS: testMarkdownTOCExtraction")
}

func testMemoryTimelineGroupingAndTags() {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = TimeZone(secondsFromGMT: 8 * 3600)!
    let now = ISO8601DateFormatter().date(from: "2026-12-02T10:00:00+08:00")!

    let mToday = MemoryEntry(id: "m1", content: "Today insight", tags: ["xbrain", "macos"], source: "MacBook:antigravity:sess-1", createdAt: "2026-12-02T01:30:00Z")
    let mYesterday = MemoryEntry(id: "m2", content: "Yesterday note", tags: ["xbrain"], source: "MacBook:claude:sess-2", createdAt: "2026-12-01T10:00:00Z")
    let mWeek = MemoryEntry(id: "m3", content: "Monday note", tags: ["backend"], source: "quickbar", createdAt: "2026-11-30T08:00:00Z")
    let mEarlier = MemoryEntry(id: "m4", content: "Old note", tags: ["ops"], source: "console", createdAt: "2026-11-10T08:00:00Z")

    let sections = MemoryTimelineGrouper.group([mToday, mYesterday, mWeek, mEarlier], now: now, calendar: cal)
    expect(sections.map(\.bucket) == [.today, .yesterday, .thisWeek, .earlier], "buckets memories into 4 timeline sections")
    expect(sections[0].items.map(\.id) == ["m1"], "today has m1")

    let topTags = MemoryTimelineGrouper.topTags(from: [mToday, mYesterday, mWeek, mEarlier], limit: 3)
    expect(topTags.first == "xbrain", "top tag is xbrain")

    let badge = SourceAgentBadgeInfo.resolve("MacBook:antigravity:sess-1")
    expect(badge.label == "Antigravity", "parses antigravity agent label")
    print("PASS: testMemoryTimelineGroupingAndTags")
}

func testShortTermHandoffAndLifecycleAPI() async throws {
    let now = ISO8601DateFormatter().date(from: "2026-12-02T10:00:00Z")!
    let item = ShortTermMemoryItem(
        scopeKey: "project.xbrain.stagec",
        title: "Stage C Console Overhaul",
        summary: "Building Inbox and L0 views",
        anchors: ["ConsoleRootView.swift", "InboxReviewsView.swift"],
        nextActions: ["Verify build_app.sh"],
        tags: ["xbrain", "macos"],
        ttlHours: 72,
        expiresAt: "2026-12-03T10:00:00Z"
    )
    let prompt = ShortTermFormatter.buildHandoffPrompt(item)
    expect(prompt.contains("project.xbrain.stagec") && prompt.contains("ConsoleRootView.swift") && prompt.contains("Verify build_app.sh"), "handoff prompt includes scope, anchors, and next actions")

    let ttl = ShortTermFormatter.remainingTTL(expiresAt: item.expiresAt, ttlHours: item.ttlHours, now: now)
    expect(ttl.hoursLeft == 24 && !ttl.isExpired && ttl.fractionRemaining > 0.3 && ttl.fractionRemaining < 0.35, "calculates 24h remaining TTL")

    let config = URLSessionConfiguration.ephemeral
    config.protocolClasses = [MockURLProtocol.self]
    let session = URLSession(configuration: config)
    let client = XBrainAPIClient(baseURLString: "http://127.0.0.1:18765", adminToken: "", session: session)

    MockURLProtocol.handler = { req in
        if req.url?.path == "/api/v1/admin/short-term/project.xbrain.stagec/close" {
            let json = """
            {
              "item": {"id": "s1", "scope_key": "project.xbrain.stagec", "title": "Stage C", "summary": "Done", "status": "promoted", "ttl_hours": 72},
              "promoted": true
            }
            """.data(using: .utf8)!
            return (200, json)
        }
        if req.url?.path == "/api/v1/admin/short-term/project.xbrain.stagec/extend" {
            let json = """
            {
              "short_term_memory": {"id": "s1", "scope_key": "project.xbrain.stagec", "title": "Stage C", "summary": "Extended", "status": "active", "ttl_hours": 144}
            }
            """.data(using: .utf8)!
            return (200, json)
        }
        if req.url?.path == "/api/v1/admin/short-term/project.xbrain.stagec" && req.httpMethod == "DELETE" {
            return (200, "{\"status\":\"deleted\"}".data(using: .utf8)!)
        }
        if req.url?.path == "/api/v1/admin/short-term/gc" {
            return (200, "{\"expired_count\":1,\"deleted_count\":0,\"settled_count\":1}".data(using: .utf8)!)
        }
        return (404, Data())
    }

    let closed = try await client.closeShortTermMemory(scopeKey: "project.xbrain.stagec", promoteToMemory: true)
    expect(closed.promoted && closed.item.status == "promoted", "closeShortTermMemory decodes promoted response")
    let extended = try await client.extendShortTermMemory(scopeKey: "project.xbrain.stagec", ttlHours: 144)
    expect(extended.ttlHours == 144, "extendShortTermMemory decodes updated ttl_hours")
    try await client.deleteShortTermMemory(scopeKey: "project.xbrain.stagec")
    let gc = try await client.runShortTermGC()
    expect(gc.expiredCount == 1 && gc.settledCount == 1, "runShortTermGC decodes counts")
    print("PASS: testShortTermHandoffAndLifecycleAPI")
}

func testQuickBarV2ParserAndCycling() {
    expect(QuickBarMode.search.next == .quickNote, "search cycles to quickNote")
    expect(QuickBarMode.quickNote.next == .workingContext, "quickNote cycles to workingContext")
    expect(QuickBarMode.workingContext.next == .backlog, "workingContext cycles to backlog")
    expect(QuickBarMode.backlog.next == .search, "backlog cycles to search")

    let note = QuickInputParser.parse("+ Capture insight #Architecture #xBrain")
    expect(note == .quickNote(content: "Capture insight", tags: ["architecture", "xbrain"]), "parses + quick note")

    let ctx = QuickInputParser.parse("! Finish QuickBar keyboard loop #project.xbrain.ui #macos")
    expect(
        ctx == .workingContext(
            content: "Finish QuickBar keyboard loop",
            scopeKey: "project.xbrain.ui",
            tags: ["project", "xbrain", "ui", "macos"]
        ),
        "parses ! working context with scopeKey and tags"
    )

    let ctxSingle = QuickInputParser.parse("! Ship feature #xbrain #ui")
    expect(
        ctxSingle == .workingContext(
            content: "Ship feature",
            scopeKey: "xbrain",
            tags: ["xbrain", "ui"]
        ),
        "parses ! working context with single-tag scopeKey fallback"
    )

    let ctxDefault = QuickInputParser.parse("! Quick note without scope")
    expect(
        ctxDefault == .workingContext(
            content: "Quick note without scope",
            scopeKey: "quick.capture",
            tags: []
        ),
        "parses ! working context with default scopeKey"
    )

    let forcedCtx = QuickInputParser.parse("Verify QuickBar layout #project.xbrain.ui", mode: .workingContext)
    expect(
        forcedCtx == .workingContext(
            content: "Verify QuickBar layout",
            scopeKey: "project.xbrain.ui",
            tags: ["project", "xbrain", "ui"]
        ),
        "forced workingContext mode parses without ! prefix"
    )

    expect(QuickInputParser.stripModePrefix("! hello") == "hello", "strips ! prefix")
    expect(QuickInputParser.stripModePrefix("+ hello") == "hello", "strips + prefix")
    print("PASS: testQuickBarV2ParserAndCycling")
}

func testQuickBarFourSourceBuilderAndHighlighter() throws {
    let json = """
    {
      "truths": [
        {"id": "t1", "key": "project.xbrain.ops", "title": "Ops Truth", "content": "Port 8765", "tags": ["ops"], "visibility": "private", "version": 1, "source": "console", "updated_at": ""}
      ],
      "short_term_memories": [
        {
          "id": "s1",
          "scope_key": "project.xbrain.stageb",
          "title": "Stage B Progress",
          "summary": "Building QuickBar 2.0",
          "anchors": ["QuickBarPanel.swift"],
          "next_actions": ["Run tests"],
          "tags": ["xbrain"],
          "visibility": "private",
          "status": "active",
          "ttl_hours": 72
        }
      ],
      "results": [
        {"id": "m1", "kind": "memory", "content": "Use nonactivatingPanel for QuickBar"},
        {"id": "d1", "kind": "doc_chunk", "content": "[Roadmap > Phase 3]\\nQuickBar 2.0 details", "title": "Roadmap", "heading_path": "Roadmap > Phase 3", "source_path": "docs/roadmap.md"}
      ],
      "pending_review_count": 0
    }
    """.data(using: .utf8)!
    let decoded = try JSONDecoder().decode(SearchResponsePayload.self, from: json)
    expect(decoded.shortTermMemories.count == 1, "decodes short_term_memories")

    let items = QuickBarResultBuilder.build(from: decoded)
    expect(items.count == 4, "builds 4 stratified items")
    expect(items.map(\.source) == [.truth, .shortTerm, .memory, .document], "stratified order: truth -> shortTerm -> memory -> document")
    expect(items[1].markdownBody.contains("Building QuickBar 2.0") && items[1].markdownBody.contains("QuickBarPanel.swift"), "L0 markdown includes summary and anchors")

    let segs = QuickBarHighlighter.segments(in: "Use QuickBar 2.0 for quickbar search", query: "quickbar search")
    expect(segs.map(\.text).joined() == "Use QuickBar 2.0 for quickbar search", "highlighter preserves full text")
    expect(segs.filter(\.isMatch).map(\.text) == ["QuickBar", "quickbar", "search"], "highlighter marks case-insensitive matches")
    print("PASS: testQuickBarFourSourceBuilderAndHighlighter")
}

func testQuickBarLayoutAndKeyRouter() {
    let idleH = QuickBarLayoutMetrics.desiredHeight(mode: .search, query: "", resultCount: 0, hasExpandedPreview: false, hasBanner: false)
    expect(idleH == 58, "idle search bar height is 58pt")

    let expandedH = QuickBarLayoutMetrics.desiredHeight(mode: .search, query: "xbrain", resultCount: 4, hasExpandedPreview: false, hasBanner: false)
    expect(expandedH > 58 && expandedH <= 460, "expanded search height within bounds")

    let scopedEmptyH = QuickBarLayoutMetrics.desiredHeight(mode: .search, query: "", resultCount: 0, hasExpandedPreview: false, hasBanner: false, hasActiveScope: true)
    expect(scopedEmptyH > QuickBarLayoutMetrics.idleBarHeight + 100, "active scope expands panel height even when query is empty")

    let cappedH = QuickBarLayoutMetrics.desiredHeight(mode: .search, query: "xbrain", resultCount: 20, hasExpandedPreview: true, hasBanner: true)
    expect(cappedH == 460, "caps panel height at 460pt")

    let frame1 = CGRect(x: 200, y: 700, width: 640, height: 58)
    let frame2 = QuickBarLayoutMetrics.topAnchoredFrame(currentFrame: frame1, anchorTopY: 758, targetHeight: 360)
    expect(frame2.maxY == 758 && frame2.height == 360 && frame2.origin.y == 398, "top-anchored frame preserves maxY")

    // KeyRouter tests
    expect(
        QuickBarKeyRouter.route(keyCode: 48, characters: "\t", hasCommand: false, hasControl: false, isComposingIME: false, mode: .search, isNavigatingResults: false, cursorAtEnd: true, hasSelection: false) == .cycleMode,
        "Tab cycles mode"
    )
    expect(
        QuickBarKeyRouter.route(keyCode: 49, characters: " ", hasCommand: false, hasControl: false, isComposingIME: false, mode: .search, isNavigatingResults: false, cursorAtEnd: true, hasSelection: true) == .none,
        "Space while typing query does NOT toggle preview"
    )
    expect(
        QuickBarKeyRouter.route(keyCode: 49, characters: " ", hasCommand: false, hasControl: false, isComposingIME: false, mode: .search, isNavigatingResults: true, cursorAtEnd: true, hasSelection: true) == .togglePreview,
        "Space while navigating results toggles preview"
    )
    expect(
        QuickBarKeyRouter.route(keyCode: 124, characters: nil, hasCommand: false, hasControl: false, isComposingIME: false, mode: .search, isNavigatingResults: false, cursorAtEnd: false, hasSelection: true) == .none,
        "Right arrow mid-query does NOT toggle preview"
    )
    expect(
        QuickBarKeyRouter.route(keyCode: 124, characters: nil, hasCommand: false, hasControl: false, isComposingIME: false, mode: .search, isNavigatingResults: false, cursorAtEnd: true, hasSelection: true) == .togglePreview,
        "Right arrow at end of query toggles preview"
    )
    expect(
        QuickBarKeyRouter.route(keyCode: 36, characters: "\r", hasCommand: true, hasControl: false, isComposingIME: false, mode: .search, isNavigatingResults: true, cursorAtEnd: true, hasSelection: true) == .openInConsole,
        "Cmd+Return opens in Console"
    )
    expect(
        QuickBarKeyRouter.route(keyCode: 125, characters: nil, hasCommand: false, hasControl: false, isComposingIME: true, mode: .search, isNavigatingResults: false, cursorAtEnd: true, hasSelection: true) == .none,
        "IME composition suppresses arrow interception"
    )
    print("PASS: testQuickBarLayoutAndKeyRouter")
}

func testShortTermAPIClient() async throws {
    let config = URLSessionConfiguration.ephemeral
    config.protocolClasses = [MockURLProtocol.self]
    let session = URLSession(configuration: config)
    let client = XBrainAPIClient(baseURLString: "http://127.0.0.1:18765", adminToken: "", session: session)

    MockURLProtocol.handler = { req in
        if req.url?.path == "/api/v1/admin/short-term" && req.httpMethod == "GET" {
            let json = """
            {
              "short_term_memories": [
                {
                  "id": "st-1",
                  "scope_key": "project.xbrain.ui",
                  "title": "QuickBar 2.0",
                  "summary": "In progress",
                  "anchors": ["QuickBarPanel.swift"],
                  "next_actions": ["Ship"],
                  "tags": ["xbrain"],
                  "visibility": "private",
                  "status": "active",
                  "ttl_hours": 72
                }
              ]
            }
            """.data(using: .utf8)!
            return (200, json)
        }
        if req.url?.path == "/api/v1/admin/short-term/project.xbrain.ui" && req.httpMethod == "PUT" {
            let json = """
            {
              "short_term_memory": {
                "id": "st-1",
                "scope_key": "project.xbrain.ui",
                "title": "QuickBar 2.0",
                "summary": "Updated summary",
                "anchors": [],
                "next_actions": [],
                "tags": ["xbrain"],
                "visibility": "private",
                "status": "active",
                "ttl_hours": 72
              }
            }
            """.data(using: .utf8)!
            return (200, json)
        }
        return (404, Data())
    }

    let list = try await client.listShortTermMemories(scopeKey: "project.xbrain.ui", status: "active", includeInactive: false)
    expect(list.count == 1 && list[0].scopeKey == "project.xbrain.ui", "lists short-term memories")
    let updated = try await client.upsertShortTermMemory(
        scopeKey: "project.xbrain.ui",
        payload: ShortTermUpsertPayload(title: "QuickBar 2.0", summary: "Updated summary", tags: ["xbrain"])
    )
    expect(updated.summary == "Updated summary", "upserts short-term memory")
    print("PASS: testShortTermAPIClient")
}

func testClientConfigManagerDetectionDiffAndBackup() throws {
    let fm = FileManager.default
    let tmpHome = fm.temporaryDirectory.appendingPathComponent("xbrain-cfg-test-\(UUID().uuidString)")
    try fm.createDirectory(at: tmpHome, withIntermediateDirectories: true)
    defer { try? fm.removeItem(at: tmpHome) }

    // Pre-populate Antigravity MCP config with legacy homebrain key (must count as configured)
    let agyDir = tmpHome.appendingPathComponent(".gemini/antigravity")
    try fm.createDirectory(at: agyDir, withIntermediateDirectories: true)
    let agyMCP = """
    {
      "mcpServers": {
        "homebrain": {
          "serverUrl": "http://127.0.0.1:18765/mcp"
        }
      }
    }
    """
    try agyMCP.write(to: agyDir.appendingPathComponent("mcp_config.json"), atomically: true, encoding: .utf8)
    let agyRules = tmpHome.appendingPathComponent(".gemini/GEMINI.md")
    try "<!-- HOMEBRAIN:START -->\nold rules\n<!-- HOMEBRAIN:END -->\n\n# User Notes\nKeep me.\n"
        .write(to: agyRules, atomically: true, encoding: .utf8)

    let repoRules = try String(contentsOf: repoRoot().appendingPathComponent("scripts/xbrain_rules_block.md"), encoding: .utf8)
    let mgr = ClientConfigManager(
        homeDirectory: tmpHome,
        serverURL: "http://127.0.0.1:18765",
        scannerScriptPath: "/usr/local/bin/xbrain-scan-sessions.py",
        rulesBlock: repoRules
    )

    let kimiDir = tmpHome.appendingPathComponent(".kimi-code")
    try fm.createDirectory(at: kimiDir, withIntermediateDirectories: true)
    try #"{"mcpServers":{"other":{"command":"node","args":["server.js"]}}}"#
        .write(to: kimiDir.appendingPathComponent("mcp.json"), atomically: true, encoding: .utf8)
    try "# My Kimi Notes\nKeep me too.\n"
        .write(to: kimiDir.appendingPathComponent("AGENTS.md"), atomically: true, encoding: .utf8)

    let before = mgr.inspectAll()
    expect(before.count == 6, "inspects all 6 integration targets")
    let claudeBefore = before.first { $0.kind == .claudeCode }
    expect(claudeBefore?.status == .notConfigured, "claude is notConfigured initially")
    let agyBefore = before.first { $0.kind == .antigravity }
    expect(agyBefore?.status == .needsRepair, "antigravity with legacy HOMEBRAIN block needsRepair")
    let kimiBefore = before.first { $0.kind == .kimi }
    expect(kimiBefore?.status == .needsRepair, "kimi with partial config needsRepair")

    // Preview diff without modifying disk
    let claudeDiff = mgr.previewChanges(for: .claudeCode)
    expect(claudeDiff.count == 2, "claude preview has 2 files (.claude.json + CLAUDE.md)")
    expect(!fm.fileExists(atPath: tmpHome.appendingPathComponent(".claude.json").path), "preview must not touch disk")

    // Apply all targets
    for kind in IntegrationTargetKind.allCases {
        try mgr.applyChanges(for: kind)
    }

    // Verify backup created for pre-existing GEMINI.md and unrelated user notes preserved
    expect(fm.fileExists(atPath: tmpHome.appendingPathComponent(".gemini/GEMINI.md.bak").path), "creates .bak before overwriting GEMINI.md")
    let updatedGemini = try String(contentsOf: agyRules, encoding: .utf8)
    expect(updatedGemini.contains("<!-- XBRAIN:START -->") && updatedGemini.contains("# User Notes\nKeep me."), "upgrades block and preserves user notes")
    expect(updatedGemini.contains("channels=[") && updatedGemini.contains("Admission (what never enters xBrain)"), "written block is the repo v3 contract, not a stale copy")
    expect(!updatedGemini.contains("<!-- HOMEBRAIN:START -->"), "removes legacy HOMEBRAIN block")

    // Kimi writes ~/.kimi-code/mcp.json (HTTP url without type) and merges AGENTS.md with backups
    expect(fm.fileExists(atPath: tmpHome.appendingPathComponent(".kimi-code/mcp.json.bak").path), "creates .bak for existing Kimi mcp.json")
    expect(fm.fileExists(atPath: tmpHome.appendingPathComponent(".kimi-code/AGENTS.md.bak").path), "creates .bak for existing Kimi AGENTS.md")
    let kimiMCPText = try String(contentsOf: kimiDir.appendingPathComponent("mcp.json"), encoding: .utf8)
    let kimiMCP = try JSONSerialization.jsonObject(with: Data(kimiMCPText.utf8)) as? [String: Any]
    let kimiServers = kimiMCP?["mcpServers"] as? [String: Any]
    let kimiEntry = kimiServers?["xbrain"] as? [String: Any]
    expect(kimiEntry?["url"] as? String == "http://127.0.0.1:18765/mcp", "kimi mcp.json entry uses HTTP url field")
    expect(kimiEntry?["type"] == nil, "kimi mcp.json HTTP entry omits type field")
    expect((kimiServers?["other"] as? [String: Any])?["command"] as? String == "node", "kimi mcp.json preserves unrelated servers")
    let updatedKimiAgents = try String(contentsOf: kimiDir.appendingPathComponent("AGENTS.md"), encoding: .utf8)
    expect(updatedKimiAgents.contains("<!-- XBRAIN:START -->") && updatedKimiAgents.contains("# My Kimi Notes\nKeep me too."), "kimi AGENTS.md gets rules block and preserves user notes")
    expect(SourceAgentBadgeInfo.resolveDisplay("kimi")?.label == "Kimi CLI", "kimi source renders a badge in timeline")

    let after = mgr.inspectAll()
    expect(after.allSatisfy { $0.status == .configured }, "all 6 targets report .configured after apply")
    print("PASS: testClientConfigManagerDetectionDiffAndBackup")
}

func testTruthGuardPresets() {
    var tg = TruthGuardConfigModel(enabled: true, vecThreshold: 0.40, trgmThreshold: 0.10, maxCandidates: 3)
    expect(TruthGuardPreset.detect(from: tg) == .strict, "detects strict preset")

    TruthGuardPreset.balanced.apply(to: &tg)
    expect(TruthGuardPreset.detect(from: tg) == .balanced && tg.vecThreshold == 0.50 && tg.trgmThreshold == 0.15, "applies balanced preset")

    TruthGuardPreset.relaxed.apply(to: &tg)
    expect(TruthGuardPreset.detect(from: tg) == .relaxed && tg.vecThreshold == 0.65 && tg.trgmThreshold == 0.25, "applies relaxed preset")

    tg.vecThreshold = 0.33
    expect(TruthGuardPreset.detect(from: tg) == .custom, "detects custom preset when tweaked")
    print("PASS: testTruthGuardPresets")
}

func testUpdateCheckerAndSemanticVersion() async throws {
    let v110 = SemanticVersion("1.1.0")
    let v120 = SemanticVersion("v1.2.0")
    let v121 = SemanticVersion("1.2.1")
    expect(v110 != nil && v120 != nil && v121 != nil, "parses semantic versions")
    expect(v110! < v120! && v120! < v121!, "compares semantic versions accurately")

    let config = URLSessionConfiguration.ephemeral
    config.protocolClasses = [MockURLProtocol.self]
    let session = URLSession(configuration: config)
    let checker = UpdateChecker(session: session)

    MockURLProtocol.handler = { _ in
        let body = """
        {"tag_name": "v1.3.0", "html_url": "https://github.com/example/xbrain/releases/tag/v1.3.0"}
        """.data(using: .utf8)!
        return (200, body)
    }
    let avail = await checker.check(currentVersion: "1.2.0")
    if case .updateAvailable(let latest, _) = avail {
        expect(latest == "1.3.0", "detects newer 1.3.0 release")
    } else {
        expect(false, "expected updateAvailable")
    }

    MockURLProtocol.handler = { _ in (404, Data()) }
    let none = await checker.check(currentVersion: "1.2.0")
    if case .unavailable = none {
        expect(true, "handles 404 gracefully as unavailable")
    } else {
        expect(false, "expected unavailable on 404")
    }
    print("PASS: testUpdateCheckerAndSemanticVersion")
}

func testAdaptivePollingPolicyAndOrchestratorDecoding() throws {
    expect(PollingPolicy.intervalSeconds(hasVisibleRegularWindow: true, isSystemSleeping: false) == 60, "60s polling when console/settings visible")
    expect(PollingPolicy.intervalSeconds(hasVisibleRegularWindow: false, isSystemSleeping: false) == 180, "180s polling in accessory idle")
    expect(PollingPolicy.intervalSeconds(hasVisibleRegularWindow: true, isSystemSleeping: true) == nil, "pauses polling during system sleep")

    let json = """
    {
      "days": 7,
      "summary": [],
      "recent_failures": [],
      "active_providers": [],
      "active_routes": {},
      "model_statuses": {},
      "orchestrator": {
        "daily_date": "2026-12-02",
        "daily_calls": 14,
        "daily_max_calls": 120,
        "quota_skipped_calls": 0,
        "window_calls": 32,
        "ok_calls": 31,
        "error_calls": 1,
        "prompt_tokens": 12000,
        "completion_tokens": 2400,
        "total_cost_usd": 0.045,
        "channel_hits": {
          "memories": 18,
          "truth_candidates": 3,
          "short_term_updates": 7,
          "ingested_docs": 4,
          "skipped_triage": 5
        }
      }
    }
    """.data(using: .utf8)!
    let decoded = try JSONDecoder().decode(LedgerResponse.self, from: json)
    expect(decoded.orchestrator?.dailyCalls == 14 && decoded.orchestrator?.dailyMaxCalls == 120, "decodes orchestrator quota metrics")
    expect(decoded.orchestrator?.channelHits["short_term_updates"] == 7, "decodes orchestrator channel hits")
    print("PASS: testAdaptivePollingPolicyAndOrchestratorDecoding")
}

// MARK: - Batch B: rules block single source, scanner legacy naming, memories total, review_kind, 422 hint

private func repoRoot() -> URL {
    URL(fileURLWithPath: #filePath)  // apps/macos/Sources/XBrainKitTestsRunner/main.swift -> repo root (5 levels up)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent()
}

func testRulesBlockSingleSourceAndScannerLegacyNaming() throws {
    let tmpHome = FileManager.default.temporaryDirectory.appendingPathComponent("xb-batch-b-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: tmpHome, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmpHome) }
    let fm = FileManager.default
    let givenBlock = "<!-- XBRAIN:START -->\n## xBrain Knowledge Base Routing Rules\n\n- pass `channels=[\"truth\"]`\n- **Admission (what never enters xBrain)**: no single-host config\n<!-- XBRAIN:END -->"

    // CLAUDE.md carries a stale block; the manager must write exactly the block it was handed — it has no copy of its own
    let claudeMD = tmpHome.appendingPathComponent(".claude/CLAUDE.md")
    try fm.createDirectory(at: claudeMD.deletingLastPathComponent(), withIntermediateDirectories: true)
    try "<!-- XBRAIN:START -->\nstale v2\n<!-- XBRAIN:END -->\n\n# Notes\nkeep\n".write(to: claudeMD, atomically: true, encoding: .utf8)
    let mgr = ClientConfigManager(homeDirectory: tmpHome, serverURL: "http://127.0.0.1:18765", scannerScriptPath: "/nonexistent/xbrain-scan-sessions.py", rulesBlock: givenBlock)
    try mgr.applyChanges(for: .claudeCode)
    let written = try String(contentsOf: claudeMD, encoding: .utf8)
    expect(written.contains(givenBlock) && !written.contains("stale v2") && written.contains("# Notes\nkeep"), "apply writes exactly the injected rules block and keeps user notes")
    expect(mgr.inspect(.claudeCode).status == .configured, "claude reports configured after apply")

    // Scanner installed by bootstrap_client.sh under the legacy names must read as connected, never as "未接入",
    // and applying must not install a second launchd job next to it.
    let legacyPlist = tmpHome.appendingPathComponent("Library/LaunchAgents/com.homebrain.session-scan.plist")
    let legacyEnv = tmpHome.appendingPathComponent(".config/homebrain/client.env")
    let legacyScript = tmpHome.appendingPathComponent(".local/bin/homebrain-scan-sessions.py")
    for f in [legacyPlist, legacyScript] {
        try fm.createDirectory(at: f.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "x".write(to: f, atomically: true, encoding: .utf8)
    }
    try fm.createDirectory(at: legacyEnv.deletingLastPathComponent(), withIntermediateDirectories: true)
    try "HOMEBRAIN_HOST_ID=mac\nHOMEBRAIN_URL=http://127.0.0.1:1\n".write(to: legacyEnv, atomically: true, encoding: .utf8)
    expect(mgr.inspect(.sessionScanner).status == .needsRepair, "legacy scanner with stale URL is needsRepair (not notConfigured)")
    expect(mgr.previewChanges(for: .sessionScanner).map(\.path) == [legacyEnv.path], "legacy scanner previews only its env file — no new-name plist")
    try mgr.applyChanges(for: .sessionScanner)
    let envAfter = try String(contentsOf: legacyEnv, encoding: .utf8)
    expect(envAfter.contains("HOMEBRAIN_HOST_ID=") && envAfter.contains("HOMEBRAIN_URL=http://127.0.0.1:18765"), "legacy env updated in place")
    expect(!fm.fileExists(atPath: tmpHome.appendingPathComponent("Library/LaunchAgents/dev.xbrain.scan-sessions.plist").path), "no second launchd plist alongside the legacy one")
    expect(!fm.fileExists(atPath: "/nonexistent/xbrain-scan-sessions.py"), "no new-name scanner script copied in legacy mode")
    let scanAfter = mgr.inspect(.sessionScanner)
    expect(scanAfter.status == .configured && scanAfter.detail.lowercased().contains("legacy"), "legacy scanner reports configured with a legacy-naming detail")
    print("PASS: testRulesBlockSingleSourceAndScannerLegacyNaming")
}

func testRulesBlockSourcePreference() throws {
    let goodA = "<!-- XBRAIN:START -->\nA\n<!-- XBRAIN:END -->"
    let goodB = "<!-- XBRAIN:START -->\nB\n<!-- XBRAIN:END -->"
    let server = RulesBlockResponse(content: goodA, sha256: XBrainChecksum.sha256Hex(goodA))
    expect(RulesBlockSource.choose(server: server, bundled: goodB) == goodA, "a verified server block wins over the bundle")
    expect(RulesBlockSource.choose(server: nil, bundled: goodB) == goodB, "falls back to the bundle when the server is unreachable")
    let tampered = RulesBlockResponse(content: goodA, sha256: String(repeating: "0", count: 64))
    expect(RulesBlockSource.choose(server: tampered, bundled: goodB) == goodB, "a server block whose sha256 does not match is rejected")
    expect(RulesBlockSource.choose(server: nil, bundled: "no anchors here") == nil, "no usable block anywhere -> nil, never an empty write")

    let repoBlock = try String(contentsOf: repoRoot().appendingPathComponent("scripts/xbrain_rules_block.md"), encoding: .utf8)
    expect(repoBlock.contains("channels=[") && repoBlock.contains("Admission (what never enters xBrain)"), "repo rules block is the v3 contract")
    let live = RulesBlockResponse(content: repoBlock, sha256: XBrainChecksum.sha256Hex(repoBlock))
    expect(RulesBlockSource.choose(server: live, bundled: goodB) == repoBlock, "the repo block served with its sha256 is accepted")
    print("PASS: testRulesBlockSourcePreference")
}

func testGovernanceTabHidesPolicy() {
    expect(GovernanceTab.visibleCases == [.cost, .diagnostics], "policy sub-page is hidden from the governance picker")
    expect(GovernanceTab.visible(.policy) == .cost && GovernanceTab.visible(.cost) == .cost, "a stored .policy selection lands on .cost")
    expect(GovernanceTab.allCases.contains(.policy), "the policy tab code stays (re-enable by adding it back to visibleCases)")
    print("PASS: testGovernanceTabHidesPolicy")
}

func testMemoriesTotalReviewKindRulesBlockAndErrorHint() async throws {
    let config = URLSessionConfiguration.ephemeral
    config.protocolClasses = [MockURLProtocol.self]
    let session = URLSession(configuration: config)
    let client = XBrainAPIClient(baseURLString: "http://127.0.0.1:18765", adminToken: "", session: session)
    let repoBlock = try String(contentsOf: repoRoot().appendingPathComponent("scripts/xbrain_rules_block.md"), encoding: .utf8)
    var seenOffset = ""
    MockURLProtocol.handler = { req in
        let path = req.url?.path ?? ""
        if path == "/api/v1/admin/memories" {
            seenOffset = req.url?.query ?? ""
            return (200, """
            {"memories": [{"id": "m1", "content": "c", "tags": [], "visibility": "private", "source": "s", "created_at": "2026-12-03", "updated_at": "2026-12-03"}], "total": 1476}
            """.data(using: .utf8)!)
        }
        if path == "/api/v1/admin/reviews" {
            return (200, """
            {"pending": [{"id": "rev-9", "target_key": "home.net.new", "proposed_content": "new", "reason": "[新建真值提案] r", "source_session": "mac:s1", "created_at": "2026-12-03", "review_kind": "create"}], "total": 1}
            """.data(using: .utf8)!)
        }
        if path == "/api/v1/admin/rules-block" {
            return (200, """
            {"content": \(jsonString(repoBlock)), "sha256": "\(XBrainChecksum.sha256Hex(repoBlock))"}
            """.data(using: .utf8)!)
        }
        if path.hasPrefix("/api/v1/admin/truths/") {
            return (422, """
            {"detail": {"error": "truth_too_long", "hint": "按侧面拆分为多个 key，或改用 doc_ingest 存为文档"}}
            """.data(using: .utf8)!)
        }
        return (404, Data())
    }
    let page = try await client.listMemoriesPage(limit: 100, offset: 300)
    expect(page.total == 1476 && page.memories.count == 1, "memories page decodes the real total")
    expect(seenOffset.contains("offset=300") && seenOffset.contains("limit=100"), "memories page passes limit/offset")
    let reviews = try await client.listPendingReviews()
    expect(reviews.pending.first?.reviewKind == .create, "review_kind=create is decoded")
    let rb = try await client.fetchRulesBlock()
    expect(rb.content == repoBlock && rb.sha256 == XBrainChecksum.sha256Hex(repoBlock), "rules-block endpoint decodes content + sha256")
    do {
        _ = try await client.upsertTruth(key: "home.net.big", payload: TruthUpsertPayload(title: "t", content: String(repeating: "x", count: 3000), tags: [], visibility: "private", reason: "test"))
        expect(false, "oversized truth must throw")
    } catch let error as APIError {
        expect(error.localizedDescription.contains("按侧面拆分"), "422 body hint surfaces in errorDescription")
        expect(error.serverHint == "按侧面拆分为多个 key，或改用 doc_ingest 存为文档", "serverHint exposes the hint separately")
    }
    print("PASS: testMemoriesTotalReviewKindRulesBlockAndErrorHint")
}

private func jsonString(_ s: String) -> String {
    let data = try! JSONSerialization.data(withJSONObject: [s])
    return String(data: data, encoding: .utf8)!.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
}

func testScannerEnvIdentityIsPreservedAndComparedSemantically() throws {
    let tmpHome = FileManager.default.temporaryDirectory.appendingPathComponent("xb-env-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: tmpHome, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmpHome) }
    let fm = FileManager.default
    let block = "<!-- XBRAIN:START -->\n<!-- XBRAIN:END -->"
    let legacyPlist = tmpHome.appendingPathComponent("Library/LaunchAgents/com.homebrain.session-scan.plist")
    let legacyEnv = tmpHome.appendingPathComponent(".config/homebrain/client.env")
    try fm.createDirectory(at: legacyPlist.deletingLastPathComponent(), withIntermediateDirectories: true)
    try "x".write(to: legacyPlist, atomically: true, encoding: .utf8)
    try fm.createDirectory(at: legacyEnv.deletingLastPathComponent(), withIntermediateDirectories: true)
    // The app's kernel host name carries ".local"; bootstrap_client.sh wrote the LocalHostName ("MacBook").
    // That is one machine with two spellings, not drift — and "repair" must never rename the scanner.
    let mgr = ClientConfigManager(homeDirectory: tmpHome, serverURL: "http://127.0.0.1:18765", hostID: "MacBook.local", scannerScriptPath: "/nonexistent/xbrain-scan-sessions.py", rulesBlock: block)
    try "HOMEBRAIN_HOST_ID=MacBook\nHOMEBRAIN_URL=http://127.0.0.1:18765\n".write(to: legacyEnv, atomically: true, encoding: .utf8)
    expect(mgr.inspect(.sessionScanner).status == .configured, "same identity + same URL is configured despite the .local host name")
    expect(mgr.previewChanges(for: .sessionScanner).allSatisfy { $0.oldContent == $0.newContent }, "no rewrite is proposed")
    try "HOMEBRAIN_HOST_ID=\"MacBook\"\nHOMEBRAIN_URL='http://127.0.0.1:18765'\n".write(to: legacyEnv, atomically: true, encoding: .utf8)
    expect(mgr.inspect(.sessionScanner).status == .configured, "quotes are not drift (the scanner's parser strips them)")
    try "HOMEBRAIN_HOST_ID=MacBook\nHOMEBRAIN_URL=http://127.0.0.1:8765\n".write(to: legacyEnv, atomically: true, encoding: .utf8)
    expect(mgr.inspect(.sessionScanner).status == .needsRepair, "a different URL is drift")
    try mgr.applyChanges(for: .sessionScanner)
    let after = try String(contentsOf: legacyEnv, encoding: .utf8)
    expect(after.contains("HOMEBRAIN_HOST_ID=MacBook\n") && after.contains("HOMEBRAIN_URL=http://127.0.0.1:18765"), "repair updates the URL and keeps the identity exactly as written")
    // the same rule holds for a new-name env
    try fm.removeItem(at: legacyPlist)
    let newEnv = tmpHome.appendingPathComponent(".config/xbrain/client.env")
    try fm.createDirectory(at: newEnv.deletingLastPathComponent(), withIntermediateDirectories: true)
    try "XBRAIN_HOST_ID=mini\nXBRAIN_URL=http://127.0.0.1:1\n".write(to: newEnv, atomically: true, encoding: .utf8)
    try mgr.applyChanges(for: .sessionScanner)
    let newAfter = try String(contentsOf: newEnv, encoding: .utf8)
    expect(newAfter.contains("XBRAIN_HOST_ID=mini\n") && newAfter.contains("XBRAIN_URL=http://127.0.0.1:18765"), "new-name env keeps its identity too")
    expect(ClientConfigManager.normalizedEnv("A=\"x\"\nB = y\n") == ClientConfigManager.normalizedEnv("A=x\n B=y"), "env comparison is semantic, not textual")
    expect(!ClientConfigManager.defaultHostID.isEmpty, "default host id resolves")
    print("PASS: testScannerEnvIdentityIsPreservedAndComparedSemantically")
}

func testMergeProposalDecodingAndAPI() async throws {
    let normal = """
    {"id":"p1","status":"pending","reason":"","proposed_content":"2026-11-18 Artex 见面会议程 3 个分享；要做分享 PPT",
     "conflict_flags":[],"source_ids":["a1","b2"],"distance":0.1766,"signals":["shared_technical_tokens:2","same_session"],
     "signal_kind":"token_and_session","run_id":"run-7","created_at":"2026-12-06T01:00:00Z","resolved_at":null,"resolved_by":"",
     "sources":[{"id":"a1","text":"议程 3 个分享","source":"MacBook:claude:s1","created_at":"2026-11-18T00:00:00Z"},
                {"id":"b2","text":"要做分享 PPT","source":"MacBook:claude:s1","created_at":"2026-11-18T00:00:00Z"}]}
    """
    let p = try JSONDecoder().decode(MergeProposal.self, from: normal.data(using: .utf8)!)
    expect(p.id == "p1" && p.status == .pending && p.signalKind == "token_and_session", "decodes a pending merge proposal")
    expect(p.distance == 0.1766 && p.signals.count == 2 && p.sources.count == 2 && p.sourceIDs == ["a1", "b2"], "distance / signals / sources round-trip")
    expect(p.proposedContent?.contains("Artex") == true && p.conflictFlags.isEmpty && p.runID == "run-7", "draft, conflicts and run id")

    // needs_decision without a draft, null distance, odd conflict shapes, no sources array at all
    let tricky = """
    {"id":"p2","status":"needs_decision","reason":"conflict:port","proposed_content":"","conflict_flags":[{"slot":"port","values":["8765","8766"]},{"slot":"mode","values":"bridged vs routed"},"not-a-dict"],
     "source_ids":["c3"],"distance":null,"signals":"same_session","signal_kind":"same_session_only"}
    """
    let q = try JSONDecoder().decode(MergeProposal.self, from: tricky.data(using: .utf8)!)
    expect(q.status == .needsDecision && (q.proposedContent ?? "").isEmpty && q.distance == nil, "needs_decision with an empty draft and null distance")
    expect(q.conflictFlags.count == 2 && q.conflictFlags[1].values == ["bridged vs routed"], "conflict flags tolerate a string `values` and skip junk")
    expect(q.signals == ["same_session"] && q.sources.isEmpty && q.signalKind == "same_session_only", "signals as a plain string, missing sources -> empty")
    let parked = try JSONDecoder().decode(MergeProposal.self, from: #"{"id":"p3","status":"superseded","reason":"source_archived:929e7c43"}"#.data(using: .utf8)!)
    expect(parked.status == .superseded && parked.reason.hasPrefix("source_archived:"), "superseded proposals decode")

    let page = try JSONDecoder().decode(MergeProposalListResult.self, from: #"{"items":[\#(normal)],"total":12}"#.data(using: .utf8)!)
    expect(page.items.count == 1 && page.total == 12, "list result carries the total")

    let config = URLSessionConfiguration.ephemeral
    config.protocolClasses = [MockURLProtocol.self]
    let session = URLSession(configuration: config)
    let client = XBrainAPIClient(baseURLString: "http://127.0.0.1:18765", adminToken: "tok", session: session)
    MockURLProtocol.handler = { req in
        if req.httpMethod == "GET" && req.url?.path == "/api/v1/admin/memory-merges" {
            let query = req.url?.query ?? ""
            expect(query.contains("status=open") && query.contains("limit=50") && query.contains("offset=40"), "merge list query carries status/limit/offset")
            expect(req.value(forHTTPHeaderField: "Authorization") == "Bearer tok", "merge list is authenticated")
            return (200, "{\"items\":[\(normal)],\"total\":12}".data(using: .utf8)!)
        }
    if req.httpMethod == "POST", let path = req.url?.path, path.hasSuffix("/memory-merges/p1/delete-sources") {
            let body = requestBody(req)
            expect(body.contains("\"confirm\":\"delete\"") && !body.contains("source_id"), "delete-sources body carries the confirmation and names no single memory")
            return (200, "{\"status\":\"superseded\",\"deleted_source_ids\":[\"a1\",\"b2\"],\"missing_source_ids\":[],\"superseded_proposal_ids\":[\"p1\",\"p2\"]}".data(using: .utf8)!)
        }
        if req.httpMethod == "POST", let path = req.url?.path, path.hasSuffix("/memory-merges/p1/resolve") {
            let body = requestBody(req)
            expect(body.contains("\"action\":\"approve\"") && !body.contains("override_content"), "resolve body sends the action and omits an absent override")
            return (200, "{\"status\":\"approved\",\"merged_memory_id\":\"m9\",\"archived_source_ids\":[\"a1\",\"b2\"],\"idempotent\":false}".data(using: .utf8)!)
        }
        if req.httpMethod == "POST", let path = req.url?.path, path.hasSuffix("/memory-merges/p2/resolve") {
            let body = requestBody(req)
            expect(body.contains("\"override_content\":\"edited\""), "an edited draft travels in override_content")
            return (422, "{\"detail\":{\"error\":\"validation_failed\",\"hint\":\"merged text lost 2 token(s): 8765, -r\"}}".data(using: .utf8)!)
        }
        return (404, Data())
    }
    let listed = try await client.listMergeProposals(status: "open", limit: 50, offset: 40)
    expect(listed.total == 12 && listed.items.first?.id == "p1", "listMergeProposals decodes items and total")
    let approved = try await client.resolveMergeProposal(id: "p1", action: "approve")
    expect(approved.status == "approved" && approved.mergedMemoryID == "m9" && approved.idempotent == false, "resolveMergeProposal decodes the result")
    do {
        _ = try await client.resolveMergeProposal(id: "p2", action: "approve", overrideContent: "edited")
        expect(false, "422 must throw")
    } catch let err as APIError {
        expect(err.localizedDescription.contains("8765"), "the server's hint reaches the UI text")
        expect(err.code == "validation_failed" && (err.serverHint ?? "").contains("8765"), "the structured code and hint are exposed for the view")
    }
    let removed = try await client.deleteMergeSources(id: "p1")
    expect(removed.status == "superseded" && removed.deletedSourceIDs == ["a1", "b2"] && removed.missingSourceIDs.isEmpty && removed.supersededProposalIDs == ["p1", "p2"], "deleteMergeSources decodes the result")
    print("PASS: testMergeProposalDecodingAndAPI")
}

func testMergeInboxLocalizationAndTabs() {
    // every key the «记忆合并» view looks up must exist in both languages
    let keys = [
        "inbox.tab.truths", "inbox.tab.merges", "merge.empty_title", "merge.empty_desc", "merge.no_selection",
        "merge.status.pending", "merge.status.needs_decision", "merge.status.approved", "merge.status.rejected",
        "merge.signal.token_and_session", "merge.signal.token_only", "merge.signal.same_session_only", "merge.signal.other",
        "merge.originals", "merge.draft", "merge.need_draft", "merge.conflicts", "merge.approve", "merge.reject",
        "merge.load_more", "merge.sources_count", "merge.edited", "merge.status.superseded",
        "merge.delete_sources", "merge.delete_sources_title", "merge.delete_sources_body", "merge.delete_sources_confirm",
        "merge.copy", "merge.source_archived",
    ]
    for key in keys {
        for lang in [AppLanguage.zhHans, .en] {
            let v = L10n.t(key, lang: lang)
            expect(!v.isEmpty && v != key, "\(key) has a \(lang) translation")
        }
    }
    expect(L10n.t("merge.status.needs_decision", lang: .zhHans) == "需决策" && L10n.t("inbox.tab.merges", lang: .en) == "Memory merges", "sample translations")
    expect(InboxTab.allCases == [.truths, .merges, .nodeMerges], "the inbox has three categories")
    // the signal label key follows the server's signal_kind
    let json = #"{"id":"p","status":"pending","reason":"","signal_kind":"same_session_only"}"#
    let p = try! JSONDecoder().decode(MergeProposal.self, from: json.data(using: .utf8)!)
    expect(p.signalKindLabelKey == "merge.signal.same_session_only" && p.needsDraftFromUser, "signal label key + missing draft detection")
    print("PASS: testMergeInboxLocalizationAndTabs")
}

func testLargeDocAndDiffPerformance() throws {
    var mdLines: [String] = ["# Large Benchmark Document"]
    for i in 0..<250 {
        mdLines.append("## Section \(i)")
        mdLines.append("Paragraph content for section \(i) with `inline_code` and details.")
        mdLines.append("- Bullet item one for section \(i)")
        mdLines.append("- Bullet item two for section \(i)")
    }
    let bigDoc = mdLines.joined(separator: "\n")
    let t0 = DispatchTime.now()
    let blocks = MarkdownParser.parseBlocks(bigDoc)
    let mdElapsed = Double(DispatchTime.now().uptimeNanoseconds - t0.uptimeNanoseconds) / 1_000_000_000.0
    expect(blocks.count >= 500, "1000-line markdown parses into >= 500 blocks (got \(blocks.count))")
    expect(mdElapsed < 0.5, "1000-line markdown parse under 0.5s (got \(String(format: "%.3f", mdElapsed))s)")

    let oldLines = (0..<1000).map { "line \($0): original value \($0 * 2)" }
    var newLines = oldLines
    for idx in stride(from: 20, to: 1000, by: 50) {
        newLines[idx] = "line \(idx): updated value \(idx * 3)"
    }
    let oldText = oldLines.joined(separator: "\n")
    let newText = newLines.joined(separator: "\n")
    let t1 = DispatchTime.now()
    let diff = DiffEngine.diffLines(old: oldText, new: newText)
    let focused = DiffEngine.focusedItems(from: diff, contextLines: 1)
    let diffElapsed = Double(DispatchTime.now().uptimeNanoseconds - t1.uptimeNanoseconds) / 1_000_000_000.0
    expect(!focused.isEmpty && diff.count >= 1000, "1000-line diff produces focused items")
    expect(diffElapsed < 0.5, "1000-line diff + focus under 0.5s (got \(String(format: "%.3f", diffElapsed))s)")
    print("PASS: testLargeDocAndDiffPerformance (md=\(String(format: "%.3f", mdElapsed))s, diff=\(String(format: "%.3f", diffElapsed))s)")
}

func testConsoleLayoutMetricsAndSnippetFormatter() {
    let compact = ConsoleLayoutMetrics.resolve(
        containerWidth: 900,
        isFullScreen: false,
        isFocusMode: false,
        isListCollapsed: false,
        wantsPinnedTOC: true
    )
    assert(compact.tier == .compact)
    assert(compact.listIdealWidth == 204)
    assert(compact.showListPane == true)
    assert(compact.canPinTOC == false)
    assert(compact.showPinnedTOC == false)
    assert(compact.readerMaxWidth == 720)

    let standard = ConsoleLayoutMetrics.resolve(
        containerWidth: 1200,
        isFullScreen: false,
        isFocusMode: false,
        isListCollapsed: false,
        wantsPinnedTOC: false
    )
    assert(standard.tier == .standard)
    assert(standard.listIdealWidth == 236)
    assert(standard.canPinTOC == false)
    assert(standard.showPinnedTOC == false)

    // Fullscreen should NOT auto-pin TOC unless explicitly requested by user
    let fullscreenDefault = ConsoleLayoutMetrics.resolve(
        containerWidth: 1440,
        isFullScreen: true,
        isFocusMode: false,
        isListCollapsed: false,
        wantsPinnedTOC: false
    )
    assert(fullscreenDefault.tier == .wide)
    assert(fullscreenDefault.readerMaxWidth == 760)
    assert(fullscreenDefault.canPinTOC == true)
    assert(fullscreenDefault.showPinnedTOC == false)

    let fullscreenPinned = ConsoleLayoutMetrics.resolve(
        containerWidth: 1440,
        isFullScreen: true,
        isFocusMode: false,
        isListCollapsed: false,
        wantsPinnedTOC: true
    )
    assert(fullscreenPinned.showPinnedTOC == true)

    let focused = ConsoleLayoutMetrics.resolve(
        containerWidth: 1440,
        isFullScreen: true,
        isFocusMode: true,
        isListCollapsed: false,
        wantsPinnedTOC: true
    )
    assert(focused.showListPane == false)
    assert(focused.canPinTOC == false)
    assert(focused.showPinnedTOC == false)

    let preview = MarkdownSnippetFormatter.plainPreview("## Title\n\n- **Key**: `127.0.0.1:8742`\n- Second item", maxLength: 40)
    assert(!preview.contains("##"))
    assert(!preview.contains("**"))
    assert(!preview.contains("`"))
    assert(preview.contains("Title Key: 127.0.0.1:8742"))
}

func testUnifiedSearchParser() {
    let docZh = UnifiedSearchParser.parse("文档：架构")
    expect(docZh.scope == .documents && docZh.keyword == "架构", "zh doc prefix")

    let docEn = UnifiedSearchParser.parse("doc: sync")
    expect(docEn.scope == .documents && docEn.keyword == "sync", "en doc prefix")

    let truthZh = UnifiedSearchParser.parse("真值：port")
    expect(truthZh.scope == .truths && truthZh.keyword == "port", "zh truth prefix")

    let memEn = UnifiedSearchParser.parse("记忆: sqlite")
    expect(memEn.scope == .memories && memEn.keyword == "sqlite", "zh/en mem prefix")

    let l0 = UnifiedSearchParser.parse("L0：ui")
    expect(l0.scope == .workingContext && l0.keyword == "ui", "case-insensitive L0 prefix")

    let plain = UnifiedSearchParser.parse("  hello world  ")
    expect(plain.scope == .all && plain.keyword == "hello world", "plain global query")

    let explicit = UnifiedSearchParser.parse("gateway", explicitScope: .truths)
    expect(explicit.scope == .truths && explicit.keyword == "gateway", "explicit scope preserved")

    expect(UnifiedSearchParser.suggestScopes(for: "文") == [.documents], "suggest zh doc")
    expect(UnifiedSearchParser.suggestScopes(for: "doc") == [.documents], "suggest en doc")
    expect(UnifiedSearchParser.suggestScopes(for: "真") == [.truths], "suggest zh truth")
    expect(UnifiedSearchParser.suggestScopes(for: "l0") == [.workingContext], "suggest l0")
    expect(UnifiedSearchParser.suggestScopes(for: "nginx").isEmpty, "no suggestion for plain keyword")
    expect(UnifiedSearchParser.suggestScopes(for: "文 档").isEmpty, "no suggestion with whitespace")

    expect(UnifiedSearchScope.truths.apiChannels == ["truth"], "truths apiChannels")
    expect(UnifiedSearchScope.all.apiChannels == nil, "all apiChannels is nil")
    let reqData = try! JSONEncoder().encode(SearchRequestPayload(query: "clash", channels: ["truth"]))
    let reqJSON = String(data: reqData, encoding: .utf8) ?? ""
    expect(reqJSON.contains("\"channels\""), "SearchRequestPayload encodes channels")

    let semanticItem = QuickBarResultItem(
        id: "truth:home.proxy",
        source: .truth,
        title: "Proxy",
        subtitle: "home.proxy",
        snippet: "clash",
        markdownBody: "clash",
        copyPayload: "clash",
        tags: [],
        deepLink: .truth(key: "home.proxy")
    )
    let dupTruth = TruthFact(key: "home.proxy", title: "Proxy", content: "clash")
    let newTruth = TruthFact(key: "home.nas", title: "NAS", content: "nas")
    let newDoc = DocumentSummary(id: "d-1", sourcePath: "docs/clash.md", title: "Clash Guide", docKind: "runbook", tags: [], visibility: "private", chunkCount: 3, updatedAt: "")
    let merged = QuickBarResultBuilder.merge(semantic: [semanticItem], extraTruths: [dupTruth, newTruth], extraDocs: [newDoc])
    expect(merged.map(\.id) == ["truth:home.proxy", "truth:home.nas", "doc-summary:d-1"], "merge deduplicates and appends literal hits")
    print("PASS: testUnifiedSearchParser")
}

func testPhase1BExplorerAndScopeLogic() throws {
    // 1. PathEncoding preserves slashes and percent-encodes special chars
    expect(PathEncoding.encodeEntityPath("xbrain/ops") == "xbrain/ops", "preserves slash-separated paths")
    expect(PathEncoding.encodeEntityPath("xbrain/hello world?x=1") == "xbrain/hello%20world%3Fx=1", "encodes space and query char inside segment")

    // 2. QuickBarScopeParser
    let p1 = QuickBarScopeParser.extractScopePrefix("@xbrain 端口")
    expect(p1.scope == "xbrain" && p1.query == "端口", "extracts @scope prefix")
    let p2 = QuickBarScopeParser.extractScopePrefix("@home/network/ router")
    expect(p2.scope == "home/network" && p2.query == "router", "extracts nested @scope/sub prefix")
    let p3 = QuickBarScopeParser.extractScopePrefix("plain query")
    expect(p3.scope == nil && p3.query == "plain query", "leaves plain query untouched")

    // 3. ExplorerTreeBuilder: nested tree, inbox pinning, text & kind filter
    let nodes = [
        TreeNodeItem(entityPath: "xbrain", depth: 1, counts: ["entities": 2, "cases": 5], total: 7, aliases: ["homebrain"]),
        TreeNodeItem(entityPath: "xbrain/ops", depth: 2, counts: ["entities": 2], total: 2, aliases: []),
        TreeNodeItem(entityPath: "inbox", depth: 1, counts: ["cases": 3], total: 3, aliases: []),
    ]
    let tree = ExplorerTreeBuilder.build(from: nodes)
    expect(tree.count == 2 && tree[0].isInbox && tree[0].entityPath == "inbox", "inbox pinned first at root")
    expect(tree[1].entityPath == "xbrain" && tree[1].children.count == 1 && tree[1].children[0].entityPath == "xbrain/ops", "builds nested children")

    let aliasFiltered = ExplorerTreeBuilder.build(from: nodes, filterText: "homebrain")
    expect(aliasFiltered.count == 1 && aliasFiltered[0].entityPath == "xbrain", "filters by alias")

    let kindFiltered = ExplorerTreeBuilder.build(from: nodes, kindFilter: "entities")
    expect(kindFiltered.count == 1 && kindFiltered[0].entityPath == "xbrain", "filters by kind")

    // 4. Decoding TreeResponse, ScopeDetailResponse, SearchResponsePayload.scopeFallbackHint
    let treeJSON = """
    {
      "scope": "",
      "depth": 2,
      "nodes": [{"entity_path": "xbrain", "depth": 1, "counts": {"entities": 1}, "total": 1, "aliases": ["homebrain"]}],
      "active_sessions": [],
      "recent_events": []
    }
    """.data(using: .utf8)!
    let decodedTree = try JSONDecoder().decode(TreeResponse.self, from: treeJSON)
    expect(decodedTree.nodes.count == 1 && decodedTree.nodes[0].aliases == ["homebrain"], "decodes TreeResponse")

    let detailJSON = """
    {
      "entity_path": "homebrain",
      "resolved_entity_path": "xbrain",
      "aliases": ["homebrain"],
      "truths": [{"id": "t1", "key": "xbrain/ops", "kind": "preferences", "entity_path": "xbrain/ops", "title": "Ops", "content": "c"}],
      "documents": [],
      "short_term_memories": [],
      "memories": []
    }
    """.data(using: .utf8)!
    let decodedDetail = try JSONDecoder().decode(ScopeDetailResponse.self, from: detailJSON)
    expect(decodedDetail.resolvedEntityPath == "xbrain" && decodedDetail.truths[0].kind == "preferences", "decodes ScopeDetailResponse")

    let searchJSON = """
    {
      "truths": [],
      "short_term_memories": [],
      "results": [],
      "pending_review_count": 0,
      "scope_fallback_hint": {"requested_scope": "xbrin", "resolved_scope": "xbrin", "matched_paths": ["xbrain"]}
    }
    """.data(using: .utf8)!
    let decodedSearch = try JSONDecoder().decode(SearchResponsePayload.self, from: searchJSON)
    expect(decodedSearch.scopeFallbackHint?.matchedPaths == ["xbrain"], "decodes scope_fallback_hint")
    print("PASS: testPhase1BExplorerAndScopeLogic")
}

func testPhase2BacklogAndQuickInput() throws {
    let parsed = QuickInputParser.parse("?调研方案 #xbrain/ops #research")
    expect(
        parsed == .backlog(title: "调研方案", entityPath: "xbrain/ops", tags: ["research"]),
        "parses ? backlog prefix with entityPath and remaining tags"
    )

    let aliasJSON = #"{"alias_path":"homebrain","canonical_path":"xbrain","created_at":"2026-12-11T00:00:00Z"}"#.data(using: .utf8)!
    let alias = try JSONDecoder().decode(AliasItem.self, from: aliasJSON)
    expect(alias.aliasPath == "homebrain" && alias.canonicalPath == "xbrain", "decodes AliasItem")

    let nodeMergeJSON = #"{"id":"nm-1","source_path":"homebrain","target_path":"xbrain","similarity":0.92,"reason":"alias match","status":"pending","created_at":"2026-12-11T00:00:00Z"}"#.data(using: .utf8)!
    let nodeMerge = try JSONDecoder().decode(NodeMergeProposal.self, from: nodeMergeJSON)
    expect(nodeMerge.id == "nm-1" && nodeMerge.similarity > 0.9 && nodeMerge.status == "pending", "decodes NodeMergeProposal")

    let backlogJSON = #"{"id":"bl-1","title":"调研方案","summary":"notes","entity_path":"xbrain/ops","tags":["research"],"status":"deferred","created_at":"2026-12-11T00:00:00Z","updated_at":"2026-12-11T00:00:00Z"}"#.data(using: .utf8)!
    let backlog = try JSONDecoder().decode(BacklogItem.self, from: backlogJSON)
    expect(backlog.id == "bl-1" && backlog.entityPath == "xbrain/ops" && backlog.status == "deferred", "decodes BacklogItem")

    let scopeJSON = #"{"entity_path":"xbrain/ops","resolved_entity_path":"xbrain/ops","aliases":[],"truths":[],"documents":[],"short_term_memories":[],"backlog_items":[{"id":"bl-1","title":"调研方案","summary":"notes","entity_path":"xbrain/ops","tags":[],"status":"deferred","created_at":"","updated_at":""}],"memories":[]}"#.data(using: .utf8)!
    let scope = try JSONDecoder().decode(ScopeDetailResponse.self, from: scopeJSON)
    expect(scope.backlogItems.count == 1 && scope.backlogItems[0].id == "bl-1", "decodes ScopeDetailResponse.backlogItems")

    let phase2Keys = [
        "explorer.aliases.add_placeholder",
        "explorer.section.events",
        "explorer.section.backlog",
        "inbox.tab.node_merges",
        "node_merge.discover",
        "node_merge.empty",
        "node_merge.compare_source",
        "node_merge.compare_target",
        "node_merge.compare_toggle",
        "node_merge.discovered_banner",
        "stm.tab.active",
        "stm.tab.backlog",
        "backlog.empty",
        "backlog.activate",
        "backlog.filter.deferred",
        "backlog.filter.active",
        "backlog.filter.archived",
        "backlog.filter.all",
        "backlog.summary_placeholder",
        "backlog.activated_banner",
        "memories.tab.cases",
        "memories.tab.events",
        "events.empty",
        "events.rollup",
        "events.rollup_banner",
        "quickbar.mode.backlog",
        "quickbar.backlog_placeholder",
        "quickbar.backlog_saved",
        "explorer.kind.cases",
        "explorer.kind.patterns",
        "explorer.kind.resources",
        "explorer.kind.session",
        "explorer.kind.backlog",
        "explorer.kind.events",
        "memories.focused_from_explorer",
        "memories.dismiss_focus",
        "nav.group.by_entity",
        "nav.group.by_type",
        "nav.group.triage_ops",
        "explorer.tree_header",
        "explorer.entity_hub_badge",
        "explorer.section.working_status",
        "explorer.edit_in_truths",
        "explorer.open_in_docs",
        "explorer.open_in_memories",
        "explorer.empty_section",
        "explorer.action.move",
        "explorer.action.rename",
        "explorer.action.dissolve",
        "explorer.action.purge",
        "explorer.move.title",
        "explorer.move.placeholder",
        "explorer.move.existing",
        "explorer.rename.title",
        "explorer.rename.placeholder",
        "explorer.dissolve.confirm_title",
        "explorer.dissolve.confirm_msg",
        "explorer.purge.confirm_title",
        "explorer.purge.confirm_msg",
        "explorer.moved_banner",
        "explorer.renamed_banner",
        "explorer.dissolved_banner",
        "explorer.purged_banner",
        "explorer.tidy.button",
        "explorer.tidy.title",
        "explorer.tidy.subtitle",
        "explorer.tidy.empty_title",
        "explorer.tidy.empty_desc",
        "explorer.tidy.section.subtrees",
        "explorer.tidy.section.inbox",
        "explorer.tidy.apply",
        "explorer.tidy.select_all",
        "explorer.tidy.deselect_all",
        "explorer.tidy.done_banner",
        "explorer.load_more_memories",
        "common.close",
        "docs.kind.doc",
        "docs.kind.spec",
        "docs.kind.roadmap",
        "docs.kind.runbook",
        "explorer.back_to_list",
    ]
    for key in phase2Keys {
        for lang in [AppLanguage.zhHans, .en] {
            let v = L10n.t(key, lang: lang)
            expect(!v.isEmpty && v != key, "\(key) has \(lang) translation")
        }
    }
    print("PASS: testPhase2BacklogAndQuickInput")
}

func testPhase3SecurityAndConfigDecoding() throws {
    expect(
        !XBrainSecurityHelper.isNonLoopbackWithoutToken(urlString: "http://127.0.0.1:8765", token: ""),
        "loopback 127.0.0.1 does not trigger warning"
    )
    expect(
        !XBrainSecurityHelper.isNonLoopbackWithoutToken(urlString: "http://localhost:8765", token: ""),
        "loopback localhost does not trigger warning"
    )
    expect(
        XBrainSecurityHelper.isNonLoopbackWithoutToken(urlString: "http://192.168.1.50:8765", token: ""),
        "non-loopback without token triggers warning"
    )
    expect(
        !XBrainSecurityHelper.isNonLoopbackWithoutToken(urlString: "http://192.168.1.50:8765", token: "tok-123"),
        "non-loopback with token does not trigger warning"
    )

    let llmJSON = """
    {
      "configured": true,
      "providers": [
        {"name": "openai", "base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY", "has_key": true, "masked_key": "sk-***1234", "currency": "USD"}
      ],
      "routes": {
        "default": [{"provider": "openai", "model": "gpt-4o-mini"}],
        "bulk_ingest": [{"provider": "openai", "model": "gpt-4o-mini"}]
      }
    }
    """.data(using: .utf8)!
    let decoded = try JSONDecoder().decode(LLMConfigSummary.self, from: llmJSON)
    expect(decoded.configured == true && decoded.providers.count == 1, "LLMConfigSummary decodes cleanly")
    print("PASS: testPhase3SecurityAndConfigDecoding")
}

func testPhase4LocalRuntimeIsolation() throws {
    let env = LocalRuntimeManager.sanitizedEnvironment(
        base: [
            "PATH": "/usr/bin:/bin",
            "HOME": "/tmp/user",
            "PYTHONPATH": "/evil/pythonpath",
            "VIRTUAL_ENV": "/evil/venv",
            "PGDATA": "/evil/pgdata",
            "PGPORT": "5432",
            "DYLD_LIBRARY_PATH": "/evil/lib",
        ],
        extra: ["XBRAIN_HOME": "/tmp/xb"]
    )
    expect(env["PYTHONPATH"] == nil && env["VIRTUAL_ENV"] == nil, "strips host Python env vars")
    expect(env["PGDATA"] == nil && env["PGPORT"] == nil, "strips host PG env vars")
    expect(env["DYLD_LIBRARY_PATH"] == nil, "strips DYLD_LIBRARY_PATH")
    expect(env["XBRAIN_HOME"] == "/tmp/xb" && env["PATH"] == "/usr/bin:/bin", "keeps safe vars and applies extra")

    let port = LocalRuntimeManager.findAvailablePort(startingAt: 15432, maxAttempts: 20)
    expect(port >= 15432 && port < 15452, "findAvailablePort returns a free port in range")

    let tmpHome = FileManager.default.temporaryDirectory.appendingPathComponent("xbrain-phase4-\(UUID().uuidString)")
    defer { try? FileManager.default.removeItem(at: tmpHome) }

    let first = try LocalRuntimeManager.ensureHomeLayout(at: tmpHome, pgPort: 15432)
    expect(!first.password.isEmpty, "generates non-empty POSTGRES_PASSWORD")
    expect(first.databaseURL == "postgresql://xbrain:\(first.password)@127.0.0.1:15432/xbrain", "builds expected DATABASE_URL")
    expect(FileManager.default.fileExists(atPath: tmpHome.appendingPathComponent("pgdata").path), "creates pgdata")
    expect(FileManager.default.fileExists(atPath: tmpHome.appendingPathComponent("logs").path), "creates logs")
    expect(FileManager.default.fileExists(atPath: tmpHome.appendingPathComponent("run").path), "creates run")

    let second = try LocalRuntimeManager.ensureHomeLayout(at: tmpHome, pgPort: 15433)
    expect(second.password == first.password, "preserves existing POSTGRES_PASSWORD on re-run")
    expect(second.databaseURL == "postgresql://xbrain:\(first.password)@127.0.0.1:15433/xbrain", "updates port when probed port changes")

    let emptyPaths = LocalRuntimePaths(runtimeRoot: tmpHome.appendingPathComponent("empty-rt"), xbrainHome: tmpHome)
    expect(!emptyPaths.isBundledRuntimeAvailable, "empty runtime root reports unavailable")
    print("PASS: testPhase4LocalRuntimeIsolation")
}

func testPhase5PreReleaseSemVerAndCompat() async throws {
    let a1 = SemanticVersion("v0.1.0-alpha.1")!
    let a2 = SemanticVersion("0.1.0-alpha.2")!
    let a10 = SemanticVersion("0.1.0-alpha.10")!
    let b1 = SemanticVersion("0.1.0-beta.1")!
    let rel = SemanticVersion("0.1.0")!
    expect(a1 < a2 && a2 < a10 && a10 < b1 && b1 < rel, "SemVer 2.0 pre-release ordering holds")

    let config = URLSessionConfiguration.ephemeral
    config.protocolClasses = [MockURLProtocol.self]
    let session = URLSession(configuration: config)

    MockURLProtocol.handler = { _ in
        let body = """
        [
          {"tag_name": "v0.1.0-alpha.2", "prerelease": true, "draft": false, "html_url": "https://github.com/example/xbrain/releases/tag/v0.1.0-alpha.2"},
          {"tag_name": "v0.0.9", "prerelease": false, "draft": false, "html_url": "https://github.com/example/xbrain/releases/tag/v0.0.9"}
        ]
        """.data(using: .utf8)!
        return (200, body)
    }

    let alphaChecker = UpdateChecker(session: session, channel: .alpha)
    if case .updateAvailable(let latest, _) = await alphaChecker.check(currentVersion: "0.1.0-alpha.1") {
        expect(latest == "0.1.0-alpha.2", "alpha channel picks alpha.2")
    } else {
        expect(false, "expected alpha update available")
    }

    let stableChecker = UpdateChecker(session: session, channel: .stable)
    if case .upToDate = await stableChecker.check(currentVersion: "0.1.0-alpha.1") {
        expect(true, "stable channel ignores pre-release alpha.2")
    } else {
        expect(false, "expected stable channel to skip pre-release")
    }

    let compatOutdated = ServerVersionCompatibility.evaluate(serverVersion: "0.1.0-alpha.1", apiVersion: "1", clientVersion: "0.1.0-alpha.2")
    expect(compatOutdated == .serverOutdated(server: "0.1.0-alpha.1", client: "0.1.0-alpha.2"), "detects outdated server")

    let compatOK = ServerVersionCompatibility.evaluate(serverVersion: "0.1.0-alpha.2", apiVersion: "1", clientVersion: "0.1.0-alpha.2")
    expect(compatOK == .compatible, "matching server and client are compatible")
    print("PASS: testPhase5PreReleaseSemVerAndCompat")
}

let semaphore = DispatchSemaphore(value: 0)
Task {
    testBillingKind()
    testDiffEngine()
    testQuickInputParser()
    testLocalizationAndSecretStore()
    testLegacyDefaultsMigration()
    do {
        try testMarkdownParser()
        try testAlertDecoding()
        try testFormattersAndMultiCurrency()
        try testWindowActivationAndMenuBarStatus()
        try testWordLevelInlineDiffAndLineNumbers()
        try testMermaidParser()
        try testDocumentDetailLosslessDecoding()
        try testLocalizationCompleteness()
        testQuickBarV2ParserAndCycling()
        try testQuickBarFourSourceBuilderAndHighlighter()
        testQuickBarLayoutAndKeyRouter()
        testMarkdownTOCExtraction()
        testMemoryTimelineGroupingAndTags()
        try await testAPIClientStubs()
        try await testShortTermAPIClient()
        try await testShortTermHandoffAndLifecycleAPI()
        try testClientConfigManagerDetectionDiffAndBackup()
        try testRulesBlockSingleSourceAndScannerLegacyNaming()
        try testScannerEnvIdentityIsPreservedAndComparedSemantically()
        try testRulesBlockSourcePreference()
        testGovernanceTabHidesPolicy()
        try await testMemoriesTotalReviewKindRulesBlockAndErrorHint()
        try await testMergeProposalDecodingAndAPI()
        testMergeInboxLocalizationAndTabs()
        testTruthGuardPresets()
        try await testUpdateCheckerAndSemanticVersion()
        try testAdaptivePollingPolicyAndOrchestratorDecoding()
        testConsoleLayoutMetricsAndSnippetFormatter()
        testUnifiedSearchParser()
        try testPhase1BExplorerAndScopeLogic()
        try testPhase2BacklogAndQuickInput()
        try testLargeDocAndDiffPerformance()
        try testPhase3SecurityAndConfigDecoding()
        try testPhase4LocalRuntimeIsolation()
        try await testPhase5PreReleaseSemVerAndCompat()
    } catch {
        fputs("FAIL: \(error)\n", stderr)
        exit(1)
    }
    semaphore.signal()
}
semaphore.wait()
print("ALL XBRAINKIT TESTS PASSED")
