import SwiftUI
import XBrainKit

public struct ExplorerTreeSidebarView: View {
    @Bindable var state: AppState
    let nodes: [ExplorerTreeNode]
    let allRawNodes: [TreeNodeItem]
    let selectedPath: String?
    @Binding var filterText: String
    let isLoading: Bool
    let onSelect: (String) -> Void
    let onOpenTidy: () -> Void
    let onRenameScope: (String) -> Void
    let onDissolveScope: (String) -> Void
    let onPurgeScope: (String) -> Void

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    TextField(state.t("explorer.search_placeholder"), text: $filterText)
                        .textFieldStyle(.plain)
                        .font(.subheadline)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
                .background(DesignTokens.Surface.control)
                .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                        .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                )

                ExplorerGhostIconButton(
                    systemName: "wand.and.stars",
                    helpText: state.t("explorer.tidy.button"),
                    action: onOpenTidy
                )
            }
            .padding(.horizontal, DesignTokens.Spacing.sm)
            .padding(.top, DesignTokens.Spacing.sm)
            .padding(.bottom, DesignTokens.Spacing.xs)

            if nodes.isEmpty && !isLoading {
                EmptyStateView(
                    title: state.t("explorer.empty"),
                    systemImage: "point.3.connected.trianglepath.dotted"
                )
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 2) {
                        ForEach(nodes) { node in
                            treeRow(node, level: 0)
                        }
                    }
                    .padding(DesignTokens.Spacing.xs)
                }
            }
        }
        .background(DesignTokens.Surface.canvas)
        .onAppear {
            initializeExpansionIfNeeded()
        }
        .onChange(of: nodes) { _, _ in
            initializeExpansionIfNeeded()
        }
    }

    private func initializeExpansionIfNeeded() {
        guard !state.explorerHasInitializedExpansion, !nodes.isEmpty else { return }
        for node in nodes where !node.children.isEmpty {
            state.explorerExpandedPaths.insert(node.entityPath)
        }
        state.explorerHasInitializedExpansion = true
    }

    @ViewBuilder
    private func treeRow(_ node: ExplorerTreeNode, level: Int) -> some View {
        let isSelected = selectedPath == node.entityPath
        let hasChildren = !node.children.isEmpty
        let isExpanded = state.explorerExpandedPaths.contains(node.entityPath) || !filterText.isEmpty

        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                if hasChildren {
                    Button {
                        if state.explorerExpandedPaths.contains(node.entityPath) {
                            state.explorerExpandedPaths.remove(node.entityPath)
                        } else {
                            state.explorerExpandedPaths.insert(node.entityPath)
                        }
                    } label: {
                        Image(systemName: isExpanded ? "chevron.down" : "chevron.right")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(.secondary)
                            .frame(width: 12, height: 12)
                    }
                    .buttonStyle(.plain)
                } else {
                    Color.clear.frame(width: 12, height: 12)
                }

                Image(systemName: node.isInbox ? "tray" : (hasChildren ? "folder" : "doc.text"))
                    .font(.caption)
                    .foregroundStyle(node.isInbox ? .orange : (isSelected ? Color.accentColor : .secondary))

                Text(node.name)
                    .font(.subheadline.weight(isSelected ? .semibold : .regular))
                    .foregroundStyle(isSelected ? Color.accentColor : Color.primary)
                    .lineLimit(1)

                if node.isInbox {
                    StatusPill(text: state.t("explorer.inbox_badge"), color: .orange)
                }

                Spacer(minLength: 4)

                if node.total > 0 {
                    Text("\(node.total)")
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1)
                        .background(Color.primary.opacity(0.06))
                        .clipShape(Capsule())
                }
            }
            .padding(.leading, CGFloat(level) * 14 + 6)
            .padding(.trailing, 8)
            .padding(.vertical, 6)
            .background(isSelected ? Color.accentColor.opacity(0.12) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
            .contentShape(Rectangle())
            .onTapGesture {
                if hasChildren {
                    state.explorerExpandedPaths.insert(node.entityPath)
                }
                onSelect(node.entityPath)
            }
            .contextMenu {
                if !node.isInbox {
                    Button(state.t("explorer.action.rename")) {
                        onRenameScope(node.entityPath)
                    }
                    Button(state.t("explorer.action.dissolve")) {
                        onDissolveScope(node.entityPath)
                    }
                    Divider()
                    Button(state.t("explorer.action.purge"), role: .destructive) {
                        onPurgeScope(node.entityPath)
                    }
                }
            }

            if hasChildren && isExpanded {
                ForEach(node.children) { child in
                    AnyView(treeRow(child, level: level + 1))
                }
            }
        }
    }
}
