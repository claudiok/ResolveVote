// swift-tools-version: 5.9

import PackageDescription

let package = Package(
    name: "ResolveVoteVoterCore",
    platforms: [
        .iOS(.v16),
        .macOS(.v13),
    ],
    products: [
        .library(name: "ResolveVoteVoterCore", targets: ["ResolveVoteVoterCore"]),
    ],
    targets: [
        .target(name: "ResolveVoteVoterCore"),
        .testTarget(
            name: "ResolveVoteVoterCoreTests",
            dependencies: ["ResolveVoteVoterCore"]
        ),
    ]
)
