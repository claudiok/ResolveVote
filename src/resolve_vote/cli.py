"""Command-line interface for the ResolveVote connector."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
import sys
from typing import Any, Callable, Protocol, Sequence, TextIO

from .connector import ResolveConnector
from .errors import ConnectorError
from .models import RatingChange, ResolveStatus
from .voting import strip_vote_history


EXIT_USAGE = 2
EXIT_INTERNAL = 5


class CliUsageError(Exception):
    """Raised instead of allowing argparse to terminate the process."""


class HostRunner(Protocol):
    def __call__(
        self,
        args: argparse.Namespace,
        connector_factory: Callable[[], ResolveConnector],
        stdout: TextIO,
        stderr: TextIO,
    ) -> int: ...


class ConnectorArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliUsageError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = ConnectorArgumentParser(
        prog="resolve-vote",
        description="Read or change the star rating of Resolve's selected Media Pool clip.",
    )
    parser.set_defaults(json_output=False)
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="emit machine-readable JSON",
    )

    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("status", "show Resolve, selection, and rating status"),
        ("get-rating", "show the selected clip's rating"),
    ):
        command = commands.add_parser(name, help=help_text)
        _add_json_option(command)

    set_command = commands.add_parser("set-rating", help="set a rating from 1 to 5")
    set_command.add_argument("rating", type=int, choices=range(1, 6))
    set_command.add_argument(
        "--expect-id",
        metavar="MEDIA_ID",
        help="abort unless this media ID is still selected",
    )
    _add_json_option(set_command)

    clear_command = commands.add_parser("clear-rating", help="clear the current rating")
    clear_command.add_argument(
        "--expect-id",
        metavar="MEDIA_ID",
        help="abort unless this media ID is still selected",
    )
    _add_json_option(clear_command)

    clear_overlay_clients = commands.add_parser(
        "clear-overlay-clients",
        help="forget persisted overlay client positions",
    )
    _add_json_option(clear_overlay_clients)

    host_command = commands.add_parser(
        "host-bitchat",
        help="run the experimental local Bitchat BLE voting host",
    )
    host_command.add_argument(
        "--poll-interval",
        type=_positive_float,
        default=0.2,
        metavar="SECONDS",
        help="seconds between Resolve selection polls (default: 0.2)",
    )
    host_command.add_argument(
        "--stable-selection",
        type=_nonnegative_float,
        default=0.3,
        metavar="SECONDS",
        help="time a selection must remain unchanged (default: 0.3)",
    )
    host_command.add_argument(
        "--closing-grace",
        type=_nonnegative_float,
        default=0.0,
        metavar="SECONDS",
        help="in-flight voting grace after a stable change (default: 0)",
    )
    host_command.add_argument(
        "--performance-target",
        type=_positive_float,
        default=15.0,
        metavar="SECONDS",
        help="round-duration target reported in metrics (default: 15.0)",
    )
    host_command.add_argument(
        "--minimum-votes",
        type=_positive_int,
        default=1,
        metavar="COUNT",
        help="minimum ballots required to write (default: 1)",
    )
    host_command.add_argument(
        "--discovery-announcements",
        type=_nonnegative_int,
        default=1,
        metavar="COUNT",
        help="public startup announcements; 0 disables them (default: 1)",
    )
    host_command.add_argument(
        "--count-repeat-votes",
        action="store_true",
        help="testing: count each new vote message from one peer separately",
    )
    host_command.add_argument(
        "--nickname",
        type=_nonempty_text,
        help="Bitchat host nickname (default: ResolveVote)",
    )
    host_command.add_argument(
        "--log-directory",
        metavar="PATH",
        help="private JSONL log directory (default: ~/Library/Logs/ResolveVote)",
    )
    host_command.add_argument(
        "--dry-run",
        action="store_true",
        help="count and aggregate votes without changing Resolve metadata",
    )
    host_command.add_argument(
        "--overlay",
        action="store_true",
        help="open the live voting overlay in an always-on-top macOS window",
    )
    host_command.add_argument(
        "--overlay-no-window",
        action="store_true",
        help="serve the live overlay locally without opening its window",
    )
    host_command.add_argument(
        "--overlay-port",
        type=_port_number,
        default=8765,
        metavar="PORT",
        help="localhost port for the live overlay (default: 8765)",
    )
    _add_json_option(host_command)
    return parser


def _add_json_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _nonnegative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least one")
    return parsed


def _nonnegative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


def _port_number(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if not 1 <= parsed <= 65535:
        raise argparse.ArgumentTypeError("must be from 1 through 65535")
    return parsed


def _nonempty_text(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise argparse.ArgumentTypeError("must not be empty")
    if len(normalized.encode("utf-8")) > 255:
        raise argparse.ArgumentTypeError("must be at most 255 UTF-8 bytes")
    return normalized


def main(
    argv: Sequence[str] | None = None,
    *,
    connector_factory: Callable[[], ResolveConnector] = ResolveConnector.connect,
    host_runner: HostRunner | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    wants_json = "--json" in args_list

    try:
        args = build_parser().parse_args(args_list)
    except CliUsageError as exc:
        _emit_error(
            code="invalid_arguments",
            message=str(exc),
            json_output=wants_json,
            stdout=out,
            stderr=err,
        )
        return EXIT_USAGE

    try:
        if args.command == "host-bitchat":
            if host_runner is None:
                from .host import run_bitchat_host_command

                host_runner = run_bitchat_host_command
            return host_runner(args, connector_factory, out, err)

        if args.command == "clear-overlay-clients":
            from .overlay import DEFAULT_CLIENT_REGISTRY_PATH, clear_client_registry

            cleared = clear_client_registry(DEFAULT_CLIENT_REGISTRY_PATH)
            if args.json_output:
                _write_json(
                    {
                        "ok": True,
                        "cleared": cleared,
                        "path": str(DEFAULT_CLIENT_REGISTRY_PATH),
                    },
                    out,
                )
            elif cleared:
                print(
                    "Cleared persisted overlay client positions: "
                    f"{DEFAULT_CLIENT_REGISTRY_PATH}",
                    file=out,
                )
            else:
                print(
                    "No persisted overlay client registry was found: "
                    f"{DEFAULT_CLIENT_REGISTRY_PATH}",
                    file=out,
                )
            return 0

        connector = connector_factory()
        if args.command == "status":
            status = connector.get_status()
            _emit_status(status, args.json_output, out, err)
        elif args.command == "get-rating":
            status = connector.get_status()
            _emit_rating(status, args.json_output, out, err)
        elif args.command == "set-rating":
            change = connector.set_rating(args.rating, args.expect_id)
            _emit_change(change, args.json_output, out, err, cleared=False)
        elif args.command == "clear-rating":
            target = connector.capture_selected_target(args.expect_id)
            comments = strip_vote_history(target.original_comments)
            history_cleared = comments != target.original_comments
            if history_cleared:
                change = connector.set_target_rating_and_comments(target, None, comments)
            else:
                change = connector.set_target_rating(target, None)
            _emit_change(
                change,
                args.json_output,
                out,
                err,
                cleared=True,
                vote_history_cleared=history_cleared,
            )
        else:  # pragma: no cover - argparse guarantees a known command.
            raise CliUsageError(f"unknown command: {args.command}")
    except ConnectorError as exc:
        _emit_error(
            code=exc.code,
            message=str(exc),
            json_output=args.json_output,
            stdout=out,
            stderr=err,
        )
        return exc.exit_code
    except Exception as exc:  # Keep the CLI contract stable for unexpected bridge errors.
        _emit_error(
            code="internal_error",
            message=str(exc),
            json_output=args.json_output,
            stdout=out,
            stderr=err,
        )
        return EXIT_INTERNAL

    return 0


def _emit_status(
    status: ResolveStatus,
    json_output: bool,
    stdout: TextIO,
    stderr: TextIO,
) -> None:
    if json_output:
        _write_json(
            {
                "ok": True,
                "resolve": asdict(status.resolve),
                "clip": asdict(status.clip),
                "warnings": list(status.warnings),
            },
            stdout,
        )
        _emit_human_warnings(status.warnings, stderr)
        return

    print(f"Resolve: {status.resolve.product} {status.resolve.version}", file=stdout)
    print(f"Page: {status.resolve.page or 'unknown'}", file=stdout)
    _print_clip(status, stdout)
    _emit_human_warnings(status.warnings, stderr)


def _emit_rating(
    status: ResolveStatus,
    json_output: bool,
    stdout: TextIO,
    stderr: TextIO,
) -> None:
    if json_output:
        _write_json(
            {
                "ok": True,
                "clip": asdict(status.clip),
                "warnings": list(status.warnings),
            },
            stdout,
        )
        _emit_human_warnings(status.warnings, stderr)
        return

    _print_clip(status, stdout)
    _emit_human_warnings(status.warnings, stderr)


def _emit_change(
    change: RatingChange,
    json_output: bool,
    stdout: TextIO,
    stderr: TextIO,
    *,
    cleared: bool,
    vote_history_cleared: bool = False,
) -> None:
    if json_output:
        _write_json(
            {
                "ok": True,
                "clip": asdict(change.clip),
                "previous_rating": change.previous_rating,
                "rating": change.rating,
                "vote_history_cleared": vote_history_cleared,
                "warnings": list(change.warnings),
            },
            stdout,
        )
        _emit_human_warnings(change.warnings, stderr)
        return

    action = "Cleared rating" if cleared else "Set rating"
    print(
        f"{action} for {change.clip.name!r} ({change.clip.media_id}): "
        f"{_rating_label(change.previous_rating)} -> {_rating_label(change.rating)}",
        file=stdout,
    )
    if cleared:
        status = "cleared" if vote_history_cleared else "none found"
        print(f"Stored ResolveVote votes: {status}", file=stdout)
    _emit_human_warnings(change.warnings, stderr)


def _print_clip(status: ResolveStatus, stdout: TextIO) -> None:
    print(f"Selected clip: {status.clip.name}", file=stdout)
    print(f"Media ID: {status.clip.media_id}", file=stdout)
    print(f"Rating: {_rating_label(status.clip.rating)}", file=stdout)


def _emit_human_warnings(warnings: Sequence[str], stderr: TextIO) -> None:
    for warning in warnings:
        print(f"warning: {warning}", file=stderr)


def _emit_error(
    *,
    code: str,
    message: str,
    json_output: bool,
    stdout: TextIO,
    stderr: TextIO,
) -> None:
    if json_output:
        _write_json(
            {
                "ok": False,
                "error": {"code": code, "message": message},
                "warnings": [],
            },
            stdout,
        )
        return
    print(f"error [{code}]: {message}", file=stderr)


def _write_json(payload: dict[str, Any], stdout: TextIO) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True), file=stdout)


def _rating_label(rating: int | None) -> str:
    return "unrated" if rating is None else str(rating)


def entrypoint() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    entrypoint()
