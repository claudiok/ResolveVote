from __future__ import annotations

import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.request import urlopen

from resolve_vote.overlay import (
    OverlayError,
    OverlayServer,
    OverlayStatus,
    clear_client_registry,
)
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

    def test_known_clients_have_stable_colors_and_round_vote_state(self) -> None:
        status = OverlayStatus()
        status.emit(
            VotingEvent(
                "participant_known",
                1.0,
                {
                    "peer_id": "peer-alice",
                    "nickname": "Alice",
                    "code": None,
                    "rating": None,
                    "vote_revision": 0,
                },
            )
        )
        status.emit(
            VotingEvent(
                "participant_known",
                2.0,
                {
                    "peer_id": "peer-bob",
                    "nickname": "Bob",
                    "code": None,
                    "rating": None,
                    "vote_revision": 0,
                },
            )
        )

        waiting_clients = status.snapshot()["clients"]
        by_label = {client["label"]: client for client in waiting_clients}
        self.assertEqual(set(by_label), {"Alice", "Bob"})
        self.assertNotEqual(by_label["Alice"]["hue"], by_label["Bob"]["hue"])
        self.assertTrue(all(client["rating"] is None for client in waiting_clients))
        self.assertNotIn("peer-alice", repr(waiting_clients))
        alice_key = by_label["Alice"]["key"]
        alice_hue = by_label["Alice"]["hue"]
        alice_slot = by_label["Alice"]["slot"]

        status.emit(
            VotingEvent(
                "round_snapshot",
                3.0,
                {
                    "code": "K7M4",
                    "clip_name": "clip.mov",
                    "phase": "open",
                    "vote_count": 1,
                    "mean": 4.0,
                    "stddev": 0.0,
                    "rounded_mean": 4,
                    "clients": (
                        {
                            "peer_id": "peer-alice",
                            "nickname": "Alice",
                            "rating": 4,
                            "vote_revision": 0,
                        },
                        {
                            "peer_id": "peer-bob",
                            "nickname": "Bob",
                            "rating": None,
                            "vote_revision": 0,
                        },
                    ),
                },
            )
        )

        clients = {
            client["label"]: client for client in status.snapshot()["clients"]
        }
        self.assertEqual(clients["Alice"]["rating"], 4)
        self.assertIsNone(clients["Alice"]["fresh_vote_at"])
        self.assertIsNone(clients["Bob"]["rating"])
        self.assertEqual(clients["Alice"]["key"], alice_key)
        self.assertEqual(clients["Alice"]["hue"], alice_hue)
        self.assertEqual(clients["Alice"]["slot"], alice_slot)

    def test_client_color_and_position_survive_reversed_reconnect_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            registry = Path(temporary) / "app-support" / "overlay-clients.json"
            first = OverlayStatus(client_registry_path=registry)
            self._register(first, "peer-bob", "Bob")
            self._register(first, "peer-alice", "Alice")
            first_assignments = {
                client["label"]: (client["slot"], client["hue"])
                for client in first.snapshot()["clients"]
            }

            second = OverlayStatus(client_registry_path=registry)
            self._register(second, "peer-alice", "Alice")
            self._register(second, "peer-bob", "Bob")
            second_assignments = {
                client["label"]: (client["slot"], client["hue"])
                for client in second.snapshot()["clients"]
            }

            self.assertEqual(second_assignments, first_assignments)
            self.assertEqual(stat.S_IMODE(registry.stat().st_mode), 0o600)
            contents = registry.read_text(encoding="utf-8")
            self.assertNotIn("peer-alice", contents)
            self.assertNotIn("Alice", contents)
            self.assertTrue(clear_client_registry(registry))
            self.assertFalse(registry.exists())
            self.assertFalse(clear_client_registry(registry))

    @staticmethod
    def _register(status: OverlayStatus, peer_id: str, nickname: str) -> None:
        status.emit(
            VotingEvent(
                "participant_known",
                1.0,
                {
                    "peer_id": peer_id,
                    "nickname": nickname,
                    "code": None,
                    "rating": None,
                    "vote_revision": 0,
                },
            )
        )

    def test_fresh_vote_ring_timestamp_restarts_and_waiting_clears_it(self) -> None:
        status = OverlayStatus()
        with patch("resolve_vote.overlay.time.time", return_value=100.0):
            status.emit(
                VotingEvent(
                    "vote_recorded",
                    1.0,
                    {
                        "peer_id": "peer-alice",
                        "nickname": "Alice",
                        "code": "K7M4",
                        "rating": 3,
                        "revision": 1,
                    },
                )
            )
        first = status.snapshot()["clients"][0]
        self.assertEqual(first["rating"], 3)
        self.assertEqual(first["fresh_vote_at"], 100.0)

        with patch("resolve_vote.overlay.time.time", return_value=106.0):
            status.emit(
                VotingEvent(
                    "vote_recorded",
                    2.0,
                    {
                        "peer_id": "peer-alice",
                        "nickname": "Alice",
                        "code": "K7M4",
                        "rating": 5,
                        "revision": 2,
                    },
                )
            )
        repeated = status.snapshot()["clients"][0]
        self.assertEqual(repeated["rating"], 5)
        self.assertEqual(repeated["fresh_vote_at"], 106.0)

        status.emit(VotingEvent("waiting", 3.0, {"reason": "no_selection"}))
        cleared = status.snapshot()["clients"][0]
        self.assertIsNone(cleared["rating"])
        self.assertIsNone(cleared["fresh_vote_at"])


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
        self.assertIn("freshRingSeconds = 1", page)
        self.assertIn("reservedClientSlots = 40", page)
        self.assertIn("const bySlot = new Map()", page)
        self.assertIn("@keyframes client-ring-fade", page)
        self.assertIn("animationDelay = `-${age}s`", page)
        self.assertIn("grid-template-columns: repeat(20, minmax(0, 1fr))", page)
        self.assertIn(".client-dot { width: 9px; height: 9px", page)
        self.assertIn("background: transparent", page)
        self.assertIn(".client-dot.unused", page)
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
