"""Transport-independent voting coordination for ResolveVote.

The coordinator deliberately knows nothing about BLE or the Resolve SDK.  Host
adapters expose the small asynchronous protocols below, which also makes the
time-based state machine deterministic in unit tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
import json
import math
import re
import secrets
import time
import unicodedata
from typing import Any, Protocol


MessageHandler = Callable[["IncomingMessage"], Awaitable[None]]
ReceiptHandler = Callable[["DeliveryReceipt"], Awaitable[None]]


class VotingTransport(Protocol):
    """Minimal local-messaging transport used by the coordinator."""

    async def start(self, handler: MessageHandler) -> None: ...

    def set_receipt_handler(self, handler: ReceiptHandler) -> None: ...

    async def stop(self) -> None: ...

    async def broadcast(self, content: str) -> None: ...

    async def send_private(self, peer_id: str, content: str) -> str | None: ...

    def has_reachable_peers(self) -> bool: ...


class ResolveVotingFacade(Protocol):
    """Async facade around Resolve's serialized, blocking SDK connection."""

    async def get_selection(self) -> "SelectionObservation": ...

    async def capture_selected_target(
        self, expected_media_id: str | None = None
    ) -> Any: ...

    async def set_target_rating(self, target: Any, rating: int) -> Any: ...

    async def set_target_rating_and_comments(
        self,
        target: Any,
        rating: int | None,
        comments: str,
    ) -> Any: ...


class EventSink(Protocol):
    """Receives structured diagnostics; implementations must not retain DM text."""

    def emit(self, event: "VotingEvent") -> None: ...


@dataclass(frozen=True, slots=True)
class IncomingMessage:
    """A verified-or-unverified message supplied by a transport adapter."""

    peer_id: str
    message_id: str
    content: str
    is_private: bool
    signed: bool = True
    nickname: str | None = None
    timestamp: float | None = None


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    """An authenticated delivery/read receipt from the messaging transport."""

    peer_id: str
    message_id: str
    receipt_type: str
    timestamp: float | None = None


@dataclass(frozen=True, slots=True)
class SelectionObservation:
    """A selected item identity, or a nonfatal state in which hosting waits."""

    media_id: str | None
    selection_id: str | None
    waiting_reason: str | None = None
    warnings: tuple[str, ...] = ()

    @classmethod
    def selected(
        cls,
        media_id: str,
        *,
        selection_id: str | None = None,
        warnings: tuple[str, ...] = (),
    ) -> "SelectionObservation":
        if not media_id:
            raise ValueError("media_id must not be empty")
        return cls(
            media_id=media_id,
            selection_id=selection_id or media_id,
            warnings=warnings,
        )

    @classmethod
    def waiting(
        cls, reason: str, *, warnings: tuple[str, ...] = ()
    ) -> "SelectionObservation":
        if not reason:
            raise ValueError("waiting reason must not be empty")
        return cls(None, None, waiting_reason=reason, warnings=warnings)

    @property
    def is_selected(self) -> bool:
        return self.media_id is not None

    @property
    def identity(self) -> tuple[str, str]:
        if self.is_selected:
            # The constructor helpers guarantee this fallback is nonempty.
            return ("selected", self.selection_id or self.media_id or "")
        return ("waiting", self.waiting_reason or "unknown")


@dataclass(frozen=True, slots=True)
class VotingEvent:
    """A structured event suitable for permission-restricted JSONL logging."""

    name: str
    timestamp: float
    fields: Mapping[str, object] = field(default_factory=dict)


class RoundPhase(str, Enum):
    OPEN = "open"
    CLOSING = "closing"


@dataclass(frozen=True, slots=True)
class RoundSnapshot:
    code: str
    selection_id: str
    phase: RoundPhase
    vote_count: int
    opened_at: float
    closing_deadline: float | None


class ResolveTargetConflict(Exception):
    """Adapter-level marker for a stale/deleted/edited captured target."""


@dataclass(slots=True)
class _Round:
    code: str
    selection_id: str
    target: Any
    display_name: str
    opened_at: float
    votes: dict[object, int] = field(default_factory=dict)
    voter_names: dict[object, str] = field(default_factory=dict)
    revisions: dict[str, int] = field(default_factory=dict)
    comments_base: str = ""
    vote_history_valid: bool = True
    restored_vote_count: int = 0
    votes_changed: bool = False
    phase: RoundPhase = RoundPhase.OPEN
    closing_deadline: float | None = None
    finalized: bool = False
    write_attempted: bool = False
    acknowledgements_queued: int = 0
    acknowledgements_delivered: int = 0
    acknowledgements_failed: int = 0
    acknowledgements_expired: int = 0


@dataclass(frozen=True, slots=True)
class _PendingAcknowledgement:
    peer_id: str
    source_message_id: str
    round: _Round
    sent_at: float


@dataclass(frozen=True, slots=True)
class _Participant:
    """A peer that privately opted in to voting notifications."""

    nickname: str | None = None
    client_protocol: int | None = None


@dataclass(frozen=True, slots=True)
class VoteStatistics:
    """Descriptive statistics for the ordinal 1–5 ballots in one round."""

    rating_counts: tuple[int, int, int, int, int]
    mean: float | None
    median: float | None
    modes: tuple[int, ...]
    rounded_mean: int | None
    outlier_counts: tuple[int, int, int, int, int]
    outliers_evaluated: bool
    lower_outlier_fence: float | None
    upper_outlier_fence: float | None


@dataclass(frozen=True, slots=True)
class VoteHistory:
    comments_base: str
    votes: tuple[tuple[str, int], ...]


class _NullEventSink:
    def emit(self, event: VotingEvent) -> None:
        del event


_COMMAND_RE = re.compile(r"rv ([A-Z2-9]{4}) ([1-5])\Z")
_COMMAND_LIKE_RE = re.compile(r"\s*rv(?:\s|\Z)", re.IGNORECASE)
_RATING_RE = re.compile(r"\s*([1-5])\s*\Z")
_NUMBER_LIKE_RE = re.compile(r"\s*\d+\s*\Z")
_CLIENT_HELLO_RE = re.compile(r"rv-client ([1])\Z")
_CLIENT_HELLO_LIKE_RE = re.compile(r"\s*rv-client(?:\s|\Z)", re.IGNORECASE)
_STRUCTURED_EVENT_PREFIX = "rv-event 1 "
_HOST_DISCOVERY_TAG = "[rv-host:1]"
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_NONFATAL_TARGET_CODES = frozenset(
    {
        "foreign_target",
        "project_changed",
        "rating_conflict",
        "target_conflict",
        "target_comments_changed",
        "target_deleted",
        "target_identity_mismatch",
        "target_item_changed",
        "target_item_unavailable",
        "target_media_id_changed",
        "target_not_found",
        "target_project_changed",
        "target_rating_changed",
        "target_unavailable",
    }
)
_TRANSIENT_SELECTION_CODES = frozenset(
    {"multiple_selection", "no_project", "no_selection", "selection_changed"}
)
_NONFATAL_DELIVERY_CODES = frozenset(
    {"bitchat_delivery_failed", "delivery_failed", "peer_unavailable"}
)
_ACK_RECEIPT_RETENTION_SECONDS = 300.0
_MAX_TRACKED_MESSAGES = 10_000
_MAX_PENDING_ACKNOWLEDGEMENTS = 10_000
_MAX_KNOWN_PARTICIPANTS = 10_000
_CLIP_LABEL_MAX_CHARACTERS = 48
_VOTE_HISTORY_MARKER = "---\nResolveVote votes\n"
# The package delays its signed identity announce by 0.4 seconds after a phone
# subscribes to the Mac peripheral.  Sending our signed public message before
# that announce can make the phone discard it as coming from an unknown key.
# Keep these payloads short as well: the package writes peripheral broadcasts
# as a single CoreBluetooth notification, whose practical payload budget can
# be smaller than the package protocol's 512-byte packet ceiling.
_FIRST_DISCOVERY_ANNOUNCEMENT_SECONDS = 1.0
_REPEATED_DISCOVERY_ANNOUNCEMENT_SECONDS = 15.0


