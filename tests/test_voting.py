from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import unittest
from unittest.mock import patch

from resolve_vote.voting import (
    DeliveryReceipt,
    IncomingMessage,
    ResolveTargetConflict,
    RoundPhase,
    SelectionObservation,
    VotingCoordinator,
    VotingEvent,
    normalize_voter_name,
    parse_vote_history,
    render_vote_history,
    round_mean_half_up,
    strip_vote_history,
    summarize_votes,
)


class FakeClock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def set(self, value: float) -> float:
        self.value = value
        return value


class EventCollector:
    def __init__(self) -> None:
        self.events: list[VotingEvent] = []

    def emit(self, event: VotingEvent) -> None:
        self.events.append(event)

    def named(self, name: str) -> list[VotingEvent]:
        return [event for event in self.events if event.name == name]


class FakeTransport:
    def __init__(self) -> None:
        self.handler = None
        self.receipt_handler = None
        self.starts = 0
        self.stops = 0
        self.broadcasts: list[str] = []
        self.private_messages: list[tuple[str, str]] = []
        self.start_error: BaseException | None = None
        self.broadcast_error: BaseException | None = None
        self.private_error: BaseException | None = None
        self._outbound_sequence = 0
        self.reachable_peers = 0

    async def start(self, handler) -> None:
        self.starts += 1
        if self.start_error:
            raise self.start_error
        self.handler = handler

    def set_receipt_handler(self, handler) -> None:
        self.receipt_handler = handler

    async def stop(self) -> None:
        self.stops += 1

    async def broadcast(self, content: str) -> None:
        if self.broadcast_error:
            raise self.broadcast_error
        self.broadcasts.append(content)

    async def send_private(self, peer_id: str, content: str) -> str:
        if self.private_error:
            raise self.private_error
        self.private_messages.append((peer_id, content))
        self._outbound_sequence += 1
        return f"outbound-{self._outbound_sequence}"

    def has_reachable_peers(self) -> bool:
        return self.reachable_peers > 0


@dataclass(frozen=True)
class FakeTarget:
    media_id: str
    serial: int
    name: str
    original_comments: str = ""
    original_rating: int | None = None


@dataclass(frozen=True)
class FakeChange:
    warnings: tuple[str, ...] = ()


class CodedError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class FakeResolve:
    def __init__(self, selection: SelectionObservation | None = None) -> None:
        self.selection = selection or SelectionObservation.waiting("no_selection")
        self.capture_calls: list[str | None] = []
        self.write_calls: list[tuple[FakeTarget, int]] = []
        self.metadata_write_calls: list[tuple[FakeTarget, int | None, str]] = []
        self.capture_error: BaseException | None = None
        self.selection_error: BaseException | None = None
        self.write_error: BaseException | None = None
        self.serial = 0
        self.change = FakeChange()
        self.target_name: str | None = None
        self.target_comments = ""

    async def get_selection(self) -> SelectionObservation:
        if self.selection_error:
            raise self.selection_error
        return self.selection

    async def capture_selected_target(
        self, expected_media_id: str | None = None
    ) -> FakeTarget:
        self.capture_calls.append(expected_media_id)
        if self.capture_error:
            raise self.capture_error
        self.serial += 1
        media_id = expected_media_id or "unknown"
        return FakeTarget(
            media_id,
            self.serial,
            self.target_name or f"{media_id}.mov",
            self.target_comments,
        )

    async def set_target_rating(self, target: FakeTarget, rating: int) -> FakeChange:
        self.write_calls.append((target, rating))
        if self.write_error:
            raise self.write_error
        return self.change

    async def set_target_rating_and_comments(
        self,
        target: FakeTarget,
        rating: int | None,
        comments: str,
    ) -> FakeChange:
        self.metadata_write_calls.append((target, rating, comments))
        if rating is not None:
            self.write_calls.append((target, rating))
        if self.write_error:
            raise self.write_error
        self.target_comments = comments
        return self.change


def message(
    content: str,
    *,
    peer: str = "peer-a",
    message_id: str = "message-1",
    private: bool = True,
    signed: bool = True,
    nickname: str | None = None,
    timestamp: float | None = None,
) -> IncomingMessage:
    return IncomingMessage(
        peer_id=peer,
        message_id=message_id,
        content=content,
        is_private=private,
        signed=signed,
        nickname=nickname,
        timestamp=timestamp,
    )


def structured_payload(content: str) -> dict[str, object]:
    prefix = "rv-event 1 "
    if not content.startswith(prefix):
        raise AssertionError(f"not a structured ResolveVote event: {content!r}")
    payload = json.loads(content[len(prefix) :])
    if not isinstance(payload, dict):
        raise AssertionError("structured ResolveVote event must be an object")
    return payload


