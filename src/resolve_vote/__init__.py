"""Public API for the ResolveVote connector."""

from .connector import ResolveConnector
from .errors import (
    ConnectorError,
    InvalidRatingError,
    MultipleSelectionError,
    NoProjectError,
    NoSelectionError,
    RatingValueError,
    RatingVerificationError,
    RatingWriteError,
    ResolveModuleError,
    ResolveUnavailableError,
    SelectionChangedError,
    StaleSelectionWarning,
    UnsupportedPlatformError,
    UnsupportedProductError,
    UnsupportedVersionError,
)
from .models import RatingChange, ResolveInfo, ResolveStatus, SelectedClip

__all__ = [
    "ConnectorError",
    "InvalidRatingError",
    "MultipleSelectionError",
    "NoProjectError",
    "NoSelectionError",
    "RatingChange",
    "RatingValueError",
    "RatingVerificationError",
    "RatingWriteError",
    "ResolveConnector",
    "ResolveInfo",
    "ResolveModuleError",
    "ResolveStatus",
    "ResolveUnavailableError",
    "SelectedClip",
    "SelectionChangedError",
    "StaleSelectionWarning",
    "UnsupportedPlatformError",
    "UnsupportedProductError",
    "UnsupportedVersionError",
]
