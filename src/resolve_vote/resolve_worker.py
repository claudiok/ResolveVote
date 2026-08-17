"""Single-threaded asynchronous access to the synchronous Resolve bridge."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Callable, TypeVar
import warnings

from .connector import ResolveConnector
from .errors import StaleSelectionWarning


_T = TypeVar("_T")


class ResolveWorker:
    """Create and use one connector exclusively on one worker thread.

    Blackmagic's remote objects do not publish a thread-safety contract. The
    host therefore funnels connector creation, polling, captures, and writes
    through the same one-thread executor.
    """

    def __init__(
        self,
        connector_factory: Callable[[], ResolveConnector] = ResolveConnector.connect,
    ) -> None:
        self._connector_factory = connector_factory
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="resolve-vote-sdk",
        )
        self._connector: ResolveConnector | None = None
        self._closed = False

    async def start(self) -> None:
        if self._closed:
            raise RuntimeError("Resolve worker is closed")
        if self._connector is None:
            self._connector = await self._submit(self._connector_factory)

    async def get_status(self) -> Any:
        connector = self._require_connector()
        return await self._submit(connector.get_status)

    async def get_host_selection(self) -> Any:
        connector = self._require_connector()
        return await self._submit(connector.get_host_selection)

    async def capture_selected_target(
        self,
        expected_media_id: str | None = None,
    ) -> Any:
        connector = self._require_connector()
        def capture() -> Any:
            # get_selection() already returns the same warning as structured
            # data. Avoid printing it every half-second from the polling thread.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", StaleSelectionWarning)
                return connector.capture_selected_target(expected_media_id)

        return await self._submit(capture)

    async def set_target_rating(self, target: Any, rating: int | None) -> Any:
        connector = self._require_connector()
        return await self._submit(partial(connector.set_target_rating, target, rating))

    async def set_target_rating_and_comments(
        self,
        target: Any,
        rating: int | None,
        comments: str,
    ) -> Any:
        connector = self._require_connector()
        return await self._submit(
            partial(connector.set_target_rating_and_comments, target, rating, comments)
        )

    async def close(self) -> None:
        if self._closed:
            return
        if self._connector is not None:
            await self._submit(self._release_connector)
        self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _require_connector(self) -> ResolveConnector:
        if self._closed:
            raise RuntimeError("Resolve worker is closed")
        if self._connector is None:
            raise RuntimeError("Resolve worker has not been started")
        return self._connector

    async def _submit(self, function: Callable[[], _T]) -> _T:
        if self._closed:
            raise RuntimeError("Resolve worker is closed")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, function)

    def _release_connector(self) -> None:
        # Drop Blackmagic remote-object references on their owning worker.
        self._connector = None
