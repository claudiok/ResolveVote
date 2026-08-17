from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from resolve_vote.bitchat_transport import BitchatBluetoothError, BitchatDependencyError
from resolve_vote.errors import NoSelectionError
from resolve_vote.host import (
    BitchatHostConnectionError,
    _HostReporter,
    _HostResolveFacade,
    _cancel_tasks_then_force_shutdown,
    _finish_interrupted_session,
    run_bitchat_host_command,
)
from resolve_vote.models import ResolveInfo, ResolveStatus, SelectedClip
from resolve_vote.voting import VotingEvent


@dataclass(frozen=True)
class FakeTarget:
    project_id: str = "project-1"
    item_id: str = "item-1"
    media_id: str = "media-1"
    original_comments: str = ""


class FakeWorker:
    def __init__(self) -> None:
        self.status = ResolveStatus(
            resolve=ResolveInfo("DaVinci Resolve Studio", "21.0.4.5", "edit"),
            clip=SelectedClip("media-1", "Secret clip name.mov", 2),
            warnings=("selection might be stale",),
        )
        self.target = FakeTarget()
        self.error: BaseException | None = None
        self.capture_calls: list[str | None] = []
        self.write_calls: list[tuple[object, int]] = []
        self.host_selection_calls = 0

    async def get_status(self) -> ResolveStatus:
        if self.error is not None:
            raise self.error
        return self.status

    async def get_host_selection(self):  # type: ignore[no-untyped-def]
        if self.error is not None:
            raise self.error
        self.host_selection_calls += 1
        return self.status, self.target

    async def capture_selected_target(self, expected_media_id=None):  # type: ignore[no-untyped-def]
        self.capture_calls.append(expected_media_id)
        return self.target

    async def set_target_rating(self, target, rating):  # type: ignore[no-untyped-def]
        self.write_calls.append((target, rating))
        return object()

    async def set_target_rating_and_comments(  # type: ignore[no-untyped-def]
        self, target, rating, comments
    ):
        self.write_calls.append((target, rating))
        return object()


class HostResolveFacadeTests(unittest.IsolatedAsyncioTestCase):
    async def test_observation_uses_project_item_and_media_identity(self) -> None:
        worker = FakeWorker()
        facade = _HostResolveFacade(worker)  # type: ignore[arg-type]

        observation = await facade.get_selection()
        captured = await facade.capture_selected_target("media-1")

        self.assertEqual(
            observation.selection_id,
            "project-1:item-1:media-1",
        )
        self.assertEqual(observation.warnings, ("selection might be stale",))
        self.assertIs(captured, worker.target)
        self.assertEqual(worker.host_selection_calls, 1)
        self.assertEqual(worker.capture_calls, [])

    async def test_empty_selection_is_a_waiting_observation(self) -> None:
        worker = FakeWorker()
        worker.error = NoSelectionError()
        facade = _HostResolveFacade(worker)  # type: ignore[arg-type]

        observation = await facade.get_selection()

        self.assertFalse(observation.is_selected)
        self.assertEqual(observation.waiting_reason, "no_selection")


