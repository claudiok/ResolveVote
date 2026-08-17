from __future__ import annotations

import unittest
import warnings

from resolve_vote import (
    InvalidRatingError,
    MultipleSelectionError,
    NoProjectError,
    NoSelectionError,
    RatingValueError,
    RatingVerificationError,
    RatingWriteError,
    ResolveConnector,
    ResolveUnavailableError,
    SelectionChangedError,
    StaleSelectionWarning,
    UnsupportedProductError,
    UnsupportedVersionError,
)

from tests.fakes import FakeClip, FakeScriptModule, graph


class ConnectionTests(unittest.TestCase):
    def test_connects_through_resolve_module(self) -> None:
        resolve, _, _ = graph()
        module = FakeScriptModule(resolve)

        connector = ResolveConnector.connect(module)

        self.assertIsInstance(connector, ResolveConnector)
        self.assertEqual(module.calls, ["Resolve"])

    def test_none_from_scriptapp_is_unavailable(self) -> None:
        with self.assertRaises(ResolveUnavailableError):
            ResolveConnector.connect(FakeScriptModule(None))

    def test_scriptapp_exception_is_unavailable(self) -> None:
        with self.assertRaises(ResolveUnavailableError):
            ResolveConnector.connect(FakeScriptModule(None, RuntimeError("IPC failed")))

    def test_requires_studio(self) -> None:
        resolve, _, _ = graph(product="DaVinci Resolve")
        with self.assertRaises(UnsupportedProductError):
            ResolveConnector(resolve)

    def test_requires_resolve_21_or_newer(self) -> None:
        resolve, _, _ = graph(version="20.3.1")
        with self.assertRaises(UnsupportedVersionError):
            ResolveConnector(resolve)

    def test_accepts_newer_major_version(self) -> None:
        resolve, _, _ = graph(version="22.0.0")
        self.assertIsInstance(ResolveConnector(resolve), ResolveConnector)

    def test_rejects_malformed_version(self) -> None:
        resolve, _, _ = graph(version="unknown")
        with self.assertRaises(UnsupportedVersionError):
            ResolveConnector(resolve)


