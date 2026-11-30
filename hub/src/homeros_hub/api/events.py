from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api/v1", tags=["events"])

_KEEPALIVE_INTERVAL_SECONDS = 15.0
_SUBSCRIBER_QUEUE_MAXSIZE = 256

_QueueItem = tuple[str, dict[str, Any]] | None


def format_sse_event(event: str, payload: dict[str, Any]) -> str:
    """Serialize an event name and JSON payload into SSE wire format."""
    serialized = json.dumps(payload, separators=(",", ":"))
    return f"event: {event}\ndata: {serialized}\n\n"


class EventBroadcaster:
    """Thread-safe, in-process async pub/sub broadcaster for Server-Sent Events."""

    def __init__(self, *, max_queue_size: int = _SUBSCRIBER_QUEUE_MAXSIZE) -> None:
        self._max_queue_size = max_queue_size
        self._lock = threading.Lock()
        self._subscribers: dict[
            int, tuple[asyncio.AbstractEventLoop, asyncio.Queue[_QueueItem]]
        ] = {}
        self._next_id = 0
        self._closed = False

    @staticmethod
    def _enqueue_nowait(queue: asyncio.Queue[_QueueItem], item: _QueueItem) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[_QueueItem]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[_QueueItem] = asyncio.Queue(maxsize=self._max_queue_size)

        with self._lock:
            self._next_id += 1
            sub_id = self._next_id
            if self._closed:
                self._enqueue_nowait(queue, None)
            else:
                self._subscribers[sub_id] = (loop, queue)

        try:
            yield queue
        finally:
            with self._lock:
                self._subscribers.pop(sub_id, None)

    def _dispatch(
        self,
        targets: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[_QueueItem]]],
        item: _QueueItem,
    ) -> None:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        for loop, queue in targets:
            if loop.is_closed():
                continue
            if current_loop is loop:
                self._enqueue_nowait(queue, item)
            else:
                try:
                    loop.call_soon_threadsafe(self._enqueue_nowait, queue, item)
                except RuntimeError:
                    # Event loop closed concurrently between is_closed() and scheduling.
                    continue

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        """Broadcast an event to all active subscribers (safe from sync or async contexts)."""
        with self._lock:
            if self._closed or not self._subscribers:
                return
            targets = list(self._subscribers.values())

        self._dispatch(targets, (event, payload))

    def close(self) -> None:
        """Signal all active SSE subscribers to terminate cleanly."""
        with self._lock:
            self._closed = True
            targets = list(self._subscribers.values())
            self._subscribers.clear()

        self._dispatch(targets, None)


@router.get("/events")
async def stream_events(request: Request) -> StreamingResponse:
    broadcaster: EventBroadcaster = request.app.state.event_broadcaster

    async def _event_generator() -> AsyncIterator[str]:
        async with broadcaster.subscribe() as queue:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(
                        queue.get(),
                        timeout=_KEEPALIVE_INTERVAL_SECONDS,
                    )
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                except asyncio.CancelledError:
                    break

                if item is None:
                    break
                event_name, payload = item
                yield format_sse_event(event_name, payload)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
