from __future__ import annotations

from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from resolve_vote import ResolveConnector, ResolveUnavailableError
from resolve_vote.cli import main

from tests.fakes import FakeClip, graph


class CliTests(unittest.TestCase):
    def invoke(self, args: list[str], connector: ResolveConnector) -> tuple[int, str, str]:
        stdout = StringIO()
        stderr = StringIO()
        exit_code = main(
            args,
            connector_factory=lambda: connector,
            stdout=stdout,
            stderr=stderr,
        )
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_human_status(self) -> None:
        clip = FakeClip(name="Image.jpg", media_id="image-1", rating="4")
        resolve, _, _ = graph(clips=[clip])

        code, stdout, stderr = self.invoke(["status"], ResolveConnector(resolve))

        self.assertEqual(code, 0)
        self.assertIn("Resolve: DaVinci Resolve Studio 21.0.4.5", stdout)
        self.assertIn("Page: media", stdout)
        self.assertIn("Selected clip: Image.jpg", stdout)
        self.assertIn("Media ID: image-1", stdout)
        self.assertIn("Rating: 4", stdout)
        self.assertEqual(stderr, "")

    def test_json_status(self) -> None:
        clip = FakeClip(name="Image.jpg", media_id="image-1", rating="")
        resolve, _, _ = graph(clips=[clip])

        code, stdout, stderr = self.invoke(
            ["status", "--json"], ResolveConnector(resolve)
        )
        payload = json.loads(stdout)

        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["resolve"]["page"], "media")
        self.assertEqual(payload["clip"]["media_id"], "image-1")
        self.assertIsNone(payload["clip"]["rating"])
        self.assertEqual(payload["warnings"], [])
        self.assertEqual(stderr, "")

    def test_json_flag_is_accepted_before_command(self) -> None:
        resolve, _, _ = graph()
        code, stdout, _ = self.invoke(
            ["--json", "get-rating"], ResolveConnector(resolve)
        )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(stdout)["ok"])

    def test_get_rating_human_and_json(self) -> None:
        clip = FakeClip(name="Video.mp4", media_id="video-1", rating="2")
        resolve, _, _ = graph(clips=[clip])
        connector = ResolveConnector(resolve)

        human_code, human_out, _ = self.invoke(["get-rating"], connector)
        json_code, json_out, _ = self.invoke(["get-rating", "--json"], connector)

        self.assertEqual(human_code, 0)
        self.assertIn("Rating: 2", human_out)
        self.assertEqual(json_code, 0)
        self.assertEqual(json.loads(json_out)["clip"]["rating"], 2)

    def test_set_rating_json_forwards_expected_id(self) -> None:
        clip = FakeClip(media_id="safe-id", rating="1")
        resolve, _, _ = graph(clips=[clip])

        code, stdout, stderr = self.invoke(
            ["set-rating", "5", "--expect-id", "safe-id", "--json"],
            ResolveConnector(resolve),
        )
        payload = json.loads(stdout)

        self.assertEqual(code, 0)
        self.assertEqual(payload["previous_rating"], 1)
        self.assertEqual(payload["rating"], 5)
        self.assertEqual(payload["clip"]["rating"], 5)
        self.assertEqual(clip.set_calls, [("Rating", "5")])
        self.assertEqual(stderr, "")

    def test_clear_rating_human(self) -> None:
        clip = FakeClip(
            name="Photo.jpg",
            rating="3",
            comments="Director note\n---\nResolveVote votes\ngh: 4",
        )
        resolve, _, _ = graph(clips=[clip])

        code, stdout, stderr = self.invoke(
            ["clear-rating"], ResolveConnector(resolve)
        )

        self.assertEqual(code, 0)
        self.assertIn("Cleared rating", stdout)
        self.assertIn("3 -> unrated", stdout)
        self.assertIn("Stored ResolveVote votes: cleared", stdout)
        self.assertEqual(
            clip.batch_set_calls,
            [{"Rating": "", "Comments": "Director note\n"}],
        )
        self.assertEqual(clip.metadata["Comments"], "Director note\n")
        self.assertEqual(stderr, "")

    def test_clear_rating_json_reports_when_no_vote_history_exists(self) -> None:
        clip = FakeClip(name="Photo.jpg", rating="2", comments="Director note")
        resolve, _, _ = graph(clips=[clip])

        code, stdout, stderr = self.invoke(
            ["clear-rating", "--json"], ResolveConnector(resolve)
        )
        payload = json.loads(stdout)

        self.assertEqual(code, 0)
        self.assertFalse(payload["vote_history_cleared"])
        self.assertEqual(clip.metadata["Comments"], "Director note")
        self.assertEqual(clip.batch_set_calls, [])
        self.assertEqual(clip.set_calls, [("Rating", "")])
        self.assertEqual(stderr, "")

    def test_human_page_warning_goes_to_stderr(self) -> None:
        resolve, _, _ = graph(page="edit")
        code, _, stderr = self.invoke(["status"], ResolveConnector(resolve))
        self.assertEqual(code, 0)
        self.assertIn("warning:", stderr)
        self.assertIn("'edit' page", stderr)

    def test_json_page_warning_is_in_payload_and_stderr(self) -> None:
        resolve, _, _ = graph(page="edit")
        code, stdout, stderr = self.invoke(
            ["status", "--json"], ResolveConnector(resolve)
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(stdout)["warnings"]), 1)
        self.assertIn("warning:", stderr)
        self.assertIn("'edit' page", stderr)

    def test_invalid_rating_returns_json_usage_error(self) -> None:
        resolve, _, _ = graph()
        code, stdout, stderr = self.invoke(
            ["set-rating", "0", "--json"], ResolveConnector(resolve)
        )
        payload = json.loads(stdout)
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "invalid_arguments")
        self.assertEqual(stderr, "")

    def test_selection_error_uses_exit_four(self) -> None:
        resolve, _, _ = graph(clips=[])
        code, stdout, stderr = self.invoke(
            ["get-rating"], ResolveConnector(resolve)
        )
        self.assertEqual(code, 4)
        self.assertEqual(stdout, "")
        self.assertIn("error [no_selection]", stderr)

    def test_connection_error_uses_exit_three(self) -> None:
        stdout = StringIO()
        stderr = StringIO()

        def unavailable() -> ResolveConnector:
            raise ResolveUnavailableError()

        code = main(
            ["status", "--json"],
            connector_factory=unavailable,
            stdout=stdout,
            stderr=stderr,
        )
        payload = json.loads(stdout.getvalue())
        self.assertEqual(code, 3)
        self.assertEqual(payload["error"]["code"], "resolve_unavailable")
        self.assertEqual(stderr.getvalue(), "")

    def test_write_error_uses_exit_five(self) -> None:
        clip = FakeClip(set_result=False)
        resolve, _, _ = graph(clips=[clip])
        code, stdout, stderr = self.invoke(
            ["set-rating", "4"], ResolveConnector(resolve)
        )
        self.assertEqual(code, 5)
        self.assertEqual(stdout, "")
        self.assertIn("error [rating_write_rejected]", stderr)

    def test_expected_id_mismatch_does_not_write(self) -> None:
        clip = FakeClip(media_id="actual")
        resolve, _, _ = graph(clips=[clip])
        code, _, stderr = self.invoke(
            ["set-rating", "4", "--expect-id", "expected"],
            ResolveConnector(resolve),
        )
        self.assertEqual(code, 4)
        self.assertIn("error [selection_changed]", stderr)
        self.assertEqual(clip.set_calls, [])

    def test_host_bitchat_forwards_defaults_without_connecting_on_main_thread(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        received: list[object] = []

        def connector_factory() -> ResolveConnector:
            raise AssertionError("the CLI must leave connection creation to the worker")

        def host_runner(args, factory, out, err) -> int:  # type: ignore[no-untyped-def]
            received.extend((args, factory, out, err))
            return 17

        code = main(
            ["host-bitchat", "--json", "--dry-run"],
            connector_factory=connector_factory,
            host_runner=host_runner,
            stdout=stdout,
            stderr=stderr,
        )

        self.assertEqual(code, 17)
        args = received[0]
        self.assertEqual(args.poll_interval, 0.2)
        self.assertEqual(args.stable_selection, 0.3)
        self.assertEqual(args.closing_grace, 0.0)
        self.assertEqual(args.performance_target, 15.0)
        self.assertEqual(args.minimum_votes, 1)
        self.assertEqual(args.discovery_announcements, 1)
        self.assertFalse(args.count_repeat_votes)
        self.assertFalse(args.overlay)
        self.assertFalse(args.overlay_no_window)
        self.assertEqual(args.overlay_port, 8765)
        self.assertTrue(args.dry_run)
        self.assertTrue(args.json_output)
        self.assertIs(received[1], connector_factory)

    def test_host_bitchat_accepts_repeat_vote_test_mode(self) -> None:
        received: list[object] = []

        def host_runner(args, *_rest):  # type: ignore[no-untyped-def]
            received.append(args)
            return 0

        code = main(
            ["host-bitchat", "--count-repeat-votes"],
            host_runner=host_runner,
        )

        self.assertEqual(code, 0)
        self.assertTrue(received[0].count_repeat_votes)

    def test_host_bitchat_accepts_overlay_options(self) -> None:
        received: list[object] = []

        def host_runner(args, *_rest):  # type: ignore[no-untyped-def]
            received.append(args)
            return 0

        code = main(
            ["host-bitchat", "--overlay", "--overlay-port", "9876"],
            host_runner=host_runner,
        )

        self.assertEqual(code, 0)
        self.assertTrue(received[0].overlay)
        self.assertFalse(received[0].overlay_no_window)
        self.assertEqual(received[0].overlay_port, 9876)

    def test_clear_overlay_clients_does_not_connect_to_resolve(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            registry = Path(temporary) / "overlay-clients.json"
            registry.write_text('{"version":1,"slots":{}}\n', encoding="utf-8")
            stdout = StringIO()
            stderr = StringIO()

            def connector_factory() -> ResolveConnector:
                raise AssertionError("clearing overlay clients must not connect")

            with patch(
                "resolve_vote.overlay.DEFAULT_CLIENT_REGISTRY_PATH",
                registry,
            ):
                code = main(
                    ["clear-overlay-clients"],
                    connector_factory=connector_factory,
                    stdout=stdout,
                    stderr=stderr,
                )

            self.assertEqual(code, 0)
            self.assertFalse(registry.exists())
            self.assertIn("Cleared persisted overlay client positions", stdout.getvalue())
            self.assertEqual(stderr.getvalue(), "")

    def test_host_bitchat_validates_timing_and_minimum(self) -> None:
        resolve, _, _ = graph()
        for arguments in (
            ["host-bitchat", "--poll-interval", "0"],
            ["host-bitchat", "--stable-selection", "-1"],
            ["host-bitchat", "--closing-grace", "-1"],
            ["host-bitchat", "--performance-target", "0"],
            ["host-bitchat", "--poll-interval", "nan"],
            ["host-bitchat", "--minimum-votes", "0"],
            ["host-bitchat", "--discovery-announcements", "-1"],
            ["host-bitchat", "--discovery-announcements", "nope"],
            ["host-bitchat", "--nickname", "   "],
            ["host-bitchat", "--nickname", "x" * 256],
            ["host-bitchat", "--overlay-port", "0"],
            ["host-bitchat", "--overlay-port", "65536"],
        ):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.invoke(arguments, ResolveConnector(resolve))
                self.assertEqual(code, 2)
                self.assertEqual(stdout, "")
                self.assertIn("error [invalid_arguments]", stderr)


if __name__ == "__main__":
    unittest.main()
