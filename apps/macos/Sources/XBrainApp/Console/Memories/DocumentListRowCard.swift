import SwiftUI
import XBrainKit

struct DocumentListRowCard: View {
    let state: AppState
    let doc: DocumentSummary
    let compact: Bool

    private func docKindColor(_ kind: String) -> Color {
        switch kind.lowercased() {
        case "roadmap": return .purple
        case "spec": return .accentColor
        case "runbook": return .orange
        default: return .teal
        }
    }

    var body: some View {
        let color = docKindColor(doc.docKind)
        VStack(alignment: .leading, spacing: 5) {
            Text(doc.title)
                .font(.subheadline.weight(.semibold))
                .lineLimit(compact ? 1 : 2)
                .truncationMode(.tail)

            HStack(spacing: 6) {
                Text(doc.entityPath.isEmpty ? doc.sourcePath : doc.entityPath)
                    .font(.caption2.monospaced())
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 6)
                HStack(spacing: 5) {
                    Text(localizedDocKindLabel(doc.docKind, state: state))
                        .font(.system(size: 10, weight: .medium))
                        .lineLimit(1)
                        .foregroundStyle(color)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(color.opacity(0.12))
                        .clipShape(Capsule())
                    if doc.chunkCount > 0 {
                        HStack(spacing: 2) {
                            Image(systemName: "square.stack.3d.up")
                                .font(.system(size: 9))
                            Text("\(doc.chunkCount)")
                                .font(.caption2.monospacedDigit())
                        }
                        .foregroundStyle(.tertiary)
                        .help(String(format: state.t("docs.chunks_count"), doc.chunkCount))
                    }
                    Image(systemName: doc.visibility == "family" ? "house" : "lock")
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                }
                .fixedSize()
            }
        }
        .padding(.vertical, 4)
    }
}

struct DocumentListSearchBar: View {
    let state: AppState
    @Binding var searchText: String
    @Binding var kindFilter: String

    private var kindOptions: [(String, String)] {
        [
            ("", state.t("truths.kind.all")),
            ("spec", state.t("docs.kind.spec")),
            ("roadmap", state.t("docs.kind.roadmap")),
            ("runbook", state.t("docs.kind.runbook")),
            ("doc", state.t("docs.kind.doc")),
        ]
    }

    var body: some View {
        HStack(spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField(state.t("docs.search_placeholder"), text: $searchText)
                    .textFieldStyle(.plain)
                    .font(.subheadline)
                if !searchText.isEmpty {
                    Button {
                        searchText = ""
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

            Menu {
                ForEach(kindOptions, id: \.0) { id, label in
                    Button {
                        kindFilter = id
                    } label: {
                        if kindFilter == id {
                            Label(label, systemImage: "checkmark")
                        } else {
                            Text(label)
                        }
                    }
                }
            } label: {
                Image(systemName: kindFilter.isEmpty ? "line.3.horizontal.decrease.circle" : "line.3.horizontal.decrease.circle.fill")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(kindFilter.isEmpty ? .secondary : Color.accentColor)
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .help(state.t("docs.filter.kind"))
        }
        .padding(.horizontal, DesignTokens.Spacing.sm)
        .padding(.top, DesignTokens.Spacing.sm)
        .padding(.bottom, DesignTokens.Spacing.xs)
    }
}
