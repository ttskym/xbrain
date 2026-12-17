import SwiftUI
import XBrainKit

public struct SurfaceCard<Content: View>: View {
    private let title: String?
    private let padding: CGFloat
    private let content: () -> Content

    public init(
        title: String? = nil,
        padding: CGFloat = DesignTokens.Spacing.md,
        @ViewBuilder content: @escaping () -> Content
    ) {
        self.title = title
        self.padding = padding
        self.content = content
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: DesignTokens.Spacing.sm) {
            if let title, !title.isEmpty {
                Text(title)
                    .font(.headline)
                    .foregroundStyle(.primary)
            }
            content()
        }
        .padding(padding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DesignTokens.Surface.control)
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.md, style: .continuous)
                .stroke(DesignTokens.Surface.strokeSubtle, lineWidth: 1)
        )
    }
}

public struct StatusPill: View {
    public let text: String
    public let color: Color
    public let systemImage: String?

    public init(text: String, color: Color, systemImage: String? = nil) {
        self.text = text
        self.color = color
        self.systemImage = systemImage
    }

    public var body: some View {
        HStack(spacing: 5) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.caption2.weight(.semibold))
            } else {
                Circle()
                    .fill(color)
                    .frame(width: 6, height: 6)
            }
            Text(text)
                .font(.caption.weight(.medium))
                .lineLimit(1)
        }
        .foregroundStyle(color)
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(color.opacity(0.12))
        .clipShape(Capsule())
        .fixedSize()
        .accessibilityElement(children: .combine)
        .accessibilityLabel(text)
    }
}

public struct NamespaceTagChip: View {
    public let text: String
    public let tint: Color
    public let isSelected: Bool
    public let filledSelected: Bool

    public init(text: String, tint: Color = .secondary, isSelected: Bool = false, filledSelected: Bool = false) {
        self.text = text
        self.tint = tint
        self.isSelected = isSelected
        self.filledSelected = filledSelected
    }

