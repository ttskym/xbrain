import Foundation

public enum MermaidDiagram: Equatable, Sendable {
    case flowchart(MermaidFlowchart)
    case sequence(MermaidSequence)
}

public enum MermaidFlowDirection: String, Equatable, Sendable {
    case topDown = "TD"
    case bottomTop = "BT"
    case leftRight = "LR"
    case rightLeft = "RL"
}

public enum MermaidNodeShape: Equatable, Sendable {
    case rectangle
    case rounded
    case stadium
    case diamond
    case circle
}

public struct MermaidNode: Equatable, Identifiable, Sendable {
    public let id: String
    public let label: String
    public let shape: MermaidNodeShape
    public let subgraphID: String?
    public let layer: Int
    public let orderInLayer: Int
}

public struct MermaidEdge: Equatable, Identifiable, Sendable {
    public let id: Int
    public let from: String
    public let to: String
    public let label: String?
    public let dashed: Bool
}

public struct MermaidSubgraph: Equatable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let nodeIDs: [String]
}

public struct MermaidFlowchart: Equatable, Sendable {
    public let direction: MermaidFlowDirection
    public let nodes: [MermaidNode]
    public let edges: [MermaidEdge]
    public let subgraphs: [MermaidSubgraph]
}

public struct MermaidParticipant: Equatable, Identifiable, Sendable {
    public let id: String
    public let label: String
}

public struct MermaidSequenceMessage: Equatable, Identifiable, Sendable {
    public let id: Int
    public let from: String
    public let to: String
    public let label: String
    public let dashed: Bool
}

public struct MermaidSequence: Equatable, Sendable {
    public let participants: [MermaidParticipant]
    public let messages: [MermaidSequenceMessage]
}

public enum MermaidParser {
    public static func parse(_ source: String) -> MermaidDiagram? {
        let rawLines = source
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .split(separator: "\n", omittingEmptySubsequences: false)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty && !$0.hasPrefix("%%") }

        guard let header = rawLines.first else { return nil }
        let lowerHeader = header.lowercased()

