import AppKit
import SwiftUI
import XBrainKit

public struct EventsTimelineView: View {
    @Bindable var state: AppState
    let refreshToken: Int
    let rollupToken: Int

    @State private var events: [MemoryEntry] = []
    @State private var searchQuery: String = ""
    @State private var isLoading = false
    @State private var isRollingUp = false
    @State private var banner: (message: String, kind: InlineFeedbackBanner.Kind)?

    public init(state: AppState, refreshToken: Int = 0, rollupToken: Int = 0) {
        self.state = state
        self.refreshToken = refreshToken
        self.rollupToken = rollupToken
    }

    private var filteredEvents: [MemoryEntry] {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return events }
        return events.filter {
            $0.content.lowercased().contains(q)
                || $0.entityPath.lowercased().contains(q)
                || $0.tags.contains { $0.lowercased().contains(q) }
        }
    }

    private var sections: [MemoryTimelineSection] {
        MemoryTimelineGrouper.group(filteredEvents)
    }

    public var body: some View {
        VStack(spacing: 0) {
            topToolbar

            if let banner {
                InlineFeedbackBanner(message: banner.message, kind: banner.kind) {
                    self.banner = nil
                }
                .frame(maxWidth: DesignTokens.Editorial.readerWideMaxWidth, alignment: .leading)
                .padding(.horizontal, DesignTokens.Spacing.lg)
                .padding(.bottom, DesignTokens.Spacing.xs)
                .frame(maxWidth: .infinity)
            }

            if (isLoading || isRollingUp) && events.isEmpty {
                ProgressView()
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(DesignTokens.Surface.canvas)
            } else if sections.isEmpty {
                EmptyStateView(
                    title: searchQuery.isEmpty ? state.t("events.empty") : state.t("search.dropdown.empty"),
                    systemImage: searchQuery.isEmpty ? "clock.arrow.circlepath" : "magnifyingglass",
                    actionTitle: searchQuery.isEmpty ? state.t("events.rollup") : state.t("search.clear"),
                    action: {
                        if searchQuery.isEmpty {
                            Task { await rollup() }
                        } else {
                            searchQuery = ""
                        }
                    }
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(DesignTokens.Surface.canvas)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                        ForEach(sections) { section in
                            Section {
                                ForEach(section.items) { evt in
                                    EventTimelineRowCard(
                                        state: state,
                                        event: evt,
                                        onDelete: { Task { await deleteEvent(evt.id) } }
                                    )
                                    .id(evt.id)
                                }
                            } header: {
                                Text(section.bucket.title(lang: state.language))
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                    .padding(.horizontal, 2)
                                    .padding(.top, DesignTokens.Spacing.sm)
                            }
                        }
                    }
                    .frame(maxWidth: DesignTokens.Editorial.readerWideMaxWidth, alignment: .leading)
                    .padding(.horizontal, DesignTokens.Spacing.lg)
                    .padding(.bottom, DesignTokens.Spacing.lg)
                    .frame(maxWidth: .infinity, alignment: .center)
                }
                .background(DesignTokens.Surface.canvas)
            }
        }
        .background(DesignTokens.Surface.canvas)
        .task {
            await load()
        }
        .onChange(of: refreshToken) { _, _ in
            Task { await load() }
        }
        .onChange(of: rollupToken) { _, _ in
            Task { await rollup() }
        }
        .onChange(of: state.silentRefreshTick) { _, _ in
            guard !isRollingUp else { return }
            Task { await load() }
        }
    }

    private var topToolbar: some View {
        HStack(spacing: DesignTokens.Spacing.sm) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField(state.t("events.search_placeholder"), text: $searchQuery)
                    .textFieldStyle(.plain)
                    .font(.subheadline)
                if !searchQuery.isEmpty {
                    Button {
                        searchQuery = ""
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

            if isRollingUp {
                ProgressView().controlSize(.small)
                    .frame(width: 28, height: 28)
            } else {
                ExplorerGhostIconButton(
                    systemName: "sparkles",
                    helpText: state.t("events.rollup")
                ) {
                    Task { await rollup() }
                }
                .disabled(isLoading || isRollingUp)
            }
        }
        .frame(maxWidth: DesignTokens.Editorial.readerWideMaxWidth, alignment: .leading)
        .padding(.horizontal, DesignTokens.Spacing.lg)
        .padding(.vertical, DesignTokens.Spacing.sm)
        .frame(maxWidth: .infinity)
        .background(DesignTokens.Surface.canvas)
    }

    private func load() async {
        isLoading = true
        defer { isLoading = false }
        do {
            events = try await state.apiClient.listEvents(days: 30)
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func rollup() async {
        guard !isRollingUp else { return }
        isRollingUp = true
        defer { isRollingUp = false }
        do {
            let written = try await state.apiClient.rollupEvents(days: 7)
            await load()
            if written == 0 {
                banner = (state.t("events.rollup_up_to_date"), .info)
            } else {
                banner = (String(format: state.t("events.rollup_banner"), written), .info)
            }
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func deleteEvent(_ id: String) async {
        do {
            try await state.apiClient.deleteMemory(id: id)
            withAnimation(.easeOut(duration: 0.18)) {
                events.removeAll { $0.id == id }
            }
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }
}

private struct EventTimelineRowCard: View {
    @Bindable var state: AppState
    let event: MemoryEntry
    let onDelete: () -> Void

    @State private var isHovered = false
    @State private var isCopied = false

    var body: some View {
        let ts = event.updatedAt.isEmpty ? event.createdAt : event.updatedAt
        let shape = RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous)

        HStack(alignment: .top, spacing: DesignTokens.Spacing.sm) {
            VStack(spacing: 0) {
                Circle()
                    .fill(Color.indigo)
                    .frame(width: 8, height: 8)
                    .padding(.top, 14)
                Rectangle()
                    .fill(DesignTokens.Surface.strokeSubtle)
                    .frame(width: 1.5)
                    .frame(maxHeight: .infinity)
                    .padding(.top, 4)
            }
            .frame(width: 12)

            VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                HStack(spacing: DesignTokens.Spacing.xs) {
                    if !ts.isEmpty {
                        Text(XBrainFormatters.formatLocalTimestamp(ts))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                    if !event.entityPath.isEmpty {
                        NamespaceTagChip(text: event.entityPath)
                    }
                    Spacer(minLength: 6)
                    HStack(spacing: 4) {
                        ExplorerGhostIconButton(
                            systemName: isCopied ? "checkmark" : "doc.on.doc",
                            helpText: state.t("common.copy"),
                            size: 22,
                            iconFont: .caption,
                            isActive: isCopied
                        ) {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(event.content, forType: .string)
                            isCopied = true
                        }
                        ExplorerGhostIconButton(
                            systemName: "trash",
                            helpText: state.t("common.delete"),
                            size: 22,
                            iconFont: .caption,
                            isDestructive: true,
                            action: onDelete
                        )
                    }
                    .opacity(isHovered || isCopied ? 1 : 0)
                    .allowsHitTesting(isHovered || isCopied)
                }
                .frame(minHeight: 22)

                EditorialMarkdownView(
                    markdown: event.content,
                    compact: true,
                    constrainWidth: false,
                    lang: state.language
                )
            }
            .padding(DesignTokens.Spacing.md)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DesignTokens.Surface.control)
            .clipShape(shape)
            .overlay(shape.stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1))
            .onHover { isHovered = $0 }
        }
    }
}
