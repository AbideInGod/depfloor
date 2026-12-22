// swift-tools-version:5.7
import PackageDescription

let package = Package(
    name: "example",
    dependencies: [
        .package(url: "https://github.com/apple/swift-nio-extras.git", from: "1.0.0")
    ],
    targets: [
        .target(
            name: "Example",
            dependencies: [.product(name: "NIOHTTPCompression", package: "swift-nio-extras")])
    ]
)
