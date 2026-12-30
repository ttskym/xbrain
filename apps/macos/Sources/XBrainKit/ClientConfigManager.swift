import Foundation

public enum IntegrationTargetKind: String, CaseIterable, Identifiable, Sendable {
    case claudeCode
    case cursor
    case antigravity
    case codex
    case kimi
    case sessionScanner

    public var id: String { rawValue }
}

public enum IntegrationHealthStatus: String, Equatable, Sendable {
    case configured
    case needsRepair
    case notConfigured
}

public struct ConfigFileDiffPreview: Identifiable, Equatable, Sendable {
    public var id: String { path }
    public let path: String
    public let oldContent: String
    public let newContent: String
    public let isNewFile: Bool

    public init(path: String, oldContent: String, newContent: String, isNewFile: Bool) {
        self.path = path
        self.oldContent = oldContent
        self.newContent = newContent
        self.isNewFile = isNewFile
    }
}

public struct IntegrationTargetStatus: Identifiable, Equatable, Sendable {
    public var id: String { kind.rawValue }
    public let kind: IntegrationTargetKind
    public let status: IntegrationHealthStatus
    public let configPaths: [String]
    public let detail: String

    public init(
        kind: IntegrationTargetKind,
        status: IntegrationHealthStatus,
        configPaths: [String],
        detail: String
    ) {
        self.kind = kind
        self.status = status
        self.configPaths = configPaths
        self.detail = detail
    }
}

/// Non-invasive local detector, unified diff previewer, and `.bak`-safe installer for AI clients & scanner.
public struct ClientConfigManager: Sendable {
    public let homeDirectory: URL
    public let serverURL: String
    public let hostID: String
    public let scannerScriptPath: String
    /// The canonical rules block, injected by the caller (server-fetched, else the copy bundled at build
    /// time). This type keeps no copy of its own: the block has exactly one source, `scripts/xbrain_rules_block.md`.
    public let rulesBlock: String
    public let bundledScannerURL: URL?
    public let scanIntervalSeconds: Int

