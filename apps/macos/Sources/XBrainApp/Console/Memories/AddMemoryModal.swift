import SwiftUI
import XBrainKit

struct AddMemoryModal: View {
    @Environment(\.dismiss) private var dismiss
    let state: AppState
    let onSaved: () -> Void

    @State private var content = ""
    @State private var tags = ""
    @State private var visibility = "private"
    @State private var err: String?

    var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
            Text(state.t("memories.add")).font(.headline)
            TextEditor(text: $content)
                .frame(minHeight: 120)
                .border(DesignTokens.Surface.strokeSubtle)
            HStack {
                TextField(state.t("memories.tags_placeholder"), text: $tags).textFieldStyle(.roundedBorder)
                Picker("", selection: $visibility) {
                    Text(state.t("visibility.private")).tag("private")
                    Text(state.t("visibility.family")).tag("family")
                }
                .frame(width: 130)
            }
            if let err { Text(err).font(.caption).foregroundStyle(.red) }
            HStack {
                Spacer()
                Button(state.t("common.cancel")) { dismiss() }
                Button(state.t("common.save")) {
                    Task {
                        let tagList = tags.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.filter { !$0.isEmpty }
                        do {
                            try await state.apiClient.createMemory(
                                MemoryCreatePayload(content: content, tags: tagList, visibility: visibility, source: "console")
                            )
                            onSaved()
                            dismiss()
                        } catch {
                            err = error.localizedDescription
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(DesignTokens.Spacing.lg)
        .frame(width: 460, height: 280)
    }
}
