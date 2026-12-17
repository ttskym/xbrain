import AppKit
import SwiftUI
import XBrainKit

public struct ShortTermDetailView: View {
    @Bindable var state: AppState
    let item: ShortTermMemoryItem
    let onUpdated: (ShortTermMemoryItem) -> Void
    let onDeleted: () -> Void

    private enum PendingConfirmation: Identifiable {
        case extendTTL
        case closePromote
        case closeOnly
        case deleteItem
        var id: Int { hashValue }
    }

    @State private var copiedHandoff = false
    @State private var copiedAnchor: String?
    @State private var isBusy = false
    @State private var banner: String?
    @State private var showClosePopover = false
    @State private var pendingConfirmation: PendingConfirmation?
    @State private var toastMessage: String?

    public var body: some View {
        PinnedHeaderScrollCanvas(maxWidth: 760) {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                if let banner {
                    InlineFeedbackBanner(message: banner, kind: .info, onDismiss: { self.banner = nil })
                }
                inlineHeader
            }
        } content: {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                SurfaceCard(title: state.t("stm.summary")) {
                    EditorialMarkdownView(
                        markdown: item.summary,
                        constrainWidth: true,
                        lang: state.language,
                        suppressLeadingHeadingTitle: item.title
                    )
                }

                if !item.anchors.isEmpty {
                    SurfaceCard(title: state.t("stm.anchors")) {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(item.anchors, id: \.self) { anchor in
                                HStack {
                                    Text(anchor)
                                        .font(.caption.monospaced())
                                        .textSelection(.enabled)
                                    Spacer()
                                    ExplorerGhostIconButton(
                                        systemName: copiedAnchor == anchor ? "checkmark" : "doc.on.doc",
                                        helpText: state.t("common.copy"),
                                        size: 22,
                                        iconFont: .caption2,
                                        isActive: copiedAnchor == anchor
                                    ) {
                                        NSPasteboard.general.clearContents()
                                        NSPasteboard.general.setString(anchor, forType: .string)
                                        copiedAnchor = anchor
                                    }
                                }
                                .padding(DesignTokens.Spacing.xs)
                                .background(DesignTokens.Surface.canvas)
                                .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
                            }
                        }
                    }
                }

