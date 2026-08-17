"""Immutable values returned by the connector."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class SelectedClip:
    media_id: str
    name: str
    rating: int | None


@dataclass(frozen=True, slots=True)
class RatingTarget:
    """An opaque snapshot and SDK handle for a clip captured for a later write.

    Instances are connector-owned.  Callers may inspect the immutable identity
    snapshot, but only the connector that captured a target may use it.
    """

    clip: SelectedClip
    project_id: str
    item_id: str
    original_comments: str
    _item: Any = field(repr=False, compare=False)
    _owner: object = field(repr=False, compare=False)

    @property
    def media_id(self) -> str:
        return self.clip.media_id

    @property
    def original_rating(self) -> int | None:
        return self.clip.rating


@dataclass(frozen=True, slots=True)
class ResolveInfo:
    product: str
    version: str
    page: str | None


@dataclass(frozen=True, slots=True)
class ResolveStatus:
    resolve: ResolveInfo
    clip: SelectedClip
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RatingChange:
    clip: SelectedClip
    previous_rating: int | None
    rating: int | None
    warnings: tuple[str, ...] = ()
