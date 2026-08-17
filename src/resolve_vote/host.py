"""Runtime wiring for the experimental local Bitchat voting host."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
from pathlib import Path
import signal
import time
import unicodedata
from typing import Any, Callable, Mapping, TextIO

from .bitchat_transport import (
    BitchatTransport,
    BitchatTransportError,
    require_supported_bitchat_python,
)
from .connector import ResolveConnector
from .diagnostics import JsonlEventLogger
from .errors import (
    ConnectorError,
    MultipleSelectionError,
    NoProjectError,
    NoSelectionError,
    SelectionChangedError,
)
from .resolve_worker import ResolveWorker
from .voting import SelectionObservation, VotingCoordinator, VotingEvent
from .overlay import DEFAULT_CLIENT_REGISTRY_PATH, OverlayError, OverlayServer


DEFAULT_IDENTITY_DIRECTORY = (
    Path.home() / "Library" / "Application Support" / "ResolveVote" / "bitchat"
)
_WAITING_ERRORS = (
    NoProjectError,
    NoSelectionError,
    MultipleSelectionError,
    SelectionChangedError,
)


class BitchatHostConnectionError(ConnectorError):
    """An optional dependency, Bluetooth, or advertising failure."""

    exit_code = 3

    def __init__(self, cause: BaseException) -> None:
        self.code = str(getattr(cause, "code", "bitchat_host_unavailable"))
        super().__init__(str(cause))


@dataclass(frozen=True, slots=True)
class BitchatHostConfig:
    poll_interval: float = 0.2
    stable_selection: float = 0.3
    closing_grace: float = 0.0
    performance_target: float = 15.0
    minimum_votes: int = 1
    discovery_announcements: int = 1
    count_repeat_votes: bool = False
    nickname: str | None = None
    log_directory: str | None = None
    dry_run: bool = False
    json_output: bool = False
    overlay: bool = False
    overlay_open_window: bool = True
    overlay_port: int = 8765


class _HostResolveFacade:
    """Translate connector outcomes into the coordinator's selection model."""

    def __init__(self, worker: ResolveWorker) -> None:
        self._worker = worker
        self._observed_target: Any | None = None

    async def get_selection(self) -> SelectionObservation:
        try:
            status, target = await self._worker.get_host_selection()
        except _WAITING_ERRORS as exc:
            self._observed_target = None
            return SelectionObservation.waiting(exc.code)

        self._observed_target = target
        selection_id = f"{target.project_id}:{target.item_id}:{target.media_id}"
        return SelectionObservation.selected(
            target.media_id,
            selection_id=selection_id,
            warnings=tuple(status.warnings),
        )

    async def capture_selected_target(
        self,
        expected_media_id: str | None = None,
    ) -> Any:
        target = self._observed_target
        if target is not None and (
            expected_media_id is None or target.media_id == expected_media_id
        ):
            return target
        return await self._worker.capture_selected_target(expected_media_id)

    async def set_target_rating(self, target: Any, rating: int) -> Any:
        return await self._worker.set_target_rating(target, rating)

    async def set_target_rating_and_comments(
        self,
        target: Any,
        rating: int | None,
        comments: str,
    ) -> Any:
        return await self._worker.set_target_rating_and_comments(
            target,
            rating,
            comments,
        )