        if lowerHeader.hasPrefix("flowchart") || lowerHeader.hasPrefix("graph") {
            return parseFlowchart(header: header, bodyLines: Array(rawLines.dropFirst()))
        }
        if lowerHeader.hasPrefix("sequencediagram") {
            return parseSequence(bodyLines: Array(rawLines.dropFirst()))
        }
        return nil
    }

    // MARK: - Flowchart

    private static func parseFlowchart(header: String, bodyLines: [String]) -> MermaidDiagram? {
        let tokens = header.split(whereSeparator: { $0.isWhitespace }).map(String.init)
        let rawDir = tokens.count > 1 ? tokens[1].uppercased() : "TD"
        let direction: MermaidFlowDirection = switch rawDir {
        case "LR": .leftRight
        case "RL": .rightLeft
        case "BT": .bottomTop
        default: .topDown
        }

        struct MutableNode {
            let id: String
            var label: String
            var shape: MermaidNodeShape
            var subgraphID: String?
        }

        var nodeOrder: [String] = []
        var nodeMap: [String: MutableNode] = [:]
        var edges: [MermaidEdge] = []
        var subgraphs: [(id: String, title: String, nodes: [String])] = []
        var subgraphStack: [Int] = []

        func registerNode(id: String, label: String?, shape: MermaidNodeShape?, currentSubgraphID: String?) {
            if var existing = nodeMap[id] {
                if let label, !label.isEmpty { existing.label = label }
                if let shape, existing.shape == .rectangle && shape != .rectangle { existing.shape = shape }
                if existing.subgraphID == nil, let currentSubgraphID { existing.subgraphID = currentSubgraphID }
                nodeMap[id] = existing
            } else {
                nodeOrder.append(id)
                nodeMap[id] = MutableNode(
                    id: id,
                    label: label ?? id,
                    shape: shape ?? .rectangle,
                    subgraphID: currentSubgraphID
                )
            }
            if let topIdx = subgraphStack.last, !subgraphs[topIdx].nodes.contains(id) {
                subgraphs[topIdx].nodes.append(id)
            }
        }

        for line in bodyLines {
            let lower = line.lowercased()
            if lower.hasPrefix("classdef ") || lower.hasPrefix("class ") || lower.hasPrefix("style ") || lower.hasPrefix("linkstyle ") {
                continue
            }
            if lower.hasPrefix("subgraph ") {
                let rest = String(line.dropFirst("subgraph ".count)).trimmingCharacters(in: .whitespaces)
                let (sgID, sgTitle) = parseSubgraphHeader(rest, fallbackIndex: subgraphs.count + 1)
                subgraphs.append((id: sgID, title: sgTitle, nodes: []))
                subgraphStack.append(subgraphs.count - 1)
                continue
            }
            if lower == "end" {
                _ = subgraphStack.popLast()
                continue
            }

            let activeSG = subgraphStack.last.map { subgraphs[$0].id }
            if let edgeMatch = parseEdgeStatement(line) {
                let fromSpec = parseNodeToken(edgeMatch.fromToken)
                let toSpec = parseNodeToken(edgeMatch.toToken)
                registerNode(id: fromSpec.id, label: fromSpec.label, shape: fromSpec.shape, currentSubgraphID: activeSG)
                registerNode(id: toSpec.id, label: toSpec.label, shape: toSpec.shape, currentSubgraphID: activeSG)
                edges.append(
                    MermaidEdge(
                        id: edges.count,
                        from: fromSpec.id,
                        to: toSpec.id,
                        label: edgeMatch.label,
                        dashed: edgeMatch.dashed
                    )
                )
                continue
            }

            let single = parseNodeToken(line)
            if !single.id.isEmpty {
                registerNode(id: single.id, label: single.label, shape: single.shape, currentSubgraphID: activeSG)
            }
        }

        guard !nodeOrder.isEmpty else { return nil }

        // Topological layer assignment (BFS / longest-path)
        var indegree: [String: Int] = Dictionary(uniqueKeysWithValues: nodeOrder.map { ($0, 0) })
        var adj: [String: [String]] = [:]
        for edge in edges where edge.from != edge.to {
            adj[edge.from, default: []].append(edge.to)
            indegree[edge.to, default: 0] += 1
        }

        var layerOf: [String: Int] = Dictionary(uniqueKeysWithValues: nodeOrder.map { ($0, 0) })
        var queue = nodeOrder.filter { (indegree[$0] ?? 0) == 0 }
        if queue.isEmpty, let first = nodeOrder.first {
            queue = [first]
        }
        var visited = Set<String>()
        var head = 0
        while head < queue.count {
            let u = queue[head]
            head += 1
            visited.insert(u)
            let nextLayer = (layerOf[u] ?? 0) + 1
            for v in adj[u] ?? [] {
                if nextLayer > (layerOf[v] ?? 0) && nextLayer <= nodeOrder.count {
                    layerOf[v] = nextLayer
                }
                indegree[v, default: 0] -= 1
                if (indegree[v] ?? 0) <= 0 && !visited.contains(v) && !queue.contains(v) {
                    queue.append(v)
                }
            }
        }

        var layerCounts: [Int: Int] = [:]
        let builtNodes: [MermaidNode] = nodeOrder.map { id in
            let m = nodeMap[id]!
            let layer = layerOf[id] ?? 0
            let order = layerCounts[layer, default: 0]
            layerCounts[layer] = order + 1
            return MermaidNode(
                id: m.id,
                label: m.label,
                shape: m.shape,
                subgraphID: m.subgraphID,
                layer: layer,
                orderInLayer: order
            )
        }

        let builtSubgraphs = subgraphs.map { MermaidSubgraph(id: $0.id, title: $0.title, nodeIDs: $0.nodes) }
        return .flowchart(
            MermaidFlowchart(
                direction: direction,
                nodes: builtNodes,
                edges: edges,
                subgraphs: builtSubgraphs
            )
        )
    }

    private static func parseSubgraphHeader(_ raw: String, fallbackIndex: Int) -> (String, String) {
        if let openBracket = raw.firstIndex(of: "["), raw.hasSuffix("]") {
            let id = String(raw[..<openBracket]).trimmingCharacters(in: .whitespaces)
            let innerStart = raw.index(after: openBracket)
            let innerEnd = raw.index(before: raw.endIndex)
            let title = cleanLabel(String(raw[innerStart..<innerEnd]))
            return (id.isEmpty ? "sg_\(fallbackIndex)" : id, title.isEmpty ? id : title)
        }
        let cleaned = cleanLabel(raw)
        let id = cleaned.replacingOccurrences(of: " ", with: "_")
        return (id.isEmpty ? "sg_\(fallbackIndex)" : id, cleaned.isEmpty ? "Group \(fallbackIndex)" : cleaned)
    }

    private static func parseEdgeStatement(_ line: String) -> (fromToken: String, toToken: String, label: String?, dashed: Bool)? {
        let patterns = [
            "-.->",
            "==>",
            "<-->",
            "-->",
            "---",
        ]
        for arrow in patterns {
            if let range = line.range(of: arrow) {
                let left = String(line[..<range.lowerBound]).trimmingCharacters(in: .whitespaces)
                var right = String(line[range.upperBound...]).trimmingCharacters(in: .whitespaces)
                var label: String? = nil

                if right.hasPrefix("|"), let endPipe = right.dropFirst().firstIndex(of: "|") {
                    let lbl = String(right[right.index(after: right.startIndex)..<endPipe])
                    label = cleanLabel(lbl)
                    right = String(right[right.index(after: endPipe)...]).trimmingCharacters(in: .whitespaces)
                }
                guard !left.isEmpty, !right.isEmpty else { return nil }
                return (left, right, label, arrow == "-.->")
            }
        }
        return nil
    }

    private static func parseNodeToken(_ raw: String) -> (id: String, label: String?, shape: MermaidNodeShape?) {
        let trimmed = raw.trimmingCharacters(in: .whitespaces)
        let delimiters: [(open: String, close: String, shape: MermaidNodeShape)] = [
            ("([", "])", .stadium),
            ("((", "))", .circle),
            ("[", "]", .rectangle),
            ("(", ")", .rounded),
            ("{", "}", .diamond),
        ]
        for (open, close, shape) in delimiters {
            if let openRange = trimmed.range(of: open), trimmed.hasSuffix(close) {
                let id = String(trimmed[..<openRange.lowerBound]).trimmingCharacters(in: .whitespaces)
                let labelRaw = String(trimmed[openRange.upperBound..<trimmed.index(trimmed.endIndex, offsetBy: -close.count)])
                let label = cleanLabel(labelRaw)
                return (id, label.isEmpty ? id : label, shape)
            }
        }
        let cleanID = trimmed.split(whereSeparator: { $0.isWhitespace || $0 == ";" }).first.map(String.init) ?? trimmed
        return (cleanID, nil, nil)
    }

    // MARK: - Sequence Diagram

    private static func parseSequence(bodyLines: [String]) -> MermaidDiagram? {
        var participantOrder: [String] = []
        var participantLabels: [String: String] = [:]
        var messages: [MermaidSequenceMessage] = []

        func ensureParticipant(_ id: String, label: String? = nil) {
            if !participantOrder.contains(id) {
                participantOrder.append(id)
            }
            if let label, !label.isEmpty {
                participantLabels[id] = label
            } else if participantLabels[id] == nil {
                participantLabels[id] = id
            }
        }

        let arrows = ["-->>", "->>", "-->", "->"]

        for line in bodyLines {
            let lower = line.lowercased()
            if lower.hasPrefix("participant ") || lower.hasPrefix("actor ") {
                let rest = String(line.dropFirst(lower.hasPrefix("participant ") ? 12 : 6)).trimmingCharacters(in: .whitespaces)
                if let asRange = rest.range(of: " as ", options: .caseInsensitive) {
                    let id = String(rest[..<asRange.lowerBound]).trimmingCharacters(in: .whitespaces)
                    let label = cleanLabel(String(rest[asRange.upperBound...]))
                    ensureParticipant(id, label: label)
                } else {
                    ensureParticipant(rest)
                }
                continue
            }
            if lower.hasPrefix("note ") || lower.hasPrefix("activate ") || lower.hasPrefix("deactivate ")
                || lower.hasPrefix("loop ") || lower.hasPrefix("alt ") || lower.hasPrefix("else ") || lower == "end"
            {
                continue
            }

            for arrow in arrows {
                if let arrowRange = line.range(of: arrow), let colonRange = line.range(of: ":", range: arrowRange.upperBound..<line.endIndex) {
                    let from = String(line[..<arrowRange.lowerBound]).trimmingCharacters(in: .whitespaces)
                    let to = String(line[arrowRange.upperBound..<colonRange.lowerBound]).trimmingCharacters(in: .whitespaces)
                    let text = cleanLabel(String(line[colonRange.upperBound...]))
                    guard !from.isEmpty, !to.isEmpty else { break }
                    ensureParticipant(from)
                    ensureParticipant(to)
                    messages.append(
                        MermaidSequenceMessage(
                            id: messages.count,
                            from: from,
                            to: to,
                            label: text,
                            dashed: arrow.hasPrefix("--")
                        )
                    )
                    break
                }
            }
        }

        guard !participantOrder.isEmpty, !messages.isEmpty else { return nil }
        let participants = participantOrder.map { MermaidParticipant(id: $0, label: participantLabels[$0] ?? $0) }
        return .sequence(MermaidSequence(participants: participants, messages: messages))
    }

    private static func cleanLabel(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespaces)
        if (s.hasPrefix("\"") && s.hasSuffix("\"")) || (s.hasPrefix("'") && s.hasSuffix("'")) {
            s = String(s.dropFirst().dropLast())
        }
        return s
            .replacingOccurrences(of: "\\n", with: "\n")
            .replacingOccurrences(of: "<br/>", with: "\n")
            .replacingOccurrences(of: "<br>", with: "\n")
            .trimmingCharacters(in: .whitespaces)
    }
}
