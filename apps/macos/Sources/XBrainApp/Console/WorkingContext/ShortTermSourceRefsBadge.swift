import SwiftUI
import XBrainKit

struct ShortTermSourceRefsBadge: View {
    @Bindable var state: AppState
    let sourceAgent: String
    let sourceRefs: [ShortTermSourceRef]
    @State private var showPopover = false

    var body: some View {
        let primaryRef = sourceRefs.last
        let badge = SourceAgentBadgeInfo.resolve(primaryRef?.agent ?? sourceAgent)
        if !sourceRefs.isEmpty {
            let labelText = sourceRefs.count > 1 ? "\(badge.label) +\(sourceRefs.count - 1)" : badge.label
            let tooltipParts: [String] = [primaryRef?.host, primaryRef?.sessionId, primaryRef?.locator].compactMap { val -> String? in
                guard let val, !val.isEmpty else { return nil }
                return val
            }
            let tooltipText = tooltipParts.isEmpty ? badge.label : tooltipParts.joined(separator: " · ")

            Button {
                showPopover.toggle()
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: badge.symbol)
                        .font(.caption2)
                    Text(labelText)
                }
                .font(.caption2.monospaced())
                .foregroundStyle(.secondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.primary.opacity(0.055))
                .clipShape(Capsule())
            }
            .buttonStyle(.plain)
            .help(tooltipText)
            .popover(isPresented: $showPopover, arrowEdge: .bottom) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(state.t("stm.source_refs"))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ForEach(Array(sourceRefs.enumerated()), id: \.offset) { _, ref in
                        let refBadge = SourceAgentBadgeInfo.resolve(ref.agent)
                        VStack(alignment: .leading, spacing: 2) {
                            Label(refBadge.label, systemImage: refBadge.symbol)
                                .font(.caption.weight(.medium))
                            if !ref.host.isEmpty {
                                Text(ref.host).font(.caption2.monospaced()).foregroundStyle(.secondary)
                            }
                            if !ref.sessionId.isEmpty {
                                Text(ref.sessionId).font(.caption2.monospaced()).foregroundStyle(.tertiary).lineLimit(1)
                            }
                            if !ref.locator.isEmpty {
                                Text(ref.locator).font(.caption2.monospaced()).foregroundStyle(.tertiary).lineLimit(1)
                            }
                        }
                        .padding(6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(DesignTokens.Surface.control)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                    }
                }
                .padding(10)
                .frame(width: 280)
            }
        } else {
            NamespaceTagChip(text: badge.label)
        }
    }
}
