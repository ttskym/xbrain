import AppKit
import Foundation
import XBrainKit
import Observation
import ServiceManagement

public enum ConsoleSection: String, CaseIterable, Identifiable, Sendable {
    case explorer
    case documents
    case truths
    case memories
    case events
    case inbox
    case workingContext
    case backlog
    case integrations
    case governance

    public var id: String { rawValue }

    public var symbol: String {
        switch self {
        case .explorer: return "point.3.connected.trianglepath.dotted"
        case .documents: return "doc.richtext"
        case .truths: return "checkmark.seal"
        case .memories: return "brain"
        case .events: return "clock.arrow.circlepath"
        case .inbox: return "tray.full"
        case .workingContext: return "bolt.horizontal.circle"
        case .backlog: return "tray.and.arrow.down"
        case .integrations: return "puzzlepiece.extension"
        case .governance: return "shield.lefthalf.filled"
        }
    }

    public func title(lang: AppLanguage) -> String {
        switch self {
        case .explorer: return L10n.t("nav.explorer", lang: lang)
        case .documents: return L10n.t("nav.documents", lang: lang)
        case .truths: return L10n.t("nav.truths", lang: lang)
        case .memories: return L10n.t("nav.memories", lang: lang)
        case .events: return L10n.t("nav.events", lang: lang)
        case .inbox: return L10n.t("nav.inbox", lang: lang)
        case .workingContext: return L10n.t("nav.working_context", lang: lang)
        case .backlog: return L10n.t("nav.backlog", lang: lang)
        case .integrations: return L10n.t("nav.integrations", lang: lang)
        case .governance: return L10n.t("nav.governance", lang: lang)
        }
    }

    public static let knowledgeGroup: [ConsoleSection] = [.explorer, .documents, .truths, .memories, .inbox]
    public static let opsGroup: [ConsoleSection] = [.workingContext, .integrations, .governance]

    public static let entityGroup: [ConsoleSection] = [.explorer]
    public static let typeGroup: [ConsoleSection] = [.truths, .documents, .memories, .events, .workingContext]
    public static let triageOpsGroup: [ConsoleSection] = [.inbox, .integrations, .governance]
}

public enum HotKeyPreset: String, CaseIterable, Identifiable, Sendable {
    case optionSpace = "option_space"
    case cmdShiftM = "cmd_shift_m"
    case optionShiftSpace = "option_shift_space"
    case disabled = "disabled"

    public var id: String { rawValue }

    public var displayLabel: String {
        displayLabel(lang: .en)
    }

    public func displayLabel(lang: AppLanguage) -> String {
        switch self {
        case .optionSpace: return "⌥ Space"
        case .cmdShiftM: return "⌘⇧M"
        case .optionShiftSpace: return "⌥⇧Space"
        case .disabled: return L10n.t("hotkey.disabled", lang: lang)
        }
    }
}

@MainActor
@Observable
public final class AppState {
    public var serverMode: AppServerMode {
        didSet {
            defaults.set(serverMode.rawValue, forKey: "xb_server_mode")
        }
    }
    public var updateChannel: UpdateChannel {
        didSet {
            defaults.set(updateChannel.rawValue, forKey: "xb_update_channel")
            SparkleUpdaterBridge.shared.updateChannel = updateChannel
        }
    }
    public var serverCompatibility: ServerCompatibilityStatus {
        let clientVer = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.1.0-alpha.13"
        return ServerVersionCompatibility.evaluate(
            serverVersion: overview?.serverVersion,
            apiVersion: overview?.apiVersion,
            clientVersion: clientVer
        )
    }
    public var serverURLString: String {
        didSet {
            defaults.set(serverURLString, forKey: "xb_server_url")
            if serverMode == .remote {
                defaults.set(serverURLString, forKey: "xb_remote_server_url")
            }
            apiClient.baseURLString = serverURLString
        }
    }
    public var scannerScriptPath: String {
        didSet { defaults.set(scannerScriptPath, forKey: "xb_scanner_path") }
    }
    public var language: AppLanguage {
        didSet {
            defaults.set(language.rawValue, forKey: "xb_language")
            onLanguageChanged?()
        }
    }
    public var hotKeyPreset: HotKeyPreset {
        didSet {
            defaults.set(hotKeyPreset.rawValue, forKey: "xb_hotkey_preset")
            onHotKeyPresetChanged?(hotKeyPreset)
        }
    }
    public var adminToken: String {
        didSet {
            secretStore.saveSecret(adminToken, account: "admin_api_token")
            apiClient.adminToken = adminToken
        }
    }

