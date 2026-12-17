// swift-tools-version: 6.0
import Foundation
import PackageDescription

let enableSparkle = ProcessInfo.processInfo.environment["XBRAIN_ENABLE_SPARKLE"] == "1"

var packageDeps: [Package.Dependency] = []
var appDeps: [Target.Dependency] = ["XBrainKit"]

if enableSparkle {
    packageDeps.append(.package(url: "https://github.com/sparkle-project/Sparkle", from: "2.6.4"))
    appDeps.append(.product(name: "Sparkle", package: "Sparkle"))
}

let package = Package(
    name: "XBrainMac",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .library(name: "XBrainKit", targets: ["XBrainKit"]),
        .executable(name: "xBrain", targets: ["XBrainApp"]),
        .executable(name: "XBrainKitTestsRunner", targets: ["XBrainKitTestsRunner"])
    ],
    dependencies: packageDeps,
    targets: [
        .target(
            name: "XBrainKit",
            path: "Sources/XBrainKit",
            swiftSettings: [.swiftLanguageMode(.v5)]
        ),
        .executableTarget(
            name: "XBrainApp",
            dependencies: appDeps,
            path: "Sources/XBrainApp",
            swiftSettings: [.swiftLanguageMode(.v5)]
        ),
        .executableTarget(
            name: "XBrainKitTestsRunner",
            dependencies: ["XBrainKit"],
            path: "Sources/XBrainKitTestsRunner",
            swiftSettings: [.swiftLanguageMode(.v5)]
        )
    ]
)
