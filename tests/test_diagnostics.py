from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from resolve_vote.diagnostics import JsonlEventLogger


class JsonlEventLoggerTests(unittest.TestCase):
    def test_creates_private_directory_and_file_and_flushes_each_event(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "logs"
            logger = JsonlEventLogger(directory)
            logger.emit("vote_recorded", peer_id="peer-1", rating=4, revision=1)

            payload = json.loads(logger.path.read_text(encoding="utf-8"))
            self.assertEqual(payload["event"], "vote_recorded")
            self.assertEqual(payload["peer_id"], "peer-1")
            self.assertIn("timestamp", payload)
            self.assertEqual(os.stat(directory).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(logger.path).st_mode & 0o777, 0o600)
            logger.close()

    def test_rejects_fields_that_could_store_arbitrary_dm_text(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            logger = JsonlEventLogger(temporary)
            with self.assertRaises(ValueError):
                logger.emit("incoming", content="please persist me")
            with self.assertRaises(ValueError):
                logger.emit("private_message", public_content="please persist me")
            logger.close()

    def test_allows_public_content_only_on_public_observation_event(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            logger = JsonlEventLogger(temporary)
            logger.emit(
                "public_message_observed",
                peer_id="peer-1",
                public_content="hello from #mesh",
                authenticated=True,
            )

            payload = json.loads(logger.path.read_text(encoding="utf-8"))
            self.assertEqual(payload["event"], "public_message_observed")
            self.assertEqual(payload["public_content"], "hello from #mesh")
            logger.close()

    def test_custom_directory_expands_the_home_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch(
            "pathlib.Path.expanduser",
            return_value=Path(temporary) / "custom-logs",
        ) as expanduser:
            logger = JsonlEventLogger("~/custom-logs")
            self.assertEqual(logger.directory, Path(temporary) / "custom-logs")
            expanduser.assert_called_once_with()
            logger.close()


if __name__ == "__main__":
    unittest.main()