class _HostReporter:
    """Render coordinator events for an operator without exposing clip details."""

    def __init__(self, stdout: TextIO, stderr: TextIO, *, json_output: bool) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self._json_output = json_output

    def emit(self, event: VotingEvent) -> None:
        if self._json_output:
            payload = {"event": event.name, "time": event.timestamp, **event.fields}
            print(
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                file=self._stdout,
                flush=True,
            )

        # These are internal lifecycle events. The CLI prints the final error
        # once after the host unwinds. In JSON mode keep one detailed host_failed
        # line on stderr as well as the JSONL event stream.
        if event.name in {"resolve_failed", "transport_failed"}:
            return
        if event.name == "host_failed" and not self._json_output:
            return

        destination = self._stderr if event.name in {
            "acknowledgement_failed",
            "resolve_write_cancelled",
            "resolve_warning",
            "vote_history_invalid",
            "vote_history_write_skipped",
            "resolve_failed",
            "transport_failed",
            "host_failed",
        } else self._stdout
        message = self._human_message(event.name, event.fields)
        if message is not None and (not self._json_output or destination is self._stderr):
            print(message, file=destination, flush=True)

    @staticmethod
    def _human_message(name: str, fields: Mapping[str, object]) -> str | None:
        if name == "log_opened":
            return f"Diagnostics: {fields['path']}"
        if name == "bitchat_ready":
            modes: list[str] = []
            if fields.get("dry_run"):
                modes.append("dry run")
            if fields.get("count_repeat_votes"):
                modes.append("repeat-vote test mode")
            suffix = f" ({'; '.join(modes)})" if modes else ""
            message = f"Bitchat host {fields['nickname']} is ready{suffix}."
            if fields.get("count_repeat_votes"):
                message += (
                    " Repeated ballots from one nickname are stored as separate "
                    "Resolve Comments entries."
                )
            return message
        if name == "discovery_announced":
            return (
                "Public discovery announcement "
                f"{fields.get('sequence', '?')}/{fields.get('total', '?')} "
                "queued on an active BLE link."
            )
        if name == "overlay_ready":
            window = "always-on-top window" if fields.get("window_opened") else "page"
            return f"Live overlay {window}: {fields['url']}"
        if name == "public_message_observed":
            voter = _HostReporter._voter_label(fields)
            content = _HostReporter._safe_terminal_text(
                fields.get("public_content"),
                max_length=240,
            )
            trust = "" if fields.get("authenticated") else " [unverified]"
            return f"#mesh <{voter}>{trust} {content}"
        if name == "waiting":
            return f"Waiting for Resolve: {fields.get('reason', 'unknown')}."
        if name == "round_opened":
            restored = int(fields.get("restored_vote_count") or 0)
            return (
                f"Poll {fields['code']} opened{_HostReporter._clip_suffix(fields)}. "
                f"Previous votes restored from Resolve metadata: {restored}."
            )
        if name == "votes_restored":
            # The count is already present on round_opened. Keep this event in
            # JSONL diagnostics without printing a duplicate human message.
            return None
        if name == "vote_restored":
            loaded_count = int(fields.get("loaded_count") or 0)
            noun = "vote" if loaded_count == 1 else "votes"
            voter = _HostReporter._safe_terminal_text(
                fields.get("nickname") or "anonymous",
                max_length=48,
            ) or "anonymous"
            return (
                f"Poll {fields['code']}{_HostReporter._clip_suffix(fields)}: "
                f"{loaded_count} {noun} loaded — {voter} previously cast a "
                f"{fields['rating']}★ vote."
            )
        if name == "round_closing":
            return (
                f"Poll {fields['code']}{_HostReporter._clip_suffix(fields)} "
                f"is closing with {fields['vote_count']} votes."
            )
        if name == "vote_recorded":
            voter = _HostReporter._voter_label(fields)
            if fields.get("updated"):
                action = f"{voter} changed their vote to {fields['rating']}★"
            else:
                action = f"{voter} cast a new {fields['rating']}★ vote"
            return (
                f"Poll {fields['code']}{_HostReporter._clip_suffix(fields)}: "
                f"{fields['vote_count']} votes recorded — "
                f"{action}."
            )
        if name == "round_finalized":
            return _HostReporter._finalized_message(fields)
        if name == "resolve_warning":
            return f"warning: {fields.get('warning', 'Resolve selection may be stale')}"
        if name == "vote_history_invalid":
            return (
                "warning: the existing ResolveVote section in Comments is malformed; "
                "it will not be overwritten."
            )
        if name == "vote_history_write_skipped":
            return "warning: individual vote history was not written to Comments."
        if name == "acknowledgement_failed":
            return "warning: a vote was recorded but its private acknowledgement failed."
        if name == "resolve_write_cancelled":
            return (
                "warning: shutdown interrupted an in-flight Resolve write; "
                "its outcome is unknown."
            )
        if name in {"resolve_failed", "transport_failed", "host_failed"}:
            return f"error [{fields.get('error', name)}]: {fields.get('detail', name)}"
        return None

    @staticmethod
    def _voter_label(fields: Mapping[str, object]) -> str:
        nickname = _HostReporter._safe_terminal_text(
            fields.get("nickname") or "peer",
            max_length=48,
        ) or "peer"

        peer_id = str(fields.get("peer_id") or "")
        safe_id = "".join(
            character
            for character in peer_id
            if character.isascii() and character.isalnum()
        )
        suffix = safe_id[-4:].upper() or "????"
        return f"{nickname} [{suffix}]"

    @staticmethod
    def _clip_suffix(fields: Mapping[str, object]) -> str:
        clip_name = _HostReporter._safe_terminal_text(
            fields.get("clip_name") or "",
            max_length=80,
        )
        return f" (“{clip_name}”)" if clip_name else ""

    @staticmethod
    def _finalized_message(fields: Mapping[str, object]) -> str:
        prefix = (
            f"Poll {fields['code']}{_HostReporter._clip_suffix(fields)} finalized: "
        )
        vote_count = int(fields.get("vote_count") or 0)
        counts = tuple(fields.get("rating_counts") or ())
        if vote_count == 0 or len(counts) != 5:
            aggregate = fields.get("aggregate")
            rating = "no aggregate" if aggregate is None else f"{aggregate}★"
            return f"{prefix}{vote_count} votes, {rating}, {fields['outcome']}."

        distribution = _HostReporter._format_rating_counts(counts)
        mean = float(fields["mean"])
        rating_sum = int(fields.get("rating_sum") or sum(
            rating * int(count)
            for rating, count in enumerate(counts, start=1)
        ))
        median = float(fields["median"])
        rounded = int(fields["rounded_mean"])

        raw_modes = tuple(fields.get("modes") or ())
        if not raw_modes:
            mode_text = "mode none"
        elif len(raw_modes) == 1:
            mode_text = f"mode {raw_modes[0]}★"
        else:
            mode_text = "modes " + "/".join(f"{mode}★" for mode in raw_modes)

        if not fields.get("outliers_evaluated"):
            outlier_text = "Tukey outliers n/a (<4 votes)"
        else:
            outlier_counts = tuple(fields.get("outlier_counts") or ())
            formatted_outliers = _HostReporter._format_rating_counts(outlier_counts)
            outlier_text = (
                f"Tukey outliers {formatted_outliers}"
                if formatted_outliers != "none"
                else "Tukey outliers none"
            )

        metadata_status = ""
        if fields.get("comments_written"):
            metadata_status = " Resolve Comments updated."
        elif fields.get("vote_history_persistence_enabled") is False:
            metadata_status = " Resolve Comments persistence disabled."
        else:
            metadata_status = " Resolve Comments unchanged."

        return (
            f"{prefix}{vote_count} votes; distribution {distribution}; "
            f"mean {rating_sum}/{vote_count} = {mean:.3f} → {rounded}★; "
            f"median {median:.2f}; "
            f"{mode_text}; {outlier_text}; {fields['outcome']}."
            f"{metadata_status}"
        )

    @staticmethod
    def _format_rating_counts(raw_counts: tuple[object, ...]) -> str:
        parts = [
            f"{rating}★×{int(count)}"
            for rating, count in enumerate(raw_counts, start=1)
            if int(count) > 0
        ]
        return ", ".join(parts) if parts else "none"

    @staticmethod
    def _safe_terminal_text(value: object, *, max_length: int) -> str:
        safe_characters: list[str] = []
        for character in str(value):
            if character.isspace():
                safe_characters.append(" ")
                continue
            if unicodedata.category(character).startswith("C"):
                continue
            safe_characters.append(character)
        normalized = " ".join("".join(safe_characters).split())
        if len(normalized) <= max_length:
            return normalized
        if max_length <= 1:
            return normalized[:max_length]
        return normalized[: max_length - 1] + "…"


