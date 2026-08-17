"""Immutable values returned by the connector."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SelectedClip:
    media_id: str
    name: str
    rating: int | None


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

