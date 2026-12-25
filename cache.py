"""Short-lived cache for public country replies on the bot's event loop."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic


@dataclass
class _Pending:
    task: asyncio.Task[list[str]]
    waiters: int = 0


class CountryCache:
    def __init__(self, ttl: float = 300, capacity: int = 64):
        self.ttl = ttl
        self.capacity = capacity
        self._entries = OrderedDict()
        self._pending = {}

    async def get(self, key, fetch) -> list[str]:
        if key in self._entries:
            expires, cards = self._entries[key]
            if monotonic() < expires:
                self._entries.move_to_end(key)
                return list(cards)
            del self._entries[key]

        # All requests for this key share the same search, even on a cache miss.
        if key not in self._pending:
            self._pending[key] = _Pending(asyncio.create_task(fetch()))
        pending = self._pending[key]
        pending.waiters += 1
        try:
            cards = await asyncio.shield(pending.task)
            if cards and all(card.startswith("<b>") for card in cards):
                self._entries[key] = monotonic() + self.ttl, tuple(cards)
                if len(self._entries) > self.capacity:
                    self._entries.popitem(last=False)
            return list(cards)
        finally:
            pending.waiters -= 1
            if not pending.waiters:
                del self._pending[key]
                if not pending.task.done():
                    pending.task.cancel()
                    await asyncio.gather(pending.task, return_exceptions=True)
