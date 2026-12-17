import SwiftUI

/// Scroll container for `SelectableRecordCard` lists that restores `↑` / `↓` keyboard navigation.
public struct RecordCardListScroll<ID: Hashable, Content: View>: View {
    private let ids: [ID]
    private let selectedID: ID?
    private let onSelect: (ID) -> Void
    private let content: () -> Content

    @FocusState private var isFocused: Bool

    public init(
        ids: [ID],
        selectedID: ID?,
        onSelect: @escaping (ID) -> Void,
        @ViewBuilder content: @escaping () -> Content
    ) {
        self.ids = ids
        self.selectedID = selectedID
        self.onSelect = onSelect
        self.content = content
    }

    public var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(spacing: 6) {
                    content()
                }
                .padding(.horizontal, DesignTokens.Spacing.xs)
                .padding(.top, 16)
                .padding(.bottom, DesignTokens.Spacing.xs)
            }
            .background(DesignTokens.Surface.control.opacity(0.45))
            .overlay(alignment: .top) {
                LinearGradient(
                    colors: [DesignTokens.Surface.control.opacity(0.85), DesignTokens.Surface.control.opacity(0)],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: 14)
                .allowsHitTesting(false)
            }
            .focusable()
            .focusEffectDisabled()
            .focused($isFocused)
            .simultaneousGesture(TapGesture().onEnded { isFocused = true })
            .onMoveCommand { direction in
                guard !ids.isEmpty else { return }
                let nextIndex: Int
                if let selectedID, let idx = ids.firstIndex(of: selectedID) {
                    switch direction {
                    case .up:
                        nextIndex = max(0, idx - 1)
                    case .down:
                        nextIndex = min(ids.count - 1, idx + 1)
                    default:
                        return
                    }
                } else {
                    nextIndex = 0
                }
                let targetID = ids[nextIndex]
                onSelect(targetID)
                withAnimation(.easeOut(duration: 0.12)) {
                    proxy.scrollTo(targetID, anchor: .center)
                }
            }
        }
    }
}

/// 20pt left-edge strip shown when the secondary record list is collapsed, allowing 1-click re-expansion.
public struct CollapsedListExpandRail: View {
    private let helpText: String
    private let onExpand: () -> Void

    public init(helpText: String, onExpand: @escaping () -> Void) {
        self.helpText = helpText
        self.onExpand = onExpand
    }

    public var body: some View {
        Button(action: onExpand) {
            VStack {
                Image(systemName: "chevron.right.2")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .padding(.top, DesignTokens.Spacing.sm)
                Spacer()
            }
            .frame(width: 20)
            .frame(maxHeight: .infinity)
            .background(DesignTokens.Surface.control.opacity(0.45))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(helpText)
        .overlay(alignment: .trailing) {
            Rectangle()
                .fill(DesignTokens.Surface.strokeSubtle)
                .frame(width: 1)
        }
    }
}