class _HostEventSink:
    def __init__(
        self,
        logger: JsonlEventLogger,
        reporter: _HostReporter,
        overlay: OverlayServer | None = None,
    ) -> None:
        self._logger = logger
        self._reporter = reporter
        self._overlay = overlay

    def emit(self, event: VotingEvent) -> None:
        self._logger.emit(
            event.name,
            monotonic_timestamp=event.timestamp,
            **dict(event.fields),
        )
        self._reporter.emit(event)
        if self._overlay is not None:
            self._overlay.emit(event)


async def _finish_interrupted_session(
    coordinator: VotingCoordinator,
    run_task: asyncio.Task[None],
    bluetooth_failure: asyncio.Task[None],
    interrupt_queue: asyncio.Queue[int],
    managed_tasks: set[asyncio.Task[Any]],
) -> None:
    """Finalize after Ctrl+C without masking concurrent host failures."""

    graceful = asyncio.create_task(
        coordinator.shutdown(force=False),
        name="resolve-vote-graceful-shutdown",
    )
    second_interrupt = asyncio.create_task(
        interrupt_queue.get(),
        name="resolve-vote-force-interrupt",
    )
    managed_tasks.update({graceful, second_interrupt})
    watching: set[asyncio.Task[Any]] = {
        graceful,
        second_interrupt,
        bluetooth_failure,
        run_task,
    }

    while True:
        done, _ = await asyncio.wait(watching, return_when=asyncio.FIRST_COMPLETED)

        if bluetooth_failure in done:
            watching.discard(bluetooth_failure)
            if not bluetooth_failure.cancelled():
                # wait_failure() always raises its concrete fatal BLE error.
                bluetooth_failure.result()

        if run_task in done:
            watching.discard(run_task)
            run_task.result()

        if graceful in done:
            graceful.result()
            second_interrupt.cancel()
            with suppress(asyncio.CancelledError):
                await second_interrupt
            if not run_task.done():
                await run_task
            return

        if second_interrupt in done:
            graceful.cancel()
            with suppress(asyncio.CancelledError):
                await graceful
            # Cancel an in-flight poll before force shutdown waits for the
            # coordinator lock.  The serialized Resolve bridge call itself may
            # still finish on its worker thread, but no follow-up write occurs.
            if not run_task.done():
                run_task.cancel()
                with suppress(asyncio.CancelledError):
                    await run_task
            await coordinator.shutdown(force=True)
            return


