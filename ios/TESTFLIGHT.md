# ResolveVoter: signing and TestFlight checklist

The checked-in project builds without signing. Distribution requires values
that cannot be inferred from source control: an active paid Apple Developer
Program team, an App Store Connect app record, a globally unique bundle ID,
contact details, and a public privacy-policy URL.

## Xcode setup

1. Open `ResolveVoteVoter.xcodeproj` in Xcode.
2. Select the **ResolveVoteVoter** target, then **Signing & Capabilities**.
3. Keep **Automatically manage signing** enabled, select the paid team, and
   replace `com.resolvevote.voter` if that identifier is not available to the
   team. Use the exact same identifier when creating the App Store Connect
   record.
4. Run on a physical iPhone. Core Bluetooth mesh behavior cannot be validated
   in Simulator.
5. Keep the app target free of **Background Modes**. Version 1 intentionally
   stops the mesh on entering the background.

The app requests only `NSBluetoothAlwaysUsageDescription`. Its privacy manifest
declares the pseudonymous peer/display identity and submitted ratings as linked
data used for app functionality, with no tracking. In App Store Connect, review
the corresponding **User ID** and **Other User Content** answers, and provide a
published version of `PRIVACY_POLICY.md` as the required policy URL.
Apple's current definitions are in
[`App Privacy Details`](https://developer.apple.com/app-store/app-privacy-details/).

## Encryption/export compliance

The embedded transport uses published cryptographic building blocks for Noise
private sessions and signed identities, including Curve25519/Ed25519,
ChaChaPoly/SHA-256, and secp256k1 support. For the current distribution plan,
which excludes France, App Store Connect determined from the submitted answers
that no encryption documentation is required. The project therefore sets
`ITSAppUsesNonExemptEncryption` to `false`; this declares that the encryption is
exempt from documentation, not that the app contains no encryption.

Repeat the App Store Connect determination before submitting if the
cryptography changes or if the app will become available in France. If Apple
then requires documentation, attach the approved document to the build, set
`ITSAppUsesNonExemptEncryption` to `true`, and add Apple's provided compliance
key. Export classification remains a legal/account-holder determination.

See Apple's
[`Overview of export compliance`](https://developer.apple.com/help/app-store-connect/manage-app-information/overview-of-export-compliance)
and
[`Determine and upload app encryption documentation`](https://developer.apple.com/help/app-store-connect/manage-app-information/determine-and-upload-app-encryption-documentation).

## External TestFlight

1. Increment `CURRENT_PROJECT_VERSION` for every upload.
2. Choose **Any iOS Device (arm64)**, then **Product > Archive**.
3. Validate and upload the archive from Organizer.
4. In App Store Connect, finish export-compliance, privacy, beta description,
   feedback email, and Beta App Review contact/test instructions.
5. Create an internal group first, then an external group; add the build and
   submit the first external build for TestFlight Beta App Review.
6. After approval, create a public link and set an appropriate tester limit.

TestFlight builds are available for at most 90 days. Public-link testers do not
need to give the developer their names or email addresses, but they do need the
TestFlight app and must keep ResolveVoter foregrounded while voting.
Refer to Apple's
[`TestFlight overview`](https://developer.apple.com/help/app-store-connect/test-a-beta-version/testflight-overview)
and
[`Invite external testers`](https://developer.apple.com/help/app-store-connect/test-a-beta-version/invite-external-testers)
for the live account workflow.

## Physical gates

Do not describe 50-device capacity as supported until these pass in order:

1. One current iPhone against the Mac host: discovery, private registration,
   vote, acknowledgement, clip transition, restored vote, and retry.
2. Custom iPhone, stock Bitchat iPhone, and stock Bitchat Android in one round.
3. Ten foreground devices across repeated clip transitions.
4. Up to fifty foreground devices while measuring discovery time, acceptance,
   acknowledgement latency, relay behavior, loss, and battery use.