    public var body: some View {
        let fg: Color = isSelected ? (filledSelected ? .white : Color.accentColor) : tint
        let bg: Color = isSelected ? (filledSelected ? Color.accentColor : Color.accentColor.opacity(0.14)) : Color.primary.opacity(0.055)
        Text(text)
            .font(.caption2.monospaced())
            .foregroundStyle(fg)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(bg)
            .clipShape(Capsule())
            .overlay(
                Capsule()
                    .stroke(isSelected && !filledSelected ? Color.accentColor.opacity(0.35) : Color.clear, lineWidth: 1)
            )
            .accessibilityLabel(text)
            .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

/// HTML-design-aligned selectable card for record lists (replaces macOS Finder-style flat blue `List(.inset)` rows).
public struct SelectableRecordCard<Content: View>: View {
    private let isSelected: Bool
    private let onSelect: () -> Void
    private let content: () -> Content

    @State private var isHovered: Bool = false

    public init(
        isSelected: Bool,
        onSelect: @escaping () -> Void,
        @ViewBuilder content: @escaping () -> Content
    ) {
        self.isSelected = isSelected
        self.onSelect = onSelect
        self.content = content
    }

    public var body: some View {
        let shape = RoundedRectangle(cornerRadius: 11, style: .continuous)
        let bgColor: Color = isSelected
            ? DesignTokens.Surface.control
            : (isHovered ? DesignTokens.Surface.cardTint : Color.clear)
        let strokeColor: Color = isSelected
            ? Color.accentColor.opacity(0.45)
            : (isHovered ? DesignTokens.Surface.strokeSubtle : Color.clear)

        content()
            .padding(DesignTokens.Spacing.sm)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(bgColor)
            .clipShape(shape)
            .overlay(shape.stroke(strokeColor, lineWidth: 1))
            .overlay(alignment: .leading) {
                if isSelected {
                    RoundedRectangle(cornerRadius: 2, style: .continuous)
                        .fill(Color.accentColor)
                        .frame(width: 3)
                        .padding(.vertical, 8)
                }
            }
            .shadow(color: isSelected ? Color.black.opacity(0.06) : .clear, radius: 4, y: 1)
            .contentShape(shape)
            .onHover { inside in isHovered = inside }
            .onTapGesture(perform: onSelect)
            .accessibilityAddTraits(isSelected ? [.isButton, .isSelected] : .isButton)
    }
}

public struct EmptyStateView: View {
    public let title: String
    public let systemImage: String
    public let description: String?
    public let actionTitle: String?
    public let action: (() -> Void)?

    public init(
        title: String,
        systemImage: String,
        description: String? = nil,
        actionTitle: String? = nil,
        action: (() -> Void)? = nil
    ) {
        self.title = title
        self.systemImage = systemImage
        self.description = description
        self.actionTitle = actionTitle
        self.action = action
    }

    public var body: some View {
        ContentUnavailableView {
            Label(title, systemImage: systemImage)
        } description: {
            if let description, !description.isEmpty {
                Text(description)
            }
        } actions: {
            if let actionTitle, let action {
                Button(actionTitle, action: action)
                    .buttonStyle(.borderedProminent)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

public struct InlineFeedbackBanner: View {
    public enum Kind {
        case info, success, warning, error

        var color: Color {
            switch self {
            case .info: return .accentColor
            case .success: return .green
            case .warning: return .orange
            case .error: return .red
            }
        }

        var symbol: String {
            switch self {
            case .info: return "info.circle.fill"
            case .success: return "checkmark.circle.fill"
            case .warning: return "exclamationmark.triangle.fill"
            case .error: return "xmark.octagon.fill"
            }
        }
    }

    public let message: String
    public let kind: Kind
    public let onDismiss: (() -> Void)?
    public let copyLabel: String
    public let dismissLabel: String

    public init(message: String, kind: Kind = .info, onDismiss: (() -> Void)? = nil, copyLabel: String = "", dismissLabel: String = "") {
        self.message = message
        self.kind = kind
        self.onDismiss = onDismiss
        self.copyLabel = copyLabel
        self.dismissLabel = dismissLabel
    }

    public var body: some View {
        HStack(spacing: DesignTokens.Spacing.xs) {
            Image(systemName: kind.symbol)
                .foregroundStyle(kind.color)
                .font(.caption)
                .accessibilityHidden(true)
            Text(message)
                .font(.caption)
                .foregroundStyle(.primary)
                .lineLimit(3)
                .textSelection(.enabled)  // server hints must be copyable verbatim
            Spacer()
            if !copyLabel.isEmpty {
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(message, forType: .string)
                } label: {
                    Label(copyLabel, systemImage: "doc.on.doc")
                        .font(.caption2)
                }
                .buttonStyle(.borderless)
                .help(copyLabel)
            }
            if let onDismiss {
                let effectiveDismissLabel = dismissLabel.isEmpty ? L10n.t("a11y.banner.dismiss", lang: .system) : dismissLabel
                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(effectiveDismissLabel)
                .help(effectiveDismissLabel)
            }
        }
        .padding(.horizontal, DesignTokens.Spacing.sm)
        .padding(.vertical, DesignTokens.Spacing.xs)
        .background(kind.color.opacity(0.1))
        .clipShape(RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: DesignTokens.Radius.sm, style: .continuous)
                .stroke(kind.color.opacity(0.25), lineWidth: 1)
        )
    }
}

public struct KeyCapView: View {
    public let keys: String

    public init(_ keys: String) {
        self.keys = keys
    }

    public var body: some View {
        Text(keys)
            .font(.system(size: 11, weight: .medium, design: .monospaced))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(DesignTokens.Surface.control)
            .clipShape(RoundedRectangle(cornerRadius: 4, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 4, style: .continuous)
                    .stroke(DesignTokens.Surface.strokeStrong, lineWidth: 1)
            )
    }
}
