from __future__ import annotations

import json
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.request import urlopen

from resolve_vote.overlay import OverlayError, OverlayServer, OverlayStatus
from resolve_vote.voting import VotingEvent


class OverlayStatusTests(unittest.TestCase):
    def test_projects_live_round_statistics_and_lifecycle(self) -> None:
        status = OverlayStatus()
        status.emit(
            VotingEvent(
                "round_snapshot",
                1.0,
                {
                    "code": "K7M4",
                    "clip_name": "IMG_2042.jpg",
                    "phase": "open",
                    "vote_count": 3,
                    "mean": 11 / 3,
                    "stddev": 0.9428,
                    "rounded_mean": 4,
                },
            )
        )

        snapshot = status.snapshot()
        self.assertEqual(snapshot["phase"], "open")
        self.assertEqual(snapshot["clip_name"], "IMG_2042.jpg")
        self.assertEqual(snapshot["vote_count"], 3)
        self.assertAlmostEqual(snapshot["mean"], 11 / 3)
        self.assertEqual(snapshot["rounded_rating"], 4)

        status.emit(VotingEvent("round_closing", 2.0, {}))
        self.assertEqual(status.snapshot()["phase"], "closing")
        status.emit(VotingEvent("waiting", 3.0, {"reason": "no_selection"}))
        waiting = status.snapshot()
        self.assertEqual(waiting["phase"], "waiting")
        self.assertEqual(waiting["vote_count"], 0)
        self.assertIn("Select one", waiting["message"])


class OverlayServerTests(unittest.TestCase):
    def test_serves_page_and_json_on_loopback(self) -> None:
        server = OverlayServer(0, open_window=False)
        server.start()
        try:
            server.emit(
                VotingEvent(
                    "round_snapshot",
                    1.0,
                    {
                        "code": "K7M4",
                        "clip_name": "clip.mov",
                        "phase": "open",
                        "vote_count": 2,
                        "mean": 4.5,
                        "stddev": 0.5,
                        "rounded_mean": 5,
                    },
                )
            )
            with urlopen(server.url, timeout=2) as response:
                page = response.read().decode()
            with urlopen(server.url + "status.json", timeout=2) as response:
                payload = json.load(response)
        finally:
            server.close()

        self.assertIn("★★★★★", page)
        self.assertIn("user-select: none", page)
        self.assertNotIn("box-shadow", page)
        self.assertEqual(payload["clip_name"], "clip.mov")
        self.assertEqual(payload["rounded_rating"], 5)

    @unittest.skipUnless(sys.platform == "darwin", "macOS launcher")
    def test_window_uses_separate_swift_process(self) -> None:
        process = Mock()
        process.poll.return_value = 0
        with patch("resolve_vote.overlay.subprocess.Popen", return_value=process) as popen:
            server = OverlayServer(0, open_window=True)
            server.start()
            server.close()

        command = popen.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/swift")
        self.assertTrue(command[1].endswith("overlay_panel.swift"))
        self.assertEqual(command[2], server.url)

    def test_non_macos_window_request_is_explicit(self) -> None:
        with patch("resolve_vote.overlay.sys.platform", "linux"):
            server = OverlayServer(0, open_window=True)
            with self.assertRaises(OverlayError):
                server.start()
            self.assertIsNone(server._server)


if __name__ == "__main__":
    unittest.main()
