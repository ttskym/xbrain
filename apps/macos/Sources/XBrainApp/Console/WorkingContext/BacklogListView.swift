import SwiftUI
import XBrainKit

public struct BacklogListView: View {
    public enum StatusFilter: String, CaseIterable, Identifiable {
        case deferred, active, archived, all
        public var id: String { rawValue }
    }

    @Bindable var state: AppState
    @State private var items: [BacklogItem] = []
    @State private var statusFilter: StatusFilter = .deferred
    @State private var isLoading = false
    @State private var isBusy = false
    @State private var newTitle = ""
    @State private var newEntityPath = ""
    @State private var newSummary = ""
    @State private var banner: (message: String, kind: InlineFeedbackBanner.Kind)?

    public init(state: AppState) {
        self.state = state
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DesignTokens.Spacing.sm) {
                HStack(spacing: 4) {
                    ForEach(StatusFilter.allCases) { f in
                        let selected = statusFilter == f
                        Button {
                            statusFilter = f
                            Task { await load() }
                        } label: {
                            Text(state.t("backlog.filter.\(f.rawValue)"))
                                .font(.caption.weight(selected ? .semibold : .regular))
                                .padding(.horizontal, 10)
                                .padding(.vertical, 4)
                                .background(selected ? Color.accentColor.opacity(0.16) : DesignTokens.Surface.control)
                                .foregroundStyle(selected ? Color.accentColor : Color.secondary)
                                .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }

                Spacer()

                Button {
                    Task { await load() }
                } label: {
                    if isLoading {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: "arrow.clockwise")
                    }
                }
                .buttonStyle(.borderless)
                .disabled(isLoading)
            }
            .padding(.horizontal, DesignTokens.Spacing.md)
            .padding(.vertical, DesignTokens.Spacing.xs)

            Divider()

            if let banner {
                InlineFeedbackBanner(message: banner.message, kind: banner.kind) {
                    self.banner = nil
                }
                .padding(.horizontal, DesignTokens.Spacing.md)
                .padding(.top, DesignTokens.Spacing.sm)
            }

            ScrollView {
                LazyVStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
                    if statusFilter == .deferred || statusFilter == .all {
                        createCard
                    }

                    if items.isEmpty && !isLoading {
                        EmptyStateView(
                            title: state.t("backlog.empty"),
                            systemImage: "tray.and.arrow.down"
                        )
                        .padding(.top, DesignTokens.Spacing.lg)
                    } else {
                        ForEach(items) { item in
                            itemCard(item)
                        }
                    }
                }
                .frame(maxWidth: DesignTokens.Editorial.readerWideMaxWidth, alignment: .leading)
                .padding(DesignTokens.Spacing.lg)
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .background(DesignTokens.Surface.canvas)
        }
        .background(DesignTokens.Surface.canvas)
        .task {
            await load()
        }
    }

    private var createCard: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                HStack(spacing: DesignTokens.Spacing.sm) {
                    TextField(state.t("backlog.title_placeholder"), text: $newTitle)
                        .textFieldStyle(.roundedBorder)
                        .onSubmit { Task { await createItem() } }

                    TextField(state.t("backlog.path_placeholder"), text: $newEntityPath)
                        .textFieldStyle(.roundedBorder)
                        .frame(maxWidth: 200)
                        .onSubmit { Task { await createItem() } }

                    Button {
                        Task { await createItem() }
                    } label: {
                        Label(state.t("backlog.new"), systemImage: "plus")
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isBusy || newTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                TextField(state.t("backlog.summary_placeholder"), text: $newSummary)
                    .textFieldStyle(.roundedBorder)
                    .font(.subheadline)
                    .onSubmit { Task { await createItem() } }
            }
        }
    }

    private func itemCard(_ item: BacklogItem) -> some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                HStack(spacing: 8) {
                    Text(item.title)
                        .font(.headline)
                    if !item.entityPath.isEmpty {
                        NamespaceTagChip(text: item.entityPath)
                    }
                    Spacer()
                    StatusPill(
                        text: item.status,
                        color: item.status == "active" ? .teal : (item.status == "archived" ? .secondary : .orange)
                    )
                }

                if !item.summary.isEmpty {
                    Text(item.summary)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                }

                HStack(spacing: DesignTokens.Spacing.sm) {
                    Text(item.updatedAt.prefix(10))
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                    Spacer()

                    if item.status == "deferred" {
                        Button(state.t("backlog.archive")) {
                            Task { await archiveItem(item) }
                        }
                        .buttonStyle(.bordered)
                        .disabled(isBusy)
                    }

                    Button(state.t("common.delete"), role: .destructive) {
                        Task { await deleteItem(item) }
                    }
                    .buttonStyle(.bordered)
                    .disabled(isBusy)

                    if item.status == "deferred" {
                        Button(state.t("backlog.activate")) {
                            Task { await activateItem(item) }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(isBusy)
                    }
                }
            }
        }
    }

    private func load() async {
        isLoading = true
        defer { isLoading = false }
        do {
            let statusParam = statusFilter == .all ? nil : statusFilter.rawValue
            items = try await state.apiClient.listBacklog(status: statusParam)
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func createItem() async {
        let title = newTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { return }
        let path = newEntityPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let summary = newSummary.trimmingCharacters(in: .whitespacesAndNewlines)
        isBusy = true
        defer { isBusy = false }
        do {
            _ = try await state.apiClient.createBacklog(
                BacklogCreatePayload(
                    title: title,
                    summary: summary,
                    entityPath: path.isEmpty ? "inbox" : path
                )
            )
            newTitle = ""
            newEntityPath = ""
            newSummary = ""
            await load()
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func activateItem(_ item: BacklogItem) async {
        isBusy = true
        defer { isBusy = false }
        do {
            try await state.apiClient.activateBacklog(id: item.id)
            banner = (state.t("backlog.activated_banner"), .success)
            await load()
            await state.refreshOverview(silent: true)
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func archiveItem(_ item: BacklogItem) async {
        isBusy = true
        defer { isBusy = false }
        do {
            try await state.apiClient.archiveBacklog(id: item.id)
            await load()
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }

    private func deleteItem(_ item: BacklogItem) async {
        isBusy = true
        defer { isBusy = false }
        do {
            try await state.apiClient.deleteBacklog(id: item.id)
            await load()
        } catch {
            banner = (error.localizedDescription, .error)
        }
    }
}
