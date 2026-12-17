import AppKit
import SwiftUI
import XBrainKit

/// Native vector renderer for parsed Mermaid flowcharts & sequence diagrams with Source toggle and Zoom.
public struct MermaidDiagramView: View {
    public let source: String
    public let lang: AppLanguage

    @State private var showSource: Bool = false
    @State private var showZoomSheet: Bool = false
    @State private var copied: Bool = false

    public init(source: String, lang: AppLanguage = .system) {
        self.source = source
        self.lang = lang
    }

    private var parsed: MermaidDiagram? {
        MermaidParser.parse(source)
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            headerBar
            Divider()
            if showSource || parsed == nil {
                ScrollView(.horizontal, showsIndicators: true) {
                    Text(source.isEmpty ? " " : source)
                        .font(.system(size: 12, design: .monospaced))
                        .textSelection(.enabled)
                        .padding(DesignTokens.Spacing.sm)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .background(DesignTokens.Surface.canvas)
            } else if let diagram = parsed {
                ScrollView([.horizontal, .vertical], showsIndicators: true) {
                    diagramCanvas(diagram, scale: 1.0)
                        .padding(DesignTokens.Spacing.md)
                }
                .frame(maxHeight: 360)
                .background(DesignTokens.Surface.canvas)
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous)
                .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
        )
        .sheet(isPresented: $showZoomSheet) {
            if let diagram = parsed {
                MermaidZoomSheet(diagram: diagram, lang: lang)
            }
        }
    }

    private var headerBar: some View {
        HStack(spacing: DesignTokens.Spacing.xs) {
            Label("mermaid", systemImage: "point.3.connected.trianglepath.dotted")
                .font(.caption2.monospaced())
                .foregroundStyle(.secondary)
            Spacer()
            if parsed != nil {
                Picker("", selection: $showSource) {
                    Text(L10n.t("mermaid.diagram", lang: lang)).tag(false)
                    Text(L10n.t("mermaid.source", lang: lang)).tag(true)
                }
                .pickerStyle(.segmented)
                .frame(width: 130)

                Button {
                    showZoomSheet = true
                } label: {
                    Image(systemName: "arrow.up.left.and.arrow.down.right")
                        .font(.caption2)
                }
                .buttonStyle(.borderless)
                .help(L10n.t("mermaid.zoom", lang: lang))
            }
            Button {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(source, forType: .string)
                copied = true
            } label: {
                Image(systemName: copied ? "checkmark" : "doc.on.doc")
                    .font(.caption2)
                    .foregroundStyle(copied ? Color.green : Color.secondary)
            }
            .buttonStyle(.borderless)
        }
        .padding(.horizontal, DesignTokens.Spacing.sm)
        .padding(.vertical, 6)
        .background(DesignTokens.Surface.control)
    }

    @ViewBuilder
    fileprivate func diagramCanvas(_ diagram: MermaidDiagram, scale: CGFloat) -> some View {
        switch diagram {
        case let .flowchart(flow):
            FlowchartCanvas(flow: flow, scale: scale)
        case let .sequence(seq):
            SequenceCanvas(seq: seq, scale: scale)
        }
    }
}

private struct FlowchartCanvas: View {
    let flow: MermaidFlowchart
    let scale: CGFloat

    private var isHorizontal: Bool {
        flow.direction == .leftRight || flow.direction == .rightLeft
    }

    private func nodeFrame(_ node: MermaidNode) -> CGRect {
        let w: CGFloat = 148 * scale
        let h: CGFloat = 46 * scale
        let gapX: CGFloat = 56 * scale
        let gapY: CGFloat = 42 * scale
        let pad: CGFloat = 20 * scale
        if isHorizontal {
            let x = pad + CGFloat(node.layer) * (w + gapX)
            let y = pad + CGFloat(node.orderInLayer) * (h + gapY)
            return CGRect(x: x, y: y, width: w, height: h)
        } else {
            let x = pad + CGFloat(node.orderInLayer) * (w + gapX)
            let y = pad + CGFloat(node.layer) * (h + gapY)
            return CGRect(x: x, y: y, width: w, height: h)
        }
    }