class HostShutdownTests(unittest.IsolatedAsyncioTestCase):
    class BlockingCoordinator:
        def __init__(self) -> None:
            self.graceful_started = asyncio.Event()
            self.graceful_release = asyncio.Event()
            self.calls: list[bool] = []

        async def shutdown(self, *, force: bool = False) -> None:
            self.calls.append(force)
            if not force:
                self.graceful_started.set()
                await self.graceful_release.wait()

    @staticmethod
    async def wait_forever() -> None:
        await asyncio.Event().wait()

    async def test_fatal_bluetooth_during_graceful_shutdown_is_not_masked(self) -> None:
        coordinator = self.BlockingCoordinator()
        trigger_failure = asyncio.Event()

        async def fail_bluetooth() -> None:
            await trigger_failure.wait()
            raise BitchatBluetoothError("radio failed")

        run_task = asyncio.create_task(self.wait_forever())
        bluetooth_failure = asyncio.create_task(fail_bluetooth())
        managed: set[asyncio.Task[object]] = {run_task, bluetooth_failure}  # type: ignore[arg-type]
        helper = asyncio.create_task(
            _finish_interrupted_session(
                coordinator,  # type: ignore[arg-type]
                run_task,
                bluetooth_failure,
                asyncio.Queue(),
                managed,  # type: ignore[arg-type]
            )
        )
        try:
            await coordinator.graceful_started.wait()
            trigger_failure.set()
            with self.assertRaises(BitchatBluetoothError):
                await helper
        finally:
            for task in managed:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*managed, return_exceptions=True)

    async def test_second_interrupt_cancels_polling_before_force_shutdown(self) -> None:
        coordinator = self.BlockingCoordinator()
        run_task = asyncio.create_task(self.wait_forever())
        bluetooth_failure = asyncio.create_task(self.wait_forever())
        interrupts: asyncio.Queue[int] = asyncio.Queue()
        managed: set[asyncio.Task[object]] = {run_task, bluetooth_failure}  # type: ignore[arg-type]
        helper = asyncio.create_task(
            _finish_interrupted_session(
                coordinator,  # type: ignore[arg-type]
                run_task,
                bluetooth_failure,
                interrupts,
                managed,  # type: ignore[arg-type]
            )
        )
        try:
            await coordinator.graceful_started.wait()
            interrupts.put_nowait(2)
            await helper

            self.assertEqual(coordinator.calls, [False, True])
            self.assertTrue(run_task.cancelled())
        finally:
            for task in managed:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*managed, return_exceptions=True)

    async def test_fatal_cleanup_releases_graceful_lock_holder_before_force(self) -> None:
        coordinator = self.BlockingCoordinator()
        graceful_cancelled = asyncio.Event()

        async def graceful_lock_holder() -> None:
            try:
                await coordinator.shutdown(force=False)
            finally:
                graceful_cancelled.set()

        graceful = asyncio.create_task(graceful_lock_holder())
        run_task = asyncio.create_task(self.wait_forever())
        await coordinator.graceful_started.wait()

        await _cancel_tasks_then_force_shutdown(
            coordinator,  # type: ignore[arg-type]
            {graceful, run_task},
        )

        self.assertTrue(graceful_cancelled.is_set())
        self.assertTrue(run_task.cancelled())
        self.assertEqual(coordinator.calls, [False, True])


