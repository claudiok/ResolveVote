# ResolveVote Voter privacy policy template

> Replace the bracketed operator details, publish this policy at a stable HTTPS
> URL, and enter that URL in App Store Connect before external TestFlight
> distribution. This repository file is not itself a public URL.

Last updated: 17 August 2026

ResolveVote Voter has no account system, advertising, analytics, or internet
service. While the app is visible, it uses Bluetooth Low Energy to communicate
through a local Bitchat-compatible mesh.

The app sends the display name you choose, a pseudonymous cryptographic device
identifier, and the star ratings you submit to the ResolveVote host selected by
you. The event operator's Mac may retain those values in DaVinci Resolve clip
metadata and in local diagnostic logs. Nearby Bitchat peers may relay encrypted
private packets and signed public discovery packets. The app does not request
location, contacts, camera, microphone, photos, or advertising-tracking access.

The display name is stored in iOS preferences. Cryptographic identity keys are
stored in the iOS Keychain. Deleting the app removes local preferences; iOS may
retain Keychain items across reinstallations. To request deletion of voting
records retained by an event operator, contact that operator. ResolveVote does
not provide a central server from which the app developer can retrieve those
records.

For privacy questions, contact: [operator/developer name and email].
