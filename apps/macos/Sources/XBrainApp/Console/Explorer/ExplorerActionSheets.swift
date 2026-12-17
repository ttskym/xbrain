import SwiftUI
import XBrainKit

public struct ExplorerMoveItemPayload: Identifiable, Equatable, Sendable {
    public var id: String { "\(itemType):\(itemID)" }
    public let itemType: String
    public let itemID: String
    public let title: String
    public let currentPath: String
}

struct ExplorerMoveItemSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let payload: ExplorerMoveItemPayload
    let existingPaths: [String]
    let onSubmit: (String) async -> Bool

    @State private var targetPath: String = ""
    @State private var isSubmitting = false

    private var candidatePaths: [String] {
        existingPaths.filter { $0 != "inbox" && $0 != payload.currentPath }
    }

    private let columns = [
        GridItem(.adaptive(minimum: 110, maximum: 240), spacing: 6, alignment: .leading)
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            Text(state.t("explorer.move.title"))
                .font(.headline)

            VStack(alignment: .leading, spacing: 4) {
                Text(payload.title)
                    .font(.subheadline.weight(.medium))
                    .lineLimit(2)
                Text(payload.currentPath.isEmpty ? "inbox" : payload.currentPath)
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
            }

            TextField(state.t("explorer.move.placeholder"), text: $targetPath)
                .textFieldStyle(.roundedBorder)
                .font(.system(.body, design: .monospaced))

            if !candidatePaths.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(state.t("explorer.move.existing"))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ScrollView {
                        LazyVGrid(columns: columns, alignment: .leading, spacing: 6) {
                            ForEach(candidatePaths, id: \.self) { path in
                                Button {
                                    targetPath = path
                                } label: {
                                    NamespaceTagChip(
                                        text: path,
                                        isSelected: targetPath.trimmingCharacters(in: .whitespacesAndNewlines) == path,
                                        filledSelected: true
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .frame(maxHeight: 140)
                }
            }

            HStack {
                Spacer()
                Button(state.t("common.cancel")) { dismiss() }
                    .disabled(isSubmitting)
                Button(state.t("common.save")) {
                    let clean = targetPath.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !clean.isEmpty else { return }
                    isSubmitting = true
                    Task {
                        let ok = await onSubmit(clean)
                        isSubmitting = false
                        if ok { dismiss() }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(isSubmitting || targetPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 460)
        .onAppear {
            targetPath = payload.currentPath == "inbox" ? "" : payload.currentPath
        }
    }
}

struct ExplorerRenameScopeSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Bindable var state: AppState
    let sourcePath: String
    let existingPaths: [String]
    let onSubmit: (String) async -> Bool

    @State private var targetPath: String = ""
    @State private var isSubmitting = false

    private var candidatePaths: [String] {
        existingPaths.filter {
            $0 != "inbox" && $0 != sourcePath && !$0.hasPrefix(sourcePath + "/")
        }
    }

    private let columns = [
        GridItem(.adaptive(minimum: 110, maximum: 240), spacing: 6, alignment: .leading)
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
            Text(state.t("explorer.rename.title"))
                .font(.headline)

            Text(sourcePath)
                .font(.subheadline.monospaced())
                .foregroundStyle(.secondary)

            TextField(state.t("explorer.rename.placeholder"), text: $targetPath)
                .textFieldStyle(.roundedBorder)
                .font(.system(.body, design: .monospaced))

            if !candidatePaths.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(state.t("explorer.move.existing"))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ScrollView {
                        LazyVGrid(columns: columns, alignment: .leading, spacing: 6) {
                            ForEach(candidatePaths, id: \.self) { path in
                                Button {
                                    targetPath = path
                                } label: {
                                    NamespaceTagChip(
                                        text: path,
                                        isSelected: targetPath.trimmingCharacters(in: .whitespacesAndNewlines) == path,
                                        filledSelected: true
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .frame(maxHeight: 140)
                }
            }

            HStack {
                Spacer()
                Button(state.t("common.cancel")) { dismiss() }
                    .disabled(isSubmitting)
                Button(state.t("common.save")) {
                    let clean = targetPath.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !clean.isEmpty, clean != sourcePath else { return }
                    isSubmitting = true
                    Task {
                        let ok = await onSubmit(clean)
                        isSubmitting = false
                        if ok { dismiss() }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(
                    isSubmitting
                        || targetPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        || targetPath.trimmingCharacters(in: .whitespacesAndNewlines) == sourcePath
                )
            }
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 460)
        .onAppear {
            targetPath = sourcePath
        }
    }
}
