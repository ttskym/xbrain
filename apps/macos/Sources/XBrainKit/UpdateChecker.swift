import Foundation

public enum UpdateChannel: String, CaseIterable, Codable, Sendable {
    case stable
    case alpha
}

public struct SemanticVersion: Comparable, Equatable, Sendable {
    public let major: Int
    public let minor: Int
    public let patch: Int
    public let prerelease: String?

    public init?(_ raw: String) {
        let trimmed = raw
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .replacingOccurrences(of: #"^v"#, with: "", options: .regularExpression)
        let splitPre = trimmed.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false)
        let coreStr = splitPre.first.map(String.init) ?? ""
        let preStr = splitPre.count > 1 ? String(splitPre[1]).trimmingCharacters(in: .whitespacesAndNewlines) : nil

        let parts = coreStr.split(separator: ".").compactMap { Int($0) }
        guard !parts.isEmpty else { return nil }
        self.major = parts[0]
        self.minor = parts.count > 1 ? parts[1] : 0
        self.patch = parts.count > 2 ? parts[2] : 0
        self.prerelease = (preStr?.isEmpty == false) ? preStr : nil
    }

    public var stringValue: String {
        if let prerelease {
            return "\(major).\(minor).\(patch)-\(prerelease)"
        }
        return "\(major).\(minor).\(patch)"
    }

    public static func < (lhs: SemanticVersion, rhs: SemanticVersion) -> Bool {
        if lhs.major != rhs.major { return lhs.major < rhs.major }
        if lhs.minor != rhs.minor { return lhs.minor < rhs.minor }
        if lhs.patch != rhs.patch { return lhs.patch < rhs.patch }

        switch (lhs.prerelease, rhs.prerelease) {
        case (nil, nil):
            return false
        case (nil, .some):
            return false
        case (.some, nil):
            return true
        case (.some(let lPre), .some(let rPre)):
            let lParts = lPre.split(separator: ".").map(String.init)
            let rParts = rPre.split(separator: ".").map(String.init)
            for idx in 0..<min(lParts.count, rParts.count) {
                let lSeg = lParts[idx]
                let rSeg = rParts[idx]
                if let lInt = Int(lSeg), let rInt = Int(rSeg) {
                    if lInt != rInt { return lInt < rInt }
                } else if lSeg != rSeg {
                    return lSeg < rSeg
                }
            }
            return lParts.count < rParts.count
        }
    }
}

public enum UpdateCheckResult: Equatable, Sendable {
    case upToDate(current: String)
    case updateAvailable(latest: String, releaseURL: URL?)
    case unavailable(reason: String)
}

public final class UpdateChecker: @unchecked Sendable {
    private let session: URLSession
    private let endpointURL: URL
    private let channel: UpdateChannel

    public init(
        session: URLSession = .shared,
        endpointURL: URL = URL(string: "https://api.github.com/repos/ttskym/xbrain/releases?per_page=10")!,
        channel: UpdateChannel = .alpha
    ) {
        self.session = session
        self.endpointURL = endpointURL
        self.channel = channel
    }

    public func check(currentVersion: String) async -> UpdateCheckResult {
        var req = URLRequest(url: endpointURL)
        req.timeoutInterval = 8
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        req.setValue("xBrain-macOS/\(currentVersion)", forHTTPHeaderField: "User-Agent")

        do {
            let (data, resp) = try await session.data(for: req)
            guard let http = resp as? HTTPURLResponse else {
                return .unavailable(reason: "Invalid response")
            }
            if http.statusCode == 404 {
                return .unavailable(reason: "No public release published yet")
            }
            guard (200..<300).contains(http.statusCode) else {
                return .unavailable(reason: "HTTP \(http.statusCode)")
            }
            guard let localVer = SemanticVersion(currentVersion) else {
                return .unavailable(reason: "Invalid local version")
            }

            let obj = try JSONSerialization.jsonObject(with: data)
            let items: [[String: Any]]
            if let arr = obj as? [[String: Any]] {
                items = arr
            } else if let single = obj as? [String: Any] {
                items = [single]
            } else {
                return .unavailable(reason: "Invalid release metadata")
            }

            var best: (ver: SemanticVersion, url: URL?)?
            for item in items {
                if (item["draft"] as? Bool) == true { continue }
                guard let tag = item["tag_name"] as? String,
                      let remoteVer = SemanticVersion(tag)
                else { continue }

                let isPre = (item["prerelease"] as? Bool) == true || remoteVer.prerelease != nil
                if channel == .stable && isPre { continue }

                let htmlURL = (item["html_url"] as? String).flatMap(URL.init(string:))
                if let currentBest = best {
                    if remoteVer > currentBest.ver {
                        best = (remoteVer, htmlURL)
                    }
                } else {
                    best = (remoteVer, htmlURL)
                }
            }

            guard let candidate = best else {
                return .unavailable(reason: "No matching release found")
            }
            if candidate.ver > localVer {
                return .updateAvailable(latest: candidate.ver.stringValue, releaseURL: candidate.url)
            }
            return .upToDate(current: localVer.stringValue)
        } catch {
            return .unavailable(reason: error.localizedDescription)
        }
    }
}

public enum ServerCompatibilityStatus: Equatable, Sendable {
    case compatible
    case serverOutdated(server: String, client: String)
    case unknown
}

public enum ServerVersionCompatibility {
    public static func evaluate(
        serverVersion: String?,
        apiVersion: String?,
        clientVersion: String
    ) -> ServerCompatibilityStatus {
        guard let rawServer = serverVersion?.trimmingCharacters(in: .whitespacesAndNewlines),
              !rawServer.isEmpty,
              let remote = SemanticVersion(rawServer),
              let local = SemanticVersion(clientVersion)
        else {
            return .unknown
        }

        if let api = apiVersion?.trimmingCharacters(in: .whitespacesAndNewlines),
           !api.isEmpty,
           api != "1" {
            return .serverOutdated(server: remote.stringValue, client: local.stringValue)
        }

        if remote < local {
            return .serverOutdated(server: remote.stringValue, client: local.stringValue)
        }
        return .compatible
    }
}