    public var overview: OverviewResponse?
    public var connectionError: String?
    /// Open merge proposals («记忆合并»), kept apart from the truth-review count so the sidebar shows both.
    public var pendingMergeProposals: Int = 0
    /// Pending node-merge proposals («节点合并») shown in the Inbox top tab bar.
    public var pendingNodeMerges: Int = 0
    public var explorerExpandedPaths: Set<String> = []
    public var explorerHasInitializedExpansion: Bool = false
    public var explorerNodeCount: Int = 0
    public var workingContextSubTab: Int = 0
    public var memoriesSubTab: Int = 0
    /// Rules block handed to `ClientConfigManager`: the copy bundled at build time, replaced by the
    /// server's canonical block once `/api/v1/admin/rules-block` answers (never the other way round).
    public var rulesBlock: String?
    public var isRefreshingOverview: Bool = false
    public var isSyncingSessions: Bool = false
    public var lastSyncMessage: String?
    public var availableUpdateVersion: String?

    public var selectedSection: ConsoleSection = .documents {
        didSet {
            if selectedSection != oldValue {
                activeBreadcrumbSubtitle = nil
                activeBreadcrumbMonospaced = false
                truthIsEditing = false
            }
        }
    }
    public var governanceSubTab: GovernanceTab = .cost
    public var truthsSubTab: Int = 0 // legacy compatibility
    public var showInspector: Bool = false
    public var isDocTOCPinned: Bool = false
    public var isConsoleFullScreen: Bool = false
    public var isFocusMode: Bool = false
    public var isListCollapsed: Bool = false
    public var isSidebarRail: Bool = false
    public var showNewTruthSheet: Bool = false
    public var showNewMemorySheet: Bool = false
    public var showNewShortTermSheet: Bool = false
    public var activeBreadcrumbSubtitle: String? = nil
    public var activeBreadcrumbMonospaced: Bool = false
    public var docShowRawChunks: Bool = false
    public var docFindText: String = ""
    public var inboxTab: InboxTab = .truths
    public var truthIsEditing: Bool = false
    public var unifiedSearchScope: UnifiedSearchScope = .all
    public var unifiedSearchText: String = ""
    public var searchFocusTrigger: Int = 0
    public var showCommandPalette: Bool = false
    public var quickBarActivationID: Int = 0
    public var pendingDeepLink: ConsoleDeepLink?
    public var hasVisibleRegularWindow: Bool = false
    public var isSystemSleeping: Bool = false
    public var silentRefreshTick: Int = 0
    public var localRuntimeState: LocalRuntimeState = .stopped

    public let apiClient: XBrainAPIClient
    public let localRuntime: LocalRuntimeManager
    private let defaults = UserDefaults.standard
    private let secretStore: SecretStoreProtocol
    private var pollTask: Task<Void, Never>?
    private var sleepObserver: NSObjectProtocol?
    private var wakeObserver: NSObjectProtocol?
    private var appActiveObserver: NSObjectProtocol?
    private var lastKnownDataFingerprint: String = ""
    private var lastForegroundRefreshAt: Date = .distantPast

    public var onHotKeyPresetChanged: ((HotKeyPreset) -> Void)?
    public var onLanguageChanged: (() -> Void)?
    public var onOpenConsole: ((ConsoleSection, Int?) -> Void)?
    public var onOpenSettings: (() -> Void)?
    public var onOpenOnboarding: (() -> Void)?
    public var onToggleQuickBar: (() -> Void)?
    public var onOverviewUpdated: ((OverviewResponse?) -> Void)?

