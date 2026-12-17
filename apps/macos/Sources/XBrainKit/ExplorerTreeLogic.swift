import Foundation

public struct ExplorerTreeNode: Identifiable, Equatable, Sendable {
    public var id: String { entityPath }
    public let name: String
    public let entityPath: String
    public let depth: Int
    public let counts: [String: Int]
    public let total: Int
    public let aliases: [String]
    public let children: [ExplorerTreeNode]
    public let isInbox: Bool

    public init(
        name: String,
        entityPath: String,
        depth: Int,
        counts: [String: Int],
        total: Int,
        aliases: [String] = [],
        children: [ExplorerTreeNode] = [],
        isInbox: Bool = false
    ) {
        self.name = name
        self.entityPath = entityPath
        self.depth = depth
        self.counts = counts
        self.total = total
        self.aliases = aliases
        self.children = children
        self.isInbox = isInbox
    }
}

public enum ExplorerTreeBuilder {
    public static func build(
        from nodes: [TreeNodeItem],
        filterText: String = "",
        kindFilter: String? = nil
    ) -> [ExplorerTreeNode] {
        var byPath: [String: TreeNodeItem] = [:]
        for item in nodes {
            let clean = item.entityPath.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
            guard !clean.isEmpty else { continue }
            byPath[clean] = item
        }

        // Ensure intermediate ancestor nodes exist so the tree never drops orphans.
        for path in Array(byPath.keys) {
            let parts = path.split(separator: "/").map(String.init)
            var prefix = ""
            for (idx, part) in parts.enumerated() {
                prefix = prefix.isEmpty ? part : "\(prefix)/\(part)"
                if byPath[prefix] == nil {
                    byPath[prefix] = TreeNodeItem(entityPath: prefix, depth: idx + 1, counts: [:], total: 0, aliases: [])
                }
            }
        }

        var childrenMap: [String: [String]] = [:]
        var roots: [String] = []
        for path in byPath.keys {
            if let slash = path.lastIndex(of: "/") {
                let parent = String(path[..<slash])
                childrenMap[parent, default: []].append(path)
            } else {
                roots.append(path)
            }
        }

        let cleanFilter = filterText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let cleanKind = kindFilter?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        func buildSubtree(_ path: String) -> ExplorerTreeNode? {
            guard let item = byPath[path] else { return nil }
            let childNodes = (childrenMap[path] ?? [])
                .compactMap(buildSubtree)
                .sorted { lhs, rhs in
                    if lhs.isInbox != rhs.isInbox { return lhs.isInbox }
                    return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
                }

            let name = path.split(separator: "/").last.map(String.init) ?? path
            let isInbox = (path == "inbox")
            let matchesText: Bool
            if cleanFilter.isEmpty {
                matchesText = true
            } else {
                matchesText = path.lowercased().contains(cleanFilter)
                    || item.aliases.contains(where: { $0.lowercased().contains(cleanFilter) })
            }

            let matchesKind: Bool
            if let k = cleanKind, !k.isEmpty {
                matchesKind = (item.counts[k] ?? 0) > 0
            } else {
                matchesKind = true
            }

            let selfMatches = matchesText && matchesKind
            if !selfMatches && childNodes.isEmpty {
                return nil
            }

            return ExplorerTreeNode(
                name: name,
                entityPath: path,
                depth: item.depth,
                counts: item.counts,
                total: item.total,
                aliases: item.aliases,
                children: childNodes,
                isInbox: isInbox
            )
        }

        return roots
            .compactMap(buildSubtree)
            .sorted { lhs, rhs in
                if lhs.isInbox != rhs.isInbox { return lhs.isInbox }
                return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
            }
    }
}

public enum QuickBarScopeParser {
    /// Extract leading `@<scope> <query>` prefix from QuickBar search input.
    public static func extractScopePrefix(_ raw: String) -> (scope: String?, query: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("@") else {
            return (nil, trimmed)
        }
        let afterAt = String(trimmed.dropFirst())
        guard let wsIdx = afterAt.firstIndex(where: { $0.isWhitespace }) else {
            return (nil, trimmed)
        }
        let scope = String(afterAt[..<wsIdx]).trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
        let rest = String(afterAt[wsIdx...]).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !scope.isEmpty, !rest.isEmpty else {
            return (nil, trimmed)
        }
        return (scope, rest)
    }
}

public enum PathEncoding {
    /// Encode each `/`-separated path segment while preserving `/` for FastAPI `{...:path}` routes.
    public static func encodeEntityPath(_ raw: String) -> String {
        let allowed = CharacterSet.urlPathAllowed.subtracting(CharacterSet(charactersIn: "?#%"))
        return raw
            .split(separator: "/", omittingEmptySubsequences: false)
            .map { seg in
                String(seg).addingPercentEncoding(withAllowedCharacters: allowed) ?? String(seg)
            }
            .joined(separator: "/")
    }
}
