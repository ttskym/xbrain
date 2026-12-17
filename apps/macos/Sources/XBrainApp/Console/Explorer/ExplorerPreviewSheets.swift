import SwiftUI
import XBrainKit

struct ExplorerTruthPreviewSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let fact: TruthFact

    var body: some View {
        PinnedHeaderScrollCanvas(maxWidth: DesignTokens.Editorial.readerMaxWidth) {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                HStack(alignment: .top, spacing: DesignTokens.Spacing.md) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(fact.title)
                            .font(.title.bold())
                            .textSelection(.enabled)
                        HStack(spacing: 6) {
                            Text(fact.key)
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                            StatusPill(
                                text: localizedKindLabel(fact.kind, state: state),
                                color: fact.kind == "preferences" ? .orange : (fact.kind == "profile" ? .purple : .accentColor)
                            )
                        }
                    }
                    Spacer(minLength: DesignTokens.Spacing.sm)
                    VStack(alignment: .trailing, spacing: 5) {
                        HStack(spacing: DesignTokens.Spacing.xs) {
                            ExplorerGhostIconButton(
                                systemName: "arrow.up.right",
                                helpText: state.t("explorer.edit_in_truths")
                            ) {
                                dismiss()
                                state.openDeepLink(.truth(key: fact.key))
                            }
                            ExplorerGhostIconButton(
                                systemName: "xmark",
                                helpText: state.t("common.close")
                            ) {
                                dismiss()
                            }
                        }
                        if !fact.updatedAt.isEmpty {
                            Text(XBrainFormatters.formatLocalTimestamp(fact.updatedAt))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.tertiary)
                        }
                    }
                }

                inlineMetadataStrip
            }
        } content: {
            SurfaceCard(padding: DesignTokens.Spacing.lg) {
                EditorialMarkdownView(
                    markdown: fact.content,
                    constrainWidth: false,
                    lang: state.language,
                    suppressLeadingHeadingTitle: fact.title
                )
            }
        }
        .background(DesignTokens.Surface.canvas)
        .frame(width: 720, height: 580)
    }

    private var inlineMetadataStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                StatusPill(text: "v\(fact.version)", color: .accentColor)
                StatusPill(
                    text: state.t("visibility.\(fact.visibility)"),
                    color: fact.visibility == "family" ? .green : .secondary,
                    systemImage: fact.visibility == "family" ? "house" : "lock"
                )
                if !fact.source.isEmpty {
                    KnowledgeSourcePill(source: fact.source, state: state)
                }
                if !fact.tags.isEmpty {
                    Divider().frame(height: 12)
                }
                ForEach(fact.tags, id: \.self) { tag in
                    NamespaceTagChip(text: "#\(tag)")
                }
            }
        }
        .padding(.bottom, DesignTokens.Spacing.xs)
    }
}

struct ExplorerMemoryPreviewSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let memory: MemoryEntry

    private var timestamp: String {
        memory.updatedAt.isEmpty ? memory.createdAt : memory.updatedAt
    }

    var body: some View {
        PinnedHeaderScrollCanvas(maxWidth: DesignTokens.Editorial.readerMaxWidth) {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                HStack(alignment: .top, spacing: DesignTokens.Spacing.md) {
                    HStack(spacing: 6) {
                        StatusPill(
                            text: localizedKindLabel(memory.kind, state: state),
                            color: .purple
                        )
                        Text(memory.entityPath.isEmpty ? "inbox" : memory.entityPath)
                            .font(.subheadline.monospaced())
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                    }
                    Spacer(minLength: DesignTokens.Spacing.sm)
                    VStack(alignment: .trailing, spacing: 5) {
                        HStack(spacing: DesignTokens.Spacing.xs) {
                            ExplorerGhostIconButton(
                                systemName: "arrow.up.right",
                                helpText: state.t("explorer.open_in_memories")
                            ) {
                                dismiss()
                                state.openDeepLink(.memory(id: memory.id, queryHint: String(memory.content.prefix(48))))
                            }
                            ExplorerGhostIconButton(
                                systemName: "xmark",
                                helpText: state.t("common.close")
                            ) {
                                dismiss()
                            }
                        }
                        if !timestamp.isEmpty {
                            Text(XBrainFormatters.formatLocalTimestamp(timestamp))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.tertiary)
                        }
                    }
                }

                inlineMetadataStrip
            }
        } content: {
            SurfaceCard(padding: DesignTokens.Spacing.lg) {
                EditorialMarkdownView(
                    markdown: memory.content,
                    constrainWidth: false,
                    lang: state.language
                )
            }
        }
        .background(DesignTokens.Surface.canvas)
        .frame(width: 720, height: 520)
    }

    private var inlineMetadataStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                StatusPill(
                    text: state.t("visibility.\(memory.visibility)"),
                    color: memory.visibility == "family" ? .green : .secondary,
                    systemImage: memory.visibility == "family" ? "house" : "lock"
                )
                if !memory.source.isEmpty {
                    NamespaceTagChip(text: memory.source)
                }
                ForEach(memory.tags, id: \.self) { tag in
                    NamespaceTagChip(text: "#\(tag)")
                }
            }
        }
        .padding(.bottom, DesignTokens.Spacing.xs)
    }
}

struct ExplorerSessionPreviewSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let item: ShortTermMemoryItem

    var body: some View {
        PinnedHeaderScrollCanvas(maxWidth: DesignTokens.Editorial.readerMaxWidth) {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                HStack(alignment: .top, spacing: DesignTokens.Spacing.md) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(item.title)
                            .font(.title.bold())
                            .textSelection(.enabled)
                        HStack(spacing: 6) {
                            Text(item.entityPath.isEmpty ? item.scopeKey : item.entityPath)
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                            StatusPill(
                                text: localizedKindLabel(item.kind, state: state),
                                color: .teal
                            )
                        }
                    }
                    Spacer(minLength: DesignTokens.Spacing.sm)
                    VStack(alignment: .trailing, spacing: 5) {
                        HStack(spacing: DesignTokens.Spacing.xs) {
                            ExplorerGhostIconButton(
                                systemName: "arrow.up.right",
                                helpText: state.t("explorer.open_in_section")
                            ) {
                                dismiss()
                                state.openDeepLink(.shortTerm(item: item))
                            }
                            ExplorerGhostIconButton(
                                systemName: "xmark",
                                helpText: state.t("common.close")
                            ) {
                                dismiss()
                            }
                        }
                        if !item.updatedAt.isEmpty {
                            Text(XBrainFormatters.formatLocalTimestamp(item.updatedAt))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.tertiary)
                        }
                    }
                }

                inlineMetadataStrip
            }
        } content: {
            SurfaceCard(padding: DesignTokens.Spacing.lg) {
                EditorialMarkdownView(
                    markdown: item.summary,
                    constrainWidth: false,
                    lang: state.language,
                    suppressLeadingHeadingTitle: item.title
                )
            }
        }
        .background(DesignTokens.Surface.canvas)
        .frame(width: 720, height: 520)
    }

    private var inlineMetadataStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                StatusPill(
                    text: state.t("visibility.\(item.visibility)"),
                    color: item.visibility == "family" ? .green : .secondary,
                    systemImage: item.visibility == "family" ? "house" : "lock"
                )
                if !item.sourceAgent.isEmpty {
                    NamespaceTagChip(text: item.sourceAgent)
                }
                ForEach(item.tags, id: \.self) { tag in
                    NamespaceTagChip(text: "#\(tag)")
                }
            }
        }
        .padding(.bottom, DesignTokens.Spacing.xs)
    }
}
