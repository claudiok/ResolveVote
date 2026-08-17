from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import stat
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from resolve_vote.bitchat_transport import (
    BitchatAdvertisingError,
    BitchatBluetoothError,
    BitchatDependencyError,
    BitchatDeliveryError,
    BitchatRuntimeError,
    BitchatSessionError,
    BitchatTransport,
    BitchatVersionError,
    REQUIRED_BITCHAT_VERSION,
    _Bindings,
    _load_bindings,
)


class FakeEndpoint:
    def __init__(self, *, advertising: bool = True) -> None:
        self.advertising = advertising
        self.subscribers = 0
        self.start_calls = 0
        self.stop_calls = 0

    def start(self) -> None:
        self.start_calls += 1

    def stop(self) -> None:
        self.stop_calls += 1

    def is_advertising(self) -> bool:
        return self.advertising

    def subscriber_count(self) -> int:
        return self.subscribers


class FakePackageEnvironment:
    def __init__(
        self,
        root: Path,
        *,
        peripheral_supported: bool = True,
        advertising: bool = True,
        scanning: bool = True,
        lease_available: bool = True,
    ) -> None:
        self.root = root
        self.supported = peripheral_supported
        self.endpoint = FakeEndpoint(advertising=advertising)
        self.scanning = scanning
        self.lease_available = lease_available
        self.peripheral_kwargs: dict[str, object] | None = None
        self.raw_transports: list[object] = []
        self.stores: list[object] = []
        self.leases: list[object] = []

        environment = self

        class RuntimePaths:
            def __init__(self, runtime_root: Path) -> None:
                self.root = Path(runtime_root)

            @property
            def state_path(self) -> Path:
                return self.root / "state.json"

            @property
            def radio_pid_path(self) -> Path:
                return self.root / "radio.pid"

            def ensure(self) -> None:
                self.root.mkdir(parents=True, exist_ok=True)

        class Identity:
            peer_id = "0123456789abcdef"

        class StateStore:
            def __init__(self, path: Path) -> None:
                self.path = Path(path)
                self.state = SimpleNamespace(nickname="anon-0000", identity=Identity())
                self.save_calls = 0
                environment.stores.append(self)

            def load(self):
                self.save(self.state)
                self.save_calls = 0
                return self.state

            def save(self, state) -> None:
                self.save_calls += 1
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(state.nickname, encoding="utf-8")

        class ActiveSessionLease:
            def __init__(self, path: Path) -> None:
                self.path = Path(path)
                self.release_calls = 0
                environment.leases.append(self)

            def acquire(self):
                if not environment.lease_available:
                    return False, 4321
                self.path.write_text("1234\n", encoding="utf-8")
                return True, None

            def release(self) -> None:
                self.release_calls += 1
                self.path.unlink(missing_ok=True)

        class BLEChatTransport:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.peripheral_endpoint = kwargs["peripheral_endpoint"]
                self._scanner_running = False
                self.start_calls = 0
                self.stop_calls = 0
                self.stop_error = None
                self.clients: dict[str, object] = {}
                self.public_messages: list[str] = []
                self.private_messages: list[tuple[str, str]] = []
                self.nickname_updates: list[str] = []
                self.notification_calls: list[tuple[str, bytes]] = []
                self.subscribe_calls: list[str] = []
                self.unsubscribe_calls: list[str] = []
                self.known_peers: dict[str, object] = {}
                self._noise_sessions: dict[str, object] = {}
                environment.raw_transports.append(self)

            async def start(self) -> None:
                self.start_calls += 1
                self.peripheral_endpoint.start()
                self._scanner_running = environment.scanning

            async def stop(self) -> None:
                self.stop_calls += 1
                self._scanner_running = False
                self.peripheral_endpoint.stop()
                if self.stop_error is not None:
                    raise self.stop_error

            async def send_public_message(self, content: str) -> None:
                self.public_messages.append(content)

            async def set_nickname(self, nickname: str) -> None:
                self.nickname_updates.append(nickname)

            async def send_private_message(self, peer_id: str, content: str) -> str:
                if peer_id == "missing-peer":
                    raise ValueError("unknown peer")
                self.private_messages.append((peer_id, content))
                return "outbound-id"

            def list_peers(self):
                return [
                    SimpleNamespace(
                        peer_id="peer-one",
                        active_address="test-address",
                    )
                ]

            def authenticate_private_peer(self, noise_key: bytes = b"n" * 32) -> str:
                peer_id = hashlib.sha256(noise_key).hexdigest()[:16]

                class RemoteKey:
                    def public_bytes_raw(self) -> bytes:
                        return noise_key

                self.known_peers[peer_id] = SimpleNamespace(
                    peer_id=peer_id,
                    noise_public_key=noise_key,
                )
                self._noise_sessions[peer_id] = SimpleNamespace(
                    is_established=lambda: True,
                    remote_static_public_key=RemoteKey(),
                )
                return peer_id

            def _enqueue_notification(self, address: str, data: bytes) -> None:
                self.notification_calls.append((address, data))

            async def _handle_peripheral_subscribe(self, address: str) -> None:
                self.subscribe_calls.append(address)

            def _handle_peripheral_unsubscribe(self, address: str) -> None:
                self.unsubscribe_calls.append(address)

        def create_peripheral_endpoint(**kwargs):
            environment.peripheral_kwargs = kwargs
            return environment.endpoint

        self.bindings = _Bindings(
            package_version=REQUIRED_BITCHAT_VERSION,
            StateStore=StateStore,
            RuntimePaths=RuntimePaths,
            ActiveSessionLease=ActiveSessionLease,
            BLEChatTransport=BLEChatTransport,
            peripheral_supported=lambda: environment.supported,
            create_peripheral_endpoint=create_peripheral_endpoint,
            service_uuid="service-uuid",
            characteristic_uuid="characteristic-uuid",
        )