class ReporterTests(unittest.TestCase):
    def test_vote_output_identifies_new_and_changed_votes(self) -> None:
        stdout = StringIO()
        reporter = _HostReporter(stdout, StringIO(), json_output=False)

        reporter.emit(
            VotingEvent(
                "vote_recorded",
                1.0,
                {
                    "code": "K7M4",
                    "vote_count": 3,
                    "rating": 4,
                    "updated": False,
                    "nickname": "Alice",
                    "peer_id": "4d67308cfa0d5b51",
                },
            )
        )
        reporter.emit(
            VotingEvent(
                "vote_recorded",
                2.0,
                {
                    "code": "K7M4",
                    "vote_count": 3,
                    "rating": 2,
                    "updated": True,
                    "nickname": "Alice",
                    "peer_id": "4d67308cfa0d5b51",
                },
            )
        )

        self.assertEqual(
            stdout.getvalue().splitlines(),
            [
                "Poll K7M4: 3 votes recorded — Alice [5B51] cast a new 4★ vote.",
                "Poll K7M4: 3 votes recorded — Alice [5B51] changed their vote to 2★.",
            ],
        )

    def test_vote_output_sanitizes_untrusted_nickname(self) -> None:
        message = _HostReporter._human_message(
            "vote_recorded",
            {
                "code": "K7M4",
                "vote_count": 1,
                "rating": 4,
                "updated": False,
                "nickname": "Alice\nInjected\x1b",
                "peer_id": "peer-1234",
            },
        )

        self.assertIsNotNone(message)
        self.assertNotIn("\n", message)
        self.assertNotIn("\x1b", message)
        self.assertIn("Alice Injected [1234]", message)

    def test_public_mesh_output_shows_sender_and_sanitized_content(self) -> None:
        stdout = StringIO()
        reporter = _HostReporter(stdout, StringIO(), json_output=False)

        reporter.emit(
            VotingEvent(
                "public_message_observed",
                1.0,
                {
                    "nickname": "Nearby\nPhone",
                    "peer_id": "public-peer-5b51",
                    "public_content": "hello\nfrom #mesh\x1b[31m",
                    "authenticated": True,
                },
            )
        )

        self.assertEqual(
            stdout.getvalue().splitlines(),
            ["#mesh <Nearby Phone [5B51]> hello from #mesh[31m"],
        )

    def test_human_round_output_shows_clip_name_but_not_media_id(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        reporter = _HostReporter(stdout, stderr, json_output=False)

        reporter.emit(
            VotingEvent(
                "round_opened",
                1.0,
                {
                    "code": "K7M4",
                    "clip_name": "Secret.mov",
                    "media_id": "private-media-id",
                },
            )
        )

        self.assertEqual(
            stdout.getvalue(),
            "Poll K7M4 opened (“Secret.mov”). "
            "Previous votes restored from Resolve metadata: 0.\n",
        )
        self.assertIn("Secret.mov", stdout.getvalue())
        self.assertNotIn("private-media-id", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

    def test_json_mode_emits_one_event_per_line(self) -> None:
        stdout = StringIO()
        reporter = _HostReporter(stdout, StringIO(), json_output=True)
        reporter.emit(VotingEvent("round_opened", 2.5, {"code": "K7M4"}))

        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload, {"code": "K7M4", "event": "round_opened", "time": 2.5})

    def test_finalized_output_explains_the_integer_rating(self) -> None:
        message = _HostReporter._human_message(
            "round_finalized",
            {
                "code": "K7M4",
                "clip_name": "IMG_2042.jpg",
                "vote_count": 8,
                "rating_sum": 31,
                "rating_counts": (1, 0, 0, 5, 2),
                "mean": 31 / 8,
                "median": 4.0,
                "modes": (4,),
                "rounded_mean": 4,
                "outlier_counts": (1, 0, 0, 0, 0),
                "outliers_evaluated": True,
                "comments_written": True,
                "vote_history_persistence_enabled": True,
                "outcome": "written",
            },
        )

        self.assertEqual(
            message,
            "Poll K7M4 (“IMG_2042.jpg”) finalized: 8 votes; "
            "distribution 1★×1, 4★×5, 5★×2; mean 31/8 = 3.875 → 4★; "
            "median 4.00; mode 4★; Tukey outliers 1★×1; written. "
            "Resolve Comments updated.",
        )

    def test_restored_votes_are_visible_to_operator(self) -> None:
        message = _HostReporter._human_message(
            "round_opened",
            {
                "code": "K7M4",
                "clip_name": "IMG_2042.jpg",
                "restored_vote_count": 3,
            },
        )

        self.assertEqual(
            message,
            "Poll K7M4 opened (“IMG_2042.jpg”). "
            "Previous votes restored from Resolve metadata: 3.",
        )

    def test_each_restored_vote_identifies_the_previous_voter(self) -> None:
        first = _HostReporter._human_message(
            "vote_restored",
            {
                "code": "K7M4",
                "clip_name": "IMG_2042.jpg",
                "loaded_count": 1,
                "vote_count": 2,
                "nickname": "gh",
                "rating": 4,
            },
        )
        second = _HostReporter._human_message(
            "vote_restored",
            {
                "code": "K7M4",
                "clip_name": "IMG_2042.jpg",
                "loaded_count": 2,
                "vote_count": 2,
                "nickname": "ck",
                "rating": 3,
            },
        )

        self.assertEqual(
            first,
            "Poll K7M4 (“IMG_2042.jpg”): 1 vote loaded — "
            "gh previously cast a 4★ vote.",
        )
        self.assertEqual(
            second,
            "Poll K7M4 (“IMG_2042.jpg”): 2 votes loaded — "
            "ck previously cast a 3★ vote.",
        )

    def test_repeat_vote_mode_reports_repeated_metadata_entries(self) -> None:
        ready = _HostReporter._human_message(
            "bitchat_ready",
            {
                "nickname": "ResolveVote",
                "count_repeat_votes": True,
                "dry_run": False,
            },
        )
        finalized = _HostReporter._human_message(
            "round_finalized",
            {
                "code": "K7M4",
                "vote_count": 1,
                "rating_sum": 4,
                "rating_counts": (0, 0, 0, 1, 0),
                "mean": 4.0,
                "median": 4.0,
                "modes": (4,),
                "rounded_mean": 4,
                "outlier_counts": (0, 0, 0, 0, 0),
                "outliers_evaluated": False,
                "comments_written": True,
                "vote_history_persistence_enabled": True,
                "outcome": "written",
            },
        )

        self.assertIn("stored as separate Resolve Comments entries", ready or "")
        self.assertTrue((finalized or "").endswith("Resolve Comments updated."))

    def test_acknowledgement_failure_is_a_nonidentifying_warning(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        reporter = _HostReporter(stdout, stderr, json_output=False)

        reporter.emit(
            VotingEvent(
                "acknowledgement_failed",
                3.0,
                {"peer_id": "private-peer-id", "error": "bitchat_delivery_failed"},
            )
        )

        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("acknowledgement failed", stderr.getvalue())
        self.assertNotIn("private-peer-id", stderr.getvalue())

    def test_cancelled_resolve_write_warns_that_outcome_is_unknown(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        reporter = _HostReporter(stdout, stderr, json_output=False)

        reporter.emit(
            VotingEvent(
                "resolve_write_cancelled",
                4.0,
                {"code": "K7M4", "outcome": "unknown"},
            )
        )

        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("outcome is unknown", stderr.getvalue())

    def test_human_mode_defers_fatal_error_to_cli_without_duplicates(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        reporter = _HostReporter(stdout, stderr, json_output=False)

        reporter.emit(
            VotingEvent(
                "transport_failed",
                5.0,
                {"error": "bitchat_dependency_unavailable"},
            )
        )
        reporter.emit(
            VotingEvent(
                "host_failed",
                5.1,
                {
                    "error": "bitchat_dependency_unavailable",
                    "detail": "Bitchat support is not installed.",
                },
            )
        )

        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_json_mode_reports_only_the_detailed_fatal_error_on_stderr(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        reporter = _HostReporter(stdout, stderr, json_output=True)

        reporter.emit(
            VotingEvent(
                "transport_failed",
                6.0,
                {"error": "bitchat_dependency_unavailable"},
            )
        )
        reporter.emit(
            VotingEvent(
                "host_failed",
                6.1,
                {
                    "error": "bitchat_dependency_unavailable",
                    "detail": "Bitchat support is not installed.",
                },
            )
        )

        records = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(
            [record["event"] for record in records],
            ["transport_failed", "host_failed"],
        )
        self.assertNotIn("transport_failed", stderr.getvalue())
        self.assertEqual(stderr.getvalue().count("Bitchat support is not installed."), 1)


class HostCommandTests(unittest.TestCase):
    @staticmethod
    def arguments(log_directory: Path) -> argparse.Namespace:
        return argparse.Namespace(
            poll_interval=0.5,
            stable_selection=1.0,
            closing_grace=2.0,
            performance_target=15.0,
            minimum_votes=3,
            discovery_announcements=1,
            count_repeat_votes=False,
            nickname=None,
            log_directory=str(log_directory),
            dry_run=True,
            json_output=True,
        )

    def test_dependency_failure_is_wrapped_as_exit_three_connector_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            async def unavailable(*_args, **_kwargs) -> None:
                raise BitchatDependencyError("not installed")

            with patch("resolve_vote.host._run_host_session", new=unavailable), patch(
                "resolve_vote.bitchat_transport.sys.version_info", (3, 11, 0)
            ):
                with self.assertRaises(BitchatHostConnectionError) as context:
                    run_bitchat_host_command(
                        self.arguments(Path(temporary)),
                        lambda: None,  # type: ignore[arg-type,return-value]
                        StringIO(),
                        StringIO(),
                    )

            self.assertEqual(context.exception.exit_code, 3)
            self.assertEqual(context.exception.code, "bitchat_dependency_unavailable")
            records = []
            for path in Path(temporary).glob("*.jsonl"):
                records.extend(json.loads(line) for line in path.read_text().splitlines())
            self.assertEqual(
                [record["event"] for record in records],
                ["log_opened", "host_failed"],
            )

    def test_python_314_fails_before_creating_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch(
            "resolve_vote.bitchat_transport.sys.version_info", (3, 14, 0)
        ):
            with self.assertRaises(BitchatHostConnectionError) as context:
                run_bitchat_host_command(
                    self.arguments(Path(temporary)),
                    lambda: None,  # type: ignore[arg-type,return-value]
                    StringIO(),
                    StringIO(),
                )

            self.assertEqual(context.exception.exit_code, 3)
            self.assertEqual(context.exception.code, "bitchat_dependency_unavailable")
            self.assertIn("Python 3.11 through 3.13", str(context.exception))
            self.assertEqual(list(Path(temporary).glob("*.jsonl")), [])


if __name__ == "__main__":
    unittest.main()
