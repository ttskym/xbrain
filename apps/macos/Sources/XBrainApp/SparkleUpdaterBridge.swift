import Foundation
import XBrainKit

#if canImport(Sparkle)
import Sparkle
#endif

@MainActor
public final class SparkleUpdaterBridge: NSObject {
    public static let shared = SparkleUpdaterBridge()

    public var updateChannel: UpdateChannel = .alpha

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
            userDriverDelegate: nil
        )
        #endif
    }

    public func checkForUpdates() {
        #if canImport(Sparkle)
        controller?.checkForUpdates(nil)
        #endif
    }
}

#if canImport(Sparkle)
extension SparkleUpdaterBridge: SPUUpdaterDelegate {
    public func allowedChannels(for updater: SPUUpdater) -> Set<String> {
        updateChannel == .alpha ? ["alpha"] : []
    }
}
#endif