async def _cancel_tasks_then_force_shutdown(
    coordinator: VotingCoordinator,
    managed_tasks: set[asyncio.Task[Any]],
) -> None:
    """Release coordinator locks held by tasks before forced teardown."""

    current = asyncio.current_task()
    for task in managed_tasks:
        if task is not current and not task.done():
            task.cancel()
    for task in managed_tasks:
        if task is not current:
            with suppress(asyncio.CancelledError, Exception):
                await task
    # Preserve the original fatal error if teardown itself also fails.
    with suppress(Exception):
        await coordinator.shutdown(force=True)


async def _run_host_session(
    config: BitchatHostConfig,
    connector_factory: Callable[[], ResolveConnector],
    sink: _HostEventSink,
) -> None:
    worker = ResolveWorker(connector_factory)
    transport = BitchatTransport(
        DEFAULT_IDENTITY_DIRECTORY,
        nickname=config.nickname,
    )
    resolve = _HostResolveFacade(worker)
    coordinator = VotingCoordinator(
        resolve,
        transport,
        event_sink=sink,
        selection_stable_seconds=config.stable_selection,
        closing_grace_seconds=config.closing_grace,
        minimum_votes=config.minimum_votes,
        performance_target_seconds=config.performance_target,
        discovery_announcements=config.discovery_announcements,
        count_repeat_votes=config.count_repeat_votes,
        dry_run=config.dry_run,
    )

    loop = asyncio.get_running_loop()
    interrupt_queue: asyncio.Queue[int] = asyncio.Queue()
    interrupt_count = 0

    def interrupt() -> None:
        nonlocal interrupt_count
        interrupt_count += 1
        interrupt_queue.put_nowait(interrupt_count)

    signal_installed = False
    managed_tasks: set[asyncio.Task[Any]] = set()
    try:
        loop.add_signal_handler(signal.SIGINT, interrupt)
        signal_installed = True
    except (NotImplementedError, RuntimeError):  # pragma: no cover - macOS supports it.
        pass

    try:
        await worker.start()
        await coordinator.start()
        sink.emit(
            VotingEvent(
                "bitchat_ready",
                time.monotonic(),
                {
                    "nickname": transport.nickname or "ResolveVote",
                    "peer_id": transport.peer_id or "",
                    "dry_run": config.dry_run,
                    "count_repeat_votes": config.count_repeat_votes,
                },
            )
        )

        run_task = asyncio.create_task(
            coordinator.run(poll_interval=config.poll_interval),
            name="resolve-vote-coordinator",
        )
        bluetooth_failure = asyncio.create_task(
            transport.wait_failure(),
            name="resolve-vote-bluetooth-watchdog",
        )
        first_interrupt = asyncio.create_task(
            interrupt_queue.get(),
            name="resolve-vote-interrupt",
        )
        tasks = {run_task, bluetooth_failure, first_interrupt}
        managed_tasks.update(tasks)
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        if bluetooth_failure in done:
            bluetooth_failure.result()
        elif run_task in done:
            run_task.result()
        else:
            first_interrupt.result()
            await _finish_interrupted_session(
                coordinator,
                run_task,
                bluetooth_failure,
                interrupt_queue,
                managed_tasks,
            )

    finally:
        # Fatal BLE/Resolve failures cancel the round. Normal Ctrl+C has already
        # finalized it, and shutdown is idempotent.
        try:
            await _cancel_tasks_then_force_shutdown(coordinator, managed_tasks)
        finally:
            try:
                await worker.close()
            finally:
                if signal_installed:
                    loop.remove_signal_handler(signal.SIGINT)