    public init(
        homeDirectory: URL = FileManager.default.homeDirectoryForCurrentUser,
        serverURL: String,
        hostID: String? = nil,
        scannerScriptPath: String = "~/.local/bin/xbrain-scan-sessions.py",
        rulesBlock: String,
        bundledScannerURL: URL? = nil,
        scanIntervalSeconds: Int = 1200
    ) {
        self.homeDirectory = homeDirectory
        let trimmedURL = serverURL.trimmingCharacters(in: .whitespacesAndNewlines)
        self.serverURL = trimmedURL.hasSuffix("/") ? String(trimmedURL.dropLast()) : trimmedURL
        let cleanHost = (hostID ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.hostID = cleanHost.isEmpty ? Self.defaultHostID : cleanHost
        self.scannerScriptPath = NSString(string: scannerScriptPath).expandingTildeInPath
        self.rulesBlock = rulesBlock.trimmingCharacters(in: .whitespacesAndNewlines)
        self.bundledScannerURL = bundledScannerURL
        self.scanIntervalSeconds = max(300, scanIntervalSeconds)
    }

    private var mcpEndpointURL: String { "\(serverURL)/mcp" }

    /// Host id in the scanner's canonical form — `scutil --get LocalHostName` ("MacBook"), the same source
    /// `scan_sessions.py` uses. The kernel host name ("MacBook.local") names the same machine differently;
    /// treating that difference as drift made the app offer a "repair" that would have renamed the scanner.
    public static let defaultHostID: String = {
        if let name = localHostName() { return name }
        let host = ProcessInfo.processInfo.hostName
        return String(host.split(separator: ".").first ?? Substring(host))
    }()

    static func localHostName() -> String? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/scutil")
        process.arguments = ["--get", "LocalHostName"]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = Pipe()
        do { try process.run() } catch { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        let name = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return process.terminationStatus == 0 && !name.isEmpty ? name : nil
    }

    /// Key/value view of a `client.env`, parsed the way `scan_sessions.py` does (quotes and blanks stripped),
    /// so "same meaning" is never reported as drift.
    public static func normalizedEnv(_ text: String) -> [String: String] {
        var out: [String: String] = [:]
        for rawLine in text.split(whereSeparator: \.isNewline) {
            let line = rawLine.trimmingCharacters(in: .whitespaces)
            guard !line.isEmpty, !line.hasPrefix("#"), let eq = line.firstIndex(of: "=") else { continue }
            let key = line[..<eq].trimmingCharacters(in: .whitespaces)
            var value = line[line.index(after: eq)...].trimmingCharacters(in: .whitespaces)
            for quote in [Character("\""), Character("'")] where value.count >= 2 && value.first == quote && value.last == quote {
                value = String(value.dropFirst().dropLast())
            }
            out[key] = value
        }
        return out
    }

    private var legacyScannerPlistURL: URL {
        homeDirectory.appendingPathComponent("Library/LaunchAgents/com.homebrain.session-scan.plist")
    }

    private var legacyClientEnvURL: URL {
        homeDirectory.appendingPathComponent(".config/homebrain/client.env")
    }

    /// `bootstrap_client.sh` installs the scanner under the pre-rename names (`com.homebrain.session-scan`,
    /// `~/.config/homebrain/client.env`). While that plist exists the scanner is managed in place, so
    /// "configure" can never install a second launchd job next to the one that is already running.
    public var usesLegacyScannerNaming: Bool {
        FileManager.default.fileExists(atPath: legacyScannerPlistURL.path)
    }

    // MARK: - Public API

    public func inspectAll() -> [IntegrationTargetStatus] {
        IntegrationTargetKind.allCases.map { inspect($0) }
    }

    public func inspect(_ kind: IntegrationTargetKind) -> IntegrationTargetStatus {
        let previews = previewChanges(for: kind)
        let paths = previews.map(\.path)
        let fm = FileManager.default
        let anyExists = paths.contains { fm.fileExists(atPath: $0) }
        let needsChange = previews.contains { $0.oldContent != $0.newContent }

        if !needsChange {
            return IntegrationTargetStatus(
                kind: kind,
                status: .configured,
                configPaths: paths,
                detail: detail(for: .configured)
            )
        }
        if !anyExists {
            return IntegrationTargetStatus(
                kind: kind,
                status: .notConfigured,
                configPaths: paths,
                detail: detail(for: .notConfigured)
            )
        }
        return IntegrationTargetStatus(
            kind: kind,
            status: .needsRepair,
            configPaths: paths,
            detail: detail(for: .needsRepair)
        )
    }

    private func detail(for status: IntegrationHealthStatus) -> String {
        guard usesLegacyScannerNaming else {
            switch status {
            case .configured: return "MCP & rules synced"
            case .needsRepair: return "Config drift or legacy block detected"
            case .notConfigured: return "Not configured"
            }
        }
        switch status {
        case .configured: return "Connected (legacy naming)"
        case .needsRepair: return "Legacy-named scanner needs its env refreshed"
        case .notConfigured: return "Legacy-named scanner has no client.env"
        }
    }

    public func previewChanges(for kind: IntegrationTargetKind) -> [ConfigFileDiffPreview] {
        switch kind {
        case .claudeCode:
            return [
                previewJSONServerFile(
                    at: homeDirectory.appendingPathComponent(".claude.json"),
                    urlField: "url",
                    includeTypeHTTP: true
                ),
                previewMarkdownRulesFile(at: homeDirectory.appendingPathComponent(".claude/CLAUDE.md")),
            ]
        case .cursor:
            return [
                previewJSONServerFile(
                    at: homeDirectory.appendingPathComponent(".cursor/mcp.json"),
                    urlField: "url",
                    includeTypeHTTP: false
                ),
                previewCursorRuleFile(at: homeDirectory.appendingPathComponent(".cursor/rules/xbrain.mdc")),
            ]
        case .antigravity:
            return [
                previewJSONServerFile(
                    at: homeDirectory.appendingPathComponent(".gemini/antigravity/mcp_config.json"),
                    urlField: "serverUrl",
                    includeTypeHTTP: false
                ),
                previewMarkdownRulesFile(at: homeDirectory.appendingPathComponent(".gemini/GEMINI.md")),
            ]
        case .codex:
            return [
                previewCodexTOMLFile(at: homeDirectory.appendingPathComponent(".codex/config.toml")),
                previewMarkdownRulesFile(at: homeDirectory.appendingPathComponent(".codex/AGENTS.md")),
            ]
        case .kimi:
            return [
                previewJSONServerFile(
                    at: homeDirectory.appendingPathComponent(".kimi-code/mcp.json"),
                    urlField: "url",
                    includeTypeHTTP: false
                ),
                previewMarkdownRulesFile(at: homeDirectory.appendingPathComponent(".kimi-code/AGENTS.md")),
            ]
        case .sessionScanner:
            if usesLegacyScannerNaming {
                return [previewClientEnvFile(at: legacyClientEnvURL, legacy: true)]
            }
            return [
                previewClientEnvFile(at: homeDirectory.appendingPathComponent(".config/xbrain/client.env"), legacy: false),
                previewScannerLaunchAgent(at: homeDirectory.appendingPathComponent("Library/LaunchAgents/dev.xbrain.scan-sessions.plist")),
            ]
        }
    }

    public func applyChanges(for kind: IntegrationTargetKind) throws {
        let previews = previewChanges(for: kind)
        let fm = FileManager.default
        if kind == .sessionScanner,
           !usesLegacyScannerNaming,
           let src = bundledScannerURL,
           fm.fileExists(atPath: src.path),
           !fm.fileExists(atPath: scannerScriptPath)
        {
            let dstURL = URL(fileURLWithPath: scannerScriptPath)
            try fm.createDirectory(at: dstURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            try fm.copyItem(at: src, to: dstURL)
            try? fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: dstURL.path)
        }
        for item in previews where item.oldContent != item.newContent {
            let url = URL(fileURLWithPath: item.path)
            let parent = url.deletingLastPathComponent()
            try fm.createDirectory(at: parent, withIntermediateDirectories: true)
            if fm.fileExists(atPath: item.path) {
                let backupURL = URL(fileURLWithPath: item.path + ".bak")
                if fm.fileExists(atPath: backupURL.path) {
                    try fm.removeItem(at: backupURL)
                }
                try fm.copyItem(at: url, to: backupURL)
            }
            try item.newContent.write(to: url, atomically: true, encoding: .utf8)
        }
    }

    // MARK: - Generators

    private func readExisting(_ url: URL) -> (String, Bool) {
        guard FileManager.default.fileExists(atPath: url.path),
              let content = try? String(contentsOf: url, encoding: .utf8)
        else {
            return ("", true)
        }
        return (content, false)
    }

    private func previewJSONServerFile(
        at url: URL,
        urlField: String,
        includeTypeHTTP: Bool
    ) -> ConfigFileDiffPreview {
        let (oldText, isNew) = readExisting(url)
        var root: [String: Any] = [:]
        if !oldText.isEmpty,
           let data = oldText.data(using: .utf8),
           let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        {
            root = parsed
        }
        var servers = (root["mcpServers"] as? [String: Any]) ?? [:]
        // Preserve existing valid homebrain/xbrain entry if URL already matches
        let existingEntry = (servers["xbrain"] as? [String: Any]) ?? (servers["homebrain"] as? [String: Any])
        let existingURL = (existingEntry?[urlField] as? String) ?? (existingEntry?["url"] as? String) ?? (existingEntry?["serverUrl"] as? String)
        if existingURL == mcpEndpointURL && !oldText.isEmpty {
            return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: oldText, isNewFile: isNew)
        }

        var entry: [String: Any] = [urlField: mcpEndpointURL]
        if includeTypeHTTP {
            entry["type"] = "http"
        }
        let targetKey = servers["homebrain"] != nil ? "homebrain" : "xbrain"
        servers[targetKey] = entry
        root["mcpServers"] = servers

        let encoded = (try? JSONSerialization.data(withJSONObject: root, options: [.prettyPrinted, .sortedKeys])) ?? Data()
        var newText = String(data: encoded, encoding: .utf8) ?? "{}"
        if !newText.hasSuffix("\n") { newText += "\n" }
        return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: newText, isNewFile: isNew)
    }

    private func previewMarkdownRulesFile(at url: URL) -> ConfigFileDiffPreview {
        let (oldText, isNew) = readExisting(url)
        let block = rulesBlock
        guard RulesBlockSource.isUsable(block) else {
            return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: oldText, isNewFile: isNew)
        }
        var newText: String

        if let range = regexRange(in: oldText, pattern: #"<!-- XBRAIN:START -->[\s\S]*?<!-- XBRAIN:END -->"#) {
            newText = oldText.replacingCharacters(in: range, with: block)
        } else if let range = regexRange(in: oldText, pattern: #"<!-- HOMEBRAIN:START -->[\s\S]*?<!-- HOMEBRAIN:END -->"#) {
            newText = oldText.replacingCharacters(in: range, with: block)
        } else if let range = regexRange(in: oldText, pattern: #"## (?:xBrain|HomeBrain) Knowledge Base Routing Rules[\s\S]*?(?=\n## |\Z)"#) {
            newText = oldText.replacingCharacters(in: range, with: block)
        } else if !oldText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            newText = block + "\n\n" + oldText.trimmingCharacters(in: .newlines) + "\n"
        } else {
            newText = block + "\n"
        }
        if !newText.hasSuffix("\n") { newText += "\n" }
        return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: newText, isNewFile: isNew)
    }

    private func previewCursorRuleFile(at url: URL) -> ConfigFileDiffPreview {
        let (oldText, isNew) = readExisting(url)
        let header = """
        ---
        description: xBrain cross-session memory & knowledge base routing rules
        alwaysApply: true
        ---

        """
        guard RulesBlockSource.isUsable(rulesBlock) else {
            return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: oldText, isNewFile: isNew)
        }
        let newText = header + rulesBlock + "\n"
        return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: newText, isNewFile: isNew)
    }

    private func previewCodexTOMLFile(at url: URL) -> ConfigFileDiffPreview {
        let (oldText, isNew) = readExisting(url)
        if oldText.contains("[mcp_servers.xbrain]") && oldText.contains(mcpEndpointURL) {
            return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: oldText, isNewFile: isNew)
        }
        let section = """
        [mcp_servers.xbrain]
        url = "\(mcpEndpointURL)"
        """
        var newText: String
        if let range = regexRange(in: oldText, pattern: #"\[mcp_servers\.(?:xbrain|homebrain)\][\s\S]*?(?=\n\[|\Z)"#) {
            newText = oldText.replacingCharacters(in: range, with: section)
        } else if !oldText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            newText = oldText.trimmingCharacters(in: .newlines) + "\n\n" + section + "\n"
        } else {
            newText = section + "\n"
        }
        if !newText.hasSuffix("\n") { newText += "\n" }
        return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: newText, isNewFile: isNew)
    }

    private func previewClientEnvFile(at url: URL, legacy: Bool) -> ConfigFileDiffPreview {
        let (oldText, isNew) = readExisting(url)
        let keys = legacy ? ("HOMEBRAIN_HOST_ID", "HOMEBRAIN_URL") : ("XBRAIN_HOST_ID", "XBRAIN_URL")
        let other = legacy ? "XBRAIN_HOST_ID" : "HOMEBRAIN_HOST_ID"
        // A scanner that already has an identity keeps it: only the URL follows the app's settings.
        // Rewriting the host id here would turn "repair" into a silent change of device identity.
        let existing = Self.normalizedEnv(oldText)
        let host = [existing[keys.0], existing[other]].compactMap { $0 }.first { !$0.isEmpty } ?? hostID
        let newText = "\(keys.0)=\(host)\n\(keys.1)=\(serverURL)\n"
        if Self.normalizedEnv(oldText) == Self.normalizedEnv(newText) {
            return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: oldText, isNewFile: isNew)
        }
        return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: newText, isNewFile: isNew)
    }

    private func previewScannerLaunchAgent(at url: URL) -> ConfigFileDiffPreview {
        let (oldText, isNew) = readExisting(url)
        let newText = """
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0">
        <dict>
          <key>Label</key>
          <string>dev.xbrain.scan-sessions</string>
          <key>ProgramArguments</key>
          <array>
            <string>/usr/bin/python3</string>
            <string>\(scannerScriptPath)</string>
            <string>--mode</string>
            <string>live</string>
            <string>--min-idle-minutes</string>
            <string>20</string>
          </array>
          <key>StartInterval</key>
          <integer>\(scanIntervalSeconds)</integer>
          <key>RunAtLoad</key>
          <true/>
          <key>StandardOutPath</key>
          <string>/tmp/xbrain-session-scan.log</string>
          <key>StandardErrorPath</key>
          <string>/tmp/xbrain-session-scan.log</string>
        </dict>
        </plist>
        """ + "\n"
        return ConfigFileDiffPreview(path: url.path, oldContent: oldText, newContent: newText, isNewFile: isNew)
    }

    private func regexRange(in text: String, pattern: String) -> Range<String.Index>? {
        guard let regex = try? NSRegularExpression(pattern: pattern, options: []) else { return nil }
        let nsRange = NSRange(text.startIndex..<text.endIndex, in: text)
        guard let match = regex.firstMatch(in: text, options: [], range: nsRange) else { return nil }
        return Range(match.range, in: text)
    }
}
