# ResolveVote

ResolveVote connects to DaVinci Resolve Studio 21 on macOS and reads or
changes the star rating of the single selected Media Pool clip. It includes a
dependency-free connector/CLI and an experimental, local Bitchat BLE-mesh
voting host.

The voting spike lets people use either unmodified Bitchat iOS/Android apps or
the dedicated SwiftUI **ResolveVoter** iPhone app under `ios/`. The host
announces itself publicly, participants vote privately over BLE, and
ResolveVote writes the rounded group result back to the clip when the round
closes. Participants do not need an account, OS-level Bluetooth pairing,
internet access, or registration. Every BLE client must remain foregrounded
with Bluetooth permission.

> **Experimental:** ResolveVote uses the unofficial
> [`bitchat4agents==0.1.0`](https://pypi.org/project/bitchat4agents/) package.
> Interoperability, BLE range, mesh delivery, and large-room capacity must be
> tested with the actual phones before relying on it for an event. The
> [Bitchat protocol whitepaper](https://github.com/permissionlesstech/bitchat/blob/main/WHITEPAPER.md)
> describes the underlying mesh protocol.

## Requirements

The core connector requires:

- macOS
- DaVinci Resolve Studio 21 or newer, already running (one-shot commands also
  require an open project; the host can start and wait without one)
- Python 3.10 or newer
- **DaVinci Resolve > Preferences > System > General > External Scripting
  Using** set to **Local**

The Bitchat host additionally requires Python 3.11 through 3.13, working macOS
Bluetooth central and peripheral support, and Bluetooth permission for the
Terminal or Python process that runs it. The pinned native dependency stack
does not currently publish Python 3.14 macOS wheels.

Building ResolveVoter requires Xcode 15 or newer. Its deployment target is
iOS 16, but BLE interoperability must be exercised on a physical iPhone—the
Simulator build verifies compilation and UI only.

Do not select Resolve's **Network** scripting mode. The voting host exposes
only its voting protocol over BLE; it does not expose the Resolve scripting
bridge. Resolve scripting itself uses local inter-process communication, so
run the connector from a normal Terminal process. An application sandbox that
blocks local IPC can make `scriptapp("Resolve")` return `None` even while
Resolve is running.

## Installation

Install the dependency-free connector in an editable virtual environment:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

For the experimental voting host, create a separate environment with Python
3.11, 3.12, or 3.13 and install the optional extra:

```sh
python3.11 -m venv .venv-bitchat
source .venv-bitchat/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[bitchat]'
```

The `bitchat` extra is pinned to `bitchat4agents==0.1.0`; the adapter checks
that exact package contract at startup. Do not reuse a Python 3.14 environment
for the Bitchat host: its `coincurve` dependency falls back to an unsupported
source build. The normal connector still imports and runs without Bitchat and
continues to support Python 3.10 or newer.

If Resolve is installed somewhere nonstandard, set `RESOLVE_SCRIPT_API` to
its `Developer/Scripting` directory and `RESOLVE_SCRIPT_LIB` to the native
`fusionscript` library. ResolveVote checks these overrides before the standard
macOS Resolve installation paths.

## Connector commands

Select exactly one clip in Resolve's Media Pool, then run:

```sh
resolve-vote status
resolve-vote get-rating
resolve-vote set-rating 4
resolve-vote clear-rating
```

Protect a delayed selected-clip write from a selection change by passing the
media ID shown by `status`:

```sh
resolve-vote set-rating 5 --expect-id b2507b71-caeb-4d32-b6ee-96dcc0f32aeb
```

Add `--json` before or after a command for machine-readable output:

```sh
resolve-vote status --json
resolve-vote --json get-rating
```

Success output includes an `ok` boolean, clip identity, normalized rating, and
warnings. JSON warnings are also mirrored to stderr. Errors contain a stable
`error.code` and use these exit statuses:

| Exit | Meaning |
| ---: | --- |
| 0 | Success |
| 2 | Invalid CLI arguments or rating |
| 3 | Resolve or Bitchat dependency, connection, version, edition, Bluetooth, or advertising failure |
| 4 | Project, selection, or captured-target conflict |
| 5 | Rejected/unverifiable write or unexpected API operation |

The connector's stable codes include:

- Exit 2: `invalid_arguments`, `invalid_rating`
- Exit 3: `unsupported_platform`, `resolve_module_unavailable`,
  `resolve_unavailable`, `unsupported_product`, `unsupported_version`
- Exit 4: `no_project`, `no_selection`, `multiple_selection`,
  `selection_changed`, `foreign_target`, `target_project_changed`,
  `target_unavailable`, `target_rating_changed`
- Exit 5: `unexpected_rating_value`, `rating_write_rejected`,
  `rating_verification_failed`, `internal_error`

Bitchat startup/runtime errors use the same exit-status contract and report a
specific code such as `bitchat_dependency_unavailable`,
`bitchat_dependency_version`, `bitchat_bluetooth_unavailable`,
`bitchat_advertising_failed`, `bitchat_session_in_use`, or
`bitchat_runtime_error`.

## Library API

For an immediate operation on the current selection:

```python
from resolve_vote import ResolveConnector

connector = ResolveConnector.connect()
status = connector.get_status()

print(status.clip.name, status.clip.media_id, status.clip.rating)
connector.set_rating(4, expected_media_id=status.clip.media_id)
connector.set_rating(None, expected_media_id=status.clip.media_id)
```

For a vote that must still apply to clip A after the operator selects clip B,
capture an opaque target first:

```python
from resolve_vote import ResolveConnector

connector = ResolveConnector.connect()
target = connector.capture_selected_target()

# The Media Pool selection may now move to another clip.
change = connector.set_target_rating(target, 4)
print(change.clip.name, change.previous_rating, change.rating)
```

`capture_selected_target(expected_media_id=None)` records the project unique
ID, Media Pool item unique ID, media ID, original rating and Comments values,
clip snapshot, and a retained SDK item handle. `set_target_rating(target,
rating)` can recover a
stale SDK handle by recursively searching the project's Media Pool folders.
It writes only if all identifiers still match, the same project remains open,
and the rating has not changed since capture. This prevents an aggregate from
overwriting a manual rating edit. Targets are connector-owned; do not construct
or modify them yourself.

The voting host uses `set_target_rating_and_comments(target, rating, comments)`
to submit Rating and Comments through one metadata call. It verifies both
values and rejects the operation if either captured value changed first.

`get_rating()` returns an integer from 1 through 5 or `None`. Resolve values
that are missing, empty, or `"0"` normalize to `None`. Clearing always writes
an empty string to the `Rating` metadata field; the connector never writes
`"0"`. Every write requires `SetMetadata` to return exactly `True` and then
verifies the value by reading it back.

The `clear-rating` CLI command also removes the terminal `ResolveVote votes`
section from the clip's Comments metadata while preserving any human comments
above it. Rating and Comments are cleared through one conflict-checked,
read-back-verified metadata operation.

ResolveVote never saves the Resolve project. Resolve Live Save or the operator
remains responsible for persistence.

## ResolveVoter iOS app

[`ios/ResolveVoteVoter.xcodeproj`](ios/ResolveVoteVoter.xcodeproj) contains the
standalone SwiftUI voter app. It has no chat screen: after a required display
name is entered, it finds an authenticated ResolveVote host, opens the private
voting session, shows the current clip, and presents five large rating buttons.
The app shows restored/current votes and recorded, updated, retry, Bluetooth,
and host-loss states. If more than one tagged host is nearby it opens a host
picker; Settings also provides an all-peers picker for hosts with arbitrary
names.

The app identifies a host by its signed Bitchat peer ID, not its editable
nickname. A lost host remains selected and the app reconnects only when that
identity reappears. A tap sends the existing round-bound command
`rv CODE RATING`; retrying reuses its message ID, preventing a delayed vote from
silently moving to the next clip. The private structured protocol is:

```text
client -> host: rv-client 1
host -> client: rv-event 1 {"type":"poll",...}
host -> client: rv-event 1 {"type":"vote_ack",...}
host -> client: rv-event 1 {"type":"error",...}
```

Poll-state events include a per-host-process `session` token and a monotonically
increasing `version`. The app rejects older or retired-session state, so delayed
mesh packets cannot replace a newer clip. It retries `rv-client 1` with bounded
backoff until an authenticated current-state response arrives. A transient peer
snapshot loss keeps the current clip visible for a five-second reconnect grace,
marks the host as reconnecting, and disables voting. A sustained loss changes
the connection status to host lost but retains the last authenticated clip;
only an explicit signed host `waiting` event changes the screen to “Waiting for
the next clip.” Transitions from an open poll to `waiting` are presented only
after 500 milliseconds, so a short handoff to the next clip does not flash the
hourglass; the logical round still closes immediately and voting is disabled
during that interval.

The Mac's human-readable, signed public discovery message ends in
`[rv-host:1]`. Tagged announcements take precedence over the backward-compatible
`ResolveVote`/`ResolveVote-*` nickname heuristic. Clip names, votes, and results
remain private. Stock Bitchat users continue to use human-readable DMs and a
single number exactly as before.

The local [`ResolveVoteMesh`](ios/ResolveVoteMesh) package is derived from
Bitchat commit `9b84b361225facd8e623f25d76f889d3dc54a879`; its archive digest and
source boundary are recorded in `UPSTREAM.md`. The app embeds the BLE mesh,
packet routing/relay, fragmentation, delivery receipts, Noise private messages,
and persistent cryptographic identity, while exposing none of Bitchat's chat,
internet gateway, geohash/location, media, voice, board, camera, microphone, or
photo UI. The device keys live in Keychain and the display name in local
preferences. No Bluetooth background mode is declared, and the app stops its
mesh when it enters the background.

Build and run the reducer and packet-contract tests with:

```sh
cd ios/ResolveVoteVoterCore && swift test
cd ../ResolveVoteMesh && swift test
```

For an unsigned compile gate from the repository root:

```sh
xcodebuild -project ios/ResolveVoteVoter.xcodeproj \
  -scheme ResolveVoteVoter \
  -sdk iphonesimulator \
  -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```

Signing, privacy, encryption/export-compliance, external TestFlight public-link
steps, and the staged 1/3/10/50-device gates are documented in
[`ios/TESTFLIGHT.md`](ios/TESTFLIGHT.md). The code cannot select a paid team or
publish a privacy-policy URL on the account holder's behalf; choose the team
and confirm the bundle ID in Xcode before archiving. Third-party revisions and
licenses are in [`ios/THIRD_PARTY_NOTICES.md`](ios/THIRD_PARTY_NOTICES.md).

## Selection and viewer semantics

“Current clip” means exactly one selected Media Pool item. Resolve's supported
scripting API does not expose an independently loaded Media/source-viewer clip
for this purpose. Outside the Media page, operations remain allowed but emit a
warning because the retained Media Pool selection may be stale or not visible.

The one-shot connector commands reject zero or multiple selections. The
long-running voting host treats zero selections, multiple selections, and no
open project as a waiting state instead of terminating.

Resolve 21 can temporarily return no current project through its scripting
bridge while the Media page's Cmd-F full-screen viewer is active. After the
host has observed a normal Media-page selection, it retains that verified
project and Media Pool proxy for this specific blackout. Voting remains open,
and Up/Down selection changes in full-screen still close the previous round and
open the next one. Target identity, original Rating, and Comments checks remain
mandatory before a write; ordinary connector commands do not use this fallback.

## Running the Bitchat host

Close any other Bitchat client on the Mac first. Only one process should own
the Mac's BLE advertising/scanning session. With Resolve running and exactly
one Media Pool clip selected, start the host:

```sh
resolve-vote host-bitchat
```

Useful variants are:

```sh
resolve-vote host-bitchat --dry-run
resolve-vote host-bitchat --count-repeat-votes
resolve-vote host-bitchat --nickname 'ResolveVote-Screening'
resolve-vote host-bitchat --overlay
resolve-vote --json host-bitchat
```

`--dry-run` runs the complete poll, acknowledgement, aggregation, and logging
flow but never changes Resolve metadata. With `--json`, host events on stdout
are JSON Lines: one JSON object per line, suitable for a future controller.
Warnings and fatal errors are still surfaced on stderr.

The complete host options are:

| Option | Default | Purpose |
| --- | ---: | --- |
| `--poll-interval SECONDS` | `0.2` | Interval between Resolve selection checks |
| `--stable-selection SECONDS` | `0.3` | How long a new selection state must remain unchanged |
| `--closing-grace SECONDS` | `0` | In-flight voting window after a stable selection change |
| `--performance-target SECONDS` | `15.0` | Round-duration target reported in metrics |
| `--minimum-votes COUNT` | `1` | Ballots required for a rating write |
| `--discovery-announcements COUNT` | `1` | Public startup announcements; `0` disables them |
| `--count-repeat-votes` | off | Testing mode: count each new vote message as a separate ballot |
| `--nickname NAME` | `ResolveVote` | Public Bitchat nickname of the host |
| `--log-directory PATH` | `~/Library/Logs/ResolveVote` | Private JSONL diagnostics directory |
| `--dry-run` | off | Aggregate without writing Resolve metadata |
| `--overlay` | off | Serve the live display and open its always-on-top macOS window |
| `--overlay-no-window` | off | Serve the portable localhost display without opening a window |
| `--overlay-port PORT` | `8765` | Loopback port used by the live display |
| `--json` | off | Emit JSONL operational events on stdout |

The 15-second performance target is a diagnostic metric, not an automatic
poll timer. A round normally closes after a stable selection change or when
the operator stops the host.

For single-device testing, `--count-repeat-votes` counts every newly sent vote
message as another ballot, even when all messages come from the same Bitchat
peer. Re-delivery of the same transport message ID is still deduplicated. The
default remains one current vote per peer, with a later vote replacing that
peer's earlier value. The terminal marks this mode as `repeat-vote test mode`;
do not use it for a real audience poll. Combine it with `--dry-run` when you do
not want the aggregate written to Resolve.

### Live rating overlay

Add `--overlay` to show a small floating panel in the upper-right corner of the
Mac display:

```sh
resolve-vote host-bitchat --overlay
```

The panel shows the selected clip name, fractional five-star fill for the live
arithmetic mean, the half-up rounded rating that would be submitted, population
standard deviation (`σ`), vote count, and open/closing/finalized state. It uses
the native macOS floating-window level, follows all Spaces, and remains above
ordinary Resolve windows. You can drag it by its background and close it with
the standard window close control.

The bottom grid always shows two rows of 20 participant positions. Empty gray
circles are slots for clients that have not connected yet. A connected
participant receives a stable color derived from the SHA-256 hash of its
Bitchat peer ID: its dot is faint before voting and bright after either a
restored or newly submitted vote. Returning identities retain that color across
host runs. Client 41 and later extend onto additional 20-column rows. Votes
submitted during the current round add a small ring that fades from the
participant color to gray and disappears in about one second. Each
replacement/repeat vote restarts that brief pulse. Restored metadata votes are
bright immediately but do not receive a fresh-vote ring.

Overlay positions are retained across host runs in the permission-restricted
`~/Library/Application Support/ResolveVote/overlay-clients.json` registry.
It contains SHA-256 peer-ID hashes and slot numbers, but no raw peer IDs,
nicknames, ratings, or messages. These hashes are still stable identifiers and
therefore link devices across sessions. Stop the host, then delete all saved
position assignments with:

```sh
resolve-vote clear-overlay-clients
```

Colors remain derived from the current Bitchat identity; clearing the registry
only forgets positions. A Bitchat identity reset or reinstall creates a new
color and position.

The canonical display is an HTTP page served only on the Mac's loopback
interface at `http://127.0.0.1:8765/`; it is not reachable from participant
phones or the room LAN. `--overlay-no-window` serves that page without opening
the native panel, which is useful for a browser or OBS browser source. Change
the port with `--overlay-port`. The JSON projection is available read-only at
`/status.json`.

The window is a very small AppKit/WebKit wrapper around the portable page, not
Electron. It requires Apple's `swift` command (provided by Xcode Command Line
Tools) and runs in a separate process so its UI loop cannot interfere with BLE
or Resolve. The endpoint and HTML are platform-neutral; only the always-on-top
launcher is macOS-specific for now. Closing the voting host also closes the
panel.

### Participant flow

1. Install the current official Bitchat app for iOS or Android before the
   event, grant it Bluetooth permission, and keep it foregrounded.
2. In Bitchat, find the host's nickname. By default it is `ResolveVote`.
3. Look for one of the host's public discovery announcements, then send it any
   private DM. It replies with the current voting instructions,
   or says that no poll is open yet. This also opts that device into private
   notifications for new polls during the current host run.
4. Wait for a private message such as
   `Voting is open for “IMG_2042.jpg”. Reply with one number from 1 to 5`.
5. Privately DM the host a single rating such as `4`. ResolveVote applies it
   to the currently active or closing poll; voters do not need to type its code.
6. Look for `Recorded 4★`. Sending a new rating for the same round replaces the
   earlier vote and receives `Updated to 4★`. If no acknowledgement arrives,
   resend the same number once.

Malformed ratings and expired or wrong-round legacy commands receive fresh
instructions for the current poll. Private poll notifications are intentionally opt-in: the
host remembers peers that have DMed it during this process, but it does not
unsolicitedly message every unrelated Bitchat peer detected nearby. New-poll
instructions and vote acknowledgements are sent only by DM. Closing
and finalization details remain in the operator CLI and diagnostics; the public
`#mesh` receives no per-poll or vote-count traffic. The in-memory
participant list is discarded when the host exits.

Inbound public messages are shown in the operator terminal as
`#mesh <nickname [ID]> message` and recorded as `public_message_observed`
diagnostic events. This makes it possible to test the receive direction of the
BLE mesh independently from ResolveVote's public announcements.

Only a cryptographically authenticated private rating from `1` through `5` for
the active or closing poll counts. The older `rv CODE RATING` form remains
accepted for compatibility, but participants do not need it. The adapter marks
callbacks as trusted only after the
pinned transport has accepted their signed public identity/Noise session.
Public commands, unauthenticated messages, malformed commands, expired/wrong
codes, and unrelated messages do not count. Authenticated unrelated private
messages receive guidance but do not become votes. Duplicate transport messages
do not add votes. Each cryptographic Bitchat peer ID gets one current vote; this
is soft duplicate control for a device identity, not proof of one human or
physical presence in the room.

ResolveVoter performs those DM steps automatically. It recognizes the
tagged signed announcement, sends `rv-client 1`, consumes only authenticated
private `rv-event 1` responses from the chosen peer ID, and always sends the
explicit internal round code behind a star button. Unmodified Bitchat clients
remain first-class participants in the same round.

### Persistent vote history

ResolveVote stores the latest normal-mode ballot for each Bitchat nickname in
the selected clip's Resolve `Comments` metadata. Existing human comments are
preserved, and a managed terminal section remains deliberately readable:

```text
Director's existing note
---
ResolveVote votes
anon3822: 3
ck: 4
user2: 3
```

When that clip is selected again, these ballots are restored into the new
round. A returning voter with the same case-insensitive nickname updates the
stored ballot; voters who do not respond keep their previous value. The CLI
reports the total restored count and one human-readable line naming each prior
voter and rating. A manual Comments edit made while a poll is open causes a
non-writing target conflict rather than being overwritten.
Malformed managed sections are also left untouched.

Nicknames are human-friendly but not strong identities: duplicate names can be
disambiguated only for that write, and a renamed user appears new. Raw
cryptographic peer IDs remain in the private JSONL diagnostics, not in Resolve
Comments. Repeat-vote test mode stores repeated ballots as repeated lines with
the same nickname and restores each line as a distinct ballot. If that history
is later opened in normal mode, only the last entry for each case-insensitive
nickname is retained. `--dry-run` does not write Comments. ResolveVote still
never saves the Resolve project automatically.

### Round lifecycle and Resolve writes

When the BLE host starts, ResolveVote waits until at least one Bitchat peer is
connected through a writable BLE client or subscribed to the Mac peripheral,
then queues the configured number of generic discovery messages asking nearby
users to DM it. The default is one, sent one second after the first live route
appears. Additional announcements are sent at fifteen-second intervals and
carry a short per-start session marker and sequence number; the single default
announcement has no marker. This makes discovery more resilient to transient
BLE and sender-identity readiness. Public Bitchat
messages have no delivery receipts, so the host can confirm the active route
and queueing but cannot prove that a particular phone displayed a message.
After one selection remains stable for 0.3 seconds, ResolveVote captures that
clip and opens a round with a fresh four-character internal code that is not
reused during the host session. It privately announces the selected clip name
to opted-in participants, shortened to 48 characters when necessary. Internal
codes are not shown in normal voter messages. Vote acknowledgements contain
only that participant's recorded value.

When a different selection state remains stable, ResolveVote immediately
finalizes the captured old clip before it
opens a round for the new clip, so polls never overlap. Revisiting a clip opens
a new round with a new code.

Once the configurable minimum is met (one ballot by default), ResolveVote
computes the arithmetic mean and rounds exact halves upward: for example,
`3.5` becomes `4`. It writes once when the round closes. With fewer votes, it
leaves the existing rating unchanged. Private opening and guidance messages
identify the clip by its shortened name. Closing and result details stay in
the operator CLI and diagnostics. Operator round and vote lines include the
shortened clip name alongside the internal poll code.

The finalized operator line and JSONL event expose the inputs behind that
integer: counts for each submitted 1–5 rating, the pre-rounding arithmetic
mean, median, mode or tied modes, rounded mean, and Tukey 1.5×IQR outlier flags.
Outlier analysis is reported as unavailable below four votes. Flagged values
are informational and always remain included in the mean and final rating.

The captured-target checks still apply at finalization. A project/item/rating
conflict closes that round without writing and lets later rounds continue. A
Resolve write rejection or read-back mismatch, or a fatal BLE/scanning/
advertising failure, stops the host with a nonzero exit rather than continuing
silently.

Press Ctrl+C once to finalize the active round normally and exit. Press it a
second time during shutdown to force-cancel without requesting another write.
Because Resolve's bridge call is synchronous, a second Ctrl+C cannot retract a
write that the worker thread has already started; shutdown waits for that call
to return and guarantees that no second write is attempted.

### BLE-only operation

ResolveVote instantiates only `bitchat4agents`' BLE transport and macOS
peripheral support. It does not start the package's Nostr, geohash, daemon, or
other internet services. The Resolve connector is created and used only on a
single serialized worker thread, while BLE remains on the main asynchronous
event loop. Inbound Bitchat file-transfer handlers are disabled so nearby
participants cannot use the voting host to persist arbitrary files.

The host identity persists at:

```text
~/Library/Application Support/ResolveVote/bitchat
```

This keeps the host peer ID stable between sessions. The default nickname is
simply `ResolveVote`; use `--nickname` when multiple nearby hosts need to be
distinguished. The
adapter restricts the identity directory to mode `0700` and its state/lease
files to `0600` where the filesystem supports POSIX permissions.

### Diagnostics and privacy

Each host run creates a permission-restricted JSONL file under:

```text
~/Library/Logs/ResolveVote
```

The directory is mode `0700` and each log file is mode `0600`. Logs include
timestamps, shortened clip names, raw peer IDs, Bitchat nicknames,
authenticated public `#mesh`
message bodies, parsed ratings and revisions, acknowledgement
queue attempts, send failures, five-minute receipt expirations, and
authenticated delivery-receipt latency, selection
transitions, aggregates, performance timing, and Resolve outcomes. A failed
acknowledgement to one departed phone is logged but does not stop the host.
They deliberately do not persist arbitrary private DM text. Public message
bodies are persisted specifically for BLE transport diagnosis.

Raw peer IDs are stable identifiers and, together with nicknames, make votes
linkable within and across logs; selection diagnostics may also contain Resolve target identifiers.
Logs are retained indefinitely until the operator manually deletes the
individual `host-*.jsonl` files or the `~/Library/Logs/ResolveVote` directory,
for example through Finder. Protect or remove them as event privacy requires.

Public mesh traffic is intentionally limited to generic discovery instructions.
Clip names, media IDs, counts, aggregates, and individual votes are not
broadcast. Private votes are still transported through an
experimental BLE mesh, and nearby relays can extend reach beyond a single
room; this tool does not provide venue isolation or strong proof of proximity.

An acknowledgement returned by the Python transport is logged as queued, not
as delivered: an authenticated `delivered` receipt from the phone is the
authoritative delivery signal. Queued acknowledgements without a receipt expire
from tracking after five minutes. Message-deduplication and outstanding-receipt
caches are bounded so unrelated nearby mesh traffic cannot grow host memory
without limit.

## Tests

Run the complete dependency-free unit, CLI, coordinator, diagnostics, and
Bitchat adapter contract suite from the repository root:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The Swift package commands in the iOS section exercise the voter state reducer,
protocol fixtures, host selection, restored votes, acknowledgement handling,
and same-ID retries. An unsigned Xcode simulator build verifies the complete
app target. BLE itself requires the physical gates below.

The adapter contract tests use fakes and do not require Bluetooth hardware or
the optional Bitchat dependency. Live checks modify actual clip ratings and
require real devices, so they are deliberately separate from the automated
suite.

Before using the spike for a screening, run these live gates in order:

1. Capture clip A, select clip B, rate the captured A, verify that B is
   untouched, and restore both original ratings.
2. With a current iPhone, Android phone, and Mac, verify the public prompt,
   each private vote, acknowledgement, aggregate, and Resolve UI result.
3. Run repeated operator-driven rounds targeting about 15 seconds with ten
   mixed devices.
4. Only after those pass, measure repeated rounds with up to fifty foreground
   devices. Have a participant resend once when an acknowledgement is absent.

The fifty-device rehearsal has no numeric pass threshold. Record acceptance
rate, acknowledgement latency, vote revisions, apparent losses, and rejection
of late or wrong-round votes. Fifty-device capacity is unproven; the result of
this measurement determines whether the Bitchat transport is viable or should
be replaced behind the voting transport interface.

## License

ResolveVote and ResolveVoter are released into the public domain under
[The Unlicense](LICENSE). Third-party components remain subject to the licenses
listed in [the iOS third-party notices](ios/THIRD_PARTY_NOTICES.md).
