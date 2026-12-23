import AppKit
import Foundation

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private let state = AppState()
    private let windowCoordinator = WindowCoordinator()
    private var menuBarController: MenuBarController?
    private var quickBarController: QuickBarController?
    private var consoleController: ConsoleWindowController?
    private var settingsController: SettingsWindowController?
    private var onboardingController: OnboardingWindowController?

    func applicationDidFinishLaunching(_ notification: Notification) {
        if let iconURL = Bundle.main.url(forResource: "AppIcon", withExtension: "icns"),
           let icon = NSImage(contentsOf: iconURL) {
            NSApp.applicationIconImage = icon
        }

        NSApp.setActivationPolicy(.accessory)
        installMainMenu()

        let qb = QuickBarController(state: state)
        let console = ConsoleWindowController(state: state, coordinator: windowCoordinator)
        let settings = SettingsWindowController(state: state, coordinator: windowCoordinator)
        let onboarding = OnboardingWindowController(state: state, coordinator: windowCoordinator)
        let menuBar = MenuBarController(state: state)

        self.quickBarController = qb
        self.consoleController = console
        self.settingsController = settings
        self.onboardingController = onboarding
        self.menuBarController = menuBar

        windowCoordinator.onVisibilityChanged = { [weak state] visible in
            state?.updateWindowVisibility(visible)
        }
        state.onToggleQuickBar = { [weak qb] in qb?.toggle() }
        state.onOpenConsole = { [weak console] section, subTab in
            console?.show(section: section, truthsSubTab: subTab)
        }
        state.onOpenSettings = { [weak settings] in
            settings?.show()
        }
        state.onOpenOnboarding = { [weak onboarding] in
            onboarding?.show()
        }
        state.onLanguageChanged = { [weak self] in
            self?.installMainMenu()
            self?.settingsController?.refreshLocalization()
        }
        state.onOverviewUpdated = { [weak menuBar] ov in
            menuBar?.updateIcon(overview: ov)
        }

        state.ensureBundledScannerInstalledIfNeeded()
        state.startPolling()
        Task {
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            SparkleUpdaterBridge.shared.checkForUpdatesInBackground()
        }

        let defaults = UserDefaults.standard
        if state.serverMode == .local && defaults.bool(forKey: "xb_onboarding_completed") {
            Task { await state.startLocalRuntimeIfNeeded() }
        }
        if !defaults.bool(forKey: "xb_onboarding_completed") {
            if defaults.object(forKey: "xb_server_url") == nil {
                onboarding.show()
            } else {
                defaults.set(true, forKey: "xb_onboarding_completed")
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        state.stopLocalRuntime()
        state.stopPolling()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            state.openConsole(section: state.selectedSection, truthsSubTab: nil)
        }
        return true
    }

    @objc private func openAboutAction() {
        settingsController?.show(tab: .about)
    }

    @objc private func openSettingsAction() {
        state.openSettings()
    }

    @objc private func selectSectionAction(_ sender: NSMenuItem) {
        guard let raw = sender.representedObject as? String,
              let section = ConsoleSection(rawValue: raw) else { return }
        state.openConsole(section: section, truthsSubTab: nil)
    }

    @objc private func toggleCommandPaletteAction() {
        state.onToggleQuickBar?()
    }

    @objc private func toggleInspectorAction() {
        if state.selectedSection == .documents {
            state.isDocTOCPinned.toggle()
        } else if state.selectedSection == .workingContext {
            state.showInspector.toggle()
        }
    }

    @objc private func toggleListAction() {
        state.isListCollapsed.toggle()
    }

    @objc private func toggleFocusModeAction() {
        state.isFocusMode.toggle()
    }

    @objc private func newItemAction() {
        state.openConsole(section: state.selectedSection, truthsSubTab: nil)
        state.triggerNewForCurrentSection()
    }

    @objc private func refreshCurrentViewAction() {
        state.triggerManualRefresh()
    }

    private func installMainMenu() {
        let mainMenu = NSMenu()

        // App menu
        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        let aboutItem = appMenu.addItem(withTitle: state.t("menu.about"), action: #selector(openAboutAction), keyEquivalent: "")
        aboutItem.target = self
        appMenu.addItem(.separator())
        let settingsItem = appMenu.addItem(withTitle: state.t("menu.settings"), action: #selector(openSettingsAction), keyEquivalent: ",")
        settingsItem.target = self
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: state.t("menu.quit"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        // Edit menu (essential for Cmd+C/V/A/Z in LSUIElement TextFields)
        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: state.t("menu.edit"))
        editMenu.addItem(withTitle: state.t("menu.edit.undo"), action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: state.t("menu.edit.redo"), action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: state.t("menu.edit.cut"), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: state.t("menu.edit.copy"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: state.t("menu.edit.paste"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: state.t("menu.edit.select_all"), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        // View menu (⌘1 ~ ⌘7 section shortcuts + ⌘K / ⌘I)
        let viewItem = NSMenuItem()
        mainMenu.addItem(viewItem)
        let viewMenu = NSMenu(title: state.t("menu.view"))
        for (idx, section) in ConsoleSection.allCases.enumerated() {
            let item = viewMenu.addItem(
                withTitle: section.title(lang: state.language),
                action: #selector(selectSectionAction(_:)),
                keyEquivalent: "\(idx + 1)"
            )
            item.target = self
            item.representedObject = section.rawValue
        }
        viewMenu.addItem(.separator())
        let cmdK = viewMenu.addItem(withTitle: state.t("nav.command_palette"), action: #selector(toggleCommandPaletteAction), keyEquivalent: "k")
        cmdK.target = self
        let cmdI = viewMenu.addItem(withTitle: state.t("nav.inspector"), action: #selector(toggleInspectorAction), keyEquivalent: "i")
        cmdI.target = self
        let cmdShiftL = viewMenu.addItem(withTitle: state.t("nav.toggle_list"), action: #selector(toggleListAction), keyEquivalent: "L")
        cmdShiftL.keyEquivalentModifierMask = [.command, .shift]
        cmdShiftL.target = self
        let cmdShiftF = viewMenu.addItem(withTitle: state.t("nav.focus_mode"), action: #selector(toggleFocusModeAction), keyEquivalent: "F")
        cmdShiftF.keyEquivalentModifierMask = [.command, .shift]
        cmdShiftF.target = self
        let cmdN = viewMenu.addItem(withTitle: state.t("truths.new"), action: #selector(newItemAction), keyEquivalent: "n")
        cmdN.target = self
        let cmdR = viewMenu.addItem(withTitle: state.t("common.refresh"), action: #selector(refreshCurrentViewAction), keyEquivalent: "r")
        cmdR.target = self
        viewItem.submenu = viewMenu

        // Window menu
        let winItem = NSMenuItem()
        mainMenu.addItem(winItem)
        let winMenu = NSMenu(title: state.t("menu.window"))
        winMenu.addItem(withTitle: state.t("menu.window.close"), action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winMenu.addItem(withTitle: state.t("menu.window.minimize"), action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winItem.submenu = winMenu

        NSApp.mainMenu = mainMenu
    }
}
