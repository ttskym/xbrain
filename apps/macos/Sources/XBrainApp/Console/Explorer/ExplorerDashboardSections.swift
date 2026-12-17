import SwiftUI
import XBrainKit

@MainActor
func localizedKindLabel(_ kind: String, state: AppState) -> String {
    switch kind.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
    case "entities": return state.t("truths.kind.entities")
    case "preferences": return state.t("truths.kind.preferences")
    case "profile": return state.t("truths.kind.profile")
    case "cases": return state.t("explorer.kind.cases")
    case "patterns": return state.t("explorer.kind.patterns")
    case "resources": return state.t("explorer.kind.resources")
    case "session": return state.t("explorer.kind.session")
    case "backlog": return state.t("explorer.kind.backlog")
    case "events": return state.t("explorer.kind.events")
    default: return kind
    }
}

@MainActor
func localizedDocKindLabel(_ docKind: String, state: AppState) -> String {
    switch docKind.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
    case "spec": return state.t("docs.kind.spec")
    case "roadmap": return state.t("docs.kind.roadmap")
    case "runbook": return state.t("docs.kind.runbook")
    case "doc": return state.t("docs.kind.doc")
    default: return docKind
    }
}

enum ExplorerDetailTab: String, CaseIterable, Identifiable {
    case truths
    case documents
    case memories
    case working
    case events

    var id: String { rawValue }

    var symbol: String {
        switch self {
        case .truths: return "checkmark.seal"
        case .documents: return "doc.richtext"
        case .memories: return "brain"
        case .working: return "bolt.horizontal.circle"
        case .events: return "clock.arrow.circlepath"
        }
    }

    var color: Color {
        switch self {
        case .truths: return .accentColor
        case .documents: return .orange
        case .memories: return .purple
        case .working: return .teal
        case .events: return .indigo
        }
    }

    @MainActor
    func title(state: AppState) -> String {
        switch self {
        case .truths: return state.t("explorer.section.truths")
        case .documents: return state.t("explorer.section.documents")
        case .memories: return state.t("explorer.section.memories")
        case .working: return state.t("explorer.section.working_status")
        case .events: return state.t("explorer.section.events")
        }
    }
}

struct ExplorerGhostIconButton: View {
    let systemName: String
    let helpText: String
    var size: CGFloat = 28
    var iconFont: Font = .system(size: 13, weight: .medium)
    var isDestructive: Bool = false
    var isActive: Bool = false
    let action: () -> Void

    @Environment(\.isEnabled) private var isEnabled
    @State private var isHovered = false

    private var iconStyle: AnyShapeStyle {
        if !isEnabled { return AnyShapeStyle(.quaternary) }
        if isDestructive && isHovered { return AnyShapeStyle(.red) }
        if isActive { return AnyShapeStyle(Color.accentColor) }
        return AnyShapeStyle(.primary)
    }

    private var hoverBackground: Color {
        guard isEnabled, isHovered else { return .clear }
        return isDestructive ? Color.red.opacity(0.12) : DesignTokens.Surface.control
    }

    var body: some View {
        Button(role: isDestructive ? .destructive : nil, action: action) {
            Image(systemName: systemName)
                .font(iconFont)
                .foregroundStyle(iconStyle)
                .frame(width: size, height: size)
                .background(
                    RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                        .fill(hoverBackground)
                )
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { isHovered = $0 }
        .help(helpText)
    }
}

struct ExplorerSectionHeader: View {
    let title: String
    let count: Int
    let symbol: String
    let color: Color

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: symbol).foregroundStyle(color)
            Text(title).font(.subheadline.weight(.semibold))
            Text("\(count)")
                .font(.caption2.monospacedDigit())
                .foregroundStyle(.secondary)
                .padding(.horizontal, 6)
                .padding(.vertical, 1)
                .background(Color.primary.opacity(0.06))
                .clipShape(Capsule())
        }
    }
}

struct ExplorerWorkingStatusSection: View {
    @Bindable var state: AppState
    let sessions: [ShortTermMemoryItem]
    let backlogs: [BacklogItem]
    let isActivatingBacklog: Bool
    let onActivateBacklog: (String) -> Void
    let onMoveItem: (ExplorerMoveItemPayload) -> Void

    @State private var previewSession: ShortTermMemoryItem?