def round_mean_half_up(votes: list[int] | tuple[int, ...]) -> int:
    """Return an exact arithmetic mean rounded to the nearest integer, halves up."""

    if not votes:
        raise ValueError("at least one vote is required")
    if any(
        not isinstance(vote, int)
        or isinstance(vote, bool)
        or vote < 1
        or vote > 5
        for vote in votes
    ):
        raise ValueError("votes must be integers from 1 to 5")
    count = len(votes)
    # floor(sum/count + 1/2), expressed entirely as integer arithmetic.
    return (2 * sum(votes) + count) // (2 * count)


def summarize_votes(votes: list[int] | tuple[int, ...]) -> VoteStatistics:
    """Describe votes without changing which ballots feed the final mean.

    Outliers use Tukey's 1.5×IQR fences and are merely flagged. With fewer
    than four ballots the outlier check is intentionally not evaluated.
    """

    values = tuple(votes)
    if any(
        not isinstance(vote, int)
        or isinstance(vote, bool)
        or vote < 1
        or vote > 5
        for vote in values
    ):
        raise ValueError("votes must be integers from 1 to 5")
    counts = tuple(values.count(rating) for rating in range(1, 6))
    if not values:
        return VoteStatistics(
            rating_counts=counts,  # type: ignore[arg-type]
            mean=None,
            median=None,
            modes=(),
            rounded_mean=None,
            outlier_counts=(0, 0, 0, 0, 0),
            outliers_evaluated=False,
            lower_outlier_fence=None,
            upper_outlier_fence=None,
        )

    ordered = tuple(sorted(values))
    mean = sum(ordered) / len(ordered)
    median = _median(ordered)
    maximum_count = max(counts)
    modes = (
        tuple(index + 1 for index, count in enumerate(counts) if count == maximum_count)
        if maximum_count > 1
        else ()
    )

    outlier_counts = (0, 0, 0, 0, 0)
    lower_fence: float | None = None
    upper_fence: float | None = None
    evaluated = len(ordered) >= 4
    if evaluated:
        midpoint = len(ordered) // 2
        lower_half = ordered[:midpoint]
        upper_half = ordered[(len(ordered) + 1) // 2 :]
        q1 = _median(lower_half)
        q3 = _median(upper_half)
        iqr = q3 - q1
        lower_fence = q1 - 1.5 * iqr
        upper_fence = q3 + 1.5 * iqr
        flagged = tuple(
            vote for vote in ordered if vote < lower_fence or vote > upper_fence
        )
        outlier_counts = tuple(flagged.count(rating) for rating in range(1, 6))

    return VoteStatistics(
        rating_counts=counts,  # type: ignore[arg-type]
        mean=mean,
        median=median,
        modes=modes,
        rounded_mean=round_mean_half_up(ordered),
        outlier_counts=outlier_counts,  # type: ignore[arg-type]
        outliers_evaluated=evaluated,
        lower_outlier_fence=lower_fence,
        upper_outlier_fence=upper_fence,
    )


def _median(values: tuple[int, ...]) -> float:
    midpoint = len(values) // 2
    if len(values) % 2:
        return float(values[midpoint])
    return (values[midpoint - 1] + values[midpoint]) / 2


def _population_standard_deviation(values: tuple[int, ...]) -> float | None:
    if not values:
        return None
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / len(values)
    return math.sqrt(variance)


def parse_vote_history(comments: str) -> VoteHistory:
    """Parse the terminal human-readable ResolveVote section, if present."""

    if comments.startswith(_VOTE_HISTORY_MARKER):
        marker_index = 0
    else:
        needle = "\n" + _VOTE_HISTORY_MARKER
        found = comments.rfind(needle)
        if found < 0:
            return VoteHistory(comments, ())
        marker_index = found + 1

    base = comments[:marker_index]
    body = comments[marker_index + len(_VOTE_HISTORY_MARKER) :]
    votes: list[tuple[str, int]] = []
    for line in body.splitlines():
        if not line.strip():
            continue
        name, separator, raw_rating = line.rpartition(": ")
        normalized_name = normalize_voter_name(name)
        if not separator or normalized_name != name or raw_rating not in {
            "1",
            "2",
            "3",
            "4",
            "5",
        }:
            raise ValueError("Malformed ResolveVote vote history in Comments metadata")
        votes.append((normalized_name, int(raw_rating)))
    return VoteHistory(base, tuple(votes))


def strip_vote_history(comments: str) -> str:
    """Remove the terminal ResolveVote-managed section without parsing its rows."""

    if comments.startswith(_VOTE_HISTORY_MARKER):
        return ""
    found = comments.rfind("\n" + _VOTE_HISTORY_MARKER)
    if found < 0:
        return comments
    return comments[: found + 1]


def render_vote_history(
    comments_base: str,
    votes: Mapping[str, int] | Iterable[tuple[str, int]],
) -> str:
    """Append a deterministic human-readable vote section to preserved comments."""

    items = (
        sorted(votes.items(), key=lambda item: item[0].casefold())
        if isinstance(votes, Mapping)
        else list(votes)
    )
    lines = [
        f"{normalize_voter_name(name)}: {rating}"
        for name, rating in items
    ]
    if not lines:
        return comments_base
    separator = "" if not comments_base or comments_base.endswith("\n") else "\n"
    return f"{comments_base}{separator}{_VOTE_HISTORY_MARKER}" + "\n".join(lines)


def normalize_voter_name(raw_name: object) -> str:
    characters: list[str] = []
    for character in str(raw_name or "anonymous"):
        if character.isspace():
            characters.append(" ")
            continue
        if unicodedata.category(character).startswith("C"):
            continue
        characters.append("-" if character == ":" else character)
    return (" ".join("".join(characters).split())[:48] or "anonymous")


class VotingCoordinator:
    """Coordinate selection stability, private votes, and one final Resolve write."""

    def __init__(
        self,
        resolve: ResolveVotingFacade,
        transport: VotingTransport,
        *,
        event_sink: EventSink | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        selection_stable_seconds: float = 0.3,
        closing_grace_seconds: float = 0.0,
        minimum_votes: int = 1,
        performance_target_seconds: float = 15.0,
        discovery_announcements: int = 1,
        count_repeat_votes: bool = False,
        dry_run: bool = False,
        code_factory: Callable[[], str] | None = None,
        state_session: str | None = None,
        conflict_classifier: Callable[[BaseException], bool] | None = None,
        transient_selection_classifier: Callable[[BaseException], bool] | None = None,
        delivery_failure_classifier: Callable[[BaseException], bool] | None = None,
    ) -> None:
        if selection_stable_seconds < 0:
            raise ValueError("selection_stable_seconds must be nonnegative")
        if closing_grace_seconds < 0:
            raise ValueError("closing_grace_seconds must be nonnegative")
        if minimum_votes < 1:
            raise ValueError("minimum_votes must be at least one")
        if performance_target_seconds <= 0:
            raise ValueError("performance_target_seconds must be positive")
        if (
            not isinstance(discovery_announcements, int)
            or isinstance(discovery_announcements, bool)
            or discovery_announcements < 0
        ):
            raise ValueError("discovery_announcements must be a nonnegative integer")

        self._resolve = resolve
        self._transport = transport
        self._events = event_sink or _NullEventSink()
        self._clock = clock
        self._sleep = sleeper
        self.selection_stable_seconds = selection_stable_seconds
        self.closing_grace_seconds = closing_grace_seconds
        self.minimum_votes = minimum_votes
        self.performance_target_seconds = performance_target_seconds
        self.discovery_announcements = discovery_announcements
        self.count_repeat_votes = bool(count_repeat_votes)
        self.dry_run = dry_run
        self._code_factory = code_factory or self._random_code
        self._state_session = state_session or secrets.token_hex(8).upper()
        if not self._state_session:
            raise ValueError("state_session must not be empty")
        self._poll_state_version = 0
        self._is_conflict = conflict_classifier or self._default_conflict_classifier
        self._is_transient = (
            transient_selection_classifier or self._default_transient_classifier
        )
        self._is_delivery_failure = (
            delivery_failure_classifier or self._default_delivery_failure_classifier
        )

        self._lock = asyncio.Lock()
        self._candidate: SelectionObservation | None = None
        self._candidate_since = 0.0
        self._settled_identity: tuple[str, str] | None = None
        self._waiting_marker: tuple[str, str] | None = None
        self._last_warnings: tuple[str, ...] = ()
        self._active: _Round | None = None
        self._used_codes: set[str] = set()
        self._seen_messages: dict[tuple[str, str], str | None] = {}
        self._seen_ack_rounds: dict[tuple[str, str], _Round] = {}
        self._pending_acknowledgements: dict[str, _PendingAcknowledgement] = {}
        # A private message is the participant's opt-in. Keep only transient
        # peer identities so later rounds can be announced privately without
        # messaging every unrelated Bitchat user nearby.
        self._known_participants: dict[str, _Participant] = {}
        self._started = False
        self._transport_stopped = False
        self._shutdown_requested = False
        self._discovery_started_at: float | None = None
        self._discovery_announcements_sent = 0
        self._discovery_session = secrets.token_hex(2).upper()
        self._discovery_announcement_offsets = tuple(
            _FIRST_DISCOVERY_ANNOUNCEMENT_SECONDS
            if index == 0
            else index * _REPEATED_DISCOVERY_ANNOUNCEMENT_SECONDS
            for index in range(discovery_announcements)
        )

    @property
    def active_round(self) -> RoundSnapshot | None:
        current = self._active
        if current is None:
            return None
        return RoundSnapshot(
            code=current.code,
            selection_id=current.selection_id,
            phase=current.phase,
            vote_count=len(current.votes),
            opened_at=current.opened_at,
            closing_deadline=current.closing_deadline,
        )

    @property
    def shutdown_requested(self) -> bool:
        return self._shutdown_requested

    async def start(self) -> None:
        """Start the transport once and register the private-message handler."""

        if self._started:
            return
        self._transport.set_receipt_handler(self.handle_receipt)
        try:
            await self._transport.start(self.handle_message)
        except Exception as exc:
            self._emit("transport_failed", error=self._error_code(exc), operation="start")
            raise
        self._started = True
        self._emit(
            "host_started",
            dry_run=self.dry_run,
            count_repeat_votes=self.count_repeat_votes,
            minimum_votes=self.minimum_votes,
            performance_target_seconds=self.performance_target_seconds,
        )
        await self._announce_discovery_if_reachable(self._clock())

    async def run(self, *, poll_interval: float = 0.2) -> None:
        """Poll Resolve until shutdown is requested or a fatal failure is raised."""

        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        await self.start()
        try:
            while not self._shutdown_requested:
                await self.poll_once()
                await self._sleep(poll_interval)
        finally:
            # Explicit shutdown owns finalization and transport teardown.  In
            # particular, do not stop BLE underneath a graceful Resolve write.
            if not self._shutdown_requested and not self._transport_stopped:
                await self._stop_transport()

    async def poll_once(self, now: float | None = None) -> SelectionObservation:
        """Observe Resolve once and process any stability/grace transitions."""

        instant = self._time(now)
        await self._announce_discovery_if_reachable(instant)
        try:
            observation = await self._resolve.get_selection()
        except Exception as exc:
            if not self._is_transient(exc):
                self._emit(
                    "resolve_failed",
                    timestamp=instant,
                    operation="get_selection",
                    error=self._error_code(exc),
                )
                raise
            observation = SelectionObservation.waiting(self._error_code(exc))
        async with self._lock:
            self._observe(observation, instant)
            await self._reconcile(instant)
        return observation

    async def advance(self, now: float | None = None) -> None:
        """Advance grace deadlines without polling Resolve (useful for tests)."""

        instant = self._time(now)
        async with self._lock:
            await self._reconcile(instant)

    async def handle_message(self, message: IncomingMessage) -> None:
        """Accept a transport message, recording only exact signed private votes."""

        received_at = self._clock()
        async with self._lock:
            await self._handle_message_locked(message, received_at)

    async def handle_receipt(self, receipt: DeliveryReceipt) -> None:
        """Correlate an authenticated Bitchat receipt with an outbound ack."""

        received_at = self._clock()
        async with self._lock:
            self._expire_pending_acknowledgements(received_at)
            pending = self._pending_acknowledgements.get(receipt.message_id)
            if pending is None:
                self._emit(
                    "delivery_receipt_unmatched",
                    peer_id=receipt.peer_id,
                    outbound_message_id=receipt.message_id,
                    receipt_type=receipt.receipt_type,
                )
                return
            if pending.peer_id != receipt.peer_id:
                self._emit(
                    "delivery_receipt_rejected",
                    peer_id=receipt.peer_id,
                    outbound_message_id=receipt.message_id,
                    receipt_type=receipt.receipt_type,
                    reason="peer_mismatch",
                )
                return
            if receipt.receipt_type != "delivered":
                self._emit(
                    "delivery_receipt_ignored",
                    peer_id=receipt.peer_id,
                    outbound_message_id=receipt.message_id,
                    receipt_type=receipt.receipt_type,
                )
                return

            self._pending_acknowledgements.pop(receipt.message_id, None)
            pending.round.acknowledgements_delivered += 1
            self._emit(
                "acknowledgement_delivered",
                peer_id=receipt.peer_id,
                message_id=pending.source_message_id,
                outbound_message_id=receipt.message_id,
                round_code=pending.round.code,
                delivery_latency_seconds=max(0.0, received_at - pending.sent_at),
                after_round_close=pending.round.finalized,
            )

    async def shutdown(self, *, force: bool = False) -> None:
        """Stop hosting; graceful shutdown finalizes once, force skips all writes."""

        self._shutdown_requested = True
        if force:
            # Stop message dispatch before waiting for the state lock.  A BLE
            # send from an inbound handler may currently own that lock; stopping
            # the transport cancels the dispatcher and makes force shutdown able
            # to progress without initiating another Resolve operation.
            await self._stop_transport()
        async with self._lock:
            if force:
                if self._active is not None:
                    self._emit(
                        "round_cancelled",
                        code=self._active.code,
                        vote_count=len(self._active.votes),
                        reason="forced_shutdown",
                    )
                    self._active = None
            elif self._active is not None:
                await self._finalize(self._active, reason="shutdown")
        if not force:
            await self._stop_transport()

    def _observe(self, observation: SelectionObservation, now: float) -> None:
        if observation.warnings != self._last_warnings:
            for warning in observation.warnings:
                self._emit("resolve_warning", timestamp=now, warning=warning)
            self._last_warnings = observation.warnings

        if self._candidate is None or self._candidate.identity != observation.identity:
            previous = self._candidate.identity if self._candidate is not None else None
            self._candidate = observation
            self._candidate_since = now
            self._settled_identity = None
            self._emit(
                "selection_transition",
                timestamp=now,
                previous_kind=previous[0] if previous else None,
                previous_id=previous[1] if previous else None,
                kind=observation.identity[0],
                selection_id=observation.identity[1],
            )
        else:
            # Keep current warnings/reason detail without resetting stability.
            self._candidate = observation

    async def _reconcile(self, now: float) -> None:
        self._expire_pending_acknowledgements(now)
        current = self._active
        if (
            current is not None
            and current.phase is RoundPhase.CLOSING
            and current.closing_deadline is not None
            and now >= current.closing_deadline
        ):
            await self._finalize(current, reason="selection_changed")

        candidate = self._candidate
        if candidate is None:
            return
        if now - self._candidate_since < self.selection_stable_seconds:
            return

        if self._settled_identity != candidate.identity:
            self._settled_identity = candidate.identity
            self._emit(
                "selection_stable",
                timestamp=now,
                kind=candidate.identity[0],
                selection_id=candidate.identity[1],
            )

        current = self._active
        if current is None:
            if candidate.is_selected and not self._shutdown_requested:
                await self._open_round(candidate, now)
            else:
                if self._emit_waiting_once(candidate, now):
                    self._advance_poll_state()
                    await self._notify_structured_waiting()
            return

        if current.selection_id == candidate.selection_id and candidate.is_selected:
            return
        if current.phase is RoundPhase.OPEN:
            current.phase = RoundPhase.CLOSING
            current.closing_deadline = now + self.closing_grace_seconds
            self._emit(
                "round_closing",
                timestamp=now,
                code=current.code,
                clip_name=current.display_name,
                vote_count=len(current.votes),
                deadline=current.closing_deadline,
            )
            self._emit_round_snapshot(current)
            if self.closing_grace_seconds == 0:
                await self._finalize(current, reason="selection_changed")
                if candidate.is_selected and not self._shutdown_requested:
                    await self._open_round(candidate, now)

    def _emit_waiting_once(
        self,
        candidate: SelectionObservation,
        now: float,
    ) -> bool:
        # selection_stable is emitted only once for this identity, so derive whether
        # this is the same settle edge by recording a separate synthetic marker.
        marker = ("waiting-emitted", candidate.waiting_reason or "unknown")
        if self._waiting_marker == marker:
            return False
        self._waiting_marker = marker
        self._emit(
            "waiting",
            timestamp=now,
            reason=candidate.waiting_reason or "unknown",
        )
        return True

    async def _open_round(self, observation: SelectionObservation, now: float) -> None:
        assert observation.media_id is not None
        try:
            target = await self._resolve.capture_selected_target(observation.media_id)
        except Exception as exc:
            if not self._is_transient(exc):
                self._emit(
                    "resolve_failed",
                    timestamp=now,
                    operation="capture_target",
                    error=self._error_code(exc),
                )
                raise
            reason = self._error_code(exc)
            self._emit(
                "round_open_deferred",
                timestamp=now,
                reason=reason,
            )
            self._candidate = SelectionObservation.waiting(reason)
            self._candidate_since = now
            self._settled_identity = None
            return

        code = self._next_code()
        self._used_codes.add(code)
        original_comments = str(getattr(target, "original_comments", "") or "")
        history_valid = True
        try:
            history = parse_vote_history(original_comments)
        except ValueError:
            history = VoteHistory(original_comments, ())
            history_valid = False
            self._emit(
                "vote_history_invalid",
                timestamp=now,
                code=code,
                clip_name=self._target_display_name(target),
            )

        current = _Round(
            code=code,
            selection_id=observation.selection_id or observation.media_id,
            target=target,
            display_name=self._target_display_name(target),
            opened_at=now,
            comments_base=history.comments_base,
            vote_history_valid=history_valid,
        )
        if self.count_repeat_votes:
            for index, (name, rating) in enumerate(history.votes):
                vote_key = ("history", index, name.casefold())
                current.votes[vote_key] = rating
                current.voter_names[vote_key] = name
        else:
            collapsed: dict[str, tuple[str, int]] = {}
            for name, rating in history.votes:
                collapsed[name.casefold()] = (name, rating)
            for name, rating in collapsed.values():
                vote_key = ("history", name.casefold())
                current.votes[vote_key] = rating
                current.voter_names[vote_key] = name
        current.restored_vote_count = len(current.votes)
        self._active = current
        self._waiting_marker = None
        self._advance_poll_state()
        self._emit(
            "round_opened",
            timestamp=now,
            code=code,
            clip_name=self._active.display_name,
            restored_vote_count=current.restored_vote_count,
            performance_target_seconds=self.performance_target_seconds,
        )
        if current.votes:
            self._emit(
                "votes_restored",
                timestamp=now,
                code=code,
                clip_name=current.display_name,
                vote_count=len(current.votes),
            )
            for loaded_count, (vote_key, rating) in enumerate(
                current.votes.items(),
                start=1,
            ):
                self._emit(
                    "vote_restored",
                    timestamp=now,
                    code=code,
                    clip_name=current.display_name,
                    nickname=current.voter_names[vote_key],
                    rating=rating,
                    loaded_count=loaded_count,
                    vote_count=len(current.votes),
                )
        self._emit_round_snapshot(current)
        await self._notify_known_participants_of_round(self._active)

    async def _handle_message_locked(
        self,
        message: IncomingMessage,
        received_at: float,
    ) -> None:
        self._expire_pending_acknowledgements(received_at)
        key = (message.peer_id, message.message_id)
        if key in self._seen_messages:
            acknowledgement = self._seen_messages[key]
            self._emit(
                "message_duplicate",
                peer_id=message.peer_id,
                message_id=message.message_id,
                acknowledgement_repeated=acknowledgement is not None,
            )
            if acknowledgement is not None and message.is_private:
                acknowledgement_round = self._seen_ack_rounds[key]
                await self._acknowledge(
                    message,
                    acknowledgement,
                    acknowledgement_round,
                    repeated=True,
                    received_at=received_at,
                )
            return

        self._remember_message(key, None)
        client_hello_match = _CLIENT_HELLO_RE.fullmatch(message.content)
        client_hello_like = _CLIENT_HELLO_LIKE_RE.match(message.content) is not None
        command_match = _COMMAND_RE.fullmatch(message.content)
        rating_match = _RATING_RE.fullmatch(message.content)
        command_like = _COMMAND_LIKE_RE.match(message.content) is not None
        number_like = _NUMBER_LIKE_RE.fullmatch(message.content) is not None

        if not message.is_private:
            # Public mesh traffic is useful as a transport diagnostic: it lets
            # the operator distinguish a receive failure from an outbound-only
            # broadcast problem.  This is the sole message-body event emitted
            # by the coordinator; private DM bodies remain excluded.
            self._emit(
                "public_message_observed",
                timestamp=received_at,
                peer_id=message.peer_id,
                nickname=message.nickname,
                message_id=message.message_id,
                public_content=message.content,
                message_timestamp=message.timestamp,
                authenticated=message.signed,
            )
            if (
                client_hello_match
                or client_hello_like
                or command_match
                or rating_match
                or command_like
                or number_like
            ):
                self._reject(message, "public_message")
            else:
                self._ignore(message, "unrelated_public")
                self._seen_messages.pop(key, None)
            return
        if not message.signed:
            if (
                client_hello_match
                or client_hello_like
                or command_match
                or rating_match
                or command_like
                or number_like
            ):
                self._reject(message, "unsigned_message")
            else:
                self._ignore(message, "unrelated_private")
                self._seen_messages.pop(key, None)
            return

        if client_hello_match:
            protocol_version = int(client_hello_match.group(1))
            self._remember_participant(
                message.peer_id,
                nickname=message.nickname,
                client_protocol=protocol_version,
            )
            self._emit(
                "client_registered",
                peer_id=message.peer_id,
                nickname=message.nickname,
                client_protocol=protocol_version,
            )
            await self._send_current_poll_state(
                message.peer_id,
                kind="client_registered",
            )
            return

        if client_hello_like:
            self._reject(message, "unsupported_client_protocol")
            await self._send_participant_notice(
                message.peer_id,
                "Unsupported ResolveVote app protocol.",
                kind="client_protocol_error",
                round_code=self._active.code if self._active else None,
                reason="unsupported_client_protocol",
            )
            return

        self._remember_participant(message.peer_id, nickname=message.nickname)
        current = self._active
        if rating_match:
            if current is None:
                self._reject(message, "no_active_poll")
                await self._send_vote_guidance(
                    message.peer_id,
                    reason="no_active_poll",
                )
                return
            code = current.code
            raw_rating = rating_match.group(1)
        elif command_match:
            code, raw_rating = command_match.groups()
            if current is None or code != current.code:
                reason = "expired_code" if code in self._used_codes else "wrong_round"
                self._reject(message, reason, code=code)
                await self._send_vote_guidance(message.peer_id, reason=reason)
                return
        elif command_like or number_like:
            self._reject(message, "malformed_command")
            await self._send_vote_guidance(
                message.peer_id,
                reason="malformed_command",
            )
            return
        else:
            await self._send_vote_guidance(
                message.peer_id,
                reason="help_requested",
            )
            # The peer opt-in is enough. Do not retain identifiers for
            # arbitrary private conversation that was not a vote.
            self._seen_messages.pop(key, None)
            return

        assert current is not None

        rating = int(raw_rating)
        voter_name = normalize_voter_name(message.nickname or "anonymous")
        vote_key: object = (
            (message.peer_id, message.message_id)
            if self.count_repeat_votes
            else message.peer_id
        )
        historical_key: object | None = None
        if not self.count_repeat_votes and vote_key not in current.votes:
            historical_key = next(
                (
                    existing_key
                    for existing_key, existing_name in current.voter_names.items()
                    if isinstance(existing_key, tuple)
                    and existing_key[0] == "history"
                    and existing_name.casefold() == voter_name.casefold()
                ),
                None,
            )
        updated = not self.count_repeat_votes and (
            vote_key in current.votes or historical_key is not None
        )
        if historical_key is not None:
            current.votes.pop(historical_key, None)
            current.voter_names.pop(historical_key, None)
        current.votes[vote_key] = rating
        current.voter_names[vote_key] = voter_name
        current.votes_changed = True
        revision = current.revisions.get(message.peer_id, 0) + 1
        current.revisions[message.peer_id] = revision
        participant = self._known_participants.get(message.peer_id)
        if participant is not None and participant.client_protocol == 1:
            acknowledgement = self._structured_event(
                {
                    "type": "vote_ack",
                    "code": code,
                    "rating": rating,
                    "result": "updated" if updated else "recorded",
                }
            )
        else:
            acknowledgement = (
                f"Updated to {rating}★" if updated else f"Recorded {rating}★"
            )
        self._seen_messages[key] = acknowledgement
        self._seen_ack_rounds[key] = current
        self._emit(
            "vote_recorded",
            code=code,
            clip_name=current.display_name,
            peer_id=message.peer_id,
            nickname=message.nickname,
            message_id=message.message_id,
            rating=rating,
            revision=revision,
            updated=updated,
            counted_as_distinct=self.count_repeat_votes,
            vote_count=len(current.votes),
        )
        self._emit_round_snapshot(current)
        await self._acknowledge(
            message,
            acknowledgement,
            current,
            repeated=False,
            received_at=received_at,
        )

    async def _notify_known_participants_of_round(self, current: _Round) -> None:
        for peer_id, participant in tuple(self._known_participants.items()):
            content = (
                self._structured_poll_event(current, participant)
                if participant.client_protocol == 1
                else self._round_guidance(current, opening=True)
            )
            await self._send_participant_notice(
                peer_id,
                content,
                kind="round_opened",
                round_code=current.code,
            )

    async def _notify_structured_waiting(self) -> None:
        content = self._structured_waiting_event()
        for peer_id, participant in tuple(self._known_participants.items()):
            if participant.client_protocol != 1:
                continue
            await self._send_participant_notice(
                peer_id,
                content,
                kind="waiting",
                round_code=None,
            )

    async def _notify_known_participants(
        self,
        content: str,
        *,
        kind: str,
        round_code: str,
    ) -> None:
        for peer_id in tuple(self._known_participants):
            await self._send_participant_notice(
                peer_id,
                content,
                kind=kind,
                round_code=round_code,
            )

    async def _send_vote_guidance(self, peer_id: str, *, reason: str) -> None:
        participant = self._known_participants.get(peer_id)
        if participant is not None and participant.client_protocol == 1:
            if reason != "help_requested":
                error_code = {
                    "expired_code": "wrong_round",
                    "malformed_command": "invalid_vote",
                }.get(reason, reason)
                await self._send_participant_notice(
                    peer_id,
                    self._structured_event(
                        {
                            "type": "error",
                            "code": error_code,
                        }
                    ),
                    kind="vote_error",
                    round_code=self._active.code if self._active else None,
                    reason=reason,
                )
            await self._send_current_poll_state(peer_id, kind="vote_guidance")
            return

        current = self._active
        if current is None:
            content = (
                "No ResolveVote poll is open right now. "
                "I'll DM you when the next poll starts."
            )
            round_code = None
        else:
            prefix = "Invalid vote. " if reason == "malformed_command" else ""
            if reason in {"expired_code", "wrong_round"}:
                prefix = "That poll is not active. "
            content = prefix + self._round_guidance(current)
            round_code = current.code
        await self._send_participant_notice(
            peer_id,
            content,
            kind="vote_guidance",
            round_code=round_code,
            reason=reason,
        )

    async def _send_current_poll_state(self, peer_id: str, *, kind: str) -> None:
        participant = self._known_participants.get(peer_id) or _Participant(
            client_protocol=1
        )
        current = self._active
        content = (
            self._structured_poll_event(current, participant)
            if current is not None
            else self._structured_waiting_event()
        )
        await self._send_participant_notice(
            peer_id,
            content,
            kind=kind,
            round_code=current.code if current is not None else None,
        )

    @staticmethod
    def _structured_event(payload: Mapping[str, object]) -> str:
        return _STRUCTURED_EVENT_PREFIX + json.dumps(
            dict(payload),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    def _structured_poll_event(
        self,
        current: _Round,
        participant: _Participant,
    ) -> str:
        previous_vote = self._vote_for_nickname(current, participant.nickname)
        return self._structured_event(
            {
                "type": "poll",
                "state": "open",
                "code": current.code,
                "clip": current.display_name,
                "previous_vote": previous_vote,
                "session": self._state_session,
                "version": self._poll_state_version,
            }
        )

    def _structured_waiting_event(self) -> str:
        return self._structured_event(
            {
                "type": "poll",
                "state": "waiting",
                "session": self._state_session,
                "version": self._poll_state_version,
            }
        )

    def _advance_poll_state(self) -> None:
        self._poll_state_version += 1

    @staticmethod
    def _vote_for_nickname(
        current: _Round,
        nickname: str | None,
    ) -> int | None:
        if not nickname:
            return None
        normalized = normalize_voter_name(nickname).casefold()
        matches = [
            current.votes[key]
            for key, voter_name in current.voter_names.items()
            if normalize_voter_name(voter_name).casefold() == normalized
        ]
        return matches[-1] if matches else None

    @staticmethod
    def _round_guidance(current: _Round, *, opening: bool = False) -> str:
        prefix = (
            f"Voting is open for “{current.display_name}”. "
            if opening
            else f"Current clip: “{current.display_name}”. "
        )
        return prefix + "Reply with one number from 1 to 5 (example: 4)."

    @staticmethod
    def _target_display_name(target: Any) -> str:
        clip = getattr(target, "clip", None)
        raw_name = getattr(clip, "name", None) or getattr(target, "name", None)
        if not raw_name:
            return "selected clip"

        characters: list[str] = []
        for character in str(raw_name):
            if character.isspace():
                characters.append(" ")
                continue
            if unicodedata.category(character).startswith("C"):
                continue
            characters.append(character)
        name = " ".join("".join(characters).split()) or "selected clip"
        if len(name) <= _CLIP_LABEL_MAX_CHARACTERS:
            return name

        tail_size = 16
        head_size = _CLIP_LABEL_MAX_CHARACTERS - tail_size - 1
        return f"{name[:head_size]}…{name[-tail_size:]}"

    async def _send_participant_notice(
        self,
        peer_id: str,
        content: str,
        *,
        kind: str,
        round_code: str | None,
        reason: str | None = None,
    ) -> None:
        try:
            outbound_id = await self._transport.send_private(peer_id, content)
        except Exception as exc:
            if self._is_delivery_failure(exc):
                self._emit(
                    "participant_notice_failed",
                    peer_id=peer_id,
                    kind=kind,
                    round_code=round_code,
                    reason=reason,
                    error=self._error_code(exc),
                )
                return
            self._emit(
                "transport_failed",
                operation="participant_notice",
                peer_id=peer_id,
                error=self._error_code(exc),
            )
            raise
        self._emit(
            "participant_notice_queued",
            peer_id=peer_id,
            kind=kind,
            round_code=round_code,
            reason=reason,
            outbound_message_id=str(outbound_id) if outbound_id else None,
        )

    def _remember_participant(
        self,
        peer_id: str,
        *,
        nickname: str | None = None,
        client_protocol: int | None = None,
    ) -> None:
        if not peer_id:
            return
        existing = self._known_participants.pop(peer_id, None)
        participant = _Participant(
            nickname=nickname or (existing.nickname if existing else None),
            client_protocol=(
                client_protocol
                if client_protocol is not None
                else (existing.client_protocol if existing else None)
            ),
        )
        self._known_participants[peer_id] = participant
        while len(self._known_participants) > _MAX_KNOWN_PARTICIPANTS:
            oldest = next(iter(self._known_participants))
            self._known_participants.pop(oldest, None)
        if participant != existing:
            current = self._active
            self._emit(
                "participant_known",
                peer_id=peer_id,
                nickname=(
                    normalize_voter_name(participant.nickname)
                    if participant.nickname
                    else None
                ),
                client_protocol=participant.client_protocol,
                code=current.code if current else None,
                rating=(
                    self._vote_for_participant(current, peer_id, participant.nickname)
                    if current
                    else None
                ),
                vote_revision=(current.revisions.get(peer_id, 0) if current else 0),
            )

    async def _acknowledge(
        self,
        message: IncomingMessage,
        content: str,
        acknowledgement_round: _Round,
        *,
        repeated: bool,
        received_at: float,
    ) -> None:
        send_started_at = self._clock()
        try:
            outbound_id = await self._transport.send_private(message.peer_id, content)
        except Exception as exc:
            if self._is_delivery_failure(exc):
                acknowledgement_round.acknowledgements_failed += 1
                self._emit(
                    "acknowledgement_failed",
                    operation="acknowledge",
                    error=self._error_code(exc),
                    peer_id=message.peer_id,
                    message_id=message.message_id,
                    repeated=repeated,
                    processing_latency_seconds=max(0.0, self._clock() - received_at),
                )
                return
            self._emit(
                "transport_failed",
                operation="acknowledge",
                error=self._error_code(exc),
                peer_id=message.peer_id,
                message_id=message.message_id,
            )
            raise
        acknowledgement_round.acknowledgements_queued += 1
        outbound_message_id = str(outbound_id) if outbound_id else None
        if outbound_message_id is not None:
            self._pending_acknowledgements[outbound_message_id] = (
                _PendingAcknowledgement(
                    peer_id=message.peer_id,
                    source_message_id=message.message_id,
                    round=acknowledgement_round,
                    sent_at=send_started_at,
                )
            )
            self._bound_pending_acknowledgements(send_started_at)
        self._emit(
            "acknowledgement_queued",
            peer_id=message.peer_id,
            message_id=message.message_id,
            repeated=repeated,
            outbound_message_id=outbound_message_id,
            processing_latency_seconds=max(0.0, self._clock() - received_at),
        )

    async def _finalize(self, current: _Round, *, reason: str) -> None:
        if current.finalized:
            return
        current.finalized = True
        vote_count = len(current.votes)
        statistics = summarize_votes(tuple(current.votes.values()))
        rating: int | None = None
        outcome = "below_minimum"
        comments_written = False
        fatal: BaseException | None = None

        rating_eligible = vote_count >= self.minimum_votes
        if rating_eligible:
            rating = statistics.rounded_mean
            assert rating is not None
        comments_to_write: str | None = None
        if (
            current.votes_changed
            and current.vote_history_valid
        ):
            comments_to_write = render_vote_history(
                current.comments_base,
                self._vote_history_for_round(current),
            )
        elif current.votes_changed and not current.vote_history_valid:
            self._emit(
                "vote_history_write_skipped",
                code=current.code,
                clip_name=current.display_name,
                reason="invalid_existing_history",
            )

        should_write = current.votes_changed and (
            rating_eligible or comments_to_write is not None
        )
        if should_write and self.dry_run:
            outcome = "dry_run"
        elif should_write:
            current.write_attempted = True
            requested_rating = rating if rating_eligible else getattr(
                current.target,
                "original_rating",
                None,
            )
            try:
                if comments_to_write is not None:
                    change = await self._resolve.set_target_rating_and_comments(
                        current.target,
                        requested_rating,
                        comments_to_write,
                    )
                    comments_written = True
                else:
                    change = await self._resolve.set_target_rating(current.target, rating)
            except asyncio.CancelledError:
                # A synchronous Resolve call submitted to the worker cannot
                # be retracted once it starts. Propagate cancellation and
                # record that its eventual outcome is deliberately unknown.
                self._emit(
                    "resolve_write_cancelled",
                    code=current.code,
                    operation="set_target_metadata",
                    outcome="unknown",
                    write_may_have_completed=True,
                )
                raise
            except Exception as exc:
                if self._is_conflict(exc):
                    outcome = "target_conflict"
                    self._emit(
                        "resolve_conflict",
                        code=current.code,
                        error=self._error_code(exc),
                    )
                else:
                    outcome = "write_failed"
                    fatal = exc
                    self._emit(
                        "resolve_failed",
                        code=current.code,
                        operation="set_target_metadata",
                        error=self._error_code(exc),
                    )
            else:
                outcome = "written" if rating_eligible else "below_minimum"
                warnings = tuple(getattr(change, "warnings", ()) or ())
                for warning in warnings:
                    self._emit("resolve_warning", warning=warning)
        elif rating_eligible:
            outcome = "unchanged"

        elapsed = self._clock() - current.opened_at
        acknowledgements_pending = sum(
            pending.round is current
            for pending in self._pending_acknowledgements.values()
        )
        self._emit(
            "round_finalized",
            code=current.code,
            clip_name=current.display_name,
            reason=reason,
            vote_count=vote_count,
            rating_sum=sum(current.votes.values()),
            aggregate=rating,
            rating_counts=statistics.rating_counts,
            mean=statistics.mean,
            stddev=_population_standard_deviation(tuple(current.votes.values())),
            median=statistics.median,
            modes=statistics.modes,
            rounded_mean=statistics.rounded_mean,
            outlier_counts=statistics.outlier_counts,
            outliers_evaluated=statistics.outliers_evaluated,
            outlier_method="tukey_1_5_iqr",
            lower_outlier_fence=statistics.lower_outlier_fence,
            upper_outlier_fence=statistics.upper_outlier_fence,
            comments_written=comments_written,
            restored_vote_count=current.restored_vote_count,
            vote_history_persistence_enabled=True,
            outcome=outcome,
            duration_seconds=max(0.0, elapsed),
            within_performance_target=(elapsed <= self.performance_target_seconds),
            acknowledgements_queued=current.acknowledgements_queued,
            acknowledgements_delivered=current.acknowledgements_delivered,
            acknowledgements_failed=current.acknowledgements_failed,
            acknowledgements_expired=current.acknowledgements_expired,
            acknowledgements_pending=acknowledgements_pending,
        )
        self._active = None

        if fatal is not None:
            raise fatal

    def _emit_round_snapshot(self, current: _Round) -> None:
        values = tuple(current.votes.values())
        statistics = summarize_votes(values)
        self._emit(
            "round_snapshot",
            code=current.code,
            clip_name=current.display_name,
            phase=current.phase.value,
            vote_count=len(values),
            mean=statistics.mean,
            stddev=_population_standard_deviation(values),
            rounded_mean=statistics.rounded_mean,
            rating_counts=statistics.rating_counts,
            clients=self._client_snapshots(current),
        )

    def _client_snapshots(self, current: _Round) -> tuple[Mapping[str, object], ...]:
        return tuple(
            {
                "peer_id": peer_id,
                "nickname": (
                    normalize_voter_name(participant.nickname)
                    if participant.nickname
                    else None
                ),
                "rating": self._vote_for_participant(
                    current,
                    peer_id,
                    participant.nickname,
                ),
                "vote_revision": current.revisions.get(peer_id, 0),
            }
            for peer_id, participant in self._known_participants.items()
        )

    @classmethod
    def _vote_for_participant(
        cls,
        current: _Round,
        peer_id: str,
        nickname: str | None,
    ) -> int | None:
        direct = current.votes.get(peer_id)
        if direct is not None:
            return direct
        repeated = [
            rating
            for key, rating in current.votes.items()
            if isinstance(key, tuple) and key and key[0] == peer_id
        ]
        if repeated:
            return repeated[-1]
        return cls._vote_for_nickname(current, nickname)

    def _vote_history_for_round(self, current: _Round) -> list[tuple[str, int]]:
        history: list[tuple[str, int]] = []
        folded_names: set[str] = set()
        for key, rating in current.votes.items():
            name = normalize_voter_name(current.voter_names.get(key, "anonymous"))
            label = name
            if not self.count_repeat_votes and label.casefold() in folded_names:
                suffix = ""
                if isinstance(key, str):
                    suffix = "".join(character for character in key if character.isalnum())[-4:]
                label = normalize_voter_name(f"{name} ({suffix.upper() or 'duplicate'})")
            folded_names.add(label.casefold())
            history.append((label, rating))
        if not self.count_repeat_votes:
            history.sort(key=lambda item: item[0].casefold())
        return history

    async def _broadcast(self, content: str) -> None:
        try:
            await self._transport.broadcast(content)
        except Exception as exc:
            self._emit(
                "transport_failed",
                operation="broadcast",
                error=self._error_code(exc),
            )
            raise

    async def _announce_discovery_if_reachable(self, now: float) -> None:
        if (
            not self._started
            or self._discovery_announcements_sent
            >= len(self._discovery_announcement_offsets)
        ):
            return
        try:
            reachable = self._transport.has_reachable_peers()
        except Exception as exc:
            self._emit(
                "transport_failed",
                operation="peer_discovery",
                error=self._error_code(exc),
            )
            raise
        if not reachable:
            return
        if self._discovery_started_at is None:
            self._discovery_started_at = now
        offset = self._discovery_announcement_offsets[
            self._discovery_announcements_sent
        ]
        if now - self._discovery_started_at < offset:
            return
        sequence = self._discovery_announcements_sent + 1
        total = len(self._discovery_announcement_offsets)
        if total > 1:
            announcement = (
                f"ResolveVote bot #{self._discovery_session}{sequence}/{total}. "
                f"DM this account to vote. {_HOST_DISCOVERY_TAG}"
            )
        else:
            announcement = (
                "ResolveVote bot online. DM this account to vote. "
                f"{_HOST_DISCOVERY_TAG}"
            )
        await self._broadcast(announcement)
        self._discovery_announcements_sent += 1
        self._emit(
            "discovery_announced",
            sequence=self._discovery_announcements_sent,
            total=total,
            delay_seconds=offset,
            session=self._discovery_session,
        )

    async def _stop_transport(self) -> None:
        if self._transport_stopped:
            return
        if not self._started:
            self._transport_stopped = True
            return
        try:
            await self._transport.stop()
        except Exception as exc:
            self._emit("transport_failed", operation="stop", error=self._error_code(exc))
            raise
        self._transport_stopped = True
        self._emit("host_stopped")

    def _reject(self, message: IncomingMessage, reason: str, **fields: object) -> None:
        self._emit(
            "vote_rejected",
            peer_id=message.peer_id,
            message_id=message.message_id,
            reason=reason,
            **fields,
        )

    def _remember_message(
        self,
        key: tuple[str, str],
        acknowledgement: str | None,
    ) -> None:
        self._seen_messages[key] = acknowledgement
        while len(self._seen_messages) > _MAX_TRACKED_MESSAGES:
            oldest = next(iter(self._seen_messages))
            self._seen_messages.pop(oldest, None)
            self._seen_ack_rounds.pop(oldest, None)

    def _expire_pending_acknowledgements(self, now: float) -> None:
        expired = [
            message_id
            for message_id, pending in self._pending_acknowledgements.items()
            if now - pending.sent_at >= _ACK_RECEIPT_RETENTION_SECONDS
        ]
        for message_id in expired:
            self._drop_pending_acknowledgement(
                message_id,
                now=now,
                reason="receipt_timeout",
            )

    def _bound_pending_acknowledgements(self, now: float) -> None:
        while len(self._pending_acknowledgements) > _MAX_PENDING_ACKNOWLEDGEMENTS:
            oldest = next(iter(self._pending_acknowledgements))
            self._drop_pending_acknowledgement(
                oldest,
                now=now,
                reason="tracking_capacity",
            )

    def _drop_pending_acknowledgement(
        self,
        message_id: str,
        *,
        now: float,
        reason: str,
    ) -> None:
        pending = self._pending_acknowledgements.pop(message_id, None)
        if pending is None:
            return
        pending.round.acknowledgements_expired += 1
        self._emit(
            "acknowledgement_expired",
            timestamp=now,
            peer_id=pending.peer_id,
            message_id=pending.source_message_id,
            outbound_message_id=message_id,
            round_code=pending.round.code,
            wait_seconds=max(0.0, now - pending.sent_at),
            reason=reason,
            after_round_close=pending.round.finalized,
        )

    def _ignore(self, message: IncomingMessage, reason: str) -> None:
        # Stock Bitchat public traffic can be noisy, and unrelated private DMs
        # are not operational voting data.  Do not turn either into durable log
        # volume (or retain additional linkable metadata) merely to say ignored.
        del message, reason

    def _emit(self, name: str, *, timestamp: float | None = None, **fields: object) -> None:
        self._events.emit(VotingEvent(name, self._time(timestamp), fields))

    def _next_code(self) -> str:
        for _ in range(1024):
            code = self._code_factory()
            if not re.fullmatch(r"[A-Z2-9]{4}", code) or any(
                character not in _CODE_ALPHABET for character in code
            ):
                raise ValueError(
                    "poll code factory must return four uppercase unambiguous characters"
                )
            if code not in self._used_codes:
                return code
        raise RuntimeError("poll code factory could not produce a fresh code")

    @staticmethod
    def _random_code() -> str:
        return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))

    @staticmethod
    def _default_conflict_classifier(exc: BaseException) -> bool:
        return (
            isinstance(exc, ResolveTargetConflict)
            or getattr(exc, "code", None) in _NONFATAL_TARGET_CODES
        )

    @staticmethod
    def _default_transient_classifier(exc: BaseException) -> bool:
        return getattr(exc, "code", None) in _TRANSIENT_SELECTION_CODES

    @staticmethod
    def _default_delivery_failure_classifier(exc: BaseException) -> bool:
        return (
            getattr(exc, "fatal", None) is False
            or getattr(exc, "code", None) in _NONFATAL_DELIVERY_CODES
        )

    @staticmethod
    def _error_code(exc: BaseException) -> str:
        return str(getattr(exc, "code", exc.__class__.__name__))

    def _time(self, supplied: float | None) -> float:
        return self._clock() if supplied is None else supplied


__all__ = [
    "EventSink",
    "DeliveryReceipt",
    "IncomingMessage",
    "MessageHandler",
    "ReceiptHandler",
    "ResolveTargetConflict",
    "ResolveVotingFacade",
    "RoundPhase",
    "RoundSnapshot",
    "SelectionObservation",
    "VotingCoordinator",
    "VotingEvent",
    "VotingTransport",
    "round_mean_half_up",
    "strip_vote_history",
]
