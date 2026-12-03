"""Bounded logical transport over the client's single physical reader.

This module knows nothing about cloud authorization or external RPC semantics.
Closing a channel releases only its requests; the parent socket stays alive.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from ._tlv import decode_repeated


class RawChannel:
    """Exclusive send/recv view with correlation delegated to the parent client."""

    def __init__(
        self,
        certificate: bytes,
        request: Callable[[bytes, str], Awaitable[bytes]],
        write: Callable[[bytes], Awaitable[None]],
        detach: Callable[[], None],
    ) -> None:
        self.peer_certificate = certificate
        self._request = request
        self._write = write
        self._detach = detach
        self._queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue(maxsize=256)
        self._tasks: set[asyncio.Task[None]] = set()
        self._failure: ConnectionError | None = None

    @property
    def closed(self) -> bool:
        return self._failure is not None

    def abort(self) -> None:
        """Wake receivers and stop requests when the physical generation ends."""
        if self._failure is not None:
            return
        self._failure = ConnectionError("logical channel closed")
        for task in self._tasks:
            task.cancel()
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)

    def feed(self, raw: bytes) -> None:
        """Non-blocking listener hook; overflow fails the entire logical channel."""
        if self._failure is None:
            try:
                self._queue.put_nowait(raw)
            except asyncio.QueueFull:
                self.abort()

    async def send(self, raw: bytes) -> None:
        if self._failure is not None:
            raise self._failure
        if not isinstance(raw, bytes) or len(raw) > 2**20:
            raise ValueError("invalid raw envelope")
        env = decode_repeated(raw)
        mid = env.get(2, [])
        flag = env.get(10, [])
        if (
            env.get(1) not in ([2], [3])
            or len(mid) != 1
            or not isinstance(mid[0], bytes)
            or not 0 < len(mid[0]) <= 128
            or flag not in ([0], [1])
        ):
            raise ValueError("invalid raw envelope")
        try:
            message_id = mid[0].decode("ascii")
        except UnicodeDecodeError:
            raise ValueError("invalid message id") from None
        if len(self._tasks) >= 64:
            self.abort()
            raise self._failure
        if flag == [0]:
            # Replies to peer-initiated RPCs have no response of their own.
            task = asyncio.create_task(self._write(raw), name="sboom-channel-reply")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            try:
                await task
            except asyncio.CancelledError:
                if self._failure is not None:
                    raise self._failure from None
                raise
            return

        async def exchange() -> None:
            try:
                response = await self._request(raw, message_id)
                self.feed(response)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if self._failure is None:
                    try:
                        self._queue.put_nowait(error)
                    except asyncio.QueueFull:
                        self.abort()

        task = asyncio.create_task(exchange(), name="sboom-channel-request")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await asyncio.sleep(0)

    async def recv(self) -> bytes:
        if self._failure is not None:
            raise self._failure
        item = await self._queue.get()
        if item is None:
            raise self._failure or ConnectionError("logical channel closed")
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        self.abort()
        tasks = tuple(self._tasks)
        cleanup = asyncio.gather(*tasks, return_exceptions=True)
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue
            raise
        finally:
            self._detach()
