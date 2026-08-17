import Foundation

/// The upstream keychain code names its services after the application bundle.
/// The original executable defines this value on its `@main` app. ResolveVote
/// embeds only the transport library, so the same contract lives in this shim.
enum BitchatApp {
    static let bundleID = Bundle.main.bundleIdentifier ?? "com.resolvevote.voter"
    static let groupID = "group.\(bundleID)"
}