    public init(secretStore: SecretStoreProtocol = MacKeychainStore()) {
        self.secretStore = secretStore
        LegacyDefaultsMigrator.migrateIfNeeded(target: defaults, legacySuiteName: "dev.homebrain.macos")
        let url = defaults.string(forKey: "xb_server_url") ?? "http://127.0.0.1:8765"
        let scanner: String
        if let savedScanner = defaults.string(forKey: "xb_scanner_path"), !savedScanner.isEmpty {
            scanner = savedScanner
        } else {
            let xbrainScanner = "~/.local/bin/xbrain-scan-sessions.py"
            let legacyScanner = "~/.local/bin/homebrain-scan-sessions.py"
            let xExpanded = NSString(string: xbrainScanner).expandingTildeInPath
            let lExpanded = NSString(string: legacyScanner).expandingTildeInPath
            if FileManager.default.fileExists(atPath: xExpanded) {
                scanner = xbrainScanner
            } else if FileManager.default.fileExists(atPath: lExpanded) {
                scanner = legacyScanner
            } else {
                scanner = xbrainScanner
            }
        }
        let langRaw = defaults.string(forKey: "xb_language") ?? AppLanguage.system.rawValue
        let hkRaw = defaults.string(forKey: "xb_hotkey_preset") ?? HotKeyPreset.disabled.rawValue
        let modeRaw: String
        if let savedMode = defaults.string(forKey: "xb_server_mode") {
            modeRaw = savedMode
        } else if let existingURL = defaults.string(forKey: "xb_server_url"),
                  !existingURL.isEmpty,
                  existingURL != "http://127.0.0.1:8765" {
            modeRaw = AppServerMode.remote.rawValue
            defaults.set(modeRaw, forKey: "xb_server_mode")
            defaults.set(existingURL, forKey: "xb_remote_server_url")
        } else {
            modeRaw = AppServerMode.local.rawValue
        }
        let channelRaw = defaults.string(forKey: "xb_update_channel") ?? UpdateChannel.alpha.rawValue
        if defaults.string(forKey: "xb_remote_server_url") == nil,
           !url.isEmpty,
           url != "http://127.0.0.1:8765" {
            defaults.set(url, forKey: "xb_remote_server_url")
        }
        let token = secretStore.loadSecret(account: "admin_api_token")

        self.serverMode = AppServerMode(rawValue: modeRaw) ?? .local
        let resolvedChannel = UpdateChannel(rawValue: channelRaw) ?? .alpha
        self.updateChannel = resolvedChannel
        SparkleUpdaterBridge.shared.updateChannel = resolvedChannel
        self.serverURLString = url
        self.scannerScriptPath = scanner
        self.language = AppLanguage(rawValue: langRaw) ?? .system
        self.hotKeyPreset = HotKeyPreset(rawValue: hkRaw) ?? .disabled
        self.adminToken = token
        self.apiClient = XBrainAPIClient(baseURLString: url, adminToken: token)
        self.localRuntime = LocalRuntimeManager()
        SparkleUpdaterBridge.shared.onUpdateFound = { [weak self] ver in
            self?.availableUpdateVersion = ver
        }
        self.localRuntime.onStateChanged = { [weak self] newState in
            Task { @MainActor in
                self?.localRuntimeState = newState
            }
        }
        if let url = Bundle.main.url(forResource: "xbrain_rules_block", withExtension: "md"),
           let text = try? String(contentsOf: url, encoding: .utf8),
           RulesBlockSource.isUsable(text) {
            self.rulesBlock = text
        }
    }

    public func t(_ key: String) -> String {
        L10n.t(key, lang: language)
    }

    public func startPolling() {
        registerPowerObserversIfNeeded()
        schedulePollLoop()
    }

