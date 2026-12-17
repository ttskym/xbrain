import AppKit
import QuartzCore
import SwiftUI
import XBrainKit

private final class FloatingQuickBarPanel: NSPanel {
    var onKeyAction: ((QuickBarKeyAction) -> Void)?
    var keyContextProvider: (() -> (mode: QuickBarMode, isNavigatingResults: Bool, hasSelection: Bool))?

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    override func cancelOperation(_ sender: Any?) {
        orderOut(nil)
    }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown, let provider = keyContextProvider {
            let tv = firstResponder as? NSTextView
            let isComposingIME = tv?.hasMarkedText() ?? false
            let cursorAtEnd: Bool
            if let tv {
                let len = (tv.string as NSString).length
                let sel = tv.selectedRange()
                cursorAtEnd = sel.length == 0 && sel.location >= len
            } else {
                cursorAtEnd = true
            }
            let ctx = provider()
            let mods = event.modifierFlags
            let action = QuickBarKeyRouter.route(
                keyCode: event.keyCode,
                characters: event.charactersIgnoringModifiers,
                hasCommand: mods.contains(.command),
                hasControl: mods.contains(.control),
                isComposingIME: isComposingIME,
                mode: ctx.mode,
                isNavigatingResults: ctx.isNavigatingResults,
                cursorAtEnd: cursorAtEnd,
                hasSelection: ctx.hasSelection
            )
            if action != .none {
                onKeyAction?(action)
                return
            }
        }
        super.sendEvent(event)
    }
}

@MainActor
public final class QuickBarController: NSObject, NSWindowDelegate {
    private let state: AppState
    private let viewModel: QuickBarViewModel
    private var panel: FloatingQuickBarPanel?
    private var anchorTopY: CGFloat?
    private var isResizingProgrammatically: Bool = false

    public init(state: AppState) {
        self.state = state
        self.viewModel = QuickBarViewModel(state: state)
        super.init()
    }

    public func toggle() {
        if let panel, panel.isVisible {
            panel.orderOut(nil)
            return
        }
        show()
    }

    public func show() {
        if panel == nil {
            let content = QuickBarView(
                state: state,
                viewModel: viewModel,
                onDismiss: { [weak self] in self?.hide() },
                onHeightChange: { [weak self] height in self?.updatePanelHeight(height, animated: true) }
            )
            let hosting = NSHostingController(rootView: content)
            hosting.sizingOptions = []
            let p = FloatingQuickBarPanel(
                contentRect: NSRect(x: 0, y: 0, width: QuickBarLayoutMetrics.width, height: QuickBarLayoutMetrics.idleBarHeight),
                styleMask: [.borderless, .nonactivatingPanel],
                backing: .buffered,
                defer: false
            )
            p.isMovableByWindowBackground = true
            p.level = .floating
            p.hidesOnDeactivate = false
            p.becomesKeyOnlyIfNeeded = false
            p.isFloatingPanel = true
            p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
            p.isOpaque = false
            p.backgroundColor = .clear
            p.hasShadow = true
            p.contentViewController = hosting
            p.delegate = self

            p.keyContextProvider = { [weak self] in
                guard let self else { return (.search, false, false) }
                return (
                    self.viewModel.effectiveMode,
                    self.viewModel.isNavigatingResults,
                    self.viewModel.selectedItem != nil
                )
            }
            p.onKeyAction = { [weak self] action in
                guard let self else { return }
                self.viewModel.handleKeyAction(action) { [weak self] in
                    self?.hide()
                }
            }
            self.panel = p
        }

        guard let panel else { return }
        let targetH = viewModel.desiredPanelHeight
        if let screen = activeScreen() {
            let vf = screen.visibleFrame
            let computedTopY = round(vf.maxY - vf.height * 0.18)
            anchorTopY = computedTopY
            let x = round(vf.midX - QuickBarLayoutMetrics.width / 2)
            let frame = NSRect(x: x, y: computedTopY - targetH, width: QuickBarLayoutMetrics.width, height: targetH)
            isResizingProgrammatically = true
            panel.setFrame(frame, display: true)
            isResizingProgrammatically = false
        }
        panel.orderFrontRegardless()
        panel.makeKey()
        state.quickBarActivationID &+= 1
    }

    public func hide() {
        panel?.orderOut(nil)
    }

    public func windowDidResignKey(_ notification: Notification) {
        hide()
    }

    public func windowDidMove(_ notification: Notification) {
        guard !isResizingProgrammatically, let panel else { return }
        anchorTopY = panel.frame.maxY
    }

    private func activeScreen() -> NSScreen? {
        let mouse = NSEvent.mouseLocation
        return NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) })
            ?? NSScreen.main
            ?? NSScreen.screens.first
    }

    private func updatePanelHeight(_ targetHeight: CGFloat, animated: Bool) {
        guard let panel else { return }
        let topY = anchorTopY ?? panel.frame.maxY
        let targetFrame = QuickBarLayoutMetrics.topAnchoredFrame(
            currentFrame: panel.frame,
            anchorTopY: topY,
            targetHeight: targetHeight
        )
        guard abs(panel.frame.height - targetFrame.height) > 0.5 else { return }
        let shouldAnimate = animated && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        isResizingProgrammatically = true
        if shouldAnimate {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.18
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().setFrame(targetFrame, display: true)
            } completionHandler: { [weak self] in
                Task { @MainActor in
                    self?.isResizingProgrammatically = false
                }
            }
        } else {
            panel.setFrame(targetFrame, display: true)
            isResizingProgrammatically = false
        }
    }
}
