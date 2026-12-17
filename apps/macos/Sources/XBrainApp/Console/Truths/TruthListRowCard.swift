import SwiftUI
import XBrainKit

struct TruthListRowCard: View {
    let state: AppState
    let fact: TruthFact
    let compact: Bool

    private var kindColor: Color {
        switch fact.kind {
        case "preferences": return .orange
        case "profile": return .purple
        default: return .accentColor
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(fact.title)
                .font(.subheadline.weight(.semibold))
                .lineLimit(1)
                .truncationMode(.tail)

            if !compact {
                let preview = MarkdownSnippetFormatter.plainPreview(fact.content, maxLength: 72)
                if !preview.isEmpty {
                    Text(preview)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }

            HStack(spacing: 6) {
                Text(fact.key)
                    .font(.caption2.monospaced())
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 6)
                HStack(spacing: 5) {
                    Text(localizedKindLabel(fact.kind, state: state))
                        .font(.system(size: 10, weight: .medium))
                        .lineLimit(1)
                        .foregroundStyle(kindColor)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(kindColor.opacity(0.12))
                        .clipShape(Capsule())
                    Text("v\(fact.version)")
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.tertiary)
                    Image(systemName: fact.visibility == "family" ? "house" : "lock")
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                }
                .fixedSize()
            }
        }
        .padding(.vertical, 4)
    }
}

struct TruthListSearchBar: View {
    let state: AppState
    @Binding var searchText: String
    @Binding var kindFilter: String

    private var kindOptions: [(String, String)] {
        [
            ("", state.t("truths.kind.all")),
            ("entities", state.t("truths.kind.entities")),
            ("preferences", state.t("truths.kind.preferences")),
            ("profile", state.t("truths.kind.profile")),
        ]
    }

    var body: some View {
        HStack(spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField(state.t("truths.search_placeholder"), text: $searchText)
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
            .help(state.t("truths.field.kind"))
        }
        .padding(.horizontal, DesignTokens.Spacing.sm)
        .padding(.top, DesignTokens.Spacing.sm)
        .padding(.bottom, DesignTokens.Spacing.xs)
    }
}
