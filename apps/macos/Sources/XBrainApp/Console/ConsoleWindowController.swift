import AppKit
import SwiftUI

@MainActor
public final class ConsoleWindowController: NSObject, NSWindowDelegate {
    private let state: AppState
    private let coordinator: WindowCoordinator
    private var window: NSWindow?

    public init(state: AppState, coordinator: WindowCoordinator) {
        self.state = state
        self.coordinator = coordinator
        super.init()
    }

    public func show(section: ConsoleSection? = nil, truthsSubTab: Int? = nil) {
        if let section {
            state.selectedSection = section
        }
        if let truthsSubTab {
            state.truthsSubTab = truthsSubTab
        }

        if window == nil {
            let hosting = NSHostingController(rootView: ConsoleRootView(state: state))
            let win = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 1120, height: 740),
                styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                backing: .buffered,
                defer: false
            )
            win.title = "xBrain"
            win.titleVisibility = .hidden
            win.titlebarAppearsTransparent = true
            win.toolbar = nil
            win.minSize = NSSize(width: 880, height: 580)
            win.contentViewController = hosting
            let restored = win.setFrameUsingName("xBrainConsoleWindow")
            win.setFrameAutosaveName("xBrainConsoleWindow")
            if !restored {
                win.center()
            }
            win.isReleasedWhenClosed = false
            win.delegate = self
            self.window = win
        }

        guard let window else { return }
        coordinator.windowDidShow(id: "console", window: window)
        DispatchQueue.main.async { [weak self] in
            self?.window?.makeFirstResponder(nil)
            self?.alignTrafficLights()
        }
    }

    private func alignTrafficLights() {
        guard let window, !state.isConsoleFullScreen else { return }
        let targetCenterYFromTop: CGFloat = 19
        let types: [NSWindow.ButtonType] = [.closeButton, .miniaturizeButton, .zoomButton]
        for type in types {
            guard let btn = window.standardWindowButton(type),
                  let superview = btn.superview else { continue }
            let h = btn.frame.height
            let superH = superview.bounds.height
            let rawY = superview.isFlipped
                ? (targetCenterYFromTop - h / 2)
                : (superH - targetCenterYFromTop - h / 2)
            let clampedY = max(0, min(superH - h, rawY))
            if abs(btn.frame.origin.y - clampedY) > 0.5 {
                btn.setFrameOrigin(NSPoint(x: btn.frame.origin.x, y: clampedY))
            }
        }
    }

    // MARK: - NSWindowDelegate

    public func windowDidResize(_ notification: Notification) {
        alignTrafficLights()
    }

    public func windowWillClose(_ notification: Notification) {
        state.isConsoleFullScreen = false
        coordinator.windowWillClose(id: "console")
    }

    public func windowDidEnterFullScreen(_ notification: Notification) {
        state.isConsoleFullScreen = true
    }

    public func windowDidExitFullScreen(_ notification: Notification) {
        state.isConsoleFullScreen = false
        DispatchQueue.main.async { [weak self] in
            self?.window?.makeFirstResponder(nil)
            self?.alignTrafficLights()
        }
    }
}