class LazyLoadingTests(unittest.TestCase):
    def test_constructing_adapter_does_not_load_optional_package(self) -> None:
        with patch(
            "resolve_vote.bitchat_transport._load_bindings",
            side_effect=AssertionError("loaded too early"),
        ) as loader:
            BitchatTransport("/tmp/unused-bitchat-identity")
        loader.assert_not_called()

    def test_loads_exact_pinned_module_contract(self) -> None:
        modules = {
            "bitchat_cli": SimpleNamespace(__version__="0.1.0"),
            "bitchat_cli.state": SimpleNamespace(
                StateStore=object, RuntimePaths=object, ActiveSessionLease=object
            ),
            "bitchat_cli.transport": SimpleNamespace(BLEChatTransport=object),
            "bitchat_cli.peripheral": SimpleNamespace(
                peripheral_supported=lambda: True,
                create_peripheral_endpoint=lambda **_kwargs: object(),
            ),
            "bitchat_cli.constants": SimpleNamespace(
                SERVICE_UUID="service", CHARACTERISTIC_UUID="characteristic"
            ),
        }
        with patch(
            "resolve_vote.bitchat_transport.import_module",
            side_effect=lambda name: modules[name],
        ), patch(
            "resolve_vote.bitchat_transport.distribution_version",
            return_value="0.1.0",
        ), patch(
            "resolve_vote.bitchat_transport.sys.version_info", (3, 11, 0)
        ):
            bindings = _load_bindings()

        self.assertEqual(bindings.package_version, "0.1.0")
        self.assertEqual(bindings.service_uuid, "service")
        self.assertEqual(bindings.characteristic_uuid, "characteristic")

    def test_missing_package_has_stable_dependency_error(self) -> None:
        with patch(
            "resolve_vote.bitchat_transport.import_module",
            side_effect=ModuleNotFoundError("bitchat_cli"),
        ):
            with self.assertRaises(BitchatDependencyError) as context:
                _load_bindings()
        self.assertEqual(context.exception.code, "bitchat_dependency_unavailable")

    def test_python_314_is_rejected_with_actionable_dependency_error(self) -> None:
        with patch(
            "resolve_vote.bitchat_transport.sys.version_info", (3, 14, 0)
        ):
            with self.assertRaises(BitchatDependencyError) as context:
                _load_bindings()

        self.assertEqual(context.exception.code, "bitchat_dependency_unavailable")
        self.assertIn("Python 3.11 through 3.13", str(context.exception))
        self.assertIn("python3.11", str(context.exception))

    def test_rejects_unpinned_package_version_before_importing_components(self) -> None:
        package = SimpleNamespace(__version__="0.2.0")
        with patch(
            "resolve_vote.bitchat_transport.import_module", return_value=package
        ), patch(
            "resolve_vote.bitchat_transport.distribution_version",
            return_value="0.2.0",
        ), patch(
            "resolve_vote.bitchat_transport.sys.version_info", (3, 11, 0)
        ):
            with self.assertRaises(BitchatVersionError) as context:
                _load_bindings()
        self.assertEqual(context.exception.code, "bitchat_dependency_version")
        self.assertIn("0.1.0", str(context.exception))


class AdapterContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary_directory = TemporaryDirectory()
        self.root = Path(self.temporary_directory.name) / "identity"

    async def asyncTearDown(self) -> None:
        self.temporary_directory.cleanup()

    async def test_starts_only_ble_transport_and_macos_peripheral(self) -> None:
        environment = FakePackageEnvironment(self.root)
        received = []
        adapter = BitchatTransport(
            self.root,
            scan_interval=1.25,
            advertising_timeout=0,
            _bindings=environment.bindings,
        )

        await adapter.start(received.append)

        raw = environment.raw_transports[0]
        self.assertEqual(adapter.peer_id, "0123456789abcdef")
        self.assertEqual(adapter.nickname, "ResolveVote")
        self.assertEqual(raw.kwargs["nickname"], "ResolveVote")
        self.assertEqual(raw.kwargs["scan_interval"], 1.25)
        self.assertFalse(raw.kwargs["background_mode"])
        self.assertTrue(callable(raw.kwargs["peer_log"]))
        self.assertTrue(callable(raw.kwargs["receipt_log"]))
        self.assertEqual(
            set(raw.kwargs),
            {
                "identity",
                "nickname",
                "system_log",
                "message_log",
                "peer_log",
                "private_message_log",
                "receipt_log",
                "scan_interval",
                "background_mode",
                "peripheral_endpoint",
                "file_runtime_paths",
            },
        )
        self.assertEqual(
            environment.peripheral_kwargs["service_uuid"], "service-uuid"
        )
        self.assertEqual(
            environment.peripheral_kwargs["characteristic_uuid"],
            "characteristic-uuid",
        )
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE((self.root / "state.json").stat().st_mode), 0o600
        )

        await adapter.stop()
        self.assertEqual(raw.stop_calls, 1)
        self.assertEqual(environment.leases[0].release_calls, 1)
        self.assertFalse((self.root / "radio.pid").exists())

    async def test_duplicate_peer_announce_is_suppressed_during_cooldown(self) -> None:
        environment = FakePackageEnvironment(self.root)
        system_messages: list[str] = []
        adapter = BitchatTransport(
            self.root,
            advertising_timeout=0,
            system_log=system_messages.append,
            _bindings=environment.bindings,
        )
        await adapter.start(lambda _message: None)
        raw = environment.raw_transports[0]
        peer = SimpleNamespace(peer_id="7d650325508b490d")

        raw.kwargs["peer_log"](peer)
        raw.kwargs["peer_log"](peer)
        await asyncio.sleep(0.01)

        self.assertEqual(raw.nickname_updates, ["ResolveVote"])
        self.assertTrue(
            any("Sent reciprocal signed announce" in item for item in system_messages)
        )
        await adapter.stop()

    async def test_peer_announce_is_reciprocated_again_after_app_relaunch(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root,
            advertising_timeout=0,
            _bindings=environment.bindings,
        )
        await adapter.start(lambda _message: None)
        raw = environment.raw_transports[0]
        peer = SimpleNamespace(peer_id="7d650325508b490d")

        with patch(
            "resolve_vote.bitchat_transport."
            "_RECIPROCAL_ANNOUNCE_COOLDOWN_SECONDS",
            0.0,
        ):
            raw.kwargs["peer_log"](peer)
            await asyncio.sleep(0.01)
            # A relaunched iOS app keeps this peer ID but announces again with
            # an empty in-memory peer registry. It must receive the host's
            # signed announcement again without restarting the Mac host.
            raw.kwargs["peer_log"](peer)
            await asyncio.sleep(0.01)

        self.assertEqual(raw.nickname_updates, ["ResolveVote", "ResolveVote"])
        await adapter.stop()

    async def test_inbound_file_handlers_are_disabled_before_transport_starts(self) -> None:
        environment = FakePackageEnvironment(self.root)
        system_messages: list[str] = []
        adapter = BitchatTransport(
            self.root,
            advertising_timeout=0,
            system_log=system_messages.append,
            _bindings=environment.bindings,
        )
        await adapter.start(lambda _message: None)
        raw = environment.raw_transports[0]

        await raw._handle_file_transfer(object())
        await raw._handle_private_file_payload(
            "peer-one", b"untrusted", datetime.now(timezone.utc)
        )

        self.assertEqual(
            system_messages,
            [
                "Ignored an inbound public file transfer.",
                "Ignored an inbound private file transfer.",
            ],
        )
        self.assertFalse((self.root / "files").exists())
        await adapter.stop()

    async def test_nickname_override_is_persisted(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root,
            nickname="Voting Desk",
            advertising_timeout=0,
            _bindings=environment.bindings,
        )
        await adapter.start(lambda _message: None)

        self.assertEqual(adapter.nickname, "Voting Desk")
        self.assertEqual(environment.stores[0].state.nickname, "Voting Desk")
        self.assertEqual(environment.stores[0].save_calls, 1)
        await adapter.stop()

    async def test_forwards_verified_public_and_private_messages_asynchronously(self) -> None:
        environment = FakePackageEnvironment(self.root)
        messages = []
        got_messages = asyncio.Event()

        async def handler(message) -> None:
            messages.append(message)
            if len(messages) == 2:
                got_messages.set()

        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        await adapter.start(handler)
        raw = environment.raw_transports[0]
        timestamp = datetime(2026, 8, 17, 12, 0, tzinfo=timezone.utc)

        raw.kwargs["message_log"](
            "Public Peer", "hello", timestamp, "peer-public", "public-id"
        )
        private_peer_id = raw.authenticate_private_peer()
        raw.kwargs["private_message_log"](
            "Private Peer", "rv K7M4 4", timestamp, private_peer_id, "private-id"
        )
        await asyncio.wait_for(got_messages.wait(), timeout=1)

        public, private = messages
        self.assertEqual(public.peer_id, "peer-public")
        self.assertEqual(public.message_id, "public-id")
        self.assertFalse(public.is_private)
        self.assertTrue(public.signed)
        self.assertEqual(public.timestamp, timestamp.timestamp())
        self.assertEqual(private.peer_id, private_peer_id)
        self.assertEqual(private.content, "rv K7M4 4")
        self.assertTrue(private.is_private)
        self.assertTrue(private.signed)
        await adapter.stop()

    async def test_private_message_requires_noise_key_to_match_signed_peer(self) -> None:
        environment = FakePackageEnvironment(self.root)
        messages = []
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        await adapter.start(messages.append)
        raw = environment.raw_transports[0]
        peer_id = raw.authenticate_private_peer(b"a" * 32)
        raw._noise_sessions[peer_id].remote_static_public_key = SimpleNamespace(
            public_bytes_raw=lambda: b"b" * 32
        )

        raw.kwargs["private_message_log"](
            "Impostor",
            "rv K7M4 5",
            datetime.now(timezone.utc),
            peer_id,
            "forged-id",
        )
        await asyncio.sleep(0)

        self.assertEqual(messages, [])
        await adapter.stop()

    async def test_forwards_authenticated_delivery_receipts(self) -> None:
        environment = FakePackageEnvironment(self.root)
        receipts = []
        got_receipt = asyncio.Event()

        async def receipt_handler(receipt) -> None:
            receipts.append(receipt)
            got_receipt.set()

        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        adapter.set_receipt_handler(receipt_handler)
        await adapter.start(lambda _message: None)
        raw = environment.raw_transports[0]
        peer_id = raw.authenticate_private_peer()
        timestamp = datetime(2026, 8, 17, 12, 0, tzinfo=timezone.utc)

        raw.kwargs["receipt_log"](
            peer_id, "delivered", "outbound-id", timestamp
        )
        await asyncio.wait_for(got_receipt.wait(), timeout=1)

        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].peer_id, peer_id)
        self.assertEqual(receipts[0].receipt_type, "delivered")
        self.assertEqual(receipts[0].message_id, "outbound-id")
        self.assertEqual(receipts[0].timestamp, timestamp.timestamp())
        await adapter.stop()

    async def test_message_handler_failure_becomes_a_fatal_runtime_failure(self) -> None:
        environment = FakePackageEnvironment(self.root)

        async def broken_handler(_message) -> None:
            raise RuntimeError("coordinator broke")

        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        await adapter.start(broken_handler)
        raw = environment.raw_transports[0]
        private_peer_id = raw.authenticate_private_peer()
        timestamp = datetime(2026, 8, 17, 12, 0, tzinfo=timezone.utc)
        raw.kwargs["private_message_log"](
            "Peer", "rv K7M4 4", timestamp, private_peer_id, "private-id"
        )

        with self.assertRaises(BitchatRuntimeError):
            await asyncio.wait_for(adapter.wait_failure(), timeout=1)
        await adapter.stop()

    async def test_broadcast_private_send_and_peer_listing_delegate_to_ble(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        await adapter.start(lambda _message: None)

        await adapter.broadcast("poll open")
        message_id = await adapter.send_private("peer-one", "Recorded 4★")

        raw = environment.raw_transports[0]
        self.assertEqual(raw.public_messages, ["poll open"])
        self.assertEqual(raw.private_messages, [("peer-one", "Recorded 4★")])

        with self.assertRaises(BitchatDeliveryError):
            await adapter.send_private("missing-peer", "Recorded 4★")
        self.assertEqual(message_id, "outbound-id")
        self.assertEqual(adapter.list_peers()[0].peer_id, "peer-one")
        self.assertFalse(adapter.has_reachable_peers())
        raw.clients["test-address"] = SimpleNamespace(is_connected=True)
        self.assertTrue(adapter.has_reachable_peers())
        raw.clients.clear()
        environment.endpoint.subscribers = 1
        self.assertTrue(adapter.has_reachable_peers())
        await adapter.stop()

    async def test_private_peripheral_wiring_is_contained_in_adapter(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        await adapter.start(lambda _message: None)
        raw = environment.raw_transports[0]
        callbacks = environment.peripheral_kwargs

        callbacks["on_write"]("peripheral:a", b"packet")
        with patch(
            "resolve_vote.bitchat_transport._SUBSCRIBE_ANNOUNCE_DELAY_SECONDS",
            0.0,
        ):
            callbacks["on_subscribe"]("peripheral:a")
            await asyncio.sleep(0.01)
        callbacks["on_unsubscribe"]("peripheral:a")

        self.assertEqual(raw.notification_calls, [("peripheral:a", b"packet")])
        self.assertEqual(raw.subscribe_calls, ["peripheral:a"])
        self.assertEqual(raw.unsubscribe_calls, ["peripheral:a"])
        await adapter.stop()

    async def test_unavailable_peripheral_is_a_connection_failure(self) -> None:
        environment = FakePackageEnvironment(self.root, peripheral_supported=False)
        adapter = BitchatTransport(self.root, _bindings=environment.bindings)

        with self.assertRaises(BitchatBluetoothError) as context:
            await adapter.start(lambda _message: None)

        self.assertEqual(context.exception.code, "bitchat_bluetooth_unavailable")
        self.assertEqual(environment.raw_transports, [])

    async def test_advertising_timeout_stops_ble_and_releases_lease(self) -> None:
        environment = FakePackageEnvironment(self.root, advertising=False)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )

        with self.assertRaises(BitchatAdvertisingError) as context:
            await adapter.start(lambda _message: None)

        self.assertEqual(context.exception.code, "bitchat_advertising_failed")
        self.assertEqual(environment.raw_transports[0].stop_calls, 1)
        self.assertEqual(environment.leases[0].release_calls, 1)

    async def test_scanning_timeout_is_a_bluetooth_failure(self) -> None:
        environment = FakePackageEnvironment(self.root, scanning=False)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )

        with self.assertRaises(BitchatBluetoothError):
            await adapter.start(lambda _message: None)

        self.assertEqual(environment.raw_transports[0].stop_calls, 1)

    async def test_session_collision_has_stable_error_and_does_not_start_ble(self) -> None:
        environment = FakePackageEnvironment(self.root, lease_available=False)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )

        with self.assertRaises(BitchatSessionError) as context:
            await adapter.start(lambda _message: None)

        self.assertEqual(context.exception.code, "bitchat_session_in_use")
        self.assertIn("other Mac Bitchat", str(context.exception))
        self.assertEqual(environment.raw_transports, [])

    async def test_fatal_scan_log_is_exposed_to_host(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        await adapter.start(lambda _message: None)
        raw = environment.raw_transports[0]

        raw.kwargs["system_log"]("Failed to start BLE scan: permission denied")

        with self.assertRaises(BitchatBluetoothError):
            await asyncio.wait_for(adapter.wait_failure(), timeout=1)
        with self.assertRaises(BitchatBluetoothError):
            await adapter.broadcast("will not send")
        await adapter.stop()

    async def test_completed_scan_task_is_a_fatal_bluetooth_failure(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        with patch(
            "resolve_vote.bitchat_transport._WATCHDOG_INTERVAL_SECONDS", 0.001
        ):
            await adapter.start(lambda _message: None)
            raw = environment.raw_transports[0]
            completed = asyncio.create_task(asyncio.sleep(0))
            await completed
            raw._scan_task = completed

            with self.assertRaises(BitchatBluetoothError) as context:
                await asyncio.wait_for(adapter.wait_failure(), timeout=1)

        self.assertIn("scan task stopped", str(context.exception))
        await adapter.stop()

    async def test_completed_package_workers_are_fatal_runtime_failures(self) -> None:
        for attribute, label in (
            ("_notification_workers", "notification"),
            ("_connect_workers", "connection"),
        ):
            with self.subTest(attribute=attribute):
                environment = FakePackageEnvironment(self.root)
                adapter = BitchatTransport(
                    self.root,
                    advertising_timeout=0,
                    _bindings=environment.bindings,
                )
                with patch(
                    "resolve_vote.bitchat_transport._WATCHDOG_INTERVAL_SECONDS",
                    0.001,
                ):
                    await adapter.start(lambda _message: None)
                    raw = environment.raw_transports[0]
                    completed = asyncio.create_task(asyncio.sleep(0))
                    await completed
                    setattr(raw, attribute, [completed])

                    with self.assertRaises(BitchatRuntimeError) as context:
                        await asyncio.wait_for(adapter.wait_failure(), timeout=1)

                self.assertIn(f"{label} worker stopped", str(context.exception))
                await adapter.stop()

    async def test_watchdog_allows_compatible_transport_without_private_tasks(
        self,
    ) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        with patch(
            "resolve_vote.bitchat_transport._WATCHDOG_INTERVAL_SECONDS", 0.001
        ):
            await adapter.start(lambda _message: None)
            await asyncio.sleep(0.005)
            adapter.raise_if_failed()
        await adapter.stop()

    async def test_stop_failure_is_a_stable_runtime_error_and_releases_lease(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(
            self.root, advertising_timeout=0, _bindings=environment.bindings
        )
        await adapter.start(lambda _message: None)
        environment.raw_transports[0].stop_error = RuntimeError("radio stop failed")

        with self.assertRaises(BitchatRuntimeError):
            await adapter.stop()

        self.assertEqual(environment.leases[0].release_calls, 1)
        self.assertFalse((self.root / "radio.pid").exists())

    async def test_send_before_start_has_stable_runtime_error(self) -> None:
        environment = FakePackageEnvironment(self.root)
        adapter = BitchatTransport(self.root, _bindings=environment.bindings)
        with self.assertRaises(BitchatRuntimeError):
            await adapter.broadcast("not running")


if __name__ == "__main__":
    unittest.main()
