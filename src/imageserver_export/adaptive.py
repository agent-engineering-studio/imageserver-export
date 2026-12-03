"""Tile size and concurrency chosen from the service, not fixed: plain control loops.

``tile_px="auto"`` takes the largest image the service allows
(``maxImageWidth`` / ``maxImageHeight``), capped at :data:`AUTO_TILE_CAP`
so one failed request still costs a few MB. ``concurrency="auto"`` runs an
AIMD loop (:class:`Aimd`), the one TCP uses: one more request in flight
after a window of requests at a stable speed, half as many on a 429 or a
503, or when a request takes over twice the best time per pixel seen. Each
decision is an :class:`Event`, so a caller can see why.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import TracebackType
from typing import Literal

from imageserver_export.service import ServiceInfo

#: The largest tile side ``tile_px="auto"`` picks: 16 MB for an 8-bit band.
AUTO_TILE_CAP = 4096
#: The most requests in flight ``concurrency="auto"`` reaches.
AUTO_MAX_CONCURRENCY = 8
#: Where ``concurrency="auto"`` starts.
AUTO_START_CONCURRENCY = 2
#: Statuses that mean "the server is busy": the in-flight count is halved.
BUSY_STATUS = frozenset({429, 503})


@dataclass(frozen=True, slots=True)
class Event:
    """One decision of an export: ``kind`` (``tile_px`` or ``concurrency``), the new value, why."""

    kind: Literal["tile_px", "concurrency"]
    value: int
    reason: str


def auto_tile_px(info: ServiceInfo, cap: int = AUTO_TILE_CAP) -> int:
    """The tile side for ``tile_px="auto"``: the largest image the service allows, capped."""
    return max(1, min(info.max_width, info.max_height, cap))


class Aimd:
    """Additive increase, multiplicative decrease of the requests in flight.

    ``success(seconds, pixels)`` after each request, ``busy(status)`` on a
    429 or 503. Both return the reason when ``limit`` changed, else ``None``.
    Speed is judged per pixel, so a small edge tile is not taken for a fast
    server.
    """

    def __init__(
        self,
        start: int = AUTO_START_CONCURRENCY,
        *,
        floor: int = 1,
        ceiling: int = AUTO_MAX_CONCURRENCY,
    ) -> None:
        if not 1 <= floor <= start <= ceiling:
            raise ValueError("need 1 <= floor <= start <= ceiling")
        self.limit = start
        self.floor = floor
        self.ceiling = ceiling
        #: The best seconds per pixel seen so far.
        self.best: float | None = None
        self._stable = 0

    def success(self, seconds: float, pixels: int) -> str | None:
        rate = seconds / max(pixels, 1)
        if self.best is None or rate < self.best:
            self.best = rate
        elif rate > 2 * self.best:
            return self._halve(f"a request took {rate / self.best:.1f}x the best time per pixel")
        self._stable += 1
        if self._stable >= self.limit and self.limit < self.ceiling:
            self._stable = 0
            self.limit += 1
            n = self.limit - 1
            return f"{n} answer{'s' if n > 1 else ''} in a row at a stable speed"
        return None

    def busy(self, status: int) -> str | None:
        return self._halve(f"the server answered HTTP {status}")

    def _halve(self, reason: str) -> str | None:
        self._stable = 0
        new = max(self.floor, self.limit // 2)
        if new == self.limit:
            return None
        self.limit = new
        return reason


class Gate:
    """A semaphore whose ``limit`` can change while requests wait on it.

    A new limit is applied as requests enter and leave: a smaller one lets
    the requests in flight finish, a larger one lets more in at the next exit.
    """

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("concurrency must be ≥ 1")
        self.limit = limit
        self.active = 0
        self._cond = asyncio.Condition()

    async def __aenter__(self) -> Gate:
        async with self._cond:
            await self._cond.wait_for(lambda: self.active < self.limit)
            self.active += 1
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        async with self._cond:
            self.active -= 1
            self._cond.notify_all()
