"""In-process Server-Sent Events (SSE) broadcaster for real-time UI updates."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any


class EventHub:
    """Fan-out pub/sub hub backing /api/events."""

    def __init__(self) -> None:
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = (
            set()
        )

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        event = {
            "type": event_type,
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": payload,
        }
        stale: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
        for loop, queue in list(self._subscribers):
            if loop.is_closed():
                stale.append((loop, queue))
                continue
            try:
                loop.call_soon_threadsafe(self._try_put, queue, event)
            except RuntimeError:
                stale.append((loop, queue))
        for item in stale:
            self._subscribers.discard(item)

    @staticmethod
    def _try_put(queue: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(event)

    async def subscribe(self) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        entry = (loop, queue)
        self._subscribers.add(entry)
        try:
            yield self._format_sse("connected", {"ok": True})
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield self._format_sse(event["type"], event)
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            self._subscribers.discard(entry)

    @staticmethod
    def _format_sse(event_name: str, data: dict[str, Any]) -> str:
        return f"event: {event_name}\ndata: {json.dumps(data)}\n\n"
