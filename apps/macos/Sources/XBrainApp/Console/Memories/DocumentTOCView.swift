import SwiftUI
import XBrainKit

public struct DocumentTOCView: View {
    @Bindable var state: AppState
    let items: [MarkdownTOCItem]
    let activeBlockIndex: Int?
    let onSelectBlock: (Int) -> Void
    var onUnpin: (() -> Void)? = nil

    public init(
        state: AppState,
        items: [MarkdownTOCItem],
        activeBlockIndex: Int? = nil,
        onSelectBlock: @escaping (Int) -> Void,
        onUnpin: (() -> Void)? = nil
    ) {
        self.state = state
        self.items = items
        self.activeBlockIndex = activeBlockIndex
        self.onSelectBlock = onSelectBlock
        self.onUnpin = onUnpin
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(state.t("docs.toc.title"))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Spacer()
                    if let onUnpin {
                        Button {
                            onUnpin()
                        } label: {
                            Image(systemName: "pin.slash")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.borderless)
                        .help(state.t("docs.toc.unpin"))
                    }
                }
                .padding(.bottom, 4)

                DocumentTOCListContent(
                    state: state,
                    items: items,
                    activeBlockIndex: activeBlockIndex,
                    onSelectBlock: onSelectBlock
                )
            }
            .padding(DesignTokens.Spacing.md)
        }
        .background(DesignTokens.Surface.control.opacity(0.6))
    }
}

/// Right-edge 24pt minimap rail + true floating frosted-glass overlay (zero layout squeeze, debounced hover).
public struct DocumentTOCMinimapOverlay: View {
    @Bindable var state: AppState
    let items: [MarkdownTOCItem]
    let activeBlockIndex: Int?
    let canPin: Bool
    let onSelectBlock: (Int) -> Void
    let onPin: () -> Void

    @State private var isRailHovered: Bool = false
    @State private var isCardHovered: Bool = false
    @State private var isPinnedOpen: Bool = false
    @State private var isShowingOverlay: Bool = false
    @State private var dismissTask: Task<Void, Never>?

    private var effectiveActiveBlock: Int? {
        activeBlockIndex ?? items.first?.blockIndex
    }

    public var body: some View {
        ZStack(alignment: .topTrailing) {
            // 24pt right-edge minimap rail
            VStack(alignment: .trailing, spacing: 6) {
                ForEach(Array(items.prefix(24))) { item in
                    let isActive = item.blockIndex == effectiveActiveBlock
                    RoundedRectangle(cornerRadius: 1.5, style: .continuous)
                        .fill(isActive ? Color.accentColor : Color.primary.opacity(isRailHovered ? 0.5 : 0.22))
                        .frame(width: item.level == 1 ? 14 : (item.level == 2 ? 10 : 7), height: isActive ? 3.5 : (item.level == 1 ? 3 : 2))
                }
            }
            .padding(.vertical, DesignTokens.Spacing.md)
            .padding(.horizontal, 5)
            .frame(width: 24)
            .frame(maxHeight: .infinity)
            .background(DesignTokens.Surface.canvas)
            .overlay(alignment: .leading) {
                Rectangle()
                    .fill(DesignTokens.Surface.strokeSubtle)
                    .frame(width: 1)
            }
            .contentShape(Rectangle())
            .help(state.t("docs.toc.floating_hint"))
            .onHover { inside in
                isRailHovered = inside
                updateHoverState()
            }
            .onTapGesture {
                withAnimation(.easeOut(duration: 0.14)) {
                    isPinnedOpen.toggle()
                    isShowingOverlay = isPinnedOpen || isRailHovered || isCardHovered
                }
            }

            if isShowingOverlay {
                floatingCard
                    .padding(.top, DesignTokens.Spacing.md)
                    .padding(.trailing, 24)
                    .transition(.opacity.combined(with: .scale(scale: 0.97, anchor: .topTrailing)))
                    .onHover { inside in
                        isCardHovered = inside
                        updateHoverState()
                    }
            }
        }
        .onDisappear {
            dismissTask?.cancel()
        }
    }

    private func updateHoverState() {
        dismissTask?.cancel()
        if isRailHovered || isCardHovered || isPinnedOpen {
            withAnimation(.easeOut(duration: 0.14)) {
                isShowingOverlay = true
            }
        } else {
            dismissTask = Task { @MainActor in
                try? await Task.sleep(for: .milliseconds(180))
                guard !Task.isCancelled else { return }
                if !isRailHovered && !isCardHovered && !isPinnedOpen {
                    withAnimation(.easeOut(duration: 0.14)) {
                        isShowingOverlay = false
                    }
                }
            }
        }
    }

    private var floatingCard: some View {
        let shape = RoundedRectangle(cornerRadius: DesignTokens.Radius.lg, style: .continuous)
        return VStack(alignment: .leading, spacing: DesignTokens.Spacing.xs) {
            HStack(spacing: 6) {
                Text(state.t("docs.toc.title"))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.primary)
                Text("·")
                    .foregroundStyle(.tertiary)
                Text(String(format: state.t("docs.sections_count"), items.count))
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                Spacer()
                if canPin {
                    Button {
                        closeOverlay()
                        onPin()
                    } label: {
                        Label(state.t("docs.toc.pin"), systemImage: "pin")
                            .font(.caption2)
                    }
                    .buttonStyle(.borderless)
                } else {
                    Text(state.t("docs.toc.floating_badge"))
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                }
            }
            Divider()
            ScrollView {
                DocumentTOCListContent(
                    state: state,
                    items: items,
                    activeBlockIndex: effectiveActiveBlock
                ) { blockIndex in
                    closeOverlay()
                    onSelectBlock(blockIndex)
                }
            }
            .frame(maxHeight: 320)
        }
        .padding(DesignTokens.Spacing.md)
        .frame(width: 244)
        .background(.regularMaterial)
        .clipShape(shape)
        .overlay(shape.stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1))
        .shadow(color: Color.black.opacity(0.18), radius: 16, y: 6)
    }

    private func closeOverlay() {
        dismissTask?.cancel()
        isPinnedOpen = false
        isRailHovered = false
        isCardHovered = false
        isShowingOverlay = false
    }
}

private struct DocumentTOCListContent: View {
    @Bindable var state: AppState
    let items: [MarkdownTOCItem]
    let activeBlockIndex: Int?
    let onSelectBlock: (Int) -> Void

    var body: some View {
        let effectiveActive = activeBlockIndex ?? items.first?.blockIndex
        VStack(alignment: .leading, spacing: 3) {
            if items.isEmpty {
                Text(state.t("docs.toc.empty"))
                    .font(.caption)
                    .foregroundStyle(.tertiary)
            } else {
                ForEach(items) { item in
                    let isActive = item.blockIndex == effectiveActive
                    Button {
                        onSelectBlock(item.blockIndex)
                    } label: {
                        HStack(spacing: 6) {
                            Circle()
                                .fill(isActive ? Color.accentColor : (item.level == 1 ? Color.accentColor.opacity(0.55) : Color.secondary.opacity(0.4)))
                                .frame(width: isActive ? 6 : 4.5, height: isActive ? 6 : 4.5)
                            Text(item.title)
                                .font(isActive || item.level == 1 ? .caption.weight(.semibold) : .caption)
                                .foregroundStyle(isActive ? Color.accentColor : (item.level == 1 ? .primary : .secondary))
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.leading, CGFloat(max(0, item.level - 1)) * 10)
                        .padding(.vertical, 4)
                        .padding(.horizontal, 6)
                        .background(isActive ? Color.accentColor.opacity(0.1) : Color.clear)
                        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }
}
