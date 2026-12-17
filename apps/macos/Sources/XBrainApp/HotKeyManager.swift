import Carbon.HIToolbox
import Foundation

@MainActor
public final class HotKeyManager {
    private var hotKeyRef: EventHotKeyRef?
    private var handlerRef: EventHandlerRef?
    private let onTrigger: @MainActor () -> Void

    public init(onTrigger: @escaping @MainActor () -> Void) {
        self.onTrigger = onTrigger
        installEventHandler()
    }

    private func installEventHandler() {
        var eventSpec = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard),
            eventKind: UInt32(kEventHotKeyPressed)
        )
        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(
            GetApplicationEventTarget(),
            { _, event, userData -> OSStatus in
                guard let userData, let event else { return noErr }
                var hotKeyID = EventHotKeyID()
                let status = GetEventParameter(
                    event,
                    EventParamName(kEventParamDirectObject),
                    EventParamType(typeEventHotKeyID),
                    nil,
                    MemoryLayout<EventHotKeyID>.size,
                    nil,
                    &hotKeyID
                )
                guard status == noErr, hotKeyID.id == 1 else { return noErr }
                let manager = Unmanaged<HotKeyManager>.fromOpaque(userData).takeUnretainedValue()
                Task { @MainActor in
                    manager.onTrigger()
                }
                return noErr
            },
            1,
            &eventSpec,
            selfPtr,
            &handlerRef
        )
    }

    public func register(preset: HotKeyPreset) {
        unregister()
        let spec: (keyCode: UInt32, modifiers: UInt32)?
        switch preset {
        case .optionSpace:
            spec = (UInt32(kVK_Space), UInt32(optionKey))
        case .cmdShiftM:
            spec = (UInt32(kVK_ANSI_M), UInt32(cmdKey | shiftKey))
        case .optionShiftSpace:
            spec = (UInt32(kVK_Space), UInt32(optionKey | shiftKey))
        case .disabled:
            spec = nil
        }
        guard let spec else { return }
        let hotKeyID = EventHotKeyID(signature: 0x4842_524E, id: 1) // 'HBRN'
        RegisterEventHotKey(
            spec.keyCode,
            spec.modifiers,
            hotKeyID,
            GetApplicationEventTarget(),
            0,
            &hotKeyRef
        )
    }

    public func unregister() {
        if let ref = hotKeyRef {
            UnregisterEventHotKey(ref)
            hotKeyRef = nil
        }
    }
}
