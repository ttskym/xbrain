import SwiftUI

private struct BodyScrollOffsetKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = nextValue()
    }
}

/// Pinned header + independently scrolling body with a scroll-revealed hairline divider.
public struct PinnedHeaderScrollCanvas<Header: View, Content: View, Overlay: View>: View {
    private let maxWidth: CGFloat
    private let coordinateSpaceName: String
    private let header: () -> Header
    private let content: () -> Content
    private let bodyOverlay: () -> Overlay

    @State private var isScrolled: Bool = false

    public init(
        maxWidth: CGFloat,
        coordinateSpaceName: String = "pinnedBodyScroll",
        @ViewBuilder header: @escaping () -> Header,
        @ViewBuilder content: @escaping () -> Content,
        @ViewBuilder bodyOverlay: @escaping () -> Overlay
    ) {
        self.maxWidth = maxWidth
        self.coordinateSpaceName = coordinateSpaceName
        self.header = header
        self.content = content
        self.bodyOverlay = bodyOverlay
    }

    public init(
        maxWidth: CGFloat,
        coordinateSpaceName: String = "pinnedBodyScroll",
        @ViewBuilder header: @escaping () -> Header,
        @ViewBuilder content: @escaping () -> Content
    ) where Overlay == EmptyView {
        self.init(
            maxWidth: maxWidth,
            coordinateSpaceName: coordinateSpaceName,
            header: header,
            content: content,
            bodyOverlay: { EmptyView() }
        )
    }

    public var body: some View {
        VStack(spacing: 0) {
            header()
                .frame(maxWidth: maxWidth, alignment: .leading)
                .padding(.horizontal, DesignTokens.Spacing.xl)
                .padding(.top, DesignTokens.Spacing.lg)
                .padding(.bottom, DesignTokens.Spacing.sm)
                .frame(maxWidth: .infinity)
                .background(DesignTokens.Surface.canvas)

            Rectangle()
                .fill(DesignTokens.Surface.strokeSubtle)
                .frame(height: 0.5)
                .opacity(isScrolled ? 1 : 0)
                .animation(.easeInOut(duration: 0.15), value: isScrolled)

            ZStack(alignment: .topTrailing) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 0) {
                        GeometryReader { geo in
                            Color.clear.preference(
                                key: BodyScrollOffsetKey.self,
                                value: geo.frame(in: .named(coordinateSpaceName)).minY
                            )
                        }
                        .frame(height: 0)

                        content()
                    }
                    .frame(maxWidth: maxWidth, alignment: .leading)
                    .padding(.horizontal, DesignTokens.Spacing.xl)
                    .padding(.top, DesignTokens.Spacing.sm)
                    .padding(.bottom, DesignTokens.Spacing.xl)
                    .frame(maxWidth: .infinity)
                }
                .coordinateSpace(name: coordinateSpaceName)
                .onPreferenceChange(BodyScrollOffsetKey.self) { minY in
                    let next = minY < -4
                    if next != isScrolled {
                        isScrolled = next
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)

                bodyOverlay()
            }
        }
        .background(DesignTokens.Surface.canvas)
    }
}
