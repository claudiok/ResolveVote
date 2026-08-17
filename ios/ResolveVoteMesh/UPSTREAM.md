# ResolveVoteMesh upstream

The transport sources in `Sources/ResolveVoteMesh` and the two packages under
`localPackages` are derived from:

- Project: `permissionlesstech/bitchat`
- Revision: `9b84b361225facd8e623f25d76f889d3dc54a879`
- Archive SHA-256: `87174b54b8b911c64d7de86a81111d745ed58f49e1796c7dd6e5a97fcb3bee4c`
- License: The Unlicense

ResolveVote adds `BitchatAppShim.swift` and `ResolveVoteMeshBridge.swift`, and
builds only the BLE/Noise and supporting protocol sources selected in
`Package.swift`. The original Bitchat application UI, internet gateway,
location/geohash UI, media UI, voice UI, and board UI are not target members.

Audited ResolveVote transport patches:

- `BLEService.votingOnlyMode` drops unused feature payloads before storage or
  app delivery while retaining announces, signed public messages, mesh relay,
  Noise private messages, receipts, fragmentation, courier envelopes, and
  prekeys.
- Debug and Release builds both use Bitchat's mainnet BLE service UUID so a
  locally provisioned app interoperates with the release Python host and stock
  Bitchat clients. Upstream sends Debug builds to a separate test UUID.
- Core Bluetooth managers omit state-restoration identifiers because the v1
  voter is foreground-only and intentionally declares no Bluetooth background
  modes. Their optional `willRestoreState` delegate callbacks are compiled out
  for the same reason; implementing those callbacks without restoration
  identifiers causes Core Bluetooth API-misuse diagnostics.
