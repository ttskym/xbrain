import AppKit
import XBrainKit
import SwiftUI

@MainActor
public final class MenuBarController: NSObject {
    private let state: AppState
    private let statusItem: NSStatusItem
    private let popover: NSPopover

    public init(state: AppState) {
        self.state = state
        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        self.popover = NSPopover()
        super.init()

        popover.behavior = .transient
        let hosting = NSHostingController(
            rootView: MenuBarPopoverView(state: state) { [weak self] in
                self?.popover.performClose(nil)
            }
        )
        hosting.sizingOptions = [.preferredContentSize]
        popover.contentViewController = hosting

        if let button = statusItem.button {
            button.target = self
            button.action = #selector(togglePopover(_:))
        }
        updateIcon(overview: state.overview)
    }

    @objc private func togglePopover(_ sender: AnyObject?) {
        guard let button = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(sender)
        } else {
            Task { await state.refreshOverview(silent: true) }
            popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
            popover.contentViewController?.view.window?.makeKey()
        }
    }

    public func updateIcon(overview: OverviewResponse?) {
        guard let button = statusItem.button else { return }
        let presentation = MenuBarStatusPresentation.resolve(
            overview: overview,
            connectionError: state.connectionError
        )

        switch presentation.badge {
        case .none:
            let img = NSImage(systemSymbolName: "brain.head.profile", accessibilityDescription: "xBrain")
            img?.isTemplate = true
            button.image = img
        case .degraded:
            button.image = makeStatusBrandImage(dotColor: .systemOrange)
        case .offline:
            button.image = makeStatusBrandImage(dotColor: .systemRed)
        }

        if presentation.pendingCount > 0 {
            button.title = " \(presentation.pendingCount)"
        } else {
            button.title = ""
        }
    }

    private func makeStatusBrandImage(dotColor: NSColor) -> NSImage {
        let size = NSSize(width: 20, height: 18)
        let img = NSImage(size: size, flipped: false) { rect in
            if let base = NSImage(systemSymbolName: "brain.head.profile", accessibilityDescription: "xBrain")?
                .withSymbolConfiguration(.init(pointSize: 13.5, weight: .regular)) {
                let tinted = NSImage(size: base.size, flipped: false) { baseRect in
                    base.draw(in: baseRect)
                    NSColor.labelColor.set()
                    baseRect.fill(using: .sourceAtop)
                    return true
                }
                let origin = NSPoint(
                    x: (rect.width - base.size.width) / 2 - 1,
                    y: (rect.height - base.size.height) / 2
                )
                tinted.draw(at: origin, from: .zero, operation: .sourceOver, fraction: 1.0)
            }

            let dotSize: CGFloat = 6
            let dotRect = NSRect(x: rect.width - dotSize - 1, y: 2, width: dotSize, height: dotSize)
            let ringRect = dotRect.insetBy(dx: -1.5, dy: -1.5)
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current?.cgContext.setBlendMode(.clear)
            NSBezierPath(ovalIn: ringRect).fill()
            NSGraphicsContext.restoreGraphicsState()

            dotColor.setFill()
            NSBezierPath(ovalIn: dotRect).fill()
            return true
        }
        img.isTemplate = false
        return img
    }
}
