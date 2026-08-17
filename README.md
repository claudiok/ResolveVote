# ResolveVote Connector

ResolveVote is a small Python connector for the star rating attached to the
single selected Media Pool clip in DaVinci Resolve Studio 21. It provides both
a reusable library and the `resolve-vote` command-line tool.

This first version intentionally contains no voting server, phone UI,
Bluetooth support, or network service.

## Requirements

- macOS
- DaVinci Resolve Studio 21 or newer
- Python 3.10 or newer
- A running Resolve project
- **DaVinci Resolve > Preferences > System > General > External Scripting
  Using** set to **Local**

Do not choose Resolve's **Network** scripting mode. A future voting service
should expose its own limited local interface instead of exposing Resolve's
scripting bridge.

Resolve scripting uses local inter-process communication. Run this connector
from a normal Terminal process; application sandboxes that block local IPC may
make `scriptapp("Resolve")` return `None` even when Resolve is running.

## Installation

Create a virtual environment and install this checkout in editable mode:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

There are no runtime package dependencies. If Resolve is installed somewhere
nonstandard, set `RESOLVE_SCRIPT_API` to its `Developer/Scripting` directory
and `RESOLVE_SCRIPT_LIB` to the native `fusionscript` library before running
the CLI.

## Commands

Select exactly one clip in Resolve's Media Pool, then run:

```sh
resolve-vote status
resolve-vote get-rating
resolve-vote set-rating 4
resolve-vote clear-rating
```

Protect a delayed write from a selection change by passing the media ID shown
by `status`:

```sh
resolve-vote set-rating 5 --expect-id b2507b71-caeb-4d32-b6ee-96dcc0f32aeb
```

Add `--json` before or after a command for machine-readable output:

```sh
resolve-vote status --json
resolve-vote --json get-rating
```

Success output includes an `ok` boolean, clip identity, normalized rating, and
warnings. JSON warnings are also mirrored to stderr. Errors use a stable
`error.code` and one of these exit statuses:

| Exit | Meaning |
| ---: | --- |
| 0 | Success |
| 2 | Invalid CLI arguments or rating |
| 3 | Resolve module, connection, edition, or version failure |
| 4 | Project or clip-selection failure |
| 5 | Rejected, unverifiable, or unexpected API operation |

Stable error codes are grouped by exit status:

- Exit 2: `invalid_arguments`, `invalid_rating`
- Exit 3: `unsupported_platform`, `resolve_module_unavailable`,
  `resolve_unavailable`, `unsupported_product`, `unsupported_version`
- Exit 4: `no_project`, `no_selection`, `multiple_selection`,
  `selection_changed`
- Exit 5: `unexpected_rating_value`, `rating_write_rejected`,
  `rating_verification_failed`, `internal_error`

## Library API

```python
from resolve_vote import ResolveConnector

connector = ResolveConnector.connect()
status = connector.get_status()

print(status.clip.name, status.clip.media_id, status.clip.rating)
connector.set_rating(4, expected_media_id=status.clip.media_id)
connector.set_rating(None, expected_media_id=status.clip.media_id)
```

`get_rating()` returns an integer from 1 through 5 or `None`. Resolve values
that are missing, empty, or `"0"` normalize to `None`. Clearing always writes
an empty string to the `Rating` metadata field; the connector never writes
`"0"`.

The connector deliberately does **not** save the project. Resolve Live Save or
the operator remains responsible for persistence.

## Selection and Viewer Semantics

"Current clip" means exactly one selected Media Pool item. Resolve does not
expose the independently loaded Media/source-viewer clip through its supported
scripting API. If Resolve is not on the Media page, operations are allowed but
return a warning because the retained Media Pool selection may be stale or not
visible. Zero or multiple selections are rejected.

## Tests

Run the dependency-free unit and CLI suite from the repository root:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Live rating checks modify the selected clip temporarily and are therefore not
part of the automated unit suite.
