import AppKit
import SwiftUI

/// Centralized spacing, corner radii, editorial typography, and semantic surface tokens.
public enum DesignTokens {
    public enum Spacing {
        public static let xxs: CGFloat = 4
        public static let xs: CGFloat = 8
        public static let sm: CGFloat = 12
        public static let md: CGFloat = 16
        public static let lg: CGFloat = 20
        public static let xl: CGFloat = 24
        public static let xxl: CGFloat = 32
    }

    public enum Radius {
        public static let sm: CGFloat = 6
        public static let md: CGFloat = 10
        public static let lg: CGFloat = 14
    }

    public enum Editorial {
        public static let readerMaxWidth: CGFloat = 720
        public static let readerWideMaxWidth: CGFloat = 760
        public static let bodySize: CGFloat = 14.5
        public static let lineSpacing: CGFloat = 6.5
        public static let paragraphSpacing: CGFloat = 14
        public static let h1TopSpacing: CGFloat = 24
        public static let h2TopSpacing: CGFloat = 18
        public static let h3TopSpacing: CGFloat = 12
    }

    public enum Surface {
        /// Solid high-contrast background for reading & diff surfaces (never translucent material).
        public static let canvas = Color(nsColor: .textBackgroundColor)
        /// Solid secondary surface for cards & inspector sections.
        public static let control = Color(nsColor: .controlBackgroundColor)
        /// Subtle elevated card tint over solid canvas.
        public static let cardTint = Color.primary.opacity(0.035)
        /// Hairline 1px border for crisp separation in both Light and Dark appearances.
        public static let strokeSubtle = Color.primary.opacity(0.08)
        public static let strokeStrong = Color.primary.opacity(0.14)
    }
}
