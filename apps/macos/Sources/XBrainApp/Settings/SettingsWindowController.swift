import AppKit
import SwiftUI

@MainActor
public final class SettingsWindowController: NSObject, NSWindowDelegate, NSToolbarDelegate {
    private let state: AppState
    private let coordinator: WindowCoordinator
    private let tabModel = SettingsTabModel()
    private var window: NSWindow?
    private var toolbar: NSToolbar?

    public init(state: AppState, coordinator: WindowCoordinator) {
        self.state = state
        self.coordinator = coordinator
        super.init()
    }

    public func show(tab: SettingsTab? = nil) {
        if let tab {
            tabModel.selectedTab = tab
        }

        if window == nil {
            let hosting = NSHostingController(rootView: SettingsView(state: state, tabModel: tabModel))
            hosting.sizingOptions = [.preferredContentSize]

            let win = NSWindow(contentViewController: hosting)
            win.styleMask = [.titled, .closable]
            win.toolbarStyle = .preference
            win.title = tabModel.selectedTab.title(lang: state.language)
            win.isReleasedWhenClosed = false
            win.delegate = self

            let tb = NSToolbar(identifier: "xBrainSettingsToolbar")
            tb.delegate = self
            tb.allowsUserCustomization = false
            tb.autosavesConfiguration = false
            tb.displayMode = .iconAndLabel
            tb.selectedItemIdentifier = NSToolbarItem.Identifier(tabModel.selectedTab.rawValue)
            win.toolbar = tb
            self.toolbar = tb

            win.center()
            self.window = win
        }

        guard let win = window else { return }
        toolbar?.selectedItemIdentifier = NSToolbarItem.Identifier(tabModel.selectedTab.rawValue)
        win.title = tabModel.selectedTab.title(lang: state.language)
        resizeWindowToFitContent(animate: false)
        coordinator.windowDidShow(id: "settings", window: win)
    }

    public func refreshLocalization() {
        guard let win = window else { return }
        win.title = tabModel.selectedTab.title(lang: state.language)
        for item in toolbar?.items ?? [] {
            if let tab = SettingsTab(rawValue: item.itemIdentifier.rawValue) {
                let label = tab.title(lang: state.language)
                item.label = label
                item.paletteLabel = label
            }
        }
    }

    public func windowWillClose(_ notification: Notification) {
        coordinator.windowWillClose(id: "settings")
    }

    // MARK: - NSToolbarDelegate

    public func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        SettingsTab.allCases.map { NSToolbarItem.Identifier($0.rawValue) }
    }

    public func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        SettingsTab.allCases.map { NSToolbarItem.Identifier($0.rawValue) }
    }

    public func toolbarSelectableItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        SettingsTab.allCases.map { NSToolbarItem.Identifier($0.rawValue) }
    }

    public func toolbar(
        _ toolbar: NSToolbar,
        itemForItemIdentifier itemIdentifier: NSToolbarItem.Identifier,
        willBeInsertedIntoToolbar flag: Bool
    ) -> NSToolbarItem? {
        guard let tab = SettingsTab(rawValue: itemIdentifier.rawValue) else { return nil }
        let item = NSToolbarItem(itemIdentifier: itemIdentifier)
        let title = tab.title(lang: state.language)
        item.label = title
        item.paletteLabel = title
        item.image = NSImage(systemSymbolName: tab.symbol, accessibilityDescription: title)
        item.target = self
        item.action = #selector(selectToolbarTab(_:))
        return item
    }

    @objc private func selectToolbarTab(_ sender: NSToolbarItem) {
        guard let tab = SettingsTab(rawValue: sender.itemIdentifier.rawValue) else { return }
        tabModel.selectedTab = tab
        toolbar?.selectedItemIdentifier = sender.itemIdentifier
        window?.title = tab.title(lang: state.language)
        let shouldAnimate = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        DispatchQueue.main.async { [weak self] in
            self?.resizeWindowToFitContent(animate: shouldAnimate)
        }
    }

    private func resizeWindowToFitContent(animate: Bool) {
        guard let win = window, let contentView = win.contentView else { return }
        contentView.layoutSubtreeIfNeeded()
        let fitting = contentView.fittingSize
        let visibleFrame = win.screen?.visibleFrame ?? NSScreen.main?.visibleFrame
        let maxContentHeight = min(620, (visibleFrame?.height ?? 760) - 140)
        let targetContentSize = NSSize(
            width: max(500, fitting.width),
            height: min(max(180, fitting.height), maxContentHeight)
        )
        let newFrameSize = win.frameRect(forContentRect: NSRect(origin: .zero, size: targetContentSize)).size

        var frame = win.frame
        frame.origin.y += frame.height - newFrameSize.height
        frame.size = newFrameSize
        if let vf = visibleFrame {
            frame.origin.y = max(vf.minY + 12, frame.origin.y)
        }
        win.setFrame(frame, display: true, animate: animate)
    }
}
