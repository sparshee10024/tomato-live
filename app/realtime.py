from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, Set


class RealtimeBroker:
    """In-process async pub/sub hub for SSE and WebSocket live order tracking.

    In a horizontally scaled deployment this adapter can fan out across nodes
    via Redis Pub/Sub while keeping the exact same interface.
    """

    def __init__(self, subscriber_queue_size: int = 128) -> None:
        self._channels: Dict[str, Set[asyncio.Queue[dict[str, Any]]]] = {}
        self._queue_size = subscriber_queue_size
        self._lock = asyncio.Lock()

    async def subscribe(self, order_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._queue_size)
        async with self._lock:
            self._channels.setdefault(order_id, set()).add(queue)
        return queue

    async def unsubscribe(self, order_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        async with self._lock:
            subs = self._channels.get(order_id)
            if subs is not None:
                subs.discard(queue)
                if not subs:
                    self._channels.pop(order_id, None)

    async def publish(self, order_id: str, event_type: str, payload: dict[str, Any]) -> int:
        envelope = {
            "event": event_type,
            "order_id": order_id,
            "timestamp": time.time(),
            "data": payload,
        }
        async with self._lock:
            subs = list(self._channels.get(order_id, ()))
        delivered = 0
        for queue in subs:
            try:
                queue.put_nowait(envelope)
                delivered += 1
            except asyncio.QueueFull:
                # Drop oldest frame to protect slow subscribers from blocking producers.
                try:
                    queue.get_nowait()
                    queue.put_nowait(envelope)
                    delivered += 1
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass
        return delivered

    async def subscriber_count(self, order_id: str | None = None) -> int:
        async with self._lock:
            if order_id is not None:
                return len(self._channels.get(order_id, ()))
            return sum(len(q) for q in self._channels.values())


def format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"
