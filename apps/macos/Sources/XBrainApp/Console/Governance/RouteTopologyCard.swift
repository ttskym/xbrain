import SwiftUI
import XBrainKit

public struct RouteTopologyCard: View {
    @Bindable var state: AppState
    let ledger: LedgerResponse
    @Binding var expandedRoutes: Set<String>
    let probingHops: Set<String>
    let isProbingAll: Bool
    @Binding var probeFeedback: [ModelProbeResult]
    let onProbe: (String?, String?) async -> Void

    public var body: some View {
        let orderedRouteNames = ledger.activeRoutes.keys.sorted { a, b in
            let rank: (String) -> Int = { $0 == "default" ? 0 : ($0 == "bulk_ingest" ? 1 : 2) }
            let ra = rank(a)
            let rb = rank(b)
            return ra != rb ? ra < rb : a < b
        }
        return SurfaceCard {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(state.t("health.routes.title")).font(.headline)
                    Spacer()
                    Button {
                        Task { await onProbe(nil, nil) }
                    } label: {
                        HStack(spacing: 4) {
                            if isProbingAll { ProgressView().controlSize(.mini) }
                            Text(isProbingAll ? state.t("health.routes.probing") : state.t("health.routes.probe_all"))
                        }
                    }
                    .controlSize(.small)
                    .disabled(isProbingAll || !probingHops.isEmpty)
                }

                Text("\(state.t("health.routes.subtitle")) · \(state.t("health.realtime_hint"))")
                    .font(.caption2)
                    .foregroundStyle(.secondary)

                ForEach(Array(orderedRouteNames.enumerated()), id: \.offset) { rIdx, routeName in
                    routeRow(routeName, chain: ledger.activeRoutes[routeName] ?? [])
                    if rIdx < orderedRouteNames.count - 1 { Divider() }
                }

                if !probeFeedback.isEmpty { probeFeedbackBox }
            }
        }
    }

    private func routeRow(_ routeName: String, chain: [String]) -> some View {
        let rInfo = XBrainFormatters.routeInfo(routeName, lang: state.language)
        let isExpanded = expandedRoutes.contains(routeName)
        let visibleHops = (!isExpanded && chain.count > 4) ? Array(chain.prefix(4)) : chain

        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(rInfo.title).font(.callout.weight(.semibold))
                Text(routeName)
                    .font(.caption2.monospaced())
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1)
                    .background(Color.primary.opacity(0.06))
                    .clipShape(RoundedRectangle(cornerRadius: 4))
                if !rInfo.purpose.isEmpty {
                    Text("· \(rInfo.purpose)").font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer()
            }

            RouteFlowLayout(spacing: 6, lineSpacing: 6) {
                ForEach(Array(visibleHops.enumerated()), id: \.offset) { idx, hop in
                    let parts = hop.split(separator: "/", maxSplits: 1).map(String.init)
                    let hopProv = parts.first ?? hop
                    let hopModel = parts.count > 1 ? parts[1] : ""
                    let pTitle = XBrainFormatters.providerInfo(hopProv, lang: state.language).title
                    let live = ledger.modelStatuses[hop]
                    let liveSt = live?.status ?? "idle"
                    let isProbing = isProbingAll || probingHops.contains(hop)

                    HStack(spacing: 5) {
                        if idx > 0 { Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.tertiary) }
                        Button {
                            guard !hopModel.isEmpty else { return }
                            Task { await onProbe(hopProv, hopModel) }
                        } label: {
                            HStack(spacing: 5) {
                                if isProbing {
                                    ProgressView().controlSize(.mini).scaleEffect(0.75).frame(width: 8, height: 8)
                                } else {
                                    Circle().fill(statusColor(liveSt)).frame(width: 6, height: 6)
                                }
                                Text(idx == 0 ? "1 \(state.t("health.routes.primary_tag"))" : "\(idx + 1)")
                                    .font(.caption2.monospaced().bold())
                                    .foregroundStyle(idx == 0 ? Color.accentColor : .secondary)
                                Text(pTitle).font(.caption.weight(.medium))
                                if !hopModel.isEmpty { Text(hopModel).font(.caption.monospaced()).foregroundStyle(.secondary) }
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(idx == 0 ? Color.accentColor.opacity(0.11) : Color.primary.opacity(0.05))
                            .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(isProbing || hopModel.isEmpty)
                    }
                }
                if chain.count > 4 {
                    Button {
                        if isExpanded { expandedRoutes.remove(routeName) } else { expandedRoutes.insert(routeName) }
                    } label: {
                        Text(isExpanded ? state.t("health.routes.collapse") : "+\(chain.count - 4) \(state.t("health.routes.expand"))")
                            .font(.caption2.weight(.medium))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(Color.accentColor.opacity(0.1))
                            .clipShape(Capsule())
                    }.buttonStyle(.plain)
                }
            }
        }
    }

    private var probeFeedbackBox: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Spacer()
                Button("×") { probeFeedback = [] }.buttonStyle(.borderless).font(.caption)
            }
            ForEach(probeFeedback) { res in
                let pTitle = XBrainFormatters.providerInfo(res.provider, lang: state.language).title
                HStack(spacing: 6) {
                    Image(systemName: res.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                        .foregroundStyle(res.ok ? .green : .orange).font(.caption)
                    Text("\(pTitle) (\(res.model))").font(.caption.weight(.medium))
                    Text(res.ok ? state.t("health.routes.probe_ok") : state.t("health.routes.probe_failed"))
                        .font(.caption2).foregroundStyle(res.ok ? .green : .orange)
                    if res.latencyMs > 0 {
                        Text("\(res.latencyMs)ms").font(.caption2.monospaced()).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DesignTokens.Surface.canvas)
        .clipShape(RoundedRectangle(cornerRadius: 6))
    }

    private func statusColor(_ status: String) -> Color {
        switch status {
        case "ok": return .green
        case "alert": return .red
        case "budget_skipped": return .purple
        case "idle", "retired": return .secondary
        default: return .orange
        }
    }
}

private struct RouteFlowLayout: Layout {
    var spacing: CGFloat = 6
    var lineSpacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0, y: CGFloat = 0, rowHeight: CGFloat = 0, usedWidth: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > 0 && (x + size.width) > maxWidth { y += rowHeight + lineSpacing; x = 0; rowHeight = 0 }
            usedWidth = max(usedWidth, x + size.width)
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
        return CGSize(width: proposal.width ?? usedWidth, height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX, y = bounds.minY, rowHeight: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > bounds.minX && (x + size.width) > bounds.maxX { y += rowHeight + lineSpacing; x = bounds.minX; rowHeight = 0 }
            view.place(at: CGPoint(x: x, y: y), anchor: .topLeading, proposal: ProposedViewSize(size))
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}
