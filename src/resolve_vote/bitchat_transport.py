"""Optional, BLE-only adapter for the pinned ``bitchat4agents`` package.

This module deliberately imports no Bitchat modules at import time.  The normal
Resolve connector therefore remains usable on Python 3.10 and without the
optional dependency installed.  All accesses to the package's private
peripheral hooks live in this one adapter and are contract-tested against the
0.1.0 API.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version as distribution_version
import inspect
from pathlib import Path
import sys
from typing import Any, Awaitable, Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from .voting import DeliveryReceipt, IncomingMessage


REQUIRED_BITCHAT_VERSION = "0.1.0"
MINIMUM_BITCHAT_PYTHON = (3, 11)
MAXIMUM_BITCHAT_PYTHON_EXCLUSIVE = (3, 14)
_SUBSCRIBE_ANNOUNCE_DELAY_SECONDS = 0.4
_WATCHDOG_INTERVAL_SECONDS = 0.5
# A peer can relaunch while this Mac host keeps running.  The relaunched app
# retains its cryptographic peer ID but loses its in-memory peer registry, so it
# needs another copy of our signed ANNOUNCE.  Rate-limit reciprocal announces
# only long enough to break an announce feedback loop; do not suppress a peer
# for the lifetime of the host process.
_RECIPROCAL_ANNOUNCE_COOLDOWN_SECONDS = 2.0


class BitchatTransportError(RuntimeError):
    """Base class for failures surfaced by the optional BLE transport."""

    code = "bitchat_transport_error"


class BitchatDependencyError(BitchatTransportError):
    """The pinned optional package or one of its imports is unavailable."""

    code = "bitchat_dependency_unavailable"


class BitchatVersionError(BitchatDependencyError):
    """The installed Bitchat package is not the contract-tested version."""

    code = "bitchat_dependency_version"


class BitchatBluetoothError(BitchatTransportError):
    """Bluetooth scanning or macOS peripheral support is unavailable."""

    code = "bitchat_bluetooth_unavailable"


class BitchatAdvertisingError(BitchatTransportError):
    """The Mac could not begin advertising the Bitchat service."""

    code = "bitchat_advertising_failed"


class BitchatSessionError(BitchatTransportError):
    """Another process owns this adapter's BLE session lease."""

    code = "bitchat_session_in_use"


class BitchatRuntimeError(BitchatTransportError):
    """A running Bitchat transport operation failed."""

    code = "bitchat_runtime_error"


class BitchatDeliveryError(BitchatTransportError):
    """A message could not reach one peer; the BLE host can keep running."""

    code = "bitchat_delivery_failed"
    fatal = False


def require_supported_bitchat_python() -> None:
    """Reject interpreters unsupported by the pinned native dependencies."""

    version = sys.version_info[:2]
    if not (
        MINIMUM_BITCHAT_PYTHON
        <= version
        < MAXIMUM_BITCHAT_PYTHON_EXCLUSIVE
    ):
        raise BitchatDependencyError(
            "Bitchat hosting requires Python 3.11 through 3.13; the pinned "
            "dependency stack does not currently provide Python 3.14 macOS "
            "wheels. Create the host environment with python3.11, python3.12, "
            "or python3.13."
        )


@dataclass(frozen=True, slots=True)
class _Bindings:
    package_version: str
    StateStore: type[Any]
    RuntimePaths: type[Any]
    ActiveSessionLease: type[Any]
    BLEChatTransport: type[Any]
    peripheral_supported: Callable[[], bool]
    create_peripheral_endpoint: Callable[..., Any]
    service_uuid: str
    characteristic_uuid: str