class SelectionAndRatingTests(unittest.TestCase):
    def test_status_contains_resolve_clip_and_rating(self) -> None:
        clip = FakeClip(name="Photo 1.jpg", media_id="photo-1", rating="4")
        resolve, _, _ = graph(clips=[clip])

        status = ResolveConnector(resolve).get_status()

        self.assertEqual(status.resolve.product, "DaVinci Resolve Studio")
        self.assertEqual(status.resolve.version, "21.0.4.5")
        self.assertEqual(status.resolve.page, "media")
        self.assertEqual(status.clip.name, "Photo 1.jpg")
        self.assertEqual(status.clip.media_id, "photo-1")
        self.assertEqual(status.clip.rating, 4)
        self.assertEqual(status.warnings, ())

    def test_dict_selection_is_supported(self) -> None:
        clip = FakeClip(rating="3")
        resolve, _, _ = graph(clips={1: clip})
        self.assertEqual(ResolveConnector(resolve).get_rating(), 3)

    def test_no_open_project_is_explicit(self) -> None:
        resolve, _, _ = graph(project_open=False)
        with self.assertRaises(NoProjectError):
            ResolveConnector(resolve).get_selected_clip()

    def test_no_selection_is_explicit(self) -> None:
        resolve, _, _ = graph(clips=[])
        with self.assertRaises(NoSelectionError):
            ResolveConnector(resolve).get_selected_clip()

    def test_false_selection_is_treated_as_empty(self) -> None:
        resolve, _, _ = graph(clips=False)
        with self.assertRaises(NoSelectionError):
            ResolveConnector(resolve).get_selected_clip()

    def test_multiple_selection_is_explicit(self) -> None:
        resolve, _, _ = graph(clips=[FakeClip(), FakeClip(media_id="media-2")])
        with self.assertRaises(MultipleSelectionError) as context:
            ResolveConnector(resolve).get_selected_clip()
        self.assertEqual(context.exception.count, 2)

    def test_normalizes_supported_raw_values(self) -> None:
        cases = ((None, None), ("", None), ("0", None), (0, None))
        cases += tuple((str(value), value) for value in range(1, 6))
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(ResolveConnector.normalize_rating(raw), expected)

    def test_rejects_unexpected_raw_rating(self) -> None:
        for raw in ("6", "3.5", "favorite", -1):
            with self.subTest(raw=raw), self.assertRaises(RatingValueError):
                ResolveConnector.normalize_rating(raw)

    def test_status_attaches_page_warning_without_changing_page(self) -> None:
        resolve, _, _ = graph(page="edit")

        status = ResolveConnector(resolve).get_status()

        self.assertEqual(len(status.warnings), 1)
        self.assertIn("'edit' page", status.warnings[0])
        self.assertEqual(resolve.open_page_calls, [])

    def test_direct_clip_access_emits_stale_selection_warning(self) -> None:
        resolve, _, _ = graph(page="photo")
        connector = ResolveConnector(resolve)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            connector.get_rating()

        self.assertEqual(len(caught), 1)
        self.assertTrue(issubclass(caught[0].category, StaleSelectionWarning))

    def test_host_selection_tracks_media_pool_during_fullscreen_project_blackout(self) -> None:
        first = FakeClip(name="First.jpg", media_id="media-1", unique_id="item-1")
        second = FakeClip(name="Second.jpg", media_id="media-2", unique_id="item-2")
        resolve, manager, pool = graph(clips=[first], page="media")
        connector = ResolveConnector(resolve)

        initial_status, initial_target = connector.get_host_selection()
        manager.project = None
        pool.selected = [second]
        fullscreen_status, fullscreen_target = connector.get_host_selection()

        self.assertEqual(initial_status.clip.media_id, "media-1")
        self.assertEqual(initial_target.item_id, "item-1")
        self.assertEqual(fullscreen_status.clip.media_id, "media-2")
        self.assertEqual(fullscreen_target.item_id, "item-2")
        self.assertIn("Media full-screen", fullscreen_status.warnings[0])

    def test_host_selection_does_not_reuse_project_outside_media_page(self) -> None:
        resolve, manager, _ = graph(page="media")
        connector = ResolveConnector(resolve)
        connector.get_host_selection()
        manager.project = None
        resolve.page = "edit"

        with self.assertRaises(NoProjectError):
            connector.get_host_selection()

    def test_host_target_write_uses_active_media_fullscreen_fallback(self) -> None:
        first = FakeClip(
            name="First.jpg",
            media_id="media-1",
            unique_id="item-1",
            rating="2",
        )
        second = FakeClip(name="Second.jpg", media_id="media-2", unique_id="item-2")
        resolve, manager, pool = graph(clips=[first], page="media")
        connector = ResolveConnector(resolve)
        _, first_target = connector.get_host_selection()
        manager.project = None
        pool.selected = [second]
        connector.get_host_selection()

        change = connector.set_target_rating(first_target, 4)

        self.assertEqual(first.GetMetadata("Rating"), "4")
        self.assertEqual(change.rating, 4)
        self.assertIn("Media full-screen", change.warnings[0])

    def test_host_combined_write_uses_active_media_fullscreen_fallback(self) -> None:
        first = FakeClip(
            name="First.jpg",
            media_id="media-1",
            unique_id="item-1",
            rating="2",
            comments="",
        )
        second = FakeClip(name="Second.jpg", media_id="media-2", unique_id="item-2")
        resolve, manager, pool = graph(clips=[first], page="media")
        connector = ResolveConnector(resolve)
        _, first_target = connector.get_host_selection()
        manager.project = None
        pool.selected = [second]
        connector.get_host_selection()

        change = connector.set_target_rating_and_comments(
            first_target,
            5,
            "---\nResolveVote votes\ngh: 5",
        )

        self.assertEqual(first.GetMetadata("Rating"), "5")
        self.assertEqual(
            first.GetMetadata("Comments"),
            "---\nResolveVote votes\ngh: 5",
        )
        self.assertIn("Media full-screen", change.warnings[0])


