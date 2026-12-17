import AppKit
import SwiftUI

@MainActor
public final class OnboardingWindowController: NSObject, NSWindowDelegate {
    private let state: AppState
    private let coordinator: WindowCoordinator
    private var window: NSWindow?

    public init(state: AppState, coordinator: WindowCoordinator) {
        self.state = state
        self.coordinator = coordinator
        super.init()
    }

    public func show() {
        if window == nil {
            let root = OnboardingView(state: state) { [weak self] in
                self?.window?.close()
            }
            let hosting = NSHostingController(rootView: root)
            let win = NSWindow(contentViewController: hosting)
            win.styleMask = [.titled, .closable]
            win.title = state.t("onboarding.title")
            win.setContentSize(NSSize(width: 640, height: 480))
            win.isReleasedWhenClosed = false
            win.delegate = self
            win.center()
            self.window = win
        }
        guard let win = window else { return }
        win.title = state.t("onboarding.title")
        coordinator.windowDidShow(id: "onboarding", window: win)
    }

    public func windowWillClose(_ notification: Notification) {
        coordinator.windowWillClose(id: "onboarding")
    }
}
