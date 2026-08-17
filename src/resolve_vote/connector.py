"""High-level, selection-driven access to Resolve clip ratings."""

from __future__ import annotations

import re
from types import ModuleType
from typing import Any, Iterable
import warnings

from .errors import (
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
    UnsupportedProductError,
    UnsupportedVersionError,
)
from .loader import load_resolve_script_module
from .models import RatingChange, ResolveInfo, ResolveStatus, SelectedClip


RATING_METADATA_KEY = "Rating"
MINIMUM_RESOLVE_MAJOR = 21


class ResolveConnector:
    """Connect to Resolve and operate on its single selected Media Pool clip."""

    def __init__(self, resolve: Any) -> None:
        if resolve is None:
            raise ResolveUnavailableError()
        self._resolve = resolve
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

    def _get_single_selected_item(self) -> Any:
        try:
            project_manager = self._resolve.GetProjectManager()
            project = project_manager.GetCurrentProject() if project_manager else None
        except Exception as exc:
            raise ResolveUnavailableError() from exc
        if project is None:
            raise NoProjectError()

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
