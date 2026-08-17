from __future__ import annotations

import unittest

from resolve_vote.connector import ResolveConnector
from resolve_vote.errors import (
    ForeignTargetError,
    RatingVerificationError,
    RatingValueError,
    RatingWriteError,
    SelectionChangedError,
    TargetProjectChangedError,
    TargetCommentsConflictError,
    TargetRatingConflictError,
    TargetUnavailableError,
)

from tests.fakes import FakeClip, FakeFolder, FakeMediaPool, FakeProject, FakeResolve


class CapturedTargetTests(unittest.TestCase):
    def _connector_graph(
        self,
        selected: FakeClip,
        *all_clips: FakeClip,
    ) -> tuple[ResolveConnector, FakeResolve, FakeMediaPool]:
        root = FakeFolder([selected, *all_clips])
        pool = FakeMediaPool([selected], root)
        resolve = FakeResolve(project=FakeProject(pool))
        return ResolveConnector(resolve), resolve, pool

    def test_capture_exposes_an_immutable_identity_snapshot(self) -> None:
        clip = FakeClip(
            name="still.jpg",
            media_id="media-a",
            unique_id="item-a",
            rating="4",
            comments="Director note",
        )
        connector, _, _ = self._connector_graph(clip)

        target = connector.capture_selected_target(expected_media_id="media-a")

        self.assertEqual(target.clip.name, "still.jpg")
        self.assertEqual(target.project_id, "project-1")
        self.assertEqual(target.item_id, "item-a")
        self.assertEqual(target.media_id, "media-a")
        self.assertEqual(target.original_rating, 4)
        self.assertEqual(target.original_comments, "Director note")
        self.assertNotIn("FakeClip", repr(target))

    def test_capture_expected_media_id_mismatch(self) -> None:
        clip = FakeClip(media_id="actual", unique_id="item-a")
        connector, _, _ = self._connector_graph(clip)
        with self.assertRaises(SelectionChangedError):
            connector.capture_selected_target(expected_media_id="expected")

    def test_writes_captured_clip_after_selection_moves(self) -> None:
        clip_a = FakeClip(media_id="media-a", unique_id="item-a", rating="2")
        clip_b = FakeClip(media_id="media-b", unique_id="item-b", rating="5")
        connector, resolve, pool = self._connector_graph(clip_a, clip_b)
        target = connector.capture_selected_target()
        pool.selected = [clip_b]

        change = connector.set_target_rating(target, 4)

        self.assertEqual(change.previous_rating, 2)
        self.assertEqual(change.rating, 4)
        self.assertEqual(clip_a.GetMetadata("Rating"), "4")
        self.assertEqual(clip_b.GetMetadata("Rating"), "5")
        self.assertEqual(resolve.project_manager.save_calls, 0)

    def test_recovers_stale_handle_recursively_by_both_ids(self) -> None:
        stale = FakeClip(media_id="media-a", unique_id="item-a", rating="1")
        replacement = FakeClip(media_id="media-a", unique_id="item-a", rating="1")
        wrong_media = FakeClip(media_id="media-wrong", unique_id="item-a", rating="1")
        nested = FakeFolder([wrong_media, replacement], unique_id="folder-child")
        root = FakeFolder([], [nested])
        pool = FakeMediaPool([stale], root)
        resolve = FakeResolve(project=FakeProject(pool))
        connector = ResolveConnector(resolve)
        target = connector.capture_selected_target()
        stale.available = False

        change = connector.set_target_rating(target, 3)

        self.assertEqual(change.rating, 3)
        self.assertEqual(replacement.set_calls, [("Rating", "3")])
        self.assertEqual(wrong_media.set_calls, [])

    def test_recovers_when_retained_handle_fails_during_prewrite_read(self) -> None:
        stale = FakeClip(media_id="media-a", unique_id="item-a", rating="1")
        fresh = FakeClip(media_id="media-a", unique_id="item-a", rating="1")
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()
        stale.metadata_exception = RuntimeError("stale metadata proxy")

        change = connector.set_target_rating(target, 3)

        self.assertEqual(change.rating, 3)
        self.assertEqual(stale.set_calls, [])
        self.assertEqual(fresh.set_calls, [("Rating", "3")])

    def test_prewrite_read_can_retry_same_proxy_returned_by_traversal(self) -> None:
        clip = FakeClip(media_id="media-a", unique_id="item-a", rating="1")
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()
        clip.metadata_failures = 1

        change = connector.set_target_rating(target, 3)

        self.assertEqual(change.rating, 3)
        self.assertEqual(clip.set_calls, [("Rating", "3")])

    def test_project_change_rejects_without_writing(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2")
        connector, resolve, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()
        replacement_pool = FakeMediaPool([clip], FakeFolder([clip]))
        resolve.project_manager.project = FakeProject(
            replacement_pool, unique_id="project-2"
        )

        with self.assertRaises(TargetProjectChangedError):
            connector.set_target_rating(target, 5)
        self.assertEqual(clip.set_calls, [])

    def test_closed_project_is_a_nonfatal_target_project_conflict(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2")
        connector, resolve, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()
        resolve.project_manager.project = None

        with self.assertRaises(TargetProjectChangedError) as context:
            connector.set_target_rating(target, 5)

        self.assertEqual(context.exception.actual_project_id, "")
        self.assertEqual(clip.set_calls, [])

    def test_deleted_target_is_unavailable(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2")
        connector, _, pool = self._connector_graph(clip)
        target = connector.capture_selected_target()
        clip.available = False
        pool.root_folder = FakeFolder([])

        with self.assertRaises(TargetUnavailableError):
            connector.set_target_rating(target, 5)

    def test_manual_rating_change_is_a_non_writing_conflict(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2")
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()
        clip.metadata["Rating"] = "3"

        with self.assertRaises(TargetRatingConflictError) as context:
            connector.set_target_rating(target, 5)

        self.assertEqual(context.exception.expected, 2)
        self.assertEqual(context.exception.actual, 3)
        self.assertEqual(clip.set_calls, [])

    def test_unexpected_rating_value_is_not_masked_as_an_unavailable_target(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2")
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()
        clip.metadata["Rating"] = "favorite"

        with self.assertRaises(RatingValueError):
            connector.set_target_rating(target, 5)
        self.assertEqual(clip.set_calls, [])

    def test_foreign_connector_target_is_rejected(self) -> None:
        clip = FakeClip(unique_id="item-a")
        connector, resolve, _ = self._connector_graph(clip)
        foreign_connector = ResolveConnector(resolve)
        target = connector.capture_selected_target()

        with self.assertRaises(ForeignTargetError):
            foreign_connector.set_target_rating(target, 4)
        self.assertEqual(clip.set_calls, [])

    def test_rejected_write_remains_a_fatal_write_error(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2", set_result=False)
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()

        with self.assertRaises(RatingWriteError):
            connector.set_target_rating(target, 4)
        self.assertEqual(clip.set_calls, [("Rating", "4")])

    def test_stale_rejected_proxy_retries_once_through_fresh_item(self) -> None:
        stale = FakeClip(unique_id="item-a", rating="2", set_result=False)
        fresh = FakeClip(unique_id="item-a", rating="2")
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()

        change = connector.set_target_rating(target, 4)

        self.assertEqual(change.rating, 4)
        self.assertEqual(stale.set_calls, [("Rating", "4")])
        self.assertEqual(fresh.set_calls, [("Rating", "4")])

    def test_stale_throwing_proxy_retries_once_through_fresh_item(self) -> None:
        stale = FakeClip(
            unique_id="item-a",
            rating="2",
            set_exception=RuntimeError("stale write proxy"),
        )
        fresh = FakeClip(unique_id="item-a", rating="2")
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()

        change = connector.set_target_rating(target, 5)

        self.assertEqual(change.rating, 5)
        self.assertEqual(stale.set_calls, [("Rating", "5")])
        self.assertEqual(fresh.set_calls, [("Rating", "5")])

    def test_rejected_call_that_mutated_is_not_retried_or_accepted(self) -> None:
        stale = FakeClip(
            unique_id="item-a",
            rating="2",
            set_result=False,
            apply_on_rejection=True,
        )
        fresh = FakeClip(unique_id="item-a", rating="2")
        fresh.metadata = stale.metadata
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()

        with self.assertRaises(RatingWriteError):
            connector.set_target_rating(target, 4)

        self.assertEqual(stale.GetMetadata("Rating"), "4")
        self.assertEqual(fresh.set_calls, [])

    def test_throwing_call_that_mutated_is_not_retried_or_accepted(self) -> None:
        stale = FakeClip(
            unique_id="item-a",
            rating="2",
            set_exception=RuntimeError("transport failed after mutation"),
            apply_before_set_exception=True,
        )
        fresh = FakeClip(unique_id="item-a", rating="2")
        fresh.metadata = stale.metadata
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()

        with self.assertRaises(RatingWriteError):
            connector.set_target_rating(target, 4)

        self.assertEqual(stale.GetMetadata("Rating"), "4")
        self.assertEqual(fresh.set_calls, [])

    def test_write_recovery_rechecks_original_rating_before_retry(self) -> None:
        stale = FakeClip(unique_id="item-a", rating="2", set_result=False)
        fresh = FakeClip(unique_id="item-a", rating="3")
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()

        with self.assertRaises(TargetRatingConflictError) as context:
            connector.set_target_rating(target, 4)

        self.assertEqual(context.exception.actual, 3)
        self.assertEqual(fresh.set_calls, [])

    def test_readback_mismatch_remains_a_fatal_verification_error(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2", apply_write=False)
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()

        with self.assertRaises(RatingVerificationError) as context:
            connector.set_target_rating(target, 4)
        self.assertEqual(context.exception.actual, 2)

    def test_stale_readback_recovers_through_fresh_item_without_rewriting(self) -> None:
        stale = FakeClip(unique_id="item-a", rating="2", read_error_after_set=True)
        fresh = FakeClip(unique_id="item-a", rating="2")
        fresh.metadata = stale.metadata
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()

        change = connector.set_target_rating(target, 4)

        self.assertEqual(change.rating, 4)
        self.assertEqual(stale.set_calls, [("Rating", "4")])
        self.assertEqual(fresh.set_calls, [])

    def test_readback_can_retry_same_proxy_without_rewriting(self) -> None:
        clip = FakeClip(
            unique_id="item-a",
            rating="2",
            read_failures_after_set=1,
        )
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()

        change = connector.set_target_rating(target, 4)

        self.assertEqual(change.rating, 4)
        self.assertEqual(clip.set_calls, [("Rating", "4")])

    def test_fresh_readback_mismatch_does_not_issue_a_second_write(self) -> None:
        stale = FakeClip(
            unique_id="item-a",
            rating="2",
            write_transform=lambda value: "1",
        )
        fresh = FakeClip(unique_id="item-a", rating="2")
        fresh.metadata = stale.metadata
        connector, _, _ = self._connector_graph(stale, fresh)
        target = connector.capture_selected_target()

        with self.assertRaises(RatingVerificationError) as context:
            connector.set_target_rating(target, 4)

        self.assertEqual(context.exception.actual, 1)
        self.assertEqual(fresh.set_calls, [])

    def test_target_clear_uses_empty_string(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="5")
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()

        change = connector.set_target_rating(target, None)

        self.assertIsNone(change.rating)
        self.assertEqual(clip.set_calls, [("Rating", "")])

    def test_writes_rating_and_comments_in_one_metadata_call(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2", comments="Human note")
        connector, resolve, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()
        comments = "Human note\n---\nResolveVote votes\nAlice: 5"

        change = connector.set_target_rating_and_comments(target, 5, comments)

        self.assertEqual(change.rating, 5)
        self.assertEqual(
            clip.batch_set_calls,
            [{"Rating": "5", "Comments": comments}],
        )
        self.assertEqual(clip.GetMetadata("Comments"), comments)
        self.assertEqual(resolve.project_manager.save_calls, 0)

    def test_manual_comments_change_rejects_combined_write(self) -> None:
        clip = FakeClip(unique_id="item-a", rating="2", comments="Original")
        connector, _, _ = self._connector_graph(clip)
        target = connector.capture_selected_target()
        clip.metadata["Comments"] = "Manual edit"

        with self.assertRaises(TargetCommentsConflictError):
            connector.set_target_rating_and_comments(target, 5, "Vote history")

        self.assertEqual(clip.set_calls, [])


if __name__ == "__main__":
    unittest.main()
