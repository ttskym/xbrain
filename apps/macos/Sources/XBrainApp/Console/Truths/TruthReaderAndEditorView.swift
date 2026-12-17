import SwiftUI
import XBrainKit

public struct TruthReaderAndEditorView: View {
    @Bindable var state: AppState
    let fact: TruthFact
    @Binding var isEditing: Bool
    @Binding var editTitle: String
    @Binding var editContent: String
    @Binding var editTags: String
    @Binding var editVisibility: String
    @Binding var editReason: String
    let isBusy: Bool
    let onSave: () -> Void
    let onShowHistory: () -> Void
    let onDelete: () -> Void

    @State private var showPreviewWhileEditing: Bool = false
    @State private var showDeleteConfirm: Bool = false

    private var readerMaxWidth: CGFloat {
        state.isConsoleFullScreen ? DesignTokens.Editorial.readerWideMaxWidth : DesignTokens.Editorial.readerMaxWidth
    }

    public var body: some View {
        mainCanvas
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(DesignTokens.Surface.canvas)
            .confirmationDialog(state.t("truths.delete"), isPresented: $showDeleteConfirm, titleVisibility: .visible) {
                Button(state.t("truths.delete"), role: .destructive) { onDelete() }
                Button(state.t("common.cancel"), role: .cancel) {}
            }
    }

    @ViewBuilder
    private var mainCanvas: some View {
        if isEditing {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                HStack(spacing: DesignTokens.Spacing.sm) {
                    Text(fact.key)
                        .font(.caption.monospaced())
                        .foregroundStyle(Color.accentColor)
                    Spacer()
                    Picker("", selection: $showPreviewWhileEditing) {
                        Text(state.t("markdown.edit")).tag(false)
                        Text(state.t("markdown.preview")).tag(true)
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 150)
                    Button(state.t("common.cancel")) { isEditing = false }
                    Button(state.t("truths.save")) { onSave() }
                        .buttonStyle(.borderedProminent)
                        .keyboardShortcut(.return, modifiers: .command)
                        .disabled(isBusy)
                }
                TextField(state.t("truths.field.title"), text: $editTitle)
                    .textFieldStyle(.roundedBorder)
                HStack {
                    TextField(state.t("memories.tags_placeholder"), text: $editTags)
                        .textFieldStyle(.roundedBorder)
                    Picker("", selection: $editVisibility) {
                        Text(state.t("visibility.private")).tag("private")
                        Text(state.t("visibility.family")).tag("family")
                    }
                    .frame(width: 130)
                }
                TextField(state.t("truths.field.reason"), text: $editReason)
                    .textFieldStyle(.roundedBorder)

                if showPreviewWhileEditing {
                    ScrollView {
                        EditorialMarkdownView(
                            markdown: editContent,
                            constrainWidth: true,
                            maxWidth: readerMaxWidth,
                            lang: state.language,
                            suppressLeadingHeadingTitle: editTitle
                        )
                            .padding(DesignTokens.Spacing.md)
                    }
                    .background(DesignTokens.Surface.canvas)
                    .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                            .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
                    )
                } else {
                    TextEditor(text: $editContent)
                        .font(.system(.body, design: .monospaced))
                        .padding(DesignTokens.Spacing.xs)
                        .background(DesignTokens.Surface.canvas)
                        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                                .stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1)
                        )
                }
            }
            .frame(maxWidth: readerMaxWidth, alignment: .leading)
            .padding(DesignTokens.Spacing.xl)
            .frame(maxWidth: .infinity, alignment: .center)
        } else {
            PinnedHeaderScrollCanvas(maxWidth: readerMaxWidth) {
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
                                    systemName: "pencil",
                                    helpText: "\(state.t("markdown.edit")) (⌘E)"
                                ) {
                                    isEditing = true
                                }
                                .keyboardShortcut("e", modifiers: .command)
                                ExplorerGhostIconButton(
                                    systemName: "clock.arrow.circlepath",
                                    helpText: state.t("truths.history")
                                ) {
                                    onShowHistory()
                                }
                                .disabled(fact.version <= 1)
                                ExplorerGhostIconButton(
                                    systemName: state.isFocusMode ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                                    helpText: "\(state.t("nav.focus_mode")) (⌘⇧F)"
                                ) {
                                    withAnimation(.easeInOut(duration: 0.18)) { state.isFocusMode.toggle() }
                                }
                                ExplorerGhostIconButton(
                                    systemName: "trash",
                                    helpText: state.t("truths.delete"),
                                    isDestructive: true
                                ) {
                                    showDeleteConfirm = true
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
                .padding(.top, (state.isFocusMode && !state.isConsoleFullScreen) ? DesignTokens.Spacing.lg : 0)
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
        }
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

struct KnowledgeSourcePill: View {
    let source: String
    let state: AppState

    var body: some View {
        if let info = SourceAgentBadgeInfo.resolveDisplay(source) {
            let text: String = switch info.label {
            case "console": state.t("truths.source.console")
            case "mcp": state.t("truths.source.mcp")
            default: info.label
            }
            StatusPill(text: text, color: .teal, systemImage: info.symbol)
        }
    }
}

public struct NewTruthModal: View {
    @Environment(\.dismiss) private var dismiss
    let state: AppState
    let onCreated: (TruthFact) -> Void

    @State private var key = ""
    @State private var title = ""
    @State private var tags = ""
    @State private var visibility = "private"
    @State private var content = ""
    @State private var errorText: String?

    public var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
            Text(state.t("truths.new")).font(.headline)
            TextField(state.t("truths.field.key"), text: $key).textFieldStyle(.roundedBorder)
            TextField(state.t("truths.field.title"), text: $title).textFieldStyle(.roundedBorder)
            HStack {
                TextField(state.t("memories.tags_placeholder"), text: $tags).textFieldStyle(.roundedBorder)
                Picker("", selection: $visibility) {
                    Text(state.t("visibility.private")).tag("private")
                    Text(state.t("visibility.family")).tag("family")
                }
                .frame(width: 130)
            }
            TextEditor(text: $content)
                .font(.system(.body, design: .monospaced))
                .frame(minHeight: 180)
                .border(DesignTokens.Surface.strokeSubtle)
            if let errorText { Text(errorText).font(.caption).foregroundStyle(.red) }
            HStack {
                Spacer()
                Button(state.t("common.cancel")) { dismiss() }
                Button(state.t("common.save")) {
                    Task {
                        let tagList = tags.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.filter { !$0.isEmpty }
                        do {
                            let created = try await state.apiClient.upsertTruth(
                                key: key.trimmingCharacters(in: .whitespacesAndNewlines),
                                payload: TruthUpsertPayload(title: title, content: content, tags: tagList, visibility: visibility, reason: "created_via_console")
                            )
                            onCreated(created)
                            dismiss()
                        } catch {
                            errorText = error.localizedDescription
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(key.trimmingCharacters(in: .whitespaces).isEmpty || title.isEmpty || content.isEmpty)
            }
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 520, height: 420)
    }
}