class MeanTests(unittest.TestCase):
    def test_arithmetic_mean_rounds_exact_halves_up(self) -> None:
        self.assertEqual(round_mean_half_up([3, 4]), 4)
        self.assertEqual(round_mean_half_up([2, 3]), 3)
        self.assertEqual(round_mean_half_up([1, 2, 2]), 2)
        self.assertEqual(round_mean_half_up([4, 4, 5]), 4)

    def test_mean_rejects_empty_or_invalid_votes(self) -> None:
        with self.assertRaises(ValueError):
            round_mean_half_up([])
        for invalid in ([0], [6], [True]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                round_mean_half_up(invalid)

    def test_vote_statistics_include_distribution_modes_and_tukey_outliers(self) -> None:
        statistics = summarize_votes([1, 4, 4, 4, 4, 4, 5, 5])

        self.assertEqual(statistics.rating_counts, (1, 0, 0, 5, 2))
        self.assertEqual(statistics.mean, 31 / 8)
        self.assertEqual(statistics.median, 4.0)
        self.assertEqual(statistics.modes, (4,))
        self.assertEqual(statistics.rounded_mean, 4)
        self.assertTrue(statistics.outliers_evaluated)
        self.assertEqual(statistics.outlier_counts, (1, 0, 0, 0, 0))

    def test_vote_statistics_report_tied_or_absent_modes_and_small_sample(self) -> None:
        tied = summarize_votes([2, 2, 4, 4])
        small = summarize_votes([1, 5])
        empty = summarize_votes([])

        self.assertEqual(tied.modes, (2, 4))
        self.assertEqual(small.modes, ())
        self.assertFalse(small.outliers_evaluated)
        self.assertIsNone(empty.mean)
        self.assertIsNone(empty.rounded_mean)


class VoteHistoryTests(unittest.TestCase):
    def test_human_readable_history_preserves_existing_comments(self) -> None:
        rendered = render_vote_history(
            "Director's existing note",
            {"ck": 4, "anon3822": 3, "user2": 3},
        )

        self.assertEqual(
            rendered,
            "Director's existing note\n---\nResolveVote votes\n"
            "anon3822: 3\nck: 4\nuser2: 3",
        )
        parsed = parse_vote_history(rendered)
        self.assertEqual(parsed.comments_base, "Director's existing note\n")
        self.assertEqual(
            parsed.votes,
            (("anon3822", 3), ("ck", 4), ("user2", 3)),
        )

    def test_duplicate_names_are_preserved_as_distinct_human_readable_ballots(self) -> None:
        rendered = render_vote_history(
            "",
            [("ck", 4), ("ck", 3), ("ck", 5)],
        )

        self.assertEqual(
            rendered,
            "---\nResolveVote votes\nck: 4\nck: 3\nck: 5",
        )
        self.assertEqual(
            parse_vote_history(rendered).votes,
            (("ck", 4), ("ck", 3), ("ck", 5)),
        )

    def test_voter_names_are_sanitized_for_one_line_format(self) -> None:
        self.assertEqual(normalize_voter_name(" Alice:\nEditor\x1b "), "Alice- Editor")

    def test_malformed_managed_history_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_vote_history("---\nResolveVote votes\nAlice: six")

    def test_strip_history_preserves_human_comments_and_accepts_malformed_rows(self) -> None:
        self.assertEqual(
            strip_vote_history(
                "Director note\n---\nResolveVote votes\nAlice: malformed"
            ),
            "Director note\n",
        )
        self.assertEqual(strip_vote_history("Human comment only"), "Human comment only")
        self.assertEqual(strip_vote_history("---\nResolveVote votes\nAlice: 4"), "")


class VotingCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def make_coordinator(
        self,
        *,
        selection: SelectionObservation | None = None,
        codes: tuple[str, ...] = ("K7M4", "P9Q2", "R3T5"),
        stable: float = 1.0,
        grace: float = 2.0,
        minimum: int = 3,
        announcements: int = 1,
        count_repeat_votes: bool = False,
        dry_run: bool = False,
    ) -> tuple[VotingCoordinator, FakeResolve, FakeTransport, FakeClock, EventCollector]:
        resolve = FakeResolve(selection)
        transport = FakeTransport()
        clock = FakeClock()
        events = EventCollector()
        code_iterator = iter(codes)
        coordinator = VotingCoordinator(
            resolve,
            transport,
            event_sink=events,
            clock=clock,
            selection_stable_seconds=stable,
            closing_grace_seconds=grace,
            minimum_votes=minimum,
            discovery_announcements=announcements,
            count_repeat_votes=count_repeat_votes,
            dry_run=dry_run,
            code_factory=lambda: next(code_iterator),
            state_session="TESTHOST",
        )
        return coordinator, resolve, transport, clock, events

    async def open_round(
        self,
        coordinator: VotingCoordinator,
        clock: FakeClock,
        *,
        at: float = 0.0,
        settle_at: float = 1.0,
    ) -> str:
        await coordinator.poll_once(clock.set(at))
        await coordinator.poll_once(clock.set(settle_at))
        current = coordinator.active_round
        self.assertIsNotNone(current)
        return current.code  # type: ignore[union-attr]

    async def cast(
        self,
        coordinator: VotingCoordinator,
        code: str,
        rating: int,
        number: int,
        *,
        peer: str | None = None,
    ) -> None:
        await coordinator.handle_message(
            message(
                str(rating),
                peer=peer or f"peer-{number}",
                message_id=f"message-{number}",
            )
        )

    async def test_selection_must_be_stable_before_round_opens(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )

        await coordinator.poll_once(clock.set(0.0))
        await coordinator.poll_once(clock.set(0.99))
        self.assertIsNone(coordinator.active_round)

        await coordinator.poll_once(clock.set(1.0))

        self.assertEqual(coordinator.active_round.code, "K7M4")  # type: ignore[union-attr]
        self.assertEqual(resolve.capture_calls, ["media-a"])
        self.assertEqual(transport.broadcasts, [])
        self.assertEqual(len(events.named("round_opened")), 1)

    async def test_unstable_selection_flicker_does_not_close_active_round(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        await self.open_round(coordinator, clock)

        resolve.selection = SelectionObservation.selected("media-b")
        await coordinator.poll_once(clock.set(2.0))
        resolve.selection = SelectionObservation.selected("media-a")
        await coordinator.poll_once(clock.set(2.5))
        await coordinator.poll_once(clock.set(3.5))

        self.assertEqual(coordinator.active_round.code, "K7M4")  # type: ignore[union-attr]
        self.assertEqual(coordinator.active_round.phase, RoundPhase.OPEN)  # type: ignore[union-attr]
        self.assertEqual(resolve.capture_calls, ["media-a"])

    async def test_stable_change_grace_accepts_late_vote_then_finalizes_before_new_round(self) -> None:
        coordinator, resolve, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        old_code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, old_code, 2, 1)
        await self.cast(coordinator, old_code, 3, 2)

        resolve.selection = SelectionObservation.selected("media-b")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))
        current = coordinator.active_round
        self.assertEqual(current.phase, RoundPhase.CLOSING)  # type: ignore[union-attr]
        self.assertEqual(current.closing_deadline, 5.0)  # type: ignore[union-attr]
        self.assertEqual(resolve.capture_calls, ["media-a"])

        await self.cast(coordinator, old_code, 4, 3)
        await coordinator.advance(clock.set(4.99))
        self.assertEqual(resolve.write_calls, [])

        await coordinator.advance(clock.set(5.0))

        self.assertEqual(resolve.write_calls[0][1], 3)
        self.assertEqual(resolve.capture_calls, ["media-a", "media-b"])
        self.assertEqual(coordinator.active_round.code, "P9Q2")  # type: ignore[union-attr]
        private_texts = [text for _, text in transport.private_messages]
        self.assertFalse(any("closing" in text for text in private_texts))
        self.assertFalse(any("closed" in text for text in private_texts))
        self.assertTrue(
            any("Voting is open for “media-b.mov”" in text for text in private_texts)
        )

    async def test_waiting_selection_closes_round_and_does_not_open_another(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        await self.open_round(coordinator, clock)
        resolve.selection = SelectionObservation.waiting("multiple_selection")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))
        await coordinator.advance(clock.set(5.0))

        self.assertIsNone(coordinator.active_round)
        self.assertEqual(resolve.capture_calls, ["media-a"])
        self.assertEqual(events.named("waiting")[-1].fields["reason"], "multiple_selection")

    async def test_revisiting_clip_opens_fresh_nonreused_code(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            codes=("K7M4", "K7M4", "P9Q2"),
            grace=0,
        )
        self.assertEqual(await self.open_round(coordinator, clock), "K7M4")

        resolve.selection = SelectionObservation.waiting("no_selection")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))
        self.assertIsNone(coordinator.active_round)
        resolve.selection = SelectionObservation.selected("media-a")
        await coordinator.poll_once(clock.set(4.0))
        await coordinator.poll_once(clock.set(5.0))

        self.assertEqual(coordinator.active_round.code, "P9Q2")  # type: ignore[union-attr]
        self.assertEqual(resolve.capture_calls, ["media-a", "media-a"])

    async def test_vote_requires_authenticated_private_input(self) -> None:
        coordinator, _, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        code = await self.open_round(coordinator, clock)
        cases = (
            message("4", message_id="public", private=False),
            message("4", message_id="unsigned", signed=False),
            message(f"rv  {code} 4", message_id="spaces"),
            message(f"rv {code} 4 ", message_id="trailing"),
            message(f"RV {code} 4", message_id="uppercase"),
            message("hello", message_id="unrelated"),
        )
        for incoming in cases:
            await coordinator.handle_message(incoming)

        self.assertEqual(coordinator.active_round.vote_count, 0)  # type: ignore[union-attr]
        self.assertEqual(len(transport.private_messages), 4)
        self.assertTrue(
            all("one number from 1 to 5" in content for _, content in transport.private_messages)
        )
        self.assertEqual(
            sum(content.startswith("Invalid vote.") for _, content in transport.private_messages),
            3,
        )
        reasons = {event.fields["reason"] for event in events.named("vote_rejected")}
        self.assertEqual(
            reasons,
            {"public_message", "unsigned_message", "malformed_command"},
        )
        self.assertEqual(events.named("message_ignored"), [])

    async def test_public_mesh_message_is_emitted_but_never_counted(self) -> None:
        coordinator, _, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        await self.open_round(coordinator, clock)

        await coordinator.handle_message(
            message(
                "hello from #mesh",
                peer="public-peer-1234",
                message_id="public-message-1",
                private=False,
                nickname="Nearby phone",
                timestamp=1_723_000_000.25,
            )
        )

        self.assertEqual(coordinator.active_round.vote_count, 0)  # type: ignore[union-attr]
        self.assertEqual(transport.private_messages, [])
        observed = events.named("public_message_observed")
        self.assertEqual(len(observed), 1)
        self.assertEqual(
            dict(observed[0].fields),
            {
                "peer_id": "public-peer-1234",
                "nickname": "Nearby phone",
                "message_id": "public-message-1",
                "public_content": "hello from #mesh",
                "message_timestamp": 1_723_000_000.25,
                "authenticated": True,
            },
        )

    async def test_single_number_is_primary_and_coded_form_stays_compatible(self) -> None:
        coordinator, _, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        code = await self.open_round(coordinator, clock)

        await coordinator.handle_message(
            message(" 4\n", peer="primary", message_id="primary")
        )
        await coordinator.handle_message(
            message(f"rv {code} 2", peer="legacy", message_id="legacy")
        )

        self.assertEqual(coordinator.active_round.vote_count, 2)  # type: ignore[union-attr]
        self.assertEqual(
            transport.private_messages,
            [("primary", "Recorded 4★"), ("legacy", "Recorded 2★")],
        )

    async def test_structured_client_registers_and_receives_waiting_state(self) -> None:
        coordinator, _, transport, _, events = self.make_coordinator(
            selection=SelectionObservation.waiting("no_selection")
        )

        await coordinator.handle_message(
            message(
                "rv-client 1",
                peer="ios-peer",
                message_id="hello",
                nickname="Alice",
            )
        )

        self.assertEqual(len(transport.private_messages), 1)
        peer_id, content = transport.private_messages[0]
        self.assertEqual(peer_id, "ios-peer")
        self.assertEqual(
            structured_payload(content),
            {
                "type": "poll",
                "state": "waiting",
                "session": "TESTHOST",
                "version": 0,
            },
        )
        self.assertEqual(
            dict(events.named("client_registered")[0].fields),
            {
                "peer_id": "ios-peer",
                "nickname": "Alice",
                "client_protocol": 1,
            },
        )
        self.assertEqual(
            dict(events.named("participant_known")[0].fields),
            {
                "peer_id": "ios-peer",
                "nickname": "Alice",
                "client_protocol": 1,
                "code": None,
                "rating": None,
                "vote_revision": 0,
            },
        )

    async def test_structured_client_receives_open_poll_and_restored_vote(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        resolve.target_name = "IMG_2042.jpg"
        resolve.target_comments = "---\nResolveVote votes\nAlice: 4\nBob: 2"
        await self.open_round(coordinator, clock)

        await coordinator.handle_message(
            message(
                "rv-client 1",
                peer="ios-peer",
                message_id="hello",
                nickname="Alice",
            )
        )

        self.assertEqual(
            structured_payload(transport.private_messages[-1][1]),
            {
                "type": "poll",
                "state": "open",
                "code": "K7M4",
                "clip": "IMG_2042.jpg",
                "previous_vote": 4,
                "session": "TESTHOST",
                "version": 1,
            },
        )
        known = events.named("participant_known")[-1].fields
        self.assertEqual(known["rating"], 4)
        self.assertEqual(known["vote_revision"], 0)

    async def test_structured_vote_is_round_bound_and_acknowledged(self) -> None:
        coordinator, resolve, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            grace=0,
        )
        code = await self.open_round(coordinator, clock)
        await coordinator.handle_message(
            message(
                "rv-client 1",
                peer="ios-peer",
                message_id="hello",
                nickname="Alice",
            )
        )
        await coordinator.handle_message(
            message(
                f"rv {code} 5",
                peer="ios-peer",
                message_id="vote-1",
                nickname="Alice",
            )
        )

        self.assertEqual(
            structured_payload(transport.private_messages[-1][1]),
            {
                "type": "vote_ack",
                "code": code,
                "rating": 5,
                "result": "recorded",
            },
        )

        resolve.selection = SelectionObservation.selected("media-b")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))

        poll = structured_payload(transport.private_messages[-1][1])
        self.assertEqual(poll["type"], "poll")
        self.assertEqual(poll["state"], "open")
        self.assertEqual(poll["code"], "P9Q2")
        self.assertEqual(poll["clip"], "media-b.mov")
        self.assertEqual(poll["session"], "TESTHOST")
        self.assertEqual(poll["version"], 2)

    async def test_structured_client_gets_waiting_state_when_selection_clears(self) -> None:
        coordinator, resolve, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            grace=0,
        )
        await self.open_round(coordinator, clock)
        await coordinator.handle_message(
            message(
                "rv-client 1",
                peer="ios-peer",
                message_id="hello",
                nickname="Alice",
            )
        )
        transport.private_messages.clear()

        resolve.selection = SelectionObservation.waiting("no_selection")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))
        await coordinator.poll_once(clock.set(4.0))

        self.assertEqual(len(transport.private_messages), 1)
        self.assertEqual(
            structured_payload(transport.private_messages[0][1]),
            {
                "type": "poll",
                "state": "waiting",
                "session": "TESTHOST",
                "version": 2,
            },
        )

    async def test_structured_wrong_round_gets_error_then_current_state(self) -> None:
        coordinator, _, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        await self.open_round(coordinator, clock)
        await coordinator.handle_message(
            message(
                "rv-client 1",
                peer="ios-peer",
                message_id="hello",
                nickname="Alice",
            )
        )
        transport.private_messages.clear()

        await coordinator.handle_message(
            message(
                "rv Z9Z9 3",
                peer="ios-peer",
                message_id="stale-vote",
                nickname="Alice",
            )
        )

        self.assertEqual(len(transport.private_messages), 2)
        self.assertEqual(
            structured_payload(transport.private_messages[0][1]),
            {"type": "error", "code": "wrong_round"},
        )
        current = structured_payload(transport.private_messages[1][1])
        self.assertEqual(current["type"], "poll")
        self.assertEqual(current["state"], "open")
        self.assertEqual(current["code"], "K7M4")

    async def test_structured_invalid_vote_gets_error_then_current_state(self) -> None:
        coordinator, _, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        await self.open_round(coordinator, clock)
        await coordinator.handle_message(
            message(
                "rv-client 1",
                peer="ios-peer",
                message_id="hello",
                nickname="Alice",
            )
        )
        transport.private_messages.clear()

        await coordinator.handle_message(
            message(
                "rv K7M4 9",
                peer="ios-peer",
                message_id="bad-vote",
                nickname="Alice",
            )
        )

        self.assertEqual(
            structured_payload(transport.private_messages[0][1]),
            {"type": "error", "code": "invalid_vote"},
        )
        self.assertEqual(
            structured_payload(transport.private_messages[1][1])["state"],
            "open",
        )

    async def test_structured_vote_without_poll_reports_waiting_state(self) -> None:
        coordinator, _, transport, _, _ = self.make_coordinator(
            selection=SelectionObservation.waiting("no_selection")
        )
        await coordinator.handle_message(
            message(
                "rv-client 1",
                peer="ios-peer",
                message_id="hello",
                nickname="Alice",
            )
        )
        transport.private_messages.clear()

        await coordinator.handle_message(
            message(
                "5",
                peer="ios-peer",
                message_id="early-vote",
                nickname="Alice",
            )
        )

        self.assertEqual(
            [structured_payload(content) for _, content in transport.private_messages],
            [
                {"type": "error", "code": "no_active_poll"},
                {
                    "type": "poll",
                    "state": "waiting",
                    "session": "TESTHOST",
                    "version": 0,
                },
            ],
        )

    async def test_malformed_client_protocol_never_registers(self) -> None:
        coordinator, _, transport, _, events = self.make_coordinator()

        await coordinator.handle_message(
            message(
                "rv-client 2",
                peer="future-client",
                message_id="hello",
                nickname="Future",
            )
        )

        self.assertEqual(
            transport.private_messages,
            [("future-client", "Unsupported ResolveVote app protocol.")],
        )
        self.assertEqual(events.named("client_registered"), [])
        self.assertEqual(
            events.named("vote_rejected")[-1].fields["reason"],
            "unsupported_client_protocol",
        )

    async def test_vote_event_includes_voter_nickname_and_change_kind(self) -> None:
        coordinator, _, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        await self.open_round(coordinator, clock)

        await coordinator.handle_message(
            message("4", peer="abc12345", message_id="first", nickname="Alice")
        )
        await coordinator.handle_message(
            message("2", peer="abc12345", message_id="second", nickname="Alice")
        )

        recorded = events.named("vote_recorded")
        self.assertEqual(
            [event.fields["nickname"] for event in recorded],
            ["Alice", "Alice"],
        )
        self.assertEqual(
            [event.fields["updated"] for event in recorded],
            [False, True],
        )
        clients = events.named("round_snapshot")[-1].fields["clients"]
        self.assertEqual(
            clients,
            (
                {
                    "peer_id": "abc12345",
                    "nickname": "Alice",
                    "rating": 2,
                    "vote_revision": 2,
                },
            ),
        )

    async def test_private_dm_opts_in_and_receives_next_round_notification(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.waiting("no_selection")
        )

        await coordinator.handle_message(
            message("hello", peer="participant", message_id="hello")
        )
        self.assertEqual(
            transport.private_messages,
            [
                (
                    "participant",
                    "No ResolveVote poll is open right now. "
                    "I'll DM you when the next poll starts.",
                )
            ],
        )

        resolve.selection = SelectionObservation.selected("media-a")
        await coordinator.poll_once(clock.set(0.0))
        await coordinator.poll_once(clock.set(1.0))

        self.assertEqual(len(transport.private_messages), 2)
        self.assertEqual(transport.private_messages[-1][0], "participant")
        self.assertIn("Voting is open for “media-a.mov”", transport.private_messages[-1][1])
        self.assertNotIn("K7M4", transport.private_messages[-1][1])
        self.assertIn("one number from 1 to 5", transport.private_messages[-1][1])
        self.assertEqual(
            [event.fields["kind"] for event in events.named("participant_notice_queued")],
            ["vote_guidance", "round_opened"],
        )

    async def test_voter_receives_private_notification_for_following_round(self) -> None:
        coordinator, resolve, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            grace=0,
        )
        old_code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, old_code, 4, 1, peer="participant")

        resolve.selection = SelectionObservation.selected("media-b")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))

        private_notices = [
            content
            for peer_id, content in transport.private_messages
            if peer_id == "participant" and "is open" in content
        ]
        self.assertEqual(len(private_notices), 1)
        self.assertIn("Voting is open for “media-b.mov”", private_notices[0])
        self.assertNotIn("P9Q2", private_notices[0])
        self.assertIn("one number from 1 to 5", private_notices[0])

    async def test_wrong_and_expired_codes_do_not_count(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), grace=0
        )
        old_code = await self.open_round(coordinator, clock)
        await coordinator.handle_message(message("rv Z9Z9 4", message_id="wrong"))

        resolve.selection = SelectionObservation.selected("media-b")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))
        await coordinator.handle_message(message(f"rv {old_code} 5", message_id="expired"))

        self.assertEqual(coordinator.active_round.vote_count, 0)  # type: ignore[union-attr]
        reasons = [event.fields["reason"] for event in events.named("vote_rejected")]
        self.assertEqual(reasons, ["wrong_round", "expired_code"])
        self.assertIn("Current clip: “media-a.mov”", transport.private_messages[0][1])
        self.assertIn("Current clip: “media-b.mov”", transport.private_messages[-1][1])
        self.assertNotIn("K7M4", transport.private_messages[0][1])
        self.assertNotIn("P9Q2", transport.private_messages[-1][1])

    async def test_voter_facing_clip_name_is_sanitized_and_shortened(self) -> None:
        coordinator, resolve, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        resolve.target_name = (
            "A very long\nclip name with control\x1b characters and a meaningful "
            "final-suffix.jpeg"
        )
        await self.open_round(coordinator, clock)

        await coordinator.handle_message(
            message("hello", peer="participant", message_id="help")
        )

        guidance = transport.private_messages[-1][1]
        self.assertIn("Current clip: “", guidance)
        self.assertIn("…inal-suffix.jpeg”", guidance)
        self.assertNotIn("\n", guidance)
        self.assertNotIn("\x1b", guidance)
        self.assertNotIn("K7M4", guidance)
        label = guidance.split("“", 1)[1].split("”", 1)[0]
        self.assertLessEqual(len(label), 48)

    async def test_restores_votes_by_nickname_and_updates_one_without_losing_others(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        resolve.target_comments = (
            "Human note\n---\nResolveVote votes\nAlice: 4\nBob: 2"
        )
        await self.open_round(coordinator, clock)

        self.assertEqual(coordinator.active_round.vote_count, 2)  # type: ignore[union-attr]
        self.assertEqual(events.named("votes_restored")[-1].fields["vote_count"], 2)
        restored = events.named("vote_restored")
        self.assertEqual(
            [
                (event.fields["loaded_count"], event.fields["nickname"], event.fields["rating"])
                for event in restored
            ],
            [(1, "Alice", 4), (2, "Bob", 2)],
        )

        await coordinator.handle_message(
            message("5", peer="alice-peer", message_id="alice-update", nickname="Alice")
        )
        self.assertEqual(coordinator.active_round.vote_count, 2)  # type: ignore[union-attr]
        self.assertEqual(transport.private_messages[-1], ("alice-peer", "Updated to 5★"))

        await coordinator.shutdown()

        self.assertEqual(len(resolve.metadata_write_calls), 1)
        _, rating, comments = resolve.metadata_write_calls[0]
        self.assertEqual(rating, 4)
        self.assertEqual(
            comments,
            "Human note\n---\nResolveVote votes\nAlice: 5\nBob: 2",
        )

    async def test_restored_votes_without_changes_do_not_rewrite_metadata(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        resolve.target_comments = "---\nResolveVote votes\nAlice: 4"
        await self.open_round(coordinator, clock)
        await coordinator.shutdown()

        self.assertEqual(resolve.metadata_write_calls, [])
        self.assertEqual(resolve.write_calls, [])
        self.assertEqual(events.named("round_finalized")[-1].fields["outcome"], "unchanged")

    async def test_malformed_history_is_not_overwritten(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        resolve.target_comments = "---\nResolveVote votes\nAlice: not-a-rating"
        await self.open_round(coordinator, clock)
        await coordinator.handle_message(
            message("4", peer="alice-peer", message_id="vote", nickname="Alice")
        )
        await coordinator.shutdown()

        self.assertEqual(resolve.metadata_write_calls, [])
        self.assertEqual(len(resolve.write_calls), 1)
        self.assertEqual(len(events.named("vote_history_invalid")), 1)
        self.assertEqual(len(events.named("vote_history_write_skipped")), 1)

    async def test_latest_vote_replaces_previous_and_duplicate_only_repeats_ack(self) -> None:
        coordinator, _, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        code = await self.open_round(coordinator, clock)
        first = message("2", peer="same-peer", message_id="first")
        await coordinator.handle_message(first)
        await coordinator.handle_message(first)
        await coordinator.handle_message(
            message("5", peer="same-peer", message_id="revision")
        )

        self.assertEqual(coordinator.active_round.vote_count, 1)  # type: ignore[union-attr]
        self.assertEqual(
            transport.private_messages,
            [
                ("same-peer", "Recorded 2★"),
                ("same-peer", "Recorded 2★"),
                ("same-peer", "Updated to 5★"),
            ],
        )
        recorded = events.named("vote_recorded")
        self.assertEqual([event.fields["revision"] for event in recorded], [1, 2])
        self.assertEqual(
            [
                event.fields["processing_latency_seconds"]
                for event in events.named("acknowledgement_queued")
            ],
            [0.0, 0.0, 0.0],
        )
        self.assertEqual(transport.broadcasts, [])

    async def test_repeat_vote_mode_counts_new_messages_from_one_peer(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            minimum=3,
            count_repeat_votes=True,
        )
        code = await self.open_round(coordinator, clock)
        first = message("1", peer="only-device", message_id="vote-1")
        await coordinator.handle_message(first)
        await coordinator.handle_message(first)
        await coordinator.handle_message(
            message("3", peer="only-device", message_id="vote-2")
        )
        await coordinator.handle_message(
            message("5", peer="only-device", message_id="vote-3")
        )

        self.assertEqual(coordinator.active_round.vote_count, 3)  # type: ignore[union-attr]
        self.assertTrue(
            all(
                content.startswith("Recorded ")
                for _, content in transport.private_messages
            )
        )
        recorded = events.named("vote_recorded")
        self.assertEqual(len(recorded), 3)
        self.assertTrue(
            all(event.fields["counted_as_distinct"] for event in recorded)
        )

        await coordinator.shutdown()
        self.assertEqual(resolve.write_calls[0][1], 3)
        self.assertEqual(len(resolve.metadata_write_calls), 1)
        self.assertEqual(
            resolve.metadata_write_calls[0][2],
            "---\nResolveVote votes\nanonymous: 1\nanonymous: 3\nanonymous: 5",
        )

    async def test_repeat_vote_mode_restores_duplicate_names_as_distinct_ballots(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            minimum=1,
            count_repeat_votes=True,
        )
        resolve.target_comments = "---\nResolveVote votes\nck: 2\nck: 5"
        await self.open_round(coordinator, clock)

        self.assertEqual(coordinator.active_round.vote_count, 2)  # type: ignore[union-attr]
        self.assertEqual(events.named("votes_restored")[-1].fields["vote_count"], 2)

        await coordinator.handle_message(
            message("4", peer="one-device", message_id="new", nickname="ck")
        )
        await coordinator.shutdown()

        self.assertEqual(
            resolve.metadata_write_calls[0][2],
            "---\nResolveVote votes\nck: 2\nck: 5\nck: 4",
        )

    async def test_normal_mode_collapses_duplicate_history_to_last_vote(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        resolve.target_comments = "---\nResolveVote votes\nck: 2\nck: 5"
        await self.open_round(coordinator, clock)

        self.assertEqual(coordinator.active_round.vote_count, 1)  # type: ignore[union-attr]
        await coordinator.shutdown()
        finalized = events.named("round_finalized")[-1]
        self.assertEqual(finalized.fields["rating_counts"], (0, 0, 0, 0, 1))

    async def test_one_peer_ack_failure_is_logged_but_does_not_stop_host(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        code = await self.open_round(coordinator, clock)
        transport.private_error = CodedError("bitchat_delivery_failed")

        await self.cast(coordinator, code, 4, 1)
        transport.private_error = None
        await coordinator.shutdown()

        self.assertEqual(coordinator.active_round, None)
        self.assertEqual(resolve.write_calls[0][1], 4)
        self.assertEqual(
            events.named("acknowledgement_failed")[-1].fields["peer_id"],
            "peer-1",
        )

    async def test_delivery_receipt_is_correlated_and_reported_in_round_metrics(self) -> None:
        coordinator, _, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 4, 1)

        clock.set(3.5)
        await coordinator.handle_receipt(
            DeliveryReceipt(
                peer_id="peer-1",
                message_id="outbound-1",
                receipt_type="delivered",
            )
        )
        await coordinator.shutdown()

        delivered = events.named("acknowledgement_delivered")[-1]
        self.assertEqual(delivered.fields["outbound_message_id"], "outbound-1")
        self.assertEqual(delivered.fields["delivery_latency_seconds"], 2.5)
        finalized = events.named("round_finalized")[-1]
        self.assertEqual(finalized.fields["acknowledgements_queued"], 1)
        self.assertEqual(finalized.fields["acknowledgements_delivered"], 1)
        self.assertEqual(finalized.fields["acknowledgements_failed"], 0)
        self.assertEqual(finalized.fields["acknowledgements_expired"], 0)
        self.assertEqual(finalized.fields["acknowledgements_pending"], 0)

    async def test_delivery_receipt_must_match_the_ack_peer(self) -> None:
        coordinator, _, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 4, 1)

        await coordinator.handle_receipt(
            DeliveryReceipt(
                peer_id="different-peer",
                message_id="outbound-1",
                receipt_type="delivered",
            )
        )
        await coordinator.handle_receipt(
            DeliveryReceipt(
                peer_id="peer-1",
                message_id="outbound-1",
                receipt_type="read",
            )
        )

        self.assertEqual(len(events.named("delivery_receipt_rejected")), 1)
        self.assertEqual(len(events.named("delivery_receipt_ignored")), 1)
        self.assertEqual(events.named("acknowledgement_delivered"), [])

    async def test_unresolved_acknowledgement_expires_and_releases_round(self) -> None:
        coordinator, _, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 4, 1)

        await coordinator.advance(clock.set(301.0))
        await coordinator.shutdown()

        expired = events.named("acknowledgement_expired")[-1]
        self.assertEqual(expired.fields["reason"], "receipt_timeout")
        self.assertEqual(expired.fields["outbound_message_id"], "outbound-1")
        finalized = events.named("round_finalized")[-1]
        self.assertEqual(finalized.fields["acknowledgements_expired"], 1)
        self.assertEqual(finalized.fields["acknowledgements_pending"], 0)

    async def test_three_votes_write_half_up_mean_once(self) -> None:
        coordinator, resolve, _, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=3
        )
        code = await self.open_round(coordinator, clock)
        for number, rating in enumerate((3, 4, 4), start=1):
            await self.cast(coordinator, code, rating, number)

        await coordinator.shutdown()
        await coordinator.shutdown()

        self.assertEqual(len(resolve.write_calls), 1)
        self.assertEqual(resolve.write_calls[0][1], 4)

    async def test_finalized_event_contains_vote_statistics(self) -> None:
        coordinator, _, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        code = await self.open_round(coordinator, clock)
        for number, rating in enumerate((1, 4, 4, 5), start=1):
            await self.cast(coordinator, code, rating, number)

        await coordinator.shutdown()

        fields = events.named("round_finalized")[-1].fields
        self.assertEqual(fields["rating_counts"], (1, 0, 0, 2, 1))
        self.assertEqual(fields["rating_sum"], 14)
        self.assertEqual(fields["mean"], 3.5)
        self.assertAlmostEqual(fields["stddev"], 1.5)
        self.assertEqual(fields["median"], 4.0)
        self.assertEqual(fields["modes"], (4,))
        self.assertEqual(fields["rounded_mean"], 4)
        self.assertTrue(fields["outliers_evaluated"])

        snapshots = events.named("round_snapshot")
        self.assertEqual(snapshots[-1].fields["vote_count"], 4)
        self.assertEqual(snapshots[-1].fields["rounded_mean"], 4)
        self.assertAlmostEqual(snapshots[-1].fields["stddev"], 1.5)

    async def test_too_few_votes_leave_resolve_unchanged(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=3
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 5, 1)
        await self.cast(coordinator, code, 5, 2)

        await coordinator.shutdown()

        self.assertEqual(resolve.write_calls, [])
        self.assertFalse(
            any("Rating unchanged" in content for _, content in transport.private_messages)
        )
        self.assertEqual(events.named("round_finalized")[-1].fields["outcome"], "below_minimum")

    async def test_dry_run_calculates_but_never_writes(self) -> None:
        coordinator, resolve, transport, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            minimum=3,
            dry_run=True,
        )
        code = await self.open_round(coordinator, clock)
        for number, rating in enumerate((1, 2, 3), start=1):
            await self.cast(coordinator, code, rating, number)

        await coordinator.shutdown()

        self.assertEqual(resolve.write_calls, [])
        self.assertFalse(
            any("aggregate 2★" in content for _, content in transport.private_messages)
        )
        self.assertEqual(events.named("round_finalized")[-1].fields["outcome"], "dry_run")

    async def test_target_conflict_is_nonfatal_and_next_round_can_open(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1, grace=0
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 5, 1)
        resolve.write_error = ResolveTargetConflict("manually edited")
        resolve.selection = SelectionObservation.selected("media-b")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))

        self.assertEqual(coordinator.active_round.code, "P9Q2")  # type: ignore[union-attr]
        self.assertEqual(events.named("round_finalized")[0].fields["outcome"], "target_conflict")

    async def test_connector_conflict_code_is_nonfatal(self) -> None:
        coordinator, resolve, _, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 5, 1)
        resolve.write_error = CodedError("target_rating_changed")

        await coordinator.shutdown()

        self.assertEqual(len(resolve.write_calls), 1)
        self.assertIsNone(coordinator.active_round)

    async def test_closed_project_target_conflict_does_not_stop_later_rounds(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1, grace=0
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 5, 1)
        resolve.write_error = CodedError("target_project_changed")
        resolve.selection = SelectionObservation.waiting("no_project")

        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))

        self.assertIsNone(coordinator.active_round)
        self.assertEqual(
            events.named("round_finalized")[-1].fields["outcome"],
            "target_conflict",
        )

    async def test_write_rejection_is_fatal_and_never_retried(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 5, 1)
        failure = CodedError("rating_write_rejected")
        resolve.write_error = failure

        with self.assertRaisesRegex(CodedError, "rating_write_rejected"):
            await coordinator.shutdown()
        await coordinator.shutdown(force=True)

        self.assertEqual(len(resolve.write_calls), 1)
        self.assertEqual(events.named("round_finalized")[-1].fields["outcome"], "write_failed")

    async def test_force_shutdown_cancels_without_write(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"), minimum=1
        )
        code = await self.open_round(coordinator, clock)
        await self.cast(coordinator, code, 5, 1)

        await coordinator.shutdown(force=True)

        self.assertEqual(resolve.write_calls, [])
        self.assertIsNone(coordinator.active_round)
        self.assertEqual(len(events.named("round_cancelled")), 1)

    async def test_force_shutdown_stops_dispatch_before_waiting_for_state_lock(self) -> None:
        coordinator, _, transport, _, _ = self.make_coordinator()
        await coordinator.start()
        await coordinator._lock.acquire()
        force = asyncio.create_task(coordinator.shutdown(force=True))
        try:
            await asyncio.sleep(0)
            self.assertEqual(transport.stops, 1)
            self.assertFalse(force.done())
        finally:
            coordinator._lock.release()
        await force

    async def test_transient_capture_failure_enters_waiting_state(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        resolve.capture_error = CodedError("selection_changed")

        await coordinator.poll_once(clock.set(0.0))
        await coordinator.poll_once(clock.set(1.0))

        self.assertIsNone(coordinator.active_round)
        self.assertEqual(events.named("round_open_deferred")[-1].fields["reason"], "selection_changed")

    async def test_selection_cardinality_errors_are_waiting_not_fatal(self) -> None:
        coordinator, resolve, _, clock, events = self.make_coordinator()
        resolve.selection_error = CodedError("multiple_selection")

        observation = await coordinator.poll_once(clock.set(0.0))
        await coordinator.advance(clock.set(1.0))

        self.assertFalse(observation.is_selected)
        self.assertEqual(observation.waiting_reason, "multiple_selection")
        self.assertEqual(events.named("waiting")[-1].fields["reason"], "multiple_selection")

    async def test_transport_lifecycle_and_failures_surface(self) -> None:
        coordinator, _, transport, clock, events = self.make_coordinator()
        transport.reachable_peers = 1
        await coordinator.start()
        await coordinator.start()
        await coordinator.poll_once(clock.set(1.0))
        await coordinator.shutdown()
        self.assertEqual((transport.starts, transport.stops), (1, 1))
        self.assertEqual(len(transport.broadcasts), 1)
        self.assertIn("DM this account to vote", transport.broadcasts[0])

        other, _, bad_transport, _, bad_events = self.make_coordinator()
        bad_transport.start_error = RuntimeError("bluetooth unavailable")
        with self.assertRaisesRegex(RuntimeError, "bluetooth unavailable"):
            await other.start()
        self.assertEqual(events.named("host_started")[0].fields["minimum_votes"], 3)
        self.assertEqual(bad_events.named("transport_failed")[0].fields["operation"], "start")

    async def test_discovery_waits_for_peer_and_sends_three_delayed_messages(self) -> None:
        coordinator, _, transport, clock, events = self.make_coordinator(
            announcements=3
        )
        await coordinator.start()
        self.assertEqual(transport.broadcasts, [])

        transport.reachable_peers = 1
        await coordinator.poll_once(clock.set(0.0))
        await coordinator.poll_once(clock.set(0.99))
        self.assertEqual(transport.broadcasts, [])

        await coordinator.poll_once(clock.set(1.0))
        await coordinator.poll_once(clock.set(14.99))
        self.assertEqual(len(transport.broadcasts), 1)

        await coordinator.poll_once(clock.set(15.0))
        await coordinator.poll_once(clock.set(29.99))
        self.assertEqual(len(transport.broadcasts), 2)

        await coordinator.poll_once(clock.set(30.0))
        await coordinator.poll_once(clock.set(60.0))

        self.assertEqual(len(transport.broadcasts), 3)
        self.assertTrue(
            all(
                "DM this account to vote" in content
                for content in transport.broadcasts
            )
        )
        self.assertTrue(
            all(len(content.encode("utf-8")) <= 64 for content in transport.broadcasts)
        )
        self.assertEqual(len(set(transport.broadcasts)), 3)
        announcements = events.named("discovery_announced")
        self.assertEqual(
            [event.fields["sequence"] for event in announcements],
            [1, 2, 3],
        )
        self.assertEqual(
            [event.fields["delay_seconds"] for event in announcements],
            [1.0, 15.0, 30.0],
        )

    async def test_single_default_discovery_has_no_sequence_marker(self) -> None:
        coordinator, _, transport, clock, events = self.make_coordinator()
        transport.reachable_peers = 1
        await coordinator.start()
        await coordinator.poll_once(clock.set(1.0))
        await coordinator.poll_once(clock.set(30.0))

        self.assertEqual(
            transport.broadcasts,
            ["ResolveVote bot online. DM this account to vote. [rv-host:1]"],
        )
        self.assertEqual(len(events.named("discovery_announced")), 1)

    async def test_public_mesh_is_used_only_for_initial_discovery(self) -> None:
        coordinator, resolve, transport, clock, _ = self.make_coordinator(
            selection=SelectionObservation.selected("media-a"),
            minimum=1,
            grace=0,
            announcements=3,
        )
        transport.reachable_peers = 1
        await coordinator.start()
        old_code = await self.open_round(coordinator, clock)
        await coordinator.handle_message(
            message("hello", peer="participant", message_id="join")
        )
        await self.cast(coordinator, old_code, 4, 1, peer="participant")

        resolve.selection = SelectionObservation.selected("media-b")
        await coordinator.poll_once(clock.set(2.0))
        await coordinator.poll_once(clock.set(3.0))
        await coordinator.poll_once(clock.set(15.0))
        await coordinator.poll_once(clock.set(30.0))

        self.assertEqual(len(transport.broadcasts), 3)
        self.assertTrue(
            all(
                "DM this account to vote" in content
                for content in transport.broadcasts
            )
        )
        private_texts = [content for _, content in transport.private_messages]
        self.assertFalse(any("aggregate 4★" in text for text in private_texts))
        self.assertTrue(
            any("Voting is open for “media-b.mov”" in text for text in private_texts)
        )

    async def test_polling_loop_does_not_stop_transport_under_graceful_write(self) -> None:
        write_started = asyncio.Event()
        write_release = asyncio.Event()
        sleep_started = asyncio.Event()
        sleep_release = asyncio.Event()

        class BlockingResolve(FakeResolve):
            async def set_target_rating(
                self, target: FakeTarget, rating: int
            ) -> FakeChange:
                self.write_calls.append((target, rating))
                write_started.set()
                await write_release.wait()
                return self.change

            async def set_target_rating_and_comments(
                self, target: FakeTarget, rating: int | None, comments: str
            ) -> FakeChange:
                assert rating is not None
                return await self.set_target_rating(target, rating)

        async def sleeper(_seconds: float) -> None:
            sleep_started.set()
            await sleep_release.wait()

        resolve = BlockingResolve(SelectionObservation.selected("media-a"))
        transport = FakeTransport()
        clock = FakeClock()
        coordinator = VotingCoordinator(
            resolve,
            transport,
            clock=clock,
            sleeper=sleeper,
            selection_stable_seconds=0,
            minimum_votes=1,
            code_factory=lambda: "K7M4",
        )
        await coordinator.poll_once(clock.set(0.0))
        await self.cast(coordinator, "K7M4", 4, 1)
        run_task = asyncio.create_task(coordinator.run())
        await sleep_started.wait()

        graceful = asyncio.create_task(coordinator.shutdown(force=False))
        await write_started.wait()
        sleep_release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        self.assertTrue(run_task.done())
        self.assertEqual(transport.stops, 0)

        write_release.set()
        await graceful
        await run_task
        self.assertEqual(transport.stops, 1)

    async def test_cancelled_write_is_reported_as_unknown_not_failed(self) -> None:
        write_started = asyncio.Event()
        write_release = asyncio.Event()

        class BlockingResolve(FakeResolve):
            async def set_target_rating(
                self, target: FakeTarget, rating: int
            ) -> FakeChange:
                self.write_calls.append((target, rating))
                write_started.set()
                await write_release.wait()
                return self.change

            async def set_target_rating_and_comments(
                self, target: FakeTarget, rating: int | None, comments: str
            ) -> FakeChange:
                assert rating is not None
                return await self.set_target_rating(target, rating)

        resolve = BlockingResolve(SelectionObservation.selected("media-a"))
        transport = FakeTransport()
        clock = FakeClock()
        events = EventCollector()
        coordinator = VotingCoordinator(
            resolve,
            transport,
            event_sink=events,
            clock=clock,
            selection_stable_seconds=0,
            minimum_votes=1,
            code_factory=lambda: "K7M4",
        )
        await coordinator.poll_once(clock.set(0.0))
        await self.cast(coordinator, "K7M4", 4, 1)

        graceful = asyncio.create_task(coordinator.shutdown(force=False))
        await write_started.wait()
        graceful.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await graceful

        cancelled = events.named("resolve_write_cancelled")[-1]
        self.assertEqual(cancelled.fields["outcome"], "unknown")
        self.assertTrue(cancelled.fields["write_may_have_completed"])
        self.assertEqual(events.named("resolve_failed"), [])
        self.assertEqual(events.named("round_finalized"), [])

        await coordinator.shutdown(force=True)
        self.assertIsNone(coordinator.active_round)

    async def test_event_diagnostics_never_persist_arbitrary_dm_text(self) -> None:
        coordinator, _, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected("media-a")
        )
        await self.open_round(coordinator, clock)
        secret_text = "my private unrelated secret"
        await coordinator.handle_message(message(secret_text, message_id="secret"))

        all_values = repr([dict(event.fields) for event in events.events])
        self.assertNotIn(secret_text, all_values)
        self.assertEqual(events.named("message_ignored"), [])
        self.assertNotIn(("peer-a", "secret"), coordinator._seen_messages)

    async def test_message_deduplication_cache_is_bounded(self) -> None:
        coordinator, _, _, _, _ = self.make_coordinator()
        with patch("resolve_vote.voting._MAX_TRACKED_MESSAGES", 2):
            for number in range(3):
                await coordinator.handle_message(
                    message("rv K7M4 4", message_id=f"message-{number}")
                )

        self.assertEqual(len(coordinator._seen_messages), 2)
        self.assertNotIn(("peer-a", "message-0"), coordinator._seen_messages)

    async def test_page_warnings_are_forwarded_as_structured_events(self) -> None:
        coordinator, _, _, clock, events = self.make_coordinator(
            selection=SelectionObservation.selected(
                "media-a", warnings=("Selection may be stale outside Media page.",)
            )
        )
        await coordinator.poll_once(clock.set(0.0))
        self.assertEqual(
            events.named("resolve_warning")[0].fields["warning"],
            "Selection may be stale outside Media page.",
        )


if __name__ == "__main__":
    unittest.main()