    public func startLocalRuntimeIfNeeded() async {
        guard serverMode == .local else { return }
        let res = await localRuntime.start()
        localRuntimeState = res
        if case .running(_, let serverPort) = res {
            let localURL = "http://127.0.0.1:\(serverPort)"
            if serverURLString != localURL {
                serverURLString = localURL
            }
            await refreshOverview()
        }
    }

    public func stopLocalRuntime() {
        localRuntime.stop()
        localRuntimeState = .stopped
    }

    public func restartLocalRuntime() async {
        stopLocalRuntime()
        await startLocalRuntimeIfNeeded()
    }

    public func switchServerMode(to newMode: AppServerMode) {
        guard newMode != serverMode else { return }
        if serverMode == .remote && !serverURLString.isEmpty {
            defaults.set(serverURLString, forKey: "xb_remote_server_url")
        }
        serverMode = newMode
        if newMode == .remote {
            stopLocalRuntime()
            if let savedRemote = defaults.string(forKey: "xb_remote_server_url"), !savedRemote.isEmpty {
                serverURLString = savedRemote
            }
            Task { await refreshOverview() }
        } else {
            let localPort = localRuntime.activeServerPort
            serverURLString = "http://127.0.0.1:\(localPort)"
            Task { await startLocalRuntimeIfNeeded() }
        }
    }

