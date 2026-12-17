import AppKit
import Foundation
import XBrainKit

/// Coordinates NSApplication activation policy (.regular vs .accessory) across all regular windows.
@MainActor
public final class WindowCoordinator {
    private var tracker = WindowActivationTracker()
    public var onVisibilityChanged: ((Bool) -> Void)?

    public init() {}

    public func windowDidShow(id: String, window: NSWindow, activateApp: Bool = true) {
        let mode = tracker.windowDidShow(id)
        if mode == .regular, NSApp.activationPolicy() != .regular {
            NSApp.setActivationPolicy(.regular)
        }
        window.makeKeyAndOrderFront(nil)
        if activateApp {
            NSApp.activate(ignoringOtherApps: true)
        }
        onVisibilityChanged?(tracker.hasVisibleWindows)
    }

    public func windowWillClose(id: String) {
        let mode = tracker.windowWillClose(id)
        if mode == .accessory, NSApp.activationPolicy() != .accessory {
            NSApp.setActivationPolicy(.accessory)
        }
        onVisibilityChanged?(tracker.hasVisibleWindows)
    }
}
