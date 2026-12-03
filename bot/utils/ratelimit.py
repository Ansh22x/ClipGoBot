from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator


class RateLimiter:
    """Simple per-user cooldown rate limiter."""

    def __init__(self, cooldown_seconds: float) -> None:
        self._cooldown = cooldown_seconds
        self._last_request: dict[int, float] = {}

    def check(self, user_id: int) -> float:
        """Returns 0.0 if allowed, or remaining seconds to wait."""
        if self._cooldown <= 0:
            return 0.0
        now = time.monotonic()
        last = self._last_request.get(user_id)
        if last is not None:
            elapsed = now - last
            if elapsed < self._cooldown:
                return round(self._cooldown - elapsed, 1)
        self._last_request[user_id] = now
        return 0.0


class DownloadQueue:
    """Concurrency-bounded download queue with per-user active job guard."""

    def __init__(self, max_concurrency: int) -> None:
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._active_users: set[int] = set()

    def is_user_active(self, user_id: int) -> bool:
        return user_id in self._active_users

    @asynccontextmanager
    async def slot(self, user_id: int) -> AsyncIterator[None]:
        self._active_users.add(user_id)
        try:
            async with self._semaphore:
                yield
        finally:
            self._active_users.discard(user_id)