    public func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
        let center = NSWorkspace.shared.notificationCenter
        if let sleepObserver {
            center.removeObserver(sleepObserver)
            self.sleepObserver = nil
        }
        if let wakeObserver {
            center.removeObserver(wakeObserver)
            self.wakeObserver = nil
        }
        if let appActiveObserver {
            NotificationCenter.default.removeObserver(appActiveObserver)
            self.appActiveObserver = nil
        }
    }

    public func updateWindowVisibility(_ visible: Bool) {
        let changed = (hasVisibleRegularWindow != visible)
        hasVisibleRegularWindow = visible
        if changed {
            schedulePollLoop(immediateRefresh: visible)
        }
    }

    private func registerPowerObserversIfNeeded() {
        let center = NSWorkspace.shared.notificationCenter
        if sleepObserver == nil {
            sleepObserver = center.addObserver(
                forName: NSWorkspace.willSleepNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.isSystemSleeping = true
                    self?.pollTask?.cancel()
                    self?.pollTask = nil
                }
            }
        }
        if wakeObserver == nil {
            wakeObserver = center.addObserver(
                forName: NSWorkspace.didWakeNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.isSystemSleeping = false
                    self?.schedulePollLoop(immediateRefresh: true)
                }
            }
        }
        if appActiveObserver == nil {
            appActiveObserver = NotificationCenter.default.addObserver(
                forName: NSApplication.didBecomeActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    guard let self,
                          self.hasVisibleRegularWindow,
                          !self.isSystemSleeping,
                          Date().timeIntervalSince(self.lastForegroundRefreshAt) >= 8.0 else {
                        return
                    }
                    self.lastForegroundRefreshAt = Date()
                    await self.refreshOverview(silent: true, forceContentRefresh: true)
                }
            }
        }
    }

    public func triggerManualRefresh() {
        lastForegroundRefreshAt = Date()
        Task { @MainActor [weak self] in
            await self?.refreshOverview(silent: false, forceContentRefresh: true)
        }
    }

    private func schedulePollLoop(immediateRefresh: Bool = true) {
        pollTask?.cancel()
        guard let seconds = PollingPolicy.intervalSeconds(
            hasVisibleRegularWindow: hasVisibleRegularWindow,
            isSystemSleeping: isSystemSleeping
        ) else {
            pollTask = nil
            return
        }
        pollTask = Task { [weak self] in
            if immediateRefresh {
                await self?.refreshOverview(silent: true)
            }
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(seconds))
                if Task.isCancelled { break }
                await self?.refreshOverview(silent: true)
            }
        }
    }

    public func refreshOverview(silent: Bool = false, forceContentRefresh: Bool = false) async {
        let shouldShowSpinner = !silent || overview == nil
        if shouldShowSpinner {
            isRefreshingOverview = true
        }
        defer {
            if shouldShowSpinner {
                isRefreshingOverview = false
            }
        }
        do {
            let ov = try await apiClient.fetchOverview()
            self.overview = ov
            self.connectionError = nil
            if let merges = try? await apiClient.listMergeProposals(status: "open", limit: 1) {  // non-fatal (older server: 404)
                self.pendingMergeProposals = merges.total
            }
            if let nodeMerges = try? await apiClient.listNodeMerges(status: "pending") {
                self.pendingNodeMerges = nodeMerges.count
            }
            if let remote = try? await apiClient.fetchRulesBlock() {
                self.rulesBlock = RulesBlockSource.choose(server: remote, bundled: self.rulesBlock) ?? self.rulesBlock
            }
            let fp = [
                ov.dataVersion,
                "\(ov.counts.truths)",
                "\(ov.counts.documents)",
                "\(ov.counts.pendingReviews)",
                "\(ov.counts.activeShortTermMemories)",
                "\(pendingMergeProposals)",
                "\(pendingNodeMerges)",
            ].joined(separator: "|")
            if forceContentRefresh {
                lastKnownDataFingerprint = fp
                silentRefreshTick &+= 1
            } else if !lastKnownDataFingerprint.isEmpty && fp != lastKnownDataFingerprint {
                lastKnownDataFingerprint = fp
                silentRefreshTick &+= 1
            } else if lastKnownDataFingerprint.isEmpty {
                lastKnownDataFingerprint = fp
            }
            onOverviewUpdated?(ov)
        } catch {
            self.connectionError = error.localizedDescription
            onOverviewUpdated?(nil)
        }
    }

    public func updateCounts(
        pendingReviews: Int? = nil,
        truths: Int? = nil,
        documents: Int? = nil,
        activeShortTermMemories: Int? = nil
    ) {
        guard let cur = overview else { return }
        let updated = OverviewResponse(
            status: cur.status,
            postgres: cur.postgres,
            nasMounted: cur.nasMounted,
            storageBackend: cur.storageBackend,
            storageOK: cur.storageOK,
            components: cur.components,
            alert: cur.alert,
            counts: OverviewCounts(
                truths: truths ?? cur.counts.truths,
                documents: documents ?? cur.counts.documents,
                pendingReviews: pendingReviews ?? cur.counts.pendingReviews,
                activeShortTermMemories: activeShortTermMemories ?? cur.counts.activeShortTermMemories
            ),
            cost7dUSD: cur.cost7dUSD,
            cost30dUSD: cur.cost30dUSD,
            cost7dByCurrency: cur.cost7dByCurrency,
            cost30dByCurrency: cur.cost30dByCurrency,
            ownerID: cur.ownerID,
            dataVersion: cur.dataVersion
        )
        self.overview = updated
        onOverviewUpdated?(updated)
    }

    public func setBreadcrumb(_ text: String?, monospaced: Bool = false) {
        activeBreadcrumbSubtitle = text
        activeBreadcrumbMonospaced = monospaced
    }

    public var parsedUnifiedSearch: UnifiedSearchQuery {
        UnifiedSearchParser.parse(unifiedSearchText, explicitScope: unifiedSearchScope)
    }

    public func scopedQuery(for scope: UnifiedSearchScope) -> String {
        let q = parsedUnifiedSearch
        return q.scope == scope ? q.keyword : ""
    }

    public func activateSearchScope(_ scope: UnifiedSearchScope, switchSection: Bool = true) {
        unifiedSearchScope = scope
        guard switchSection else { return }
        switch scope {
        case .all:
            break
        case .documents:
            selectedSection = .documents
        case .truths:
            selectedSection = .truths
        case .memories:
            selectedSection = .memories
        case .workingContext:
            selectedSection = .workingContext
        }
    }

    public func openConsole(section: ConsoleSection = .documents, truthsSubTab: Int? = nil) {
        self.selectedSection = section
        if let truthsSubTab {
            self.truthsSubTab = truthsSubTab
        }
        onOpenConsole?(section, truthsSubTab)
    }

    public func triggerNewForCurrentSection() {
        switch selectedSection {
        case .truths:
            showNewTruthSheet = true
        case .memories:
            showNewMemorySheet = true
        case .workingContext:
            showNewShortTermSheet = true
        default:
            selectedSection = .truths
            showNewTruthSheet = true
        }
    }

    public func openGovernance(tab: GovernanceTab) {
        self.governanceSubTab = GovernanceTab.visible(tab)
        openConsole(section: .governance, truthsSubTab: nil)
    }

    public func openDeepLink(_ link: ConsoleDeepLink) {
        pendingDeepLink = link
        switch link {
        case .explorer:
            openConsole(section: .explorer, truthsSubTab: nil)
        case .truth:
            openConsole(section: .truths, truthsSubTab: nil)
        case .shortTerm:
            openConsole(section: .workingContext, truthsSubTab: nil)
        case .memory:
            memoriesSubTab = 0
            openConsole(section: .memories, truthsSubTab: nil)
        case .document:
            openConsole(section: .documents, truthsSubTab: nil)
        }
    }

    public func openSettings() {
        onOpenSettings?()
    }

    public var launchAtLoginEnabled: Bool {
        SMAppService.mainApp.status == .enabled
    }

    public func setLaunchAtLogin(_ enabled: Bool) {
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
        } catch {
            self.lastSyncMessage = error.localizedDescription
        }
    }

    public func ensureBundledScannerInstalledIfNeeded() {
        let fm = FileManager.default
        let defaultPath = NSString(string: "~/.local/bin/xbrain-scan-sessions.py").expandingTildeInPath
        let expanded = NSString(string: scannerScriptPath).expandingTildeInPath
        guard expanded == defaultPath,
              !fm.fileExists(atPath: expanded),
              let src = Bundle.main.url(forResource: "scan_sessions", withExtension: "py"),
              fm.fileExists(atPath: src.path) else {
            return
        }
        let dstURL = URL(fileURLWithPath: expanded)
        try? fm.createDirectory(at: dstURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? fm.copyItem(at: src, to: dstURL)
        try? fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: dstURL.path)
    }

    public func syncLocalSessions() async {
        guard !isSyncingSessions else { return }
        isSyncingSessions = true
        lastSyncMessage = nil
        defer { isSyncingSessions = false }

        ensureBundledScannerInstalledIfNeeded()

        let expanded = NSString(string: scannerScriptPath).expandingTildeInPath
        let resolvedScanner: String
        if FileManager.default.fileExists(atPath: expanded) {
            resolvedScanner = expanded
        } else if let bundled = Bundle.main.url(forResource: "scan_sessions", withExtension: "py")?.path,
                  FileManager.default.fileExists(atPath: bundled)
        {
            resolvedScanner = bundled
        } else {
            lastSyncMessage = "Scanner not found: \(expanded)"
            return
        }

        let serverURL = serverURLString
        let pythonExecutable = FileManager.default.isExecutableFile(atPath: localRuntime.paths.pythonBin.path)
            ? localRuntime.paths.pythonBin.path
            : "/usr/bin/python3"
        let result: (Int32, String) = await Task.detached(priority: .utility) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: pythonExecutable)
            proc.arguments = [resolvedScanner, "--base-url", serverURL, "--min-idle-minutes", "1"]
            let pipe = Pipe()
            proc.standardOutput = pipe
            proc.standardError = pipe
            do {
                try proc.run()
                proc.waitUntilExit()
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                let out = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                return (proc.terminationStatus, out)
            } catch {
                return (-1, error.localizedDescription)
            }
        }.value

        if result.0 == 0 {
            let tail = result.1.components(separatedBy: "\n").last ?? "Sync complete"
            lastSyncMessage = tail
            await refreshOverview()
        } else {
            lastSyncMessage = "Sync failed (\(result.0)): \(result.1.prefix(160))"
        }
    }
}
