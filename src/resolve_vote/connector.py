"""High-level, selection-driven access to Resolve clip ratings."""

from __future__ import annotations

import re
from types import ModuleType
from typing import Any, Iterable
import warnings

from .errors import (
    ForeignTargetError,
    InvalidRatingError,
    MultipleSelectionError,
    NoProjectError,
    NoSelectionError,
    RatingValueError,
    RatingVerificationError,
    RatingWriteError,
    ResolveUnavailableError,
    SelectionChangedError,
    StaleSelectionWarning,
    TargetProjectChangedError,
    TargetCommentsConflictError,
    TargetRatingConflictError,
    TargetUnavailableError,
    UnsupportedProductError,
    UnsupportedVersionError,
    VoteMetadataVerificationError,
    VoteMetadataWriteError,
)
from .loader import load_resolve_script_module
from .models import RatingChange, RatingTarget, ResolveInfo, ResolveStatus, SelectedClip


RATING_METADATA_KEY = "Rating"
COMMENTS_METADATA_KEY = "Comments"
MINIMUM_RESOLVE_MAJOR = 21
MEDIA_FULLSCREEN_FALLBACK_WARNING = (
    "Resolve temporarily hid the current project in Media full-screen; "
    "selection is being read from the retained Media Pool."
)


class ResolveConnector:
    """Connect to Resolve and operate on its single selected Media Pool clip."""

    def __init__(self, resolve: Any) -> None:
        if resolve is None:
            raise ResolveUnavailableError()
        self._resolve = resolve
        self._target_owner = object()
        self._host_project: Any | None = None
        self._host_project_fallback_active = False
        self._validate_host()

    @classmethod
    def connect(cls, script_module: ModuleType | Any | None = None) -> "ResolveConnector":
        """Connect to the running Resolve instance through Blackmagic's bridge."""

        module = script_module if script_module is not None else load_resolve_script_module()
        try:
            resolve = module.scriptapp("Resolve")
        except Exception as exc:
            raise ResolveUnavailableError() from exc
        return cls(resolve)

    def get_status(self) -> ResolveStatus:
        info = self._resolve_info()
        item = self._get_single_selected_item()
        return ResolveStatus(
            resolve=info,
            clip=self._clip_from_item(item),
            warnings=self._page_warnings(info.page),
        )

    def get_selected_clip(self) -> SelectedClip:
        self._issue_page_warning(self._resolve_info().page)
        return self._clip_from_item(self._get_single_selected_item())

    def get_rating(self) -> int | None:
        return self.get_selected_clip().rating

    def get_host_selection(self) -> tuple[ResolveStatus, RatingTarget]:
        """Capture one host-poll snapshot, tolerating Media full-screen blackout.

        Resolve 21 may temporarily return no current project while its Media
        Cinema Viewer is active. The previously verified project proxy remains
        usable there and continues to expose arrow-key selection changes.
        """

        info = self._resolve_info()
        fallback = False
        try:
            project = self._get_current_project()
        except NoProjectError:
            if info.page != "media" or self._host_project is None:
                self._host_project_fallback_active = False
                raise
            project = self._host_project
            fallback = True
        else:
            self._host_project = project
            self._host_project_fallback_active = False

        item = self._get_single_selected_item(project)
        clip = self._clip_from_item(item)
        target = self._target_from_item(project, item, clip)
        self._host_project_fallback_active = fallback
        warnings = list(self._page_warnings(info.page))
        if fallback:
            warnings.append(MEDIA_FULLSCREEN_FALLBACK_WARNING)
        return (
            ResolveStatus(resolve=info, clip=clip, warnings=tuple(warnings)),
            target,
        )

    def set_rating(
        self,
        rating: int | None,
        expected_media_id: str | None = None,
    ) -> RatingChange:
        """Set 1-5, or clear with None, on the selected Media Pool item."""

        self._validate_rating_input(rating)
        info = self._resolve_info()
        item = self._get_single_selected_item()
        before = self._clip_from_item(item)

        if expected_media_id is not None and before.media_id != expected_media_id:
            raise SelectionChangedError(expected_media_id, before.media_id)

        raw_rating = "" if rating is None else str(rating)
        if item.SetMetadata(RATING_METADATA_KEY, raw_rating) is not True:
            raise RatingWriteError()

        actual = self._rating_from_item(item)
        if actual != rating:
            raise RatingVerificationError(rating, actual)

        after = SelectedClip(
            media_id=before.media_id,
            name=before.name,
            rating=actual,
        )
        return RatingChange(
            clip=after,
            previous_rating=before.rating,
            rating=actual,
            warnings=self._page_warnings(info.page),
        )

    def capture_selected_target(
        self,
        expected_media_id: str | None = None,
    ) -> RatingTarget:
        """Capture the selected Media Pool item for a conflict-safe later write."""

        self._issue_page_warning(self._resolve_info().page)
        project = self._get_current_project()
        self._host_project = project
        item = self._get_single_selected_item(project)
        clip = self._clip_from_item(item)
        if expected_media_id is not None and clip.media_id != expected_media_id:
            raise SelectionChangedError(expected_media_id, clip.media_id)

        return self._target_from_item(project, item, clip)

    def _target_from_item(
        self,
        project: Any,
        item: Any,
        clip: SelectedClip,
    ) -> RatingTarget:
        try:
            project_id = str(project.GetUniqueId() or "")
            item_id = str(item.GetUniqueId() or "")
        except Exception as exc:
            raise ResolveUnavailableError() from exc
        if not project_id or not item_id:
            raise ResolveUnavailableError()
        try:
            original_comments = self._comments_from_item(item)
        except Exception as exc:
            raise ResolveUnavailableError() from exc

        return RatingTarget(
            clip=clip,
            project_id=project_id,
            item_id=item_id,
            original_comments=original_comments,
            _item=item,
            _owner=self._target_owner,
        )

    def set_target_rating(
        self,
        target: RatingTarget,
        rating: int | None,
    ) -> RatingChange:
        """Write a captured item without depending on the current selection.

        The target is rejected if its project, item identity, media identity, or
        original rating no longer matches the live Resolve state.
        """

        self._validate_rating_input(rating)
        if not isinstance(target, RatingTarget) or target._owner is not self._target_owner:
            raise ForeignTargetError()

        info = self._resolve_info()
        project, fallback = self._project_for_target_write(target, info.page)
        try:
            current_project_id = str(project.GetUniqueId() or "")
        except Exception as exc:
            raise ResolveUnavailableError() from exc
        if current_project_id != target.project_id:
            raise TargetProjectChangedError(target.project_id, current_project_id)

        item = self._resolve_target_item(project, target)
        try:
            current_rating = self._rating_from_item(item)
        except RatingValueError:
            raise
        except Exception:
            # A proxy can become stale after its identity getters succeeded. Retry
            # once with a fresh item found through the Media Pool folder graph.
            item = self._find_target_item(
                project,
                target,
                prefer_distinct_from=item,
            )
            try:
                current_rating = self._rating_from_item(item)
            except RatingValueError:
                raise
            except Exception as exc:
                raise TargetUnavailableError(target.item_id) from exc

        if current_rating != target.original_rating:
            raise TargetRatingConflictError(target.original_rating, current_rating)

        raw_rating = "" if rating is None else str(rating)
        item = self._write_target_with_recovery(project, target, item, raw_rating, rating)
        item, actual = self._verify_target_rating(project, target, item, rating)

        after = SelectedClip(
            media_id=target.media_id,
            name=target.clip.name,
            rating=actual,
        )
        return RatingChange(
            clip=after,
            previous_rating=target.original_rating,
            rating=actual,
            warnings=self._target_write_warnings(info.page, fallback),
        )

    def set_target_rating_and_comments(
        self,
        target: RatingTarget,
        rating: int | None,
        comments: str,
    ) -> RatingChange:
        """Conflict-safely write a captured rating and Comments value together."""

        self._validate_rating_input(rating)
        if not isinstance(comments, str):
            raise TypeError("comments must be a string")
        if not isinstance(target, RatingTarget) or target._owner is not self._target_owner:
            raise ForeignTargetError()

        info = self._resolve_info()
        project, fallback = self._project_for_target_write(target, info.page)
        try:
            current_project_id = str(project.GetUniqueId() or "")
        except Exception as exc:
            raise ResolveUnavailableError() from exc
        if current_project_id != target.project_id:
            raise TargetProjectChangedError(target.project_id, current_project_id)

        item = self._resolve_target_item(project, target)
        try:
            current_rating = self._rating_from_item(item)
            current_comments = self._comments_from_item(item)
        except RatingValueError:
            raise
        except Exception:
            item = self._find_target_item(project, target, prefer_distinct_from=item)
            try:
                current_rating = self._rating_from_item(item)
                current_comments = self._comments_from_item(item)
            except RatingValueError:
                raise
            except Exception as exc:
                raise TargetUnavailableError(target.item_id) from exc

        if current_rating != target.original_rating:
            raise TargetRatingConflictError(target.original_rating, current_rating)
        if current_comments != target.original_comments:
            raise TargetCommentsConflictError()

        raw_rating = "" if rating is None else str(rating)
        payload = {
            RATING_METADATA_KEY: raw_rating,
            COMMENTS_METADATA_KEY: comments,
        }
        try:
            accepted = item.SetMetadata(payload)
        except Exception as exc:
            raise VoteMetadataWriteError() from exc
        if accepted is not True:
            raise VoteMetadataWriteError()

        first_error: Exception | None = None
        try:
            actual_rating = self._rating_from_item(item)
            actual_comments = self._comments_from_item(item)
        except Exception as exc:
            first_error = exc
        else:
            if actual_rating == rating and actual_comments == comments:
                return RatingChange(
                    clip=SelectedClip(target.media_id, target.clip.name, actual_rating),
                    previous_rating=target.original_rating,
                    rating=actual_rating,
                    warnings=self._target_write_warnings(info.page, fallback),
                )

        try:
            fresh_item = self._find_target_item(
                project,
                target,
                prefer_distinct_from=item,
            )
            actual_rating = self._rating_from_item(fresh_item)
            actual_comments = self._comments_from_item(fresh_item)
        except Exception as exc:
            raise VoteMetadataVerificationError() from (first_error or exc)
        if actual_rating != rating or actual_comments != comments:
            raise VoteMetadataVerificationError()

        return RatingChange(
            clip=SelectedClip(target.media_id, target.clip.name, actual_rating),
            previous_rating=target.original_rating,
            rating=actual_rating,
            warnings=self._target_write_warnings(info.page, fallback),
        )

    def _project_for_target_write(
        self,
        target: RatingTarget,
        page: str | None,
    ) -> tuple[Any, bool]:
        try:
            return self._get_current_project(), False
        except NoProjectError as exc:
            if (
                page == "media"
                and self._host_project_fallback_active
                and self._host_project is not None
            ):
                return self._host_project, True
            raise TargetProjectChangedError(target.project_id, "") from exc

    @staticmethod
    def _target_write_warnings(page: str | None, fallback: bool) -> tuple[str, ...]:
        warnings = list(ResolveConnector._page_warnings(page))
        if fallback:
            warnings.append(MEDIA_FULLSCREEN_FALLBACK_WARNING)
        return tuple(warnings)

    def _validate_host(self) -> None:
        try:
            product = str(self._resolve.GetProductName() or "")
            version = str(self._resolve.GetVersionString() or "")
        except Exception as exc:
            raise ResolveUnavailableError() from exc

        if "studio" not in product.casefold():
            raise UnsupportedProductError(product)

        major = self._version_major(version)
        if major < MINIMUM_RESOLVE_MAJOR:
            raise UnsupportedVersionError(version)

    def _resolve_info(self) -> ResolveInfo:
        try:
            return ResolveInfo(
                product=str(self._resolve.GetProductName() or ""),
                version=str(self._resolve.GetVersionString() or ""),
                page=self._resolve.GetCurrentPage(),
            )
        except Exception as exc:
            raise ResolveUnavailableError() from exc

    def _get_current_project(self) -> Any:
        try:
            project_manager = self._resolve.GetProjectManager()
            project = project_manager.GetCurrentProject() if project_manager else None
        except Exception as exc:
            raise ResolveUnavailableError() from exc
        if project is None:
            raise NoProjectError()
        return project

    def _get_single_selected_item(self, project: Any | None = None) -> Any:
        if project is None:
            project = self._get_current_project()

        try:
            media_pool = project.GetMediaPool()
            selected = media_pool.GetSelectedClips() if media_pool else None
        except Exception as exc:
            raise ResolveUnavailableError() from exc
        items = list(self._selection_values(selected))
        if not items:
            raise NoSelectionError()
        if len(items) != 1:
            raise MultipleSelectionError(len(items))
        return items[0]

    def _resolve_target_item(self, project: Any, target: RatingTarget) -> Any:
        item = target._item
        try:
            if (
                str(item.GetUniqueId() or "") == target.item_id
                and str(item.GetMediaId() or "") == target.media_id
            ):
                return item
        except Exception:
            pass
        return self._find_target_item(project, target)

    def _write_target_with_recovery(
        self,
        project: Any,
        target: RatingTarget,
        item: Any,
        raw_rating: str,
        rating: int | None,
    ) -> Any:
        write_exception: Exception | None = None
        try:
            accepted = item.SetMetadata(RATING_METADATA_KEY, raw_rating)
        except Exception as exc:
            accepted = False
            write_exception = exc
        if accepted is True:
            return item

        # A False result can be a genuinely rejected write or a stale proxy. A
        # retry is safe only through a distinct, freshly discovered proxy whose
        # authoritative value proves that the first call did not mutate the
        # rating and that no manual edit has raced the operation.
        try:
            fresh_item = self._find_target_item(
                project,
                target,
                prefer_distinct_from=item,
                require_distinct=True,
            )
        except TargetUnavailableError:
            if write_exception is not None:
                raise RatingWriteError() from write_exception
            raise RatingWriteError()

        try:
            fresh_rating = self._rating_from_item(fresh_item)
        except RatingValueError:
            raise
        except Exception as exc:
            raise RatingWriteError() from exc

        if fresh_rating == rating:
            # The failed call may already have applied the requested value. It
            # did not return literal True, so do not claim success or write twice.
            if write_exception is not None:
                raise RatingWriteError() from write_exception
            raise RatingWriteError()
        if fresh_rating != target.original_rating:
            raise TargetRatingConflictError(target.original_rating, fresh_rating)

        try:
            fresh_accepted = fresh_item.SetMetadata(RATING_METADATA_KEY, raw_rating)
        except Exception as exc:
            raise RatingWriteError() from exc
        if fresh_accepted is not True:
            raise RatingWriteError()
        return fresh_item

    def _verify_target_rating(
        self,
        project: Any,
        target: RatingTarget,
        item: Any,
        expected: int | None,
    ) -> tuple[Any, int | None]:
        first_actual: int | None = None
        first_error: Exception | None = None
        try:
            first_actual = self._rating_from_item(item)
        except Exception as exc:
            first_error = exc
        else:
            if first_actual == expected:
                return item, first_actual

        # SetMetadata returned True, so verification through a fresh proxy must
        # never issue another write. This also handles stale cached read-back.
        try:
            fresh_item = self._find_target_item(
                project,
                target,
                prefer_distinct_from=item,
            )
        except TargetUnavailableError:
            if isinstance(first_error, RatingValueError):
                raise first_error
            raise RatingVerificationError(expected, first_actual) from first_error

        try:
            fresh_actual = self._rating_from_item(fresh_item)
        except RatingValueError:
            raise
        except Exception as exc:
            raise RatingVerificationError(expected, None) from exc
        if fresh_actual != expected:
            raise RatingVerificationError(expected, fresh_actual)
        return fresh_item, fresh_actual

    def _find_target_item(
        self,
        project: Any,
        target: RatingTarget,
        *,
        prefer_distinct_from: Any | None = None,
        require_distinct: bool = False,
    ) -> Any:
        try:
            media_pool = project.GetMediaPool()
            root = media_pool.GetRootFolder() if media_pool else None
        except Exception as exc:
            raise TargetUnavailableError(target.item_id) from exc
        if root is None:
            raise TargetUnavailableError(target.item_id)

        distinct_matches: list[Any] = []
        same_proxy_matches: list[Any] = []
        seen_items: set[int] = set()
        folders = [root]
        seen_folders: set[tuple[str, object]] = set()
        while folders:
            folder = folders.pop()
            try:
                folder_id = str(folder.GetUniqueId() or "")
            except Exception:
                folder_id = ""
            marker: tuple[str, object] = (
                ("unique_id", folder_id) if folder_id else ("object_id", id(folder))
            )
            if marker in seen_folders:
                continue
            seen_folders.add(marker)

            try:
                clips = self._selection_values(folder.GetClipList())
                subfolders = self._selection_values(folder.GetSubFolderList())
            except Exception as exc:
                raise TargetUnavailableError(target.item_id) from exc

            for candidate in clips:
                try:
                    if str(candidate.GetUniqueId() or "") != target.item_id:
                        continue
                    if str(candidate.GetMediaId() or "") == target.media_id:
                        candidate_marker = id(candidate)
                        if candidate_marker in seen_items:
                            continue
                        seen_items.add(candidate_marker)
                        if candidate is prefer_distinct_from:
                            same_proxy_matches.append(candidate)
                        else:
                            distinct_matches.append(candidate)
                except Exception:
                    continue
            folders.extend(subfolders)

        if len(distinct_matches) == 1:
            return distinct_matches[0]
        if len(distinct_matches) > 1:
            raise TargetUnavailableError(target.item_id)
        if not require_distinct and len(same_proxy_matches) == 1:
            return same_proxy_matches[0]
        raise TargetUnavailableError(target.item_id)

    @staticmethod
    def _selection_values(selected: Any) -> Iterable[Any]:
        if selected is None or selected is False:
            return ()
        if isinstance(selected, dict):
            return selected.values()
        return selected

    def _clip_from_item(self, item: Any) -> SelectedClip:
        return SelectedClip(
            media_id=str(item.GetMediaId() or ""),
            name=str(item.GetName() or ""),
            rating=self._rating_from_item(item),
        )

    def _rating_from_item(self, item: Any) -> int | None:
        return self.normalize_rating(item.GetMetadata(RATING_METADATA_KEY))

    @staticmethod
    def _comments_from_item(item: Any) -> str:
        value = item.GetMetadata(COMMENTS_METADATA_KEY)
        if value is None:
            return ""
        return str(value)

    @staticmethod
    def normalize_rating(raw_value: object) -> int | None:
        if raw_value is None:
            return None

        value = str(raw_value).strip()
        if value in {"", "0"}:
            return None
        if value in {"1", "2", "3", "4", "5"}:
            return int(value)
        raise RatingValueError(raw_value)

    @staticmethod
    def _validate_rating_input(rating: int | None) -> None:
        if rating is None:
            return
        if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
            raise InvalidRatingError(rating)

    @staticmethod
    def _version_major(version: str) -> int:
        match = re.match(r"\s*(\d+)", version)
        if match is None:
            raise UnsupportedVersionError(version)
        return int(match.group(1))

    @staticmethod
    def _page_warnings(page: str | None) -> tuple[str, ...]:
        if page == "media":
            return ()
        page_label = page if page is not None else "unknown"
        return (
            f"Resolve is on the {page_label!r} page; the Media Pool selection may be stale or not visible.",
        )

    @classmethod
    def _issue_page_warning(cls, page: str | None) -> None:
        for message in cls._page_warnings(page):
            warnings.warn(message, StaleSelectionWarning, stacklevel=3)