def _load_bindings() -> _Bindings:
    """Load and validate the exact Bitchat package contract lazily."""

    require_supported_bitchat_python()

    try:
        package = import_module("bitchat_cli")
    except ImportError as exc:
        raise BitchatDependencyError(
            "Bitchat support is not installed; install ResolveVote with the "
            "'bitchat' extra."
        ) from exc

    discovered_versions: list[str] = []
    module_version = getattr(package, "__version__", None)
    if module_version:
        discovered_versions.append(str(module_version))
    try:
        discovered_versions.append(str(distribution_version("bitchat4agents")))
    except PackageNotFoundError:
        pass

    if not discovered_versions:
        raise BitchatVersionError(
            "Could not verify the installed bitchat4agents version; "
            f"ResolveVote requires exactly {REQUIRED_BITCHAT_VERSION}."
        )
    mismatched = next(
        (item for item in discovered_versions if item != REQUIRED_BITCHAT_VERSION),
        None,
    )
    if mismatched is not None:
        raise BitchatVersionError(
            f"Unsupported bitchat4agents version {mismatched!r}; ResolveVote "
            f"requires exactly {REQUIRED_BITCHAT_VERSION}."
        )

    try:
        state_module = import_module("bitchat_cli.state")
        transport_module = import_module("bitchat_cli.transport")
        peripheral_module = import_module("bitchat_cli.peripheral")
        constants_module = import_module("bitchat_cli.constants")
        return _Bindings(
            package_version=REQUIRED_BITCHAT_VERSION,
            StateStore=state_module.StateStore,
            RuntimePaths=state_module.RuntimePaths,
            ActiveSessionLease=state_module.ActiveSessionLease,
            BLEChatTransport=transport_module.BLEChatTransport,
            peripheral_supported=peripheral_module.peripheral_supported,
            create_peripheral_endpoint=peripheral_module.create_peripheral_endpoint,
            service_uuid=str(constants_module.SERVICE_UUID),
            characteristic_uuid=str(constants_module.CHARACTERISTIC_UUID),
        )
    except Exception as exc:
        raise BitchatDependencyError(
            "The installed bitchat4agents package does not expose the "
            "contract expected by ResolveVote."
        ) from exc


MessageHandler = Callable[["IncomingMessage"], Awaitable[None] | None]
ReceiptHandler = Callable[["DeliveryReceipt"], Awaitable[None] | None]
SystemLogger = Callable[[str], None]


