"""Permission-restricted structured diagnostics for long-running hosts."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
from typing import Any, TextIO


DEFAULT_LOG_DIRECTORY = Path.home() / "Library" / "Logs" / "ResolveVote"
_FORBIDDEN_FIELDS = frozenset({"content", "message", "raw_message", "raw_text", "text"})


class JsonlEventLogger:
    """Append JSON events to a private, session-specific log file.

    Event producers deliberately cannot pass generic message-body-shaped
    fields. The one explicit exception is ``public_content`` on a
    ``public_message_observed`` event, allowing public #mesh diagnostics while
    keeping arbitrary Bitchat DM text out of persistent logs.
    """

    def __init__(self, directory: str | os.PathLike[str] | None = None) -> None:
        self.directory = (
            Path(directory).expanduser()
            if directory is not None
            else DEFAULT_LOG_DIRECTORY
        )
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.directory.chmod(0o700)
        except OSError:
            # Opening the file with 0600 is the hard boundary. Some mounted
            # filesystems do not allow chmod even when creation succeeds.
            pass

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        filename = f"host-{timestamp}-{os.getpid()}-{secrets.token_hex(3)}.jsonl"
        self.path = self.directory / filename
        descriptor = os.open(
            self.path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        self._stream: TextIO = os.fdopen(descriptor, "w", encoding="utf-8")

    def emit(self, event: str, **fields: Any) -> None:
        forbidden = _FORBIDDEN_FIELDS.intersection(fields)
        if forbidden:
            names = ", ".join(sorted(forbidden))
            raise ValueError(f"diagnostic events may not persist message bodies ({names})")
        if "public_content" in fields and event != "public_message_observed":
            raise ValueError(
                "public_content is only valid for public_message_observed events"
            )

        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
            **fields,
        }
        self._stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        self._stream.flush()

    def close(self) -> None:
        if not self._stream.closed:
            self._stream.close()

    def __enter__(self) -> "JsonlEventLogger":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
