import SwiftUI
import XBrainKit

struct ExplorerTidySheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let onCompleted: (TidyApplyResult) -> Void

    @State private var plan: TidyPlanResponse?
    @State private var selectedMergeIDs: Set<String> = []
    @State private var selectedMoveIDs: Set<String> = []
    @State private var isLoading = true
    @State private var isApplying = false
    @State private var errorText: String?

    private var selectedTotal: Int {
        selectedMergeIDs.count + selectedMoveIDs.count
    }

    var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            headerView

            if let errorText {
                InlineFeedbackBanner(message: errorText, kind: .error) {
                    self.errorText = nil
                }
            }

            if isLoading {
                VStack(spacing: 10) {
                    ProgressView()
                    Text(state.t("common.loading"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, minHeight: 260)
            } else if let plan, plan.subtreeMerges.isEmpty && plan.itemMoves.isEmpty {
                EmptyStateView(
                    title: state.t("explorer.tidy.empty_title"),
                    systemImage: "sparkles",
                    description: state.t("explorer.tidy.empty_desc")
                )
                .frame(maxWidth: .infinity, minHeight: 260)
            } else if let plan {
                checklistBody(plan)
            }

            footerView
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 580)
        .task {
            await loadPlan()
        }
    }

    private var headerView: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 4) {
                Text(state.t("explorer.tidy.title"))
                    .font(.headline)
                Text(state.t("explorer.tidy.subtitle"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            if let plan, !(plan.subtreeMerges.isEmpty && plan.itemMoves.isEmpty) {
                HStack(spacing: 8) {
                    Button(state.t("explorer.tidy.select_all")) {
                        selectedMergeIDs = Set(plan.subtreeMerges.map(\.id))
                        selectedMoveIDs = Set(plan.itemMoves.map(\.id))
                    }
                    .buttonStyle(.borderless)
                    .font(.caption)
                    Button(state.t("explorer.tidy.deselect_all")) {
                        selectedMergeIDs.removeAll()
                        selectedMoveIDs.removeAll()
                    }
                    .buttonStyle(.borderless)
                    .font(.caption)
                }
            }
        }
    }

    private func checklistBody(_ plan: TidyPlanResponse) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                if !plan.subtreeMerges.isEmpty {
                    VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                        Text("\(state.t("explorer.tidy.section.subtrees")) (\(plan.subtreeMerges.count))")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        ForEach(plan.subtreeMerges) { item in
                            mergeRow(item)
                        }
                    }
                }

                if !plan.itemMoves.isEmpty {
                    VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
                        Text("\(state.t("explorer.tidy.section.inbox")) (\(plan.itemMoves.count))")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        ForEach(plan.itemMoves) { item in
                            moveRow(item)
                        }
                    }
                }
            }
            .padding(.vertical, 2)
        }
        .frame(maxHeight: 340)
    }

    private func mergeRow(_ item: TidySubtreeMerge) -> some View {
        let checked = selectedMergeIDs.contains(item.id)
        return SurfaceCard {
            HStack(spacing: 10) {
                Image(systemName: checked ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(checked ? Color.accentColor : .secondary)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(item.sourcePath)
                            .font(.subheadline.monospaced())
                        Image(systemName: "arrow.right")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Text(item.targetPath)
                            .font(.subheadline.weight(.semibold).monospaced())
                            .foregroundStyle(Color.accentColor)
                    }
                    Text(item.reason)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Text("\(item.itemCount)")
                    .font(.caption2.monospacedDigit())
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(Color.primary.opacity(0.06))
                    .clipShape(Capsule())
            }
            .contentShape(Rectangle())
        }
        .onTapGesture {
            if checked {
                selectedMergeIDs.remove(item.id)
            } else {
                selectedMergeIDs.insert(item.id)
            }
        }
    }

    private func moveRow(_ item: TidyItemMove) -> some View {
        let checked = selectedMoveIDs.contains(item.id)
        return SurfaceCard {
            HStack(spacing: 10) {
                Image(systemName: checked ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(checked ? Color.accentColor : .secondary)
                VStack(alignment: .leading, spacing: 3) {
                    Text(item.title)
                        .font(.subheadline)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        StatusPill(text: item.itemType, color: .secondary)
                        Text("inbox")
                            .font(.caption2.monospaced())
                            .foregroundStyle(.secondary)
                        Image(systemName: "arrow.right")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Text(item.targetPath)
                            .font(.caption2.weight(.semibold).monospaced())
                            .foregroundStyle(Color.accentColor)
                    }
                }
                Spacer()
            }
            .contentShape(Rectangle())
        }
        .onTapGesture {
            if checked {
                selectedMoveIDs.remove(item.id)
            } else {
                selectedMoveIDs.insert(item.id)
            }
        }
    }

    private var footerView: some View {
        HStack {
            Spacer()
            Button(state.t("common.cancel")) {
                dismiss()
            }
            .disabled(isApplying)

            Button(String(format: state.t("explorer.tidy.apply"), selectedTotal)) {
                Task { await applySelected() }
            }
            .buttonStyle(.borderedProminent)
            .disabled(isLoading || isApplying || selectedTotal == 0)
        }
    }

    private func loadPlan() async {
        isLoading = true
        defer { isLoading = false }
        do {
            let loaded = try await state.apiClient.fetchTidyPlan()
            plan = loaded
            selectedMergeIDs = Set(loaded.subtreeMerges.map(\.id))
            selectedMoveIDs = Set(loaded.itemMoves.map(\.id))
        } catch {
            errorText = error.localizedDescription
        }
    }

    private func applySelected() async {
        guard let plan else { return }
        isApplying = true
        defer { isApplying = false }
        let merges = plan.subtreeMerges.filter { selectedMergeIDs.contains($0.id) }
        let moves = plan.itemMoves.filter { selectedMoveIDs.contains($0.id) }
        do {
            let result = try await state.apiClient.applyTidyPlan(subtreeMerges: merges, itemMoves: moves)
            onCompleted(result)
            dismiss()
        } catch {
            errorText = error.localizedDescription
        }
    }
}