class BitchatTransport:
    """BLE mesh transport backed only by ``bitchat4agents``' BLE components.

    ``identity_root`` contains the persistent cryptographic identity and the
    package's runtime lease.  Incoming message bodies are delivered to the
    caller but are never written by this adapter.
    """

    def __init__(
        self,
        identity_root: str | Path,
        *,
        nickname: str | None = None,
        scan_interval: float = 5.0,
        advertising_timeout: float = 5.0,
        system_log: SystemLogger | None = None,
        _bindings: _Bindings | None = None,
    ) -> None:
        if scan_interval <= 0:
            raise ValueError("scan_interval must be greater than zero")
        if advertising_timeout < 0:
            raise ValueError("advertising_timeout cannot be negative")
        self.identity_root = Path(identity_root).expanduser()
        self._nickname_override = nickname.strip() if nickname else None
        self.scan_interval = float(scan_interval)
        self.advertising_timeout = float(advertising_timeout)
        self._external_system_log = system_log
        self._bindings_override = _bindings

        self.peer_id: str | None = None
        self.nickname: str | None = None
        self._transport: Any | None = None
        self._endpoint: Any | None = None
        self._lease: Any | None = None
        self._handler: MessageHandler | None = None
        self._receipt_handler: ReceiptHandler | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._message_queue: asyncio.Queue[Any] | None = None
        self._dispatch_task: asyncio.Task[None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._failure_future: asyncio.Future[BitchatTransportError] | None = None
        self._fatal_error: BitchatTransportError | None = None
        self._pending_subscriptions: dict[str, asyncio.TimerHandle] = {}
        self._reciprocal_announce_times: dict[str, float] = {}
        self._reciprocal_announce_tasks: set[asyncio.Task[None]] = set()
        self._started = False
        self._stopping = False

    async def start(self, handler: MessageHandler) -> None:
        """Load the optional package, start scanning/advertising, then return."""

        if self._started:
            raise BitchatRuntimeError("The Bitchat transport is already running.")

        bindings = self._bindings_override or _load_bindings()
        try:
            supported = bindings.peripheral_supported()
        except Exception as exc:
            raise BitchatBluetoothError(
                "Could not inspect macOS Bluetooth peripheral support."
            ) from exc
        if not supported:
            raise BitchatBluetoothError(
                "Bitchat hosting needs macOS Bluetooth peripheral support and "
                "Bluetooth permission."
            )

        self._loop = asyncio.get_running_loop()
        self._handler = handler
        self._message_queue = asyncio.Queue()
        self._failure_future = self._loop.create_future()
        self._fatal_error = None
        self._stopping = False
        self._reciprocal_announce_times.clear()

        runtime = bindings.RuntimePaths(self.identity_root)
        try:
            # Create the leaf with restrictive permissions before the package can
            # write long-term Noise/signing keys into it. ``mode`` may be reduced
            # by umask, but can never make the directory broader than 0700.
            self.identity_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.identity_root.chmod(0o700)
            runtime.ensure()
            lease = bindings.ActiveSessionLease(runtime.radio_pid_path)
            acquired, owner_pid = lease.acquire()
            if not acquired:
                raise BitchatSessionError(
                    "Another ResolveVote Bitchat BLE session is already running"
                    f" (pid {owner_pid}). Close it and any other Mac Bitchat "
                    "client before hosting."
                )
            self._lease = lease
            try:
                Path(runtime.radio_pid_path).chmod(0o600)
            except FileNotFoundError:
                pass

            store = bindings.StateStore(runtime.state_path)
            state = store.load()
            self.peer_id = str(state.identity.peer_id)
            self.nickname = self._nickname_override or "ResolveVote"
            if state.nickname != self.nickname:
                state.nickname = self.nickname
                store.save(state)
            try:
                Path(runtime.state_path).chmod(0o600)
            except FileNotFoundError:
                pass

            transport = bindings.BLEChatTransport(
                identity=state.identity,
                nickname=self.nickname,
                system_log=self._record_system_log,
                message_log=self._on_public_message,
                peer_log=self._on_peer_discovered,
                private_message_log=self._on_private_message,
                receipt_log=self._on_delivery_receipt,
                scan_interval=self.scan_interval,
                background_mode=False,
                peripheral_endpoint=None,
                file_runtime_paths=runtime,
            )
            self._transport = transport
            self._disable_file_receiving(transport)
            endpoint = self._make_peripheral(bindings, transport)
            self._endpoint = endpoint
            transport.peripheral_endpoint = endpoint

            self._dispatch_task = asyncio.create_task(
                self._dispatch_messages(), name="resolve-vote-bitchat-messages"
            )
            await transport.start()
            await self._wait_until_ready()
            self._started = True
            self._watchdog_task = asyncio.create_task(
                self._watchdog(), name="resolve-vote-bitchat-watchdog"
            )
        except BitchatTransportError:
            await self._cleanup_after_failed_start()
            raise
        except Exception as exc:
            await self._cleanup_after_failed_start()
            raise BitchatBluetoothError(
                "Could not start Bitchat BLE. Check Bluetooth permission and "
                "close other Mac Bitchat clients."
            ) from exc

    async def stop(self) -> None:
        """Stop BLE and release the local session lease."""

        self._stopping = True
        self._started = False
        for handle in self._pending_subscriptions.values():
            handle.cancel()
        self._pending_subscriptions.clear()

        reciprocal_tasks = tuple(self._reciprocal_announce_tasks)
        for task in reciprocal_tasks:
            task.cancel()
        if reciprocal_tasks:
            await asyncio.gather(*reciprocal_tasks, return_exceptions=True)
        self._reciprocal_announce_tasks.clear()
        self._reciprocal_announce_times.clear()

        current = asyncio.current_task()
        for task in (self._watchdog_task, self._dispatch_task):
            if task is not None and task is not current:
                task.cancel()
        for task in (self._watchdog_task, self._dispatch_task):
            if task is not None and task is not current:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._watchdog_task = None
        self._dispatch_task = None

        transport, self._transport = self._transport, None
        stop_error: BitchatRuntimeError | None = None
        try:
            if transport is not None:
                try:
                    await transport.stop()
                except Exception as exc:
                    stop_error = BitchatRuntimeError(
                        "Could not stop the Bitchat BLE transport cleanly."
                    )
                    stop_error.__cause__ = exc
        finally:
            self._release_lease()
            self._endpoint = None
            self._handler = None
            self._receipt_handler = None
            self._message_queue = None
            future, self._failure_future = self._failure_future, None
            if future is not None and not future.done():
                future.cancel()
            self._stopping = False
        if stop_error is not None:
            raise stop_error

    async def broadcast(self, content: str) -> None:
        transport = self._require_running()
        try:
            await transport.send_public_message(content)
        except Exception as exc:
            raise BitchatRuntimeError("Could not broadcast the Bitchat message.") from exc

    async def send_private(self, peer_id: str, content: str) -> str:
        transport = self._require_running()
        try:
            return str(await transport.send_private_message(peer_id, content))
        except Exception as exc:
            raise BitchatDeliveryError(
                f"Could not send a private Bitchat message to peer {peer_id}."
            ) from exc

    async def send_public_message(self, content: str) -> None:
        """Package-style alias useful to low-level callers."""

        await self.broadcast(content)

    def set_receipt_handler(self, handler: ReceiptHandler) -> None:
        self._receipt_handler = handler

    async def send_private_message(self, peer_id: str, content: str) -> str:
        """Package-style alias useful to low-level callers."""

        return await self.send_private(peer_id, content)

    def list_peers(self) -> list[Any]:
        if self._transport is None:
            return []
        return list(self._transport.list_peers())

    def has_reachable_peers(self) -> bool:
        """Return whether a public packet has at least one live BLE route."""

        transport = self._transport
        if transport is None:
            return False
        clients = getattr(transport, "clients", {})
        if any(
            bool(getattr(client, "is_connected", True))
            for client in clients.values()
        ):
            return True
        endpoint = self._endpoint
        if endpoint is None:
            return False
        try:
            return int(endpoint.subscriber_count()) > 0
        except Exception:
            return False

    async def wait_failure(self) -> None:
        """Wait until BLE becomes unusable, then raise its stable exception."""

        future = self._failure_future
        if future is None:
            raise BitchatRuntimeError("The Bitchat transport is not running.")
        error = await asyncio.shield(future)
        raise error

    def raise_if_failed(self) -> None:
        if self._fatal_error is not None:
            raise self._fatal_error

    def _make_peripheral(self, bindings: _Bindings, transport: Any) -> Any:
        assert self._loop is not None

        def flush_subscribe(address: str) -> None:
            self._pending_subscriptions.pop(address, None)
            asyncio.create_task(transport._handle_peripheral_subscribe(address))

        def handle_subscribe(address: str) -> None:
            existing = self._pending_subscriptions.pop(address, None)
            if existing is not None:
                existing.cancel()
            self._pending_subscriptions[address] = self._loop.call_later(
                _SUBSCRIBE_ANNOUNCE_DELAY_SECONDS,
                flush_subscribe,
                address,
            )

        def handle_unsubscribe(address: str) -> None:
            existing = self._pending_subscriptions.pop(address, None)
            if existing is not None:
                existing.cancel()
            transport._handle_peripheral_unsubscribe(address)

        return bindings.create_peripheral_endpoint(
            service_uuid=bindings.service_uuid,
            characteristic_uuid=bindings.characteristic_uuid,
            system_log=self._record_system_log,
            on_write=transport._enqueue_notification,
            on_subscribe=handle_subscribe,
            on_unsubscribe=handle_unsubscribe,
            loop=self._loop,
        )

    def _disable_file_receiving(self, transport: Any) -> None:
        """Keep the voting endpoint text-only despite package file support.

        bitchat4agents saves inbound files before invoking its optional file
        callback. Replacing these two private dispatch hooks is therefore the
        only 0.1.0 contract point that prevents arbitrary participant files
        from being written under the host identity directory.
        """

        async def ignore_public_file(_packet: Any) -> None:
            self._record_system_log("Ignored an inbound public file transfer.")

        async def ignore_private_file(
            _peer_id: str,
            _payload: bytes,
            _timestamp: datetime,
        ) -> None:
            self._record_system_log("Ignored an inbound private file transfer.")

        transport._handle_file_transfer = ignore_public_file
        transport._handle_private_file_payload = ignore_private_file

    async def _wait_until_ready(self) -> None:
        assert self._loop is not None
        deadline = self._loop.time() + self.advertising_timeout
        while True:
            self.raise_if_failed()
            advertising = self._endpoint_is_advertising()
            scanning = bool(getattr(self._transport, "_scanner_running", False))
            if advertising and scanning:
                return
            if self._loop.time() >= deadline:
                if not advertising:
                    raise BitchatAdvertisingError(
                        "The Mac did not begin Bitchat BLE advertising. Check "
                        "Bluetooth permission and close other Mac Bitchat clients."
                    )
                raise BitchatBluetoothError(
                    "The Bitchat BLE scanner did not start. Check Bluetooth "
                    "permission and availability."
                )
            await asyncio.sleep(min(0.05, max(0.0, deadline - self._loop.time())))

    async def _watchdog(self) -> None:
        try:
            while self._started:
                await asyncio.sleep(_WATCHDOG_INTERVAL_SECONDS)
                if not self._endpoint_is_advertising():
                    self._set_fatal_error(
                        BitchatAdvertisingError(
                            "Bitchat BLE advertising stopped unexpectedly."
                        )
                    )
                    return
                if not bool(getattr(self._transport, "_scanner_running", False)):
                    self._set_fatal_error(
                        BitchatBluetoothError(
                            "Bitchat BLE scanning stopped unexpectedly."
                        )
                    )
                    return
                task_failure = self._internal_task_failure()
                if task_failure is not None:
                    self._set_fatal_error(task_failure)
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._set_fatal_error(
                BitchatBluetoothError("Could not monitor the Bitchat BLE radio.")
            )
            self._record_system_log(f"BLE watchdog failed: {exc}")

    def _internal_task_failure(self) -> BitchatTransportError | None:
        """Detect a stopped 0.1.0 BLE task without requiring private fields.

        These tasks are intended to live until ``BLEChatTransport.stop()``.
        Compatible fakes or future adapters may omit the private attributes, so
        an absent or non-task-shaped value is deliberately ignored.
        """

        transport = self._transport
        if transport is None:
            return BitchatRuntimeError(
                "The Bitchat BLE transport disappeared while hosting."
            )

        scan_task = getattr(transport, "_scan_task", None)
        if self._task_completed(scan_task):
            return BitchatBluetoothError(
                "The Bitchat BLE scan task stopped unexpectedly."
            )

        for attribute, label in (
            ("_notification_workers", "notification"),
            ("_connect_workers", "connection"),
        ):
            raw_tasks = getattr(transport, attribute, None)
            if raw_tasks is None:
                continue
            try:
                tasks = tuple(raw_tasks)
            except TypeError:
                continue
            if any(self._task_completed(task) for task in tasks):
                return BitchatRuntimeError(
                    f"A Bitchat BLE {label} worker stopped unexpectedly."
                )
        return None

    @staticmethod
    def _task_completed(task: Any) -> bool:
        if task is None:
            return False
        done = getattr(task, "done", None)
        if not callable(done):
            return False
        try:
            completed = bool(done())
        except Exception:
            return False
        if not completed:
            return False

        # Retrieve an exception, if any, so asyncio does not later report that
        # the failed package task's exception was never observed. Completion is
        # fatal whether it returned, failed, or was cancelled unexpectedly.
        cancelled = getattr(task, "cancelled", None)
        try:
            if callable(cancelled) and cancelled():
                return True
            exception = getattr(task, "exception", None)
            if callable(exception):
                exception()
        except (asyncio.CancelledError, Exception):
            pass
        return True

    def _endpoint_is_advertising(self) -> bool:
        try:
            return bool(self._endpoint is not None and self._endpoint.is_advertising())
        except Exception:
            return False

    def _record_system_log(self, message: str) -> None:
        lowered = message.casefold()
        if lowered.startswith("failed to start ble scan") or lowered.startswith(
            "scan loop failed"
        ):
            self._set_fatal_error(BitchatBluetoothError(message))
        elif lowered.startswith("failed to register peripheral service"):
            self._set_fatal_error(BitchatAdvertisingError(message))

        if self._external_system_log is not None:
            try:
                self._external_system_log(message)
            except Exception:
                pass

    def _set_fatal_error(self, error: BitchatTransportError) -> None:
        if self._stopping or self._fatal_error is not None:
            return
        self._fatal_error = error
        loop = self._loop
        future = self._failure_future
        if loop is None or future is None:
            return

        def publish() -> None:
            if not future.done():
                future.set_result(error)

        loop.call_soon_threadsafe(publish)

    def _on_public_message(
        self,
        sender: str,
        content: str,
        timestamp: datetime,
        peer_id: str | None,
        message_id: str | None,
    ) -> None:
        self._enqueue_message(
            peer_id=peer_id or "",
            nickname=sender,
            content=content,
            timestamp=timestamp,
            message_id=message_id or "",
            is_private=False,
        )

    def _on_peer_discovered(self, peer: Any) -> None:
        """Reciprocate verified peer announces, with a short loop guard.

        ``bitchat4agents`` sends a sync request after learning a peer but does
        not always send its own announce back over that newly established
        direction. Current Swift Bitchat correctly refuses sync traffic until
        it has the requester's signed announce, leaving the two clients in a
        discovery deadlock. A fresh normal announce is self-authenticating and
        lets the Swift peer establish the host identity without relaxing its
        ingress checks.  The guard is deliberately time-based rather than
        once-per-peer: an iOS app relaunch has the same peer ID but a fresh
        in-memory registry and therefore needs the announcement again.
        """

        peer_id = str(getattr(peer, "peer_id", "")).strip()
        loop = self._loop
        if not peer_id or loop is None or self._stopping:
            return

        def schedule() -> None:
            if self._stopping or self._transport is None:
                return
            now = loop.time()
            previous = self._reciprocal_announce_times.get(peer_id)
            if (
                previous is not None
                and now - previous < _RECIPROCAL_ANNOUNCE_COOLDOWN_SECONDS
            ):
                return
            self._reciprocal_announce_times[peer_id] = now
            task = asyncio.create_task(
                self._send_reciprocal_announce(peer_id),
                name=f"resolve-vote-announce-{peer_id[:8]}",
            )
            self._reciprocal_announce_tasks.add(task)
            task.add_done_callback(self._reciprocal_announce_tasks.discard)

        loop.call_soon_threadsafe(schedule)

    async def _send_reciprocal_announce(self, peer_id: str) -> None:
        transport = self._transport
        nickname = self.nickname
        if transport is None or nickname is None or self._stopping:
            return
        try:
            # This package API emits a fresh signed ANNOUNCE packet. It changes
            # no user-visible state because the nickname is already current.
            await transport.set_nickname(nickname)
            self._record_system_log(
                f"Sent reciprocal signed announce after discovering {peer_id}."
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A later periodic or subscription announce may still succeed; a
            # single-peer discovery assist is not a fatal loss of the BLE mesh.
            self._record_system_log(
                "Could not send reciprocal signed announce to the mesh: "
                f"{type(exc).__name__}: {exc}"
            )

    def _on_private_message(
        self,
        sender: str,
        content: str,
        timestamp: datetime,
        peer_id: str,
        message_id: str,
    ) -> None:
        if not self._private_sender_is_authenticated(peer_id):
            self._record_system_log(
                "Ignored a private message whose Noise identity did not match "
                "its signed peer announcement."
            )
            return
        self._enqueue_message(
            peer_id=peer_id,
            nickname=sender,
            content=content,
            timestamp=timestamp,
            message_id=message_id,
            is_private=True,
        )

    def _on_delivery_receipt(
        self,
        peer_id: str,
        receipt_type: str,
        message_id: str,
        timestamp: datetime,
    ) -> None:
        if not self._private_sender_is_authenticated(peer_id):
            self._record_system_log(
                "Ignored a delivery receipt whose Noise identity did not match "
                "its signed peer announcement."
            )
            return

        from .voting import DeliveryReceipt

        self._enqueue_inbound(
            DeliveryReceipt(
                peer_id=peer_id,
                message_id=message_id,
                receipt_type=receipt_type,
                timestamp=timestamp.timestamp(),
            )
        )

    def _private_sender_is_authenticated(self, peer_id: str) -> bool:
        """Bind a package DM callback to its signed announcement identity.

        bitchat4agents 0.1.0 authenticates the Noise channel but does not check
        that the handshake's learned remote static key equals the noise key in
        the signed announcement stored for ``peer_id``. Do that check here
        before the coordinator is allowed to treat a private command as signed.
        """

        transport = self._transport
        if transport is None or not peer_id:
            return False
        try:
            peer = transport.known_peers.get(peer_id)
            session = transport._noise_sessions.get(peer_id)
            if peer is None or session is None or not session.is_established():
                return False
            announced_key = bytes(peer.noise_public_key)
            remote_key = session.remote_static_public_key
            if remote_key is None:
                return False
            remote_bytes = bytes(remote_key.public_bytes_raw())
        except Exception:
            return False

        derived_peer_id = hashlib.sha256(announced_key).hexdigest()[:16]
        return (
            peer_id == str(peer.peer_id)
            and peer_id == derived_peer_id
            and remote_bytes == announced_key
        )

    def _enqueue_message(
        self,
        *,
        peer_id: str,
        nickname: str,
        content: str,
        timestamp: datetime,
        message_id: str,
        is_private: bool,
    ) -> None:
        # Importing the dependency-free voting model here avoids a circular
        # module dependency while keeping this adapter structurally conformant.
        from .voting import IncomingMessage

        message = IncomingMessage(
            peer_id=peer_id,
            message_id=message_id,
            content=content,
            is_private=is_private,
            signed=True,
            nickname=nickname,
            timestamp=timestamp.timestamp(),
        )

        self._enqueue_inbound(message)

    def _enqueue_inbound(self, item: Any) -> None:
        loop = self._loop
        queue = self._message_queue
        if loop is None or queue is None or self._stopping:
            return

        def enqueue() -> None:
            if self._message_queue is queue and not self._stopping:
                queue.put_nowait(item)

        loop.call_soon_threadsafe(enqueue)

    async def _dispatch_messages(self) -> None:
        assert self._message_queue is not None
        try:
            while True:
                item = await self._message_queue.get()
                from .voting import DeliveryReceipt

                handler = (
                    self._receipt_handler
                    if isinstance(item, DeliveryReceipt)
                    else self._handler
                )
                if handler is None:
                    continue
                try:
                    result = handler(item)
                    if inspect.isawaitable(result):
                        await result
                except BitchatTransportError as exc:
                    # Unhandled transport failures mean the coordinator could
                    # not preserve its contract. Per-peer acknowledgement
                    # failures are handled nonfatally by the coordinator itself.
                    self._set_fatal_error(exc)
                    return
                except Exception as exc:
                    self._record_system_log(
                        f"ResolveVote message handler failed: {type(exc).__name__}: {exc}"
                    )
                    self._set_fatal_error(
                        BitchatRuntimeError("The voting message handler failed.")
                    )
                    return
        except asyncio.CancelledError:
            raise

    def _require_running(self) -> Any:
        self.raise_if_failed()
        if not self._started or self._transport is None:
            raise BitchatRuntimeError("The Bitchat transport is not running.")
        return self._transport

    async def _cleanup_after_failed_start(self) -> None:
        self._stopping = True
        for handle in self._pending_subscriptions.values():
            handle.cancel()
        self._pending_subscriptions.clear()
        if self._dispatch_task is not None:
            self._dispatch_task.cancel()
            try:
                await self._dispatch_task
            except asyncio.CancelledError:
                pass
            self._dispatch_task = None
        transport, self._transport = self._transport, None
        if transport is not None:
            try:
                await transport.stop()
            except Exception:
                pass
        self._release_lease()
        future, self._failure_future = self._failure_future, None
        if future is not None and not future.done():
            future.cancel()
        self._endpoint = None
        self._message_queue = None
        self._handler = None
        self._receipt_handler = None
        self._stopping = False

    def _release_lease(self) -> None:
        lease, self._lease = self._lease, None
        if lease is not None:
            try:
                lease.release()
            except Exception:
                pass


__all__ = [
    "BitchatAdvertisingError",
    "BitchatBluetoothError",
    "BitchatDependencyError",
    "BitchatDeliveryError",
    "BitchatRuntimeError",
    "BitchatSessionError",
    "BitchatTransport",
    "BitchatTransportError",
    "BitchatVersionError",
    "REQUIRED_BITCHAT_VERSION",
]