class WriteTests(unittest.TestCase):
    def test_sets_every_supported_rating_and_reads_it_back(self) -> None:
        clip = FakeClip(rating="1")
        resolve, manager, _ = graph(clips=[clip])
        connector = ResolveConnector(resolve)

        for rating in range(1, 6):
            with self.subTest(rating=rating):
                previous = ResolveConnector.normalize_rating(clip.GetMetadata("Rating"))
                change = connector.set_rating(rating)
                self.assertEqual(clip.set_calls[-1], ("Rating", str(rating)))
                self.assertEqual(change.previous_rating, previous)
                self.assertEqual(change.rating, rating)
                self.assertEqual(change.clip.rating, rating)

        self.assertEqual(manager.save_calls, 0)

    def test_clear_writes_empty_string_and_normalizes_to_none(self) -> None:
        clip = FakeClip(rating="4")
        resolve, manager, _ = graph(clips=[clip])

        change = ResolveConnector(resolve).set_rating(None)

        self.assertEqual(clip.set_calls, [("Rating", "")])
        self.assertIsNone(change.rating)
        self.assertIsNone(change.clip.rating)
        self.assertEqual(clip.GetMetadata(), {"Rating": ""})
        self.assertEqual(manager.save_calls, 0)

    def test_clear_accepts_zero_readback_semantically(self) -> None:
        clip = FakeClip(rating="2", write_transform=lambda value: "0")
        resolve, _, _ = graph(clips=[clip])

        change = ResolveConnector(resolve).set_rating(None)

        self.assertEqual(clip.set_calls, [("Rating", "")])
        self.assertIsNone(change.rating)

    def test_invalid_library_ratings_never_write(self) -> None:
        for rating in (0, 6, -1, True, False, 3.5, "4"):
            clip = FakeClip()
            resolve, _, _ = graph(clips=[clip])
            with self.subTest(rating=rating), self.assertRaises(InvalidRatingError):
                ResolveConnector(resolve).set_rating(rating)  # type: ignore[arg-type]
            self.assertEqual(clip.set_calls, [])

    def test_expected_media_id_match_succeeds(self) -> None:
        clip = FakeClip(media_id="expected")
        resolve, _, _ = graph(clips=[clip])
        change = ResolveConnector(resolve).set_rating(5, expected_media_id="expected")
        self.assertEqual(change.rating, 5)

    def test_expected_media_id_mismatch_never_writes(self) -> None:
        clip = FakeClip(media_id="actual")
        resolve, _, _ = graph(clips=[clip])

        with self.assertRaises(SelectionChangedError):
            ResolveConnector(resolve).set_rating(5, expected_media_id="expected")

        self.assertEqual(clip.set_calls, [])

    def test_false_set_result_is_rejected(self) -> None:
        clip = FakeClip(set_result=False)
        resolve, _, _ = graph(clips=[clip])
        with self.assertRaises(RatingWriteError):
            ResolveConnector(resolve).set_rating(4)

    def test_unapplied_write_fails_verification(self) -> None:
        clip = FakeClip(rating="2", apply_write=False)
        resolve, _, _ = graph(clips=[clip])
        with self.assertRaises(RatingVerificationError) as context:
            ResolveConnector(resolve).set_rating(4)
        self.assertEqual(context.exception.expected, 4)
        self.assertEqual(context.exception.actual, 2)

    def test_non_media_write_returns_warning(self) -> None:
        clip = FakeClip()
        resolve, _, _ = graph(clips=[clip], page="color")
        change = ResolveConnector(resolve).set_rating(3)
        self.assertEqual(len(change.warnings), 1)
        self.assertIn("'color' page", change.warnings[0])


if __name__ == "__main__":
    unittest.main()
