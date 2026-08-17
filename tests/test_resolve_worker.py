from __future__ import annotations

import asyncio
import threading
import unittest

from resolve_vote.resolve_worker import ResolveWorker


class RecordingConnector:
    def __init__(self, calls: list[tuple[str, int]]) -> None:
        self.calls = calls

    def get_status(self) -> str:
        self.calls.append(("status", threading.get_ident()))
        return "status"

    def get_host_selection(self) -> str:
        self.calls.append(("host-selection", threading.get_ident()))
        return "host-selection"

    def capture_selected_target(self, expected_media_id: str | None = None) -> str:
        self.calls.append((f"capture:{expected_media_id}", threading.get_ident()))
        return "target"

    def set_target_rating(self, target: object, rating: int | None) -> str:
        self.calls.append((f"write:{target}:{rating}", threading.get_ident()))
        return "change"

    def set_target_rating_and_comments(
        self, target: object, rating: int | None, comments: str
    ) -> str:
        self.calls.append(
            (f"metadata:{target}:{rating}:{comments}", threading.get_ident())
        )
        return "metadata-change"


class ResolveWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_connector_work_uses_one_non_main_thread(self) -> None:
        calls: list[tuple[str, int]] = []

        def factory() -> RecordingConnector:
            calls.append(("connect", threading.get_ident()))
            return RecordingConnector(calls)

        worker = ResolveWorker(factory)  # type: ignore[arg-type]
        await worker.start()
        self.assertEqual(await worker.get_status(), "status")
        self.assertEqual(await worker.get_host_selection(), "host-selection")
        self.assertEqual(await worker.capture_selected_target("media-1"), "target")
        self.assertEqual(await worker.set_target_rating("target", 4), "change")
        self.assertEqual(
            await worker.set_target_rating_and_comments("target", 4, "comments"),
            "metadata-change",
        )
        await worker.close()

        thread_ids = {thread_id for _, thread_id in calls}
        self.assertEqual(len(thread_ids), 1)
        self.assertNotIn(threading.get_ident(), thread_ids)
        self.assertEqual(
            [name for name, _ in calls],
            [
                "connect",
                "status",
                "host-selection",
                "capture:media-1",
                "write:target:4",
                "metadata:target:4:comments",
            ],
        )

    async def test_requires_start_and_close_is_idempotent(self) -> None:
        worker = ResolveWorker(lambda: RecordingConnector([]))  # type: ignore[arg-type]
        with self.assertRaisesRegex(RuntimeError, "not been started"):
            await worker.get_status()
        await worker.close()
        await worker.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await worker.start()


if __name__ == "__main__":
    unittest.main()