def run_bitchat_host_command(
    args: argparse.Namespace,
    connector_factory: Callable[[], ResolveConnector],
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """CLI adapter. The core connector remains importable on Python 3.10."""

    try:
        require_supported_bitchat_python()
    except BitchatTransportError as exc:
        raise BitchatHostConnectionError(exc) from exc

    config = BitchatHostConfig(
        poll_interval=args.poll_interval,
        stable_selection=args.stable_selection,
        closing_grace=args.closing_grace,
        performance_target=args.performance_target,
        minimum_votes=args.minimum_votes,
        discovery_announcements=args.discovery_announcements,
        count_repeat_votes=args.count_repeat_votes,
        nickname=args.nickname,
        log_directory=args.log_directory,
        dry_run=args.dry_run,
        json_output=args.json_output,
        overlay=bool(
            getattr(args, "overlay", False)
            or getattr(args, "overlay_no_window", False)
        ),
        overlay_open_window=not bool(getattr(args, "overlay_no_window", False)),
        overlay_port=int(getattr(args, "overlay_port", 8765)),
    )
    reporter = _HostReporter(stdout, stderr, json_output=config.json_output)
    try:
        logger = JsonlEventLogger(config.log_directory)
    except OSError as exc:
        raise BitchatHostConnectionError(
            RuntimeError(f"Could not create the private host log: {exc}")
        ) from exc

    overlay: OverlayServer | None = None
    if config.overlay:
        try:
            overlay = OverlayServer(
                config.overlay_port,
                open_window=config.overlay_open_window,
                client_registry_path=DEFAULT_CLIENT_REGISTRY_PATH,
            )
            overlay.start()
        except OverlayError as exc:
            logger.close()
            raise BitchatHostConnectionError(exc) from exc

    sink = _HostEventSink(logger, reporter, overlay)
    sink.emit(VotingEvent("log_opened", time.monotonic(), {"path": str(logger.path)}))
    if overlay is not None:
        sink.emit(
            VotingEvent(
                "overlay_ready",
                time.monotonic(),
                {
                    "url": overlay.url,
                    "window_opened": config.overlay_open_window,
                },
            )
        )
    try:
        asyncio.run(_run_host_session(config, connector_factory, sink))
    except BitchatTransportError as exc:
        sink.emit(
            VotingEvent(
                "host_failed",
                time.monotonic(),
                {"error": exc.code, "detail": str(exc)},
            )
        )
        raise BitchatHostConnectionError(exc) from exc
    except ConnectorError as exc:
        sink.emit(
            VotingEvent(
                "host_failed",
                time.monotonic(),
                {"error": exc.code, "detail": str(exc)},
            )
        )
        raise
    finally:
        try:
            if overlay is not None:
                overlay.close()
        finally:
            logger.close()
    return 0


__all__ = [
    "BitchatHostConfig",
    "BitchatHostConnectionError",
    "DEFAULT_IDENTITY_DIRECTORY",
    "run_bitchat_host_command",
]