                if !item.nextActions.isEmpty {
                    SurfaceCard(title: state.t("stm.next_actions")) {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(item.nextActions, id: \.self) { action in
                                Label(action, systemImage: "circle")
                                    .font(.callout)
                            }
                        }
                    }
                }
            }
        }
        .overlay(alignment: .bottom) {
            if let toastMessage {
                HStack(spacing: 6) {
                    Image(systemName: "checkmark.circle.fill")
                        .foregroundStyle(.green)
                    Text(toastMessage)
                        .font(.callout.weight(.medium))
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .background(.regularMaterial)
                .clipShape(Capsule())
                .overlay(Capsule().stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1))
                .shadow(color: Color.black.opacity(0.14), radius: 8, y: 3)
                .padding(.bottom, 18)
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .alert(
            confirmationTitle,
            isPresented: Binding(
                get: { pendingConfirmation != nil },
                set: { if !$0 { pendingConfirmation = nil } }
            ),
            presenting: pendingConfirmation
        ) { conf in
            if conf == .deleteItem {
                Button(confirmationActionTitle(for: conf), role: .destructive) {
                    Task { await deleteItem() }
                }
            } else {
                Button(confirmationActionTitle(for: conf)) {
                    switch conf {
                    case .extendTTL: Task { await extendTTL() }
                    case .closePromote: Task { await closeItem(promote: true) }
                    case .closeOnly: Task { await closeItem(promote: false) }
                    case .deleteItem: break
                    }
                }
            }
            Button(state.t("common.cancel"), role: .cancel) {}
        } message: { conf in
            Text(confirmationMessage(for: conf))
        }
    }

    private var inlineHeader: some View {
        let ttl = ShortTermFormatter.remainingTTL(expiresAt: item.expiresAt, ttlHours: item.ttlHours)
        let ts = item.updatedAt.isEmpty ? item.createdAt : item.updatedAt
        return VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            HStack(alignment: .top, spacing: DesignTokens.Spacing.md) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.title)
                        .font(.title.bold())
                        .textSelection(.enabled)
                    Text(item.scopeKey)
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
                Spacer(minLength: DesignTokens.Spacing.sm)
                VStack(alignment: .trailing, spacing: 5) {
                    HStack(spacing: DesignTokens.Spacing.xs) {
                        ExplorerGhostIconButton(
                            systemName: copiedHandoff ? "checkmark" : "doc.on.clipboard",
                            helpText: copiedHandoff ? state.t("stm.handoff_copied") : state.t("stm.copy_handoff"),
                            isActive: copiedHandoff
                        ) {
                            let prompt = ShortTermFormatter.buildHandoffPrompt(item)
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(prompt, forType: .string)
                            copiedHandoff = true
                            showToast(state.t("stm.handoff_copied"))
                            Task {
                                try? await Task.sleep(for: .seconds(2))
                                copiedHandoff = false
                            }
                        }

                        ExplorerGhostIconButton(
                            systemName: "hourglass",
                            helpText: state.t("stm.extend_72h")
                        ) {
                            pendingConfirmation = .extendTTL
                        }
                        .disabled(isBusy)

                        ExplorerGhostIconButton(
                            systemName: "checkmark.circle",
                            helpText: state.t("stm.close_promote")
                        ) {
                            showClosePopover.toggle()
                        }
                        .disabled(isBusy)
                        .popover(isPresented: $showClosePopover, arrowEdge: .bottom) {
                            VStack(alignment: .leading, spacing: 4) {
                                Button {
                                    showClosePopover = false
                                    pendingConfirmation = .closePromote
                                } label: {
                                    Label(state.t("stm.close_promote"), systemImage: "arrow.up.circle")
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                                .buttonStyle(.plain)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 5)

                                Button {
                                    showClosePopover = false
                                    pendingConfirmation = .closeOnly
                                } label: {
                                    Label(state.t("stm.close_only"), systemImage: "checkmark.circle")
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                                .buttonStyle(.plain)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 5)
                            }
                            .font(.callout)
                            .padding(8)
                        }

                        ExplorerGhostIconButton(
                            systemName: state.isFocusMode ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                            helpText: "\(state.t("nav.focus_mode")) (⌘⇧F)"
                        ) {
                            withAnimation(.easeInOut(duration: 0.18)) { state.isFocusMode.toggle() }
                        }

                        ExplorerGhostIconButton(
                            systemName: "trash",
                            helpText: state.t("common.delete"),
                            isDestructive: true
                        ) {
                            pendingConfirmation = .deleteItem
                        }
                        .disabled(isBusy)
                    }
                    if !ts.isEmpty {
                        Text(XBrainFormatters.formatLocalTimestamp(ts))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.tertiary)
                    }
                }
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    StatusPill(
                        text: ttl.isExpired ? state.t("stm.filter.expired") : "\(ttl.hoursLeft)h",
                        color: ttl.isExpired ? .secondary : (ttl.hoursLeft <= 12 ? .orange : .teal)
                    )
                    StatusPill(
                        text: state.t("visibility.\(item.visibility)"),
                        color: item.visibility == "family" ? .green : .secondary,
                        systemImage: item.visibility == "family" ? "house" : "lock"
                    )
                    KnowledgeSourcePill(source: item.sourceAgent, state: state)
                    if !item.sourceRefs.isEmpty {
                        ShortTermSourceRefsBadge(state: state, sourceAgent: item.sourceAgent, sourceRefs: item.sourceRefs)
                    }
                    if !item.tags.isEmpty {
                        Divider().frame(height: 12)
                    }
                    ForEach(item.tags, id: \.self) { tag in
                        NamespaceTagChip(text: "#\(tag)")
                    }
                }
            }
        }
        .padding(.top, (state.isFocusMode && !state.isConsoleFullScreen) ? DesignTokens.Spacing.lg : 0)
    }

    private var confirmationTitle: String {
        switch pendingConfirmation {
        case .extendTTL: return state.t("stm.confirm.extend.title")
        case .closePromote: return state.t("stm.confirm.close_promote.title")
        case .closeOnly: return state.t("stm.confirm.close_only.title")
        case .deleteItem: return state.t("stm.confirm.delete.title")
        case nil: return ""
        }
    }

    private func confirmationMessage(for conf: PendingConfirmation) -> String {
        switch conf {
        case .extendTTL: return state.t("stm.confirm.extend.msg")
        case .closePromote: return state.t("stm.confirm.close_promote.msg")
        case .closeOnly: return state.t("stm.confirm.close_only.msg")
        case .deleteItem: return state.t("stm.confirm.delete.msg")
        }
    }

    private func confirmationActionTitle(for conf: PendingConfirmation) -> String {
        switch conf {
        case .extendTTL: return state.t("stm.extend_72h")
        case .closePromote: return state.t("stm.close_promote")
        case .closeOnly: return state.t("stm.close_only")
        case .deleteItem: return state.t("common.delete")
        }
    }

    private func showToast(_ message: String) {
        withAnimation(.easeOut(duration: 0.18)) {
            toastMessage = message
        }
        Task {
            try? await Task.sleep(for: .seconds(2))
            if toastMessage == message {
                withAnimation(.easeIn(duration: 0.18)) {
                    toastMessage = nil
                }
            }
        }
    }

    private func extendTTL() async {
        isBusy = true
        defer { isBusy = false }
        do {
            let updated = try await state.apiClient.extendShortTermMemory(scopeKey: item.scopeKey, ttlHours: 72)
            onUpdated(updated)
            showToast(state.t("stm.extended_toast"))
        } catch {
            banner = error.localizedDescription
        }
    }

    private func closeItem(promote: Bool) async {
        isBusy = true
        defer { isBusy = false }
        do {
            let res = try await state.apiClient.closeShortTermMemory(scopeKey: item.scopeKey, promoteToMemory: promote)
            onUpdated(res.item)
            showToast(state.t("stm.closed_toast"))
        } catch {
            banner = error.localizedDescription
        }
    }

    private func deleteItem() async {
        isBusy = true
        defer { isBusy = false }
        do {
            try await state.apiClient.deleteShortTermMemory(scopeKey: item.scopeKey)
            onDeleted()
        } catch {
            banner = error.localizedDescription
        }
    }
}