    private var totalSize: CGSize {
        let rects = flow.nodes.map(nodeFrame)
        let maxX = (rects.map(\.maxX).max() ?? 200) + 24 * scale
        let maxY = (rects.map(\.maxY).max() ?? 140) + 24 * scale
        return CGSize(width: maxX, height: maxY)
    }

    var body: some View {
        let rectsByID = Dictionary(uniqueKeysWithValues: flow.nodes.map { ($0.id, nodeFrame($0)) })
        ZStack(alignment: .topLeading) {
            Canvas { ctx, _ in
                for sg in flow.subgraphs {
                    let sgRects = sg.nodeIDs.compactMap { rectsByID[$0] }
                    guard !sgRects.isEmpty else { continue }
                    let union = sgRects.dropFirst().reduce(sgRects[0]) { $0.union($1) }.insetBy(dx: -12 * scale, dy: -16 * scale)
                    let path = Path(roundedRect: union, cornerRadius: 8 * scale)
                    ctx.fill(path, with: .color(Color.accentColor.opacity(0.04)))
                    ctx.stroke(path, with: .color(Color.accentColor.opacity(0.25)), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                    ctx.draw(
                        Text(sg.title).font(.caption2.weight(.semibold)).foregroundStyle(.secondary),
                        at: CGPoint(x: union.minX + 8 * scale, y: union.minY + 10 * scale),
                        anchor: .topLeading
                    )
                }

                for edge in flow.edges {
                    guard let fromR = rectsByID[edge.from], let toR = rectsByID[edge.to] else { continue }
                    let start = isHorizontal ? CGPoint(x: fromR.maxX, y: fromR.midY) : CGPoint(x: fromR.midX, y: fromR.maxY)
                    let end = isHorizontal ? CGPoint(x: toR.minX, y: toR.midY) : CGPoint(x: toR.midX, y: toR.minY)
                    var path = Path()
                    path.move(to: start)
                    let mid = CGPoint(x: (start.x + end.x) / 2, y: (start.y + end.y) / 2)
                    if isHorizontal {
                        path.addCurve(to: end, control1: CGPoint(x: mid.x, y: start.y), control2: CGPoint(x: mid.x, y: end.y))
                    } else {
                        path.addCurve(to: end, control1: CGPoint(x: start.x, y: mid.y), control2: CGPoint(x: end.x, y: mid.y))
                    }
                    let style = edge.dashed ? StrokeStyle(lineWidth: 1.4, dash: [5, 4]) : StrokeStyle(lineWidth: 1.5)
                    ctx.stroke(path, with: .color(Color.secondary.opacity(0.8)), style: style)
                    drawArrowHead(in: &ctx, at: end, from: start)
                    if let lbl = edge.label, !lbl.isEmpty {
                        ctx.draw(Text(lbl).font(.caption2).foregroundStyle(.secondary), at: mid, anchor: .center)
                    }
                }
            }

            ForEach(flow.nodes) { node in
                let rect = nodeFrame(node)
                Text(node.label)
                    .font(.system(size: 11.5 * scale, weight: .medium))
                    .multilineTextAlignment(.center)
                    .lineLimit(2)
                    .padding(.horizontal, 8)
                    .frame(width: rect.width, height: rect.height)
                    .background(DesignTokens.Surface.control)
                    .clipShape(RoundedRectangle(cornerRadius: node.shape == .stadium ? rect.height / 2 : 8 * scale))
                    .overlay(
                        RoundedRectangle(cornerRadius: node.shape == .stadium ? rect.height / 2 : 8 * scale)
                            .stroke(node.shape == .diamond ? Color.orange.opacity(0.65) : Color.accentColor.opacity(0.45), lineWidth: 1.2)
                    )
                    .position(x: rect.midX, y: rect.midY)
            }
        }
        .frame(width: totalSize.width, height: totalSize.height)
    }

    private func drawArrowHead(in ctx: inout GraphicsContext, at tip: CGPoint, from origin: CGPoint) {
        let angle = atan2(tip.y - origin.y, tip.x - origin.x)
        let len: CGFloat = 7
        let p1 = CGPoint(x: tip.x - len * cos(angle - .pi / 6), y: tip.y - len * sin(angle - .pi / 6))
        let p2 = CGPoint(x: tip.x - len * cos(angle + .pi / 6), y: tip.y - len * sin(angle + .pi / 6))
        var head = Path()
        head.move(to: tip)
        head.addLine(to: p1)
        head.addLine(to: p2)
        head.closeSubpath()
        ctx.fill(head, with: .color(Color.secondary.opacity(0.9)))
    }
}

private struct SequenceCanvas: View {
    let seq: MermaidSequence
    let scale: CGFloat