    var body: some View {
        LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            ForEach(sessions) { item in
                let displayPath = item.entityPath.isEmpty ? item.scopeKey : item.entityPath
                SurfaceCard {
                    HStack(alignment: .top, spacing: 8) {
                        StatusPill(text: localizedKindLabel(item.kind, state: state), color: .teal)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.title)
                                .font(.subheadline.weight(.semibold))
                                .lineLimit(1)
                            Text(displayPath)
                                .font(.caption2.monospaced())
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                            if !item.summary.isEmpty {
                                Text(item.summary)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }
                        }
                        Spacer(minLength: 4)
                        HStack(spacing: 6) {
                            Button {
                                onMoveItem(
                                    ExplorerMoveItemPayload(
                                        itemType: "session",
                                        itemID: item.recordID.isEmpty ? item.scopeKey : item.recordID,
                                        title: item.title,
                                        currentPath: displayPath
                                    )
                                )
                            } label: {
                                Image(systemName: "folder.badge.gearshape")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            .buttonStyle(.plain)
                            .help(state.t("explorer.action.move"))
                            Button {
                                state.openDeepLink(.shortTerm(item: item))
                            } label: {
                                Image(systemName: "arrow.up.right")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            .buttonStyle(.plain)
                            .help(state.t("explorer.open_in_section"))
                        }
                    }
                    .contentShape(Rectangle())
                    .onTapGesture {
                        previewSession = item
                    }
                }
            }

            ForEach(backlogs) { item in
                SurfaceCard {
                    HStack(alignment: .top, spacing: 8) {
                        StatusPill(text: localizedKindLabel("backlog", state: state), color: .orange)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.title)
                                .font(.subheadline.weight(.semibold))
                                .lineLimit(1)
                            Text(item.entityPath.isEmpty ? "inbox" : item.entityPath)
                                .font(.caption2.monospaced())
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                            if !item.summary.isEmpty {
                                Text(item.summary)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }
                        }
                        Spacer(minLength: 4)
                        HStack(spacing: 6) {
                            Button(state.t("backlog.activate")) {
                                onActivateBacklog(item.id)
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                            .disabled(isActivatingBacklog)
                            Button {
                                onMoveItem(
                                    ExplorerMoveItemPayload(
                                        itemType: "backlog",
                                        itemID: item.id,
                                        title: item.title,
                                        currentPath: item.entityPath
                                    )
                                )
                            } label: {
                                Image(systemName: "folder.badge.gearshape")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            .buttonStyle(.plain)
                            .help(state.t("explorer.action.move"))
                        }
                    }
                }
            }
        }
        .sheet(item: $previewSession) { item in
            ExplorerSessionPreviewSheet(state: state, item: item)
        }
    }
}

struct ExplorerTruthsGridSection: View {
    @Bindable var state: AppState
    let items: [TruthFact]
    let onMoveItem: (ExplorerMoveItemPayload) -> Void

    @State private var previewTruth: TruthFact?

    private let columns = [
        GridItem(.adaptive(minimum: 260), spacing: DesignTokens.Spacing.sm, alignment: .top)
    ]

    var body: some View {
        Group {
            if items.isEmpty {
                SurfaceCard {
                    Text(state.t("explorer.empty_section"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                LazyVGrid(columns: columns, alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                    ForEach(items) { fact in
                        SurfaceCard {
                            HStack(alignment: .top, spacing: 8) {
                                StatusPill(
                                    text: localizedKindLabel(fact.kind, state: state),
                                    color: fact.kind == "preferences" ? .orange : .accentColor
                                )
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(fact.title)
                                        .font(.subheadline.weight(.semibold))
                                        .lineLimit(1)
                                    Text(fact.entityPath)
                                        .font(.caption2.monospaced())
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                                Spacer(minLength: 4)
                                HStack(spacing: 6) {
                                    Button {
                                        onMoveItem(
                                            ExplorerMoveItemPayload(
                                                itemType: "truth",
                                                itemID: fact.id,
                                                title: fact.title,
                                                currentPath: fact.entityPath
                                            )
                                        )
                                    } label: {
                                        Image(systemName: "folder.badge.gearshape")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    .buttonStyle(.plain)
                                    .help(state.t("explorer.action.move"))
                                    Button {
                                        state.openDeepLink(.truth(key: fact.key))
                                    } label: {
                                        Image(systemName: "arrow.up.right")
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                    .buttonStyle(.plain)
                                    .help(state.t("explorer.edit_in_truths"))
                                }
                            }
                            .contentShape(Rectangle())
                            .onTapGesture {
                                previewTruth = fact
                            }
                        }
                    }
                }
            }
        }
        .sheet(item: $previewTruth) { fact in
            ExplorerTruthPreviewSheet(state: state, fact: fact)
        }
    }
}
