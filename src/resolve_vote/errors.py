"""Typed failures shared by the library and CLI."""

from __future__ import annotations


class ConnectorError(Exception):
    """Base class for an expected connector failure."""

    code = "connector_error"
    exit_code = 5


class StaleSelectionWarning(UserWarning):
    """The selected Media Pool clip might not be the clip visible to the user."""


class ResolveModuleError(ConnectorError):
    code = "resolve_module_unavailable"
    exit_code = 3


class UnsupportedPlatformError(ConnectorError):
    code = "unsupported_platform"
    exit_code = 3

    def __init__(self, platform: str) -> None:
        self.platform = platform
        super().__init__(f"ResolveVote v1 supports macOS only; current platform is {platform!r}.")


class ResolveUnavailableError(ConnectorError):
    code = "resolve_unavailable"
    exit_code = 3

    def __init__(self) -> None:
        super().__init__(
            "Could not connect to DaVinci Resolve. Ensure Resolve Studio is running, "
            "External Scripting Using is set to Local, and this process is not sandboxed."
        )


class UnsupportedProductError(ConnectorError):
    code = "unsupported_product"
    exit_code = 3

    def __init__(self, product: str) -> None:
        self.product = product
        super().__init__(
            f"DaVinci Resolve Studio is required; connected product was {product!r}."
        )


class UnsupportedVersionError(ConnectorError):
    code = "unsupported_version"
    exit_code = 3

    def __init__(self, version: str) -> None:
        self.version = version
        super().__init__(
            f"DaVinci Resolve Studio 21 or newer is required; connected version was {version!r}."
        )


class NoProjectError(ConnectorError):
    code = "no_project"
    exit_code = 4

    def __init__(self) -> None:
        super().__init__("No Resolve project is currently open.")


class NoSelectionError(ConnectorError):
    code = "no_selection"
    exit_code = 4

    def __init__(self) -> None:
        super().__init__("Select exactly one clip in the Media Pool; none are selected.")


class MultipleSelectionError(ConnectorError):
    code = "multiple_selection"
    exit_code = 4

    def __init__(self, count: int) -> None:
        self.count = count
        super().__init__(
            f"Select exactly one clip in the Media Pool; {count} clips are selected."
        )


class SelectionChangedError(ConnectorError):
    code = "selection_changed"
    exit_code = 4

    def __init__(self, expected_media_id: str, actual_media_id: str) -> None:
        self.expected_media_id = expected_media_id
        self.actual_media_id = actual_media_id
        super().__init__(
            "The selected clip changed before the rating write "
            f"(expected {expected_media_id!r}, got {actual_media_id!r})."
        )


class TargetConflictError(ConnectorError):
    """Base class for a captured target that is no longer safe to write."""

    code = "target_conflict"
    exit_code = 4


class ForeignTargetError(TargetConflictError):
    code = "foreign_target"

    def __init__(self) -> None:
        super().__init__(
            "This rating target was captured by a different Resolve connector."
        )


class TargetProjectChangedError(TargetConflictError):
    code = "target_project_changed"

    def __init__(self, expected_project_id: str, actual_project_id: str) -> None:
        self.expected_project_id = expected_project_id
        self.actual_project_id = actual_project_id
        super().__init__(
            "The open Resolve project changed after the rating target was captured "
            f"(expected {expected_project_id!r}, got {actual_project_id!r})."
        )


class TargetUnavailableError(TargetConflictError):
    code = "target_unavailable"

    def __init__(self, item_id: str) -> None:
        self.item_id = item_id
        super().__init__(
            f"The captured Media Pool item {item_id!r} is no longer available."
        )


class TargetRatingConflictError(TargetConflictError):
    code = "target_rating_changed"

    def __init__(self, expected: int | None, actual: int | None) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            "The captured clip's rating changed before the aggregate could be written "
            f"(expected {expected!r}, got {actual!r})."
        )


class TargetCommentsConflictError(TargetConflictError):
    code = "target_comments_changed"

    def __init__(self) -> None:
        super().__init__(
            "The captured clip's Comments metadata changed while voting; "
            "ResolveVote did not overwrite it."
        )


class VoteMetadataWriteError(ConnectorError):
    code = "vote_metadata_write_rejected"
    exit_code = 5

    def __init__(self) -> None:
        super().__init__("Resolve rejected the combined Rating and Comments metadata write.")


class VoteMetadataVerificationError(ConnectorError):
    code = "vote_metadata_verification_failed"
    exit_code = 5

    def __init__(self) -> None:
        super().__init__(
            "Resolve accepted the Rating and Comments write but read-back differed."
        )


class InvalidRatingError(ConnectorError, ValueError):
    code = "invalid_rating"
    exit_code = 2

    def __init__(self, rating: object) -> None:
        self.rating = rating
        super().__init__("Rating must be an integer from 1 to 5, or None to clear it.")


class RatingValueError(ConnectorError):
    code = "unexpected_rating_value"
    exit_code = 5

    def __init__(self, raw_value: object) -> None:
        self.raw_value = raw_value
        super().__init__(f"Resolve returned an unexpected Rating value: {raw_value!r}.")


class RatingWriteError(ConnectorError):
    code = "rating_write_rejected"
    exit_code = 5

    def __init__(self) -> None:
        super().__init__("Resolve rejected the Rating metadata write.")


class RatingVerificationError(ConnectorError):
    code = "rating_verification_failed"
    exit_code = 5

    def __init__(self, expected: int | None, actual: int | None) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"Resolve accepted the write but read-back differed (expected {expected!r}, got {actual!r})."
        )