    private var colWidth: CGFloat { 150 * scale }
    private var rowHeight: CGFloat { 44 * scale }

    var body: some View {
        let totalW = CGFloat(max(seq.participants.count, 1)) * colWidth + 40 * scale
        let totalH = 70 * scale + CGFloat(seq.messages.count) * rowHeight + 24 * scale
        let xForID = Dictionary(uniqueKeysWithValues: seq.participants.enumerated().map { ($1.id, 20 * scale + (CGFloat($0) + 0.5) * colWidth) })

        return Canvas { ctx, _ in
            for p in seq.participants {
                guard let cx = xForID[p.id] else { continue }
                let box = CGRect(x: cx - 56 * scale, y: 12 * scale, width: 112 * scale, height: 30 * scale)
                ctx.fill(Path(roundedRect: box, cornerRadius: 6), with: .color(DesignTokens.Surface.control))
                ctx.stroke(Path(roundedRect: box, cornerRadius: 6), with: .color(Color.accentColor.opacity(0.45)), lineWidth: 1.2)
                ctx.draw(Text(p.label).font(.caption.weight(.semibold)), at: CGPoint(x: cx, y: box.midY), anchor: .center)

                var lifeline = Path()
                lifeline.move(to: CGPoint(x: cx, y: box.maxY))
                lifeline.addLine(to: CGPoint(x: cx, y: totalH - 12 * scale))
                ctx.stroke(lifeline, with: .color(Color.secondary.opacity(0.35)), style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
            }

            for (idx, msg) in seq.messages.enumerated() {
                guard let x1 = xForID[msg.from], let x2 = xForID[msg.to] else { continue }
                let y = 64 * scale + CGFloat(idx) * rowHeight
                var line = Path()
                line.move(to: CGPoint(x: x1, y: y))
                line.addLine(to: CGPoint(x: x2, y: y))
                let style = msg.dashed ? StrokeStyle(lineWidth: 1.4, dash: [5, 3]) : StrokeStyle(lineWidth: 1.5)
                ctx.stroke(line, with: .color(Color.primary.opacity(0.75)), style: style)
                ctx.draw(Text(msg.label).font(.caption2).foregroundStyle(.primary), at: CGPoint(x: (x1 + x2) / 2, y: y - 10 * scale), anchor: .center)
            }
        }
        .frame(width: totalW, height: totalH)
    }
}

private struct MermaidZoomSheet: View {
    @Environment(\.dismiss) private var dismiss
    let diagram: MermaidDiagram
    let lang: AppLanguage

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("Mermaid").font(.headline)
                Spacer()
                Button(L10n.t("common.cancel", lang: lang)) { dismiss() }
            }
            .padding(DesignTokens.Spacing.md)
            Divider()
            ScrollView([.horizontal, .vertical]) {
                Group {
                    switch diagram {
                    case let .flowchart(flow):
                        FlowchartCanvas(flow: flow, scale: 1.35)
                    case let .sequence(seq):
                        SequenceCanvas(seq: seq, scale: 1.35)
                    }
                }
                .padding(DesignTokens.Spacing.xl)
            }
            .background(DesignTokens.Surface.canvas)
        }
        .frame(minWidth: 720, minHeight: 500)
    }
}
