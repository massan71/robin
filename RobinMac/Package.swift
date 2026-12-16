// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "RobinMac",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(name: "RobinMac", path: "Sources/RobinMac")
    ]
)
