import Foundation
import XBrainKit

#if canImport(Sparkle)
import Sparkle
#endif

@MainActor
public final class SparkleUpdaterBridge: NSObject {
    public static let shared = SparkleUpdaterBridge()

    public var updateChannel: UpdateChannel = .alpha
    public var onUpdateFound: ((String?) -> Void)?

    public var isSparkleEnabled: Bool {
        #if canImport(Sparkle)
        return true
        #else
        return false
        #endif
    }

    #if canImport(Sparkle)
    private var controller: SPUStandardUpdaterController?
    #endif

    private override init() {
        super.init()
        #if canImport(Sparkle)
        self.controller = SPUStandardUpdaterController(
            startingUpdater: true,
            updaterDelegate: self,
            userDriverDelegate: self
        )
        #endif
    }

    public func checkForUpdates() {
        #if canImport(Sparkle)
        controller?.checkForUpdates(nil)
        #endif
    }

    public func checkForUpdatesInBackground() {
        #if canImport(Sparkle)
        controller?.updater.checkForUpdatesInBackground()
        #endif
    }
}

#if canImport(Sparkle)
extension SparkleUpdaterBridge: SPUUpdaterDelegate, SPUStandardUserDriverDelegate {
    public func allowedChannels(for updater: SPUUpdater) -> Set<String> {
        updateChannel == .alpha ? ["alpha"] : []
    }

    nonisolated public func updater(_ updater: SPUUpdater, didFindValidUpdate item: SUAppcastItem) {
        let ver = item.displayVersionString
        Task { @MainActor in
            self.onUpdateFound?(ver)
        }
    }

    nonisolated public func updaterDidNotFindUpdate(_ updater: SPUUpdater) {
        Task { @MainActor in
            self.onUpdateFound?(nil)
        }
    }

    nonisolated public var supportsGentleScheduledUpdateReminders: Bool { true }

    nonisolated public func standardUserDriverWillHandleShowingUpdate(
        _ handleShowingUpdate: Bool,
        forUpdate update: SUAppcastItem,
        state: SPUUserUpdateState
    ) {
        let ver = update.displayVersionString
        Task { @MainActor in
            self.onUpdateFound?(ver)
        }
    }
}
#endif
