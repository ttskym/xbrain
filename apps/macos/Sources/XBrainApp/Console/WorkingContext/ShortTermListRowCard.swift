import SwiftUI
import XBrainKit

struct ShortTermListRowCard: View {
    let state: AppState
    let item: ShortTermMemoryItem

    var body: some View {
        let ttl = ShortTermFormatter.remainingTTL(expiresAt: item.expiresAt, ttlHours: item.ttlHours)
        let ttlColor: Color = ttl.isExpired ? .secondary : (ttl.hoursLeft <= 12 ? .orange : .teal)
        VStack(alignment: .leading, spacing: 5) {
            Text(item.title)
                .font(.subheadline.weight(.semibold))
                .lineLimit(1)
                .truncationMode(.tail)

            HStack(spacing: 6) {
                Text(item.entityPath.isEmpty ? item.scopeKey : item.entityPath)
                    .font(.caption2.monospaced())
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 6)
                HStack(spacing: 5) {
                    Text(ttl.isExpired ? state.t("stm.filter.expired") : "\(ttl.hoursLeft)h")
                        .font(.system(size: 10, weight: .medium))
                        .lineLimit(1)
                        .foregroundStyle(ttlColor)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(ttlColor.opacity(0.12))
                        .clipShape(Capsule())
                    if !item.nextActions.isEmpty {
                        HStack(spacing: 2) {
                            Image(systemName: "checklist")
                                .font(.system(size: 9))
                            Text("\(item.nextActions.count)")
                                .font(.caption2.monospacedDigit())
                        }
                        .foregroundStyle(.tertiary)
                    }
                    Image(systemName: item.visibility == "family" ? "house" : "lock")
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                }
                .fixedSize()
            }
        }
        .padding(.vertical, 4)
    }
}

struct ShortTermListSearchBar: View {
    let state: AppState
    @Binding var searchText: String
    @Binding var filter: WorkingContextView.StatusFilter
    let onRunGC: () -> Void

    var body: some View {
        HStack(spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField(state.t("stm.search_placeholder"), text: $searchText)
                    .textFieldStyle(.plain)
                    .font(.subheadline)
                if !searchText.isEmpty {
                    Button {
                        searchText = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.caption)
                            .foregroundStyle(.tertiary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(DesignTokens.Surface.control)
            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                    .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
            )

            Menu {
                ForEach(WorkingContextView.StatusFilter.allCases) { f in
                    Button {
                        filter = f
                    } label: {
                        if filter == f {
                            Label(state.t("stm.filter.\(f.rawValue)"), systemImage: "checkmark")
                        } else {
                            Text(state.t("stm.filter.\(f.rawValue)"))
                        }
                    }
                }
                Divider()
                Button(action: onRunGC) {
                    Label(state.t("stm.run_gc"), systemImage: "sparkles")
                }
            } label: {
                Image(systemName: filter == .active ? "line.3.horizontal.decrease.circle" : "line.3.horizontal.decrease.circle.fill")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(filter == .active ? .secondary : Color.accentColor)
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .help(state.t("stm.filter.\(filter.rawValue)"))
        }
        .padding(.horizontal, DesignTokens.Spacing.sm)
        .padding(.top, DesignTokens.Spacing.sm)
        .padding(.bottom, DesignTokens.Spacing.xs)
    }
}
