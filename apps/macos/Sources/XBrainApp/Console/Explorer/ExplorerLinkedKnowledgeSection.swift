import SwiftUI
import XBrainKit

struct ExplorerDocumentsTabSection: View {
    @Bindable var state: AppState
    let documents: [DocumentSummary]
    let onSelectDocument: (DocumentSummary) -> Void
    let onMoveItem: (ExplorerMoveItemPayload) -> Void

    private let columns = [
        GridItem(.adaptive(minimum: 260), spacing: DesignTokens.Spacing.sm, alignment: .top)
    ]

    private func docKindColor(_ kind: String) -> Color {
        switch kind.lowercased() {
        case "roadmap": return .purple
        case "spec": return .accentColor
        case "runbook": return .orange
        default: return .teal
        }
    }

    var body: some View {
        Group {
            if documents.isEmpty {
                SurfaceCard {
                    Text(state.t("explorer.empty_section"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                LazyVGrid(columns: columns, alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                    ForEach(documents) { doc in
                        SurfaceCard {
                            HStack(alignment: .top, spacing: 8) {
                                StatusPill(
                                    text: localizedDocKindLabel(doc.docKind, state: state),
                                    color: docKindColor(doc.docKind)
                                )
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(doc.title)
                                        .font(.subheadline.weight(.semibold))
                                        .lineLimit(1)
                                    Text(doc.entityPath.isEmpty ? "inbox" : doc.entityPath)
                                        .font(.caption2.monospaced())
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                                Spacer(minLength: 4)
                                HStack(spacing: 6) {
                                    Button {
                                        onMoveItem(
                                            ExplorerMoveItemPayload(
                                                itemType: "document",
                                                itemID: doc.id,
                                                title: doc.title,
                                                currentPath: doc.entityPath.isEmpty ? "inbox" : doc.entityPath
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
                                        state.openDeepLink(.document(sourcePath: doc.sourcePath, title: doc.title))
                                    } label: {
                                        Image(systemName: "arrow.up.right")
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                    .buttonStyle(.plain)
                                    .help(state.t("explorer.open_in_docs"))
                                }
                            }
                            .contentShape(Rectangle())
                            .onTapGesture {
                                onSelectDocument(doc)
                            }
                        }
                    }
                }
            }
        }
    }
}

struct ExplorerMemoriesTabSection: View {
    @Bindable var state: AppState
    let memories: [MemoryEntry]
    let memoriesTotal: Int
    let hasMoreMemories: Bool
    let isLoadingMore: Bool
    let onLoadMore: () -> Void
    let onMoveItem: (ExplorerMoveItemPayload) -> Void
    let onDeleteMemory: (MemoryEntry) -> Void

    @State private var previewMemory: MemoryEntry?
    @State private var pendingDeleteMemory: MemoryEntry?

    var body: some View {
        Group {
            if memories.isEmpty {
                SurfaceCard {
                    Text(state.t("explorer.empty_section"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                    ForEach(memories) { mem in
                        SurfaceCard {
                            VStack(alignment: .leading, spacing: 4) {
                                HStack(spacing: 6) {
                                    StatusPill(text: localizedKindLabel(mem.kind, state: state), color: .purple)
                                    Text(mem.entityPath.isEmpty ? "inbox" : mem.entityPath)
                                        .font(.caption2.monospaced())
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                    Spacer()
                                    Button {
                                        onMoveItem(
                                            ExplorerMoveItemPayload(
                                                itemType: "memory",
                                                itemID: mem.id,
                                                title: String(mem.content.prefix(64)),
                                                currentPath: mem.entityPath.isEmpty ? "inbox" : mem.entityPath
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
                                        state.openDeepLink(.memory(id: mem.id, queryHint: String(mem.content.prefix(48))))
                                    } label: {
                                        Image(systemName: "arrow.up.right")
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                    .buttonStyle(.plain)
                                    Button {
                                        pendingDeleteMemory = mem
                                    } label: {
                                        Image(systemName: "trash")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    .buttonStyle(.plain)
                                    .help(state.t("common.delete"))
                                }
                                Text(mem.content)
                                    .font(.caption)
                                    .foregroundStyle(.primary)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .contentShape(Rectangle())
                                    .onTapGesture {
                                        previewMemory = mem
                                    }
                            }
                        }
                    }

                    if hasMoreMemories {
                        HStack {
                            Spacer()
                            if isLoadingMore {
                                ProgressView().controlSize(.small)
                            } else {
                                Button(String(format: state.t("explorer.load_more_memories"), memories.count, max(memoriesTotal, memories.count))) {
                                    onLoadMore()
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                            }
                            Spacer()
                        }
                        .padding(.top, DesignTokens.Spacing.xs)
                    }
                }
            }
        }
        .sheet(item: $previewMemory) { mem in
            ExplorerMemoryPreviewSheet(state: state, memory: mem)
        }
        .confirmationDialog(
            state.t("explorer.confirm.delete_memory.title"),
            isPresented: Binding(
                get: { pendingDeleteMemory != nil },
                set: { if !$0 { pendingDeleteMemory = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let mem = pendingDeleteMemory {
                Button(state.t("common.delete"), role: .destructive) {
                    pendingDeleteMemory = nil
                    onDeleteMemory(mem)
                }
            }
            Button(state.t("common.cancel"), role: .cancel) {
                pendingDeleteMemory = nil
            }
        } message: {
            Text(state.t("explorer.confirm.delete_memory.msg"))
        }
    }
}
