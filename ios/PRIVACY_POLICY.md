# ResolveVoter Privacy Policy

Last updated: 17 August 2026

ResolveVoter is designed for local, account-free voting. It has no advertising,
analytics, telemetry, or project-operated internet service. While the app is
visible, it uses Bluetooth Low Energy (BLE) to communicate through a local mesh
with a ResolveVote host and nearby compatible peers.

## Bitchat Transport and Attribution

ResolveVoter's BLE communication is based on the open-source
[Bitchat](https://github.com/permissionlesstech/bitchat) protocol and
implementation. The parts of this policy that describe cryptographic identity,
encrypted private messages, mesh relaying, and local transport storage are
adapted from the
[Bitchat privacy policy](https://github.com/permissionlesstech/bitchat/blob/main/PRIVACY_POLICY.md).

ResolveVoter is a separate project. Bitchat does not operate ResolveVoter,
receive ResolveVoter votes, or control records retained by a ResolveVote event
operator.

## Summary

- **No account or central messaging service** — communication is peer-to-peer
  over a local BLE mesh.
- **No analytics, advertising, telemetry, or tracking** — ResolveVoter does not
  include analytics or advertising SDKs.
- **No sale of data** — the project does not sell user data or create
  advertising profiles.
- **No internet transport** — ResolveVoter does not enable Bitchat's optional
  Nostr, Tor, gateway, bridge, or geohash features.
- **Open source** — the app's storage, networking, and cryptography can be
  inspected in the [source code](https://github.com/claudiok/ResolveVoter).

## What ResolveVoter Stores on Your Device

### Identity and Cryptographic Keys

ResolveVoter generates its Noise and signing identity locally. Secret keys are
stored as device-only items in the iOS Keychain. Public identity material is
shared when needed for mesh communication, message authentication, and
encryption.

Cryptographic identity can persist across app launches, so the peer identifier
should be treated as pseudonymous rather than anonymous. Because iOS Keychain
items can survive an uninstall, ResolveVoter uses a non-secret install marker
and removes surviving app keys before using them after a detected reinstall.

### Display Name and Preferences

Your chosen display name and selected ResolveVote host identity are stored in
local iOS preferences. The display name does not need to be your real name, but
it is visible to nearby compatible peers and may be written into vote-history
metadata by the event operator.

### Mesh Relay Data

ResolveVoter retains the relay-capable parts of the Bitchat mesh so that nearby
devices can help messages cross a room:

- A device acting as a courier may temporarily store a bounded, opaque,
  end-to-end encrypted envelope for another peer for up to 24 hours. The
  courier cannot read the message content.
- Recent signed public mesh packets may be retained in a protected, bounded
  local gossip archive for up to 6 hours so they can cross mesh partitions and
  survive an app relaunch. ResolveVoter uses public packets for host discovery
  and does not provide a general public-chat interface.

ResolveVoter does not include Bitchat's persistent outgoing-message outbox,
bulletin boards, location channels, group chat, media sharing, or voice
features.

## Temporary Session Data

While running, ResolveVoter maintains active BLE connections, nearby-peer and
routing state, message deduplication state, the current poll, and pending vote
acknowledgements. Closing the app clears this in-memory voting state and active
connections, but it does not immediately erase the persistent identity,
preferences, or bounded relay stores described above.

## What ResolveVoter Shares

### With the Selected ResolveVote Host

When you connect and vote, ResolveVoter sends the host:

- Your chosen display name.
- Your pseudonymous cryptographic peer identifier and public identity material.
- The star rating you submit and protocol information needed to associate it
  with the active poll.

The event operator's Mac may retain the display name, peer identifier, vote,
vote revisions, and timestamps in local diagnostic logs. Display names and
individual ratings may also be written into the DaVinci Resolve clip's metadata
so votes can be restored when that clip is revisited. The operator may retain
the metadata and logs until they delete them manually.

### With Nearby Mesh Peers

Nearby compatible peers may receive:

- Your chosen display name and public Noise/signing identity material.
- Mesh announcements and capability or routing metadata needed to discover
  peers and relay packets.
- Signed public host-discovery packets and other recent public packets carried
  by the mesh.
- End-to-end encrypted private packets addressed to another peer, or opaque
  courier envelopes the device agrees to carry.
- Radio metadata available to a receiver, such as approximate Bluetooth signal
  strength.

Nearby relay peers can observe that mesh traffic exists and may see routing
metadata, but they cannot read the content of end-to-end encrypted vote
messages merely by relaying them.

### With the ResolveVoter Project

ResolveVoter has no central server that receives votes or lets the app developer
retrieve event records. Data remains on participating devices and the event
operator's Mac unless a user or operator exports or shares it separately.

## Permissions and Data the App Does Not Request

ResolveVoter requests Bluetooth access. It does not request access to precise
location, contacts, camera, microphone, photos, or advertising tracking.

ResolveVoter does not:

- Operate an account database or project-owned messaging backend.
- Include advertising, analytics, telemetry, or tracking SDKs.
- Sell user data or create advertising profiles.
- Enable the Bitchat internet, location, board, group, media, voice, camera, or
  microphone features excluded from this app.

## Retention and Deletion

Deleting ResolveVoter removes its local iOS preferences. On a detected later
reinstall, the app removes cryptographic keys that survived in the Keychain
before using them. Bounded mesh relay data expires according to the periods
described above.

Voting records stored in DaVinci Resolve metadata or the event operator's local
diagnostic logs are controlled by that event operator, not by the ResolveVoter
app. To request deletion of those records, contact the operator of the event at
which you voted.

## Children's Privacy

ResolveVoter does not knowingly operate a service that collects children's
personal data. The app has no account registration or age-verification system.
Users and guardians should understand that a chosen display name, pseudonymous
peer identity, and submitted votes are sent to the event operator, and that
nearby peers participate in relaying mesh traffic.

## Changes to This Policy

Material behavior changes will be reflected in this document and its “Last
updated” date. Updating this policy cannot retroactively retrieve data that
remained only on a user's device or an event operator's Mac.

## Contact

- View the source: [https://github.com/claudiok/ResolveVoter](https://github.com/claudiok/ResolveVoter)
- Open an issue on GitHub.

---

*This policy is released into the public domain under The Unlicense, like the
ResolveVoter project itself.*
