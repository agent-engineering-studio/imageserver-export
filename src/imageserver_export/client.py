"""An async client: describe a service, and export an area of it to a GeoTIFF.

Give it your ``httpx.AsyncClient`` and timeouts, proxies and pooling stay
yours; give it none and it opens (and closes) its own. Network errors and
429/5xx are retried ``retries`` times with exponential backoff: the policy
of every Limen library, :class:`limen_common.http.RetryPolicy`, so a
``Retry-After`` in seconds is honoured and no wait is longer than 30 s.

To route every request through your own HTTP layer (a shared retry policy,
a cache, a rate limiter), pass ``send``: an ``async (method, url, **kwargs)
-> httpx.Response``. The client then uses it for every call and does no
retrying of its own.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import shutil
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

import httpx
from limen_common import atomic_write
from limen_common.http import RetryPolicy, send

from imageserver_export.adaptive import BUSY_STATUS, Aimd, Event, Gate, auto_tile_px
from imageserver_export.errors import ImageServerError
from imageserver_export.grid import Grid
from imageserver_export.mosaic import Mosaic, read_bands, valid_pixels
from imageserver_export.request import Interpolation, check_image, export_params
from imageserver_export.service import (
    ServiceInfo,
    edition,
    parse_attribute_table,
    parse_info,
    parse_services,
)
from imageserver_export.tiles import DEFAULT_TILE_PX, Tile, plan, split

Send = Callable[..., Awaitable[httpx.Response]]


@dataclass(frozen=True)
class _Watched(RetryPolicy):
    """The shared retry policy, telling ``watch`` about every busy answer it sees."""

    watch: Callable[[int], None] | None = None

    def should_retry(self, response: httpx.Response) -> bool:
        if self.watch is not None and response.status_code in BUSY_STATUS:
            self.watch(response.status_code)
        return RetryPolicy.should_retry(self, response)


@dataclass(frozen=True, slots=True)
class Export:
    """What an export wrote.

    ``skipped`` tiles were filled with ``nodata`` without a request
    (``skip_empty``); ``reused`` tiles came from an earlier run (``resume``).
    """

    path: Path
    tiles: int
    width: int
    height: int
    valid_px: int
    skipped: int = 0
    reused: int = 0

    @property
    def valid_fraction(self) -> float:
        return self.valid_px / (self.width * self.height) if self.width and self.height else 0.0


class ImageServer:
    """One ImageServer (``https://…/arcgis/rest/services/<name>/ImageServer``)."""

    def __init__(
        self,
        url: str,
        client: httpx.AsyncClient | None = None,
        *,
        send: Send | None = None,
        retries: int = 3,
        backoff_s: float = 2.0,
        timeout_s: float = 180.0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.url = url.rstrip("/")
        self._own = client is None and send is None
        self._client = client or (
            None if send is not None else httpx.AsyncClient(follow_redirects=True)
        )
        self._send_hook = send
        self._policy = RetryPolicy(retries=retries, backoff_s=backoff_s)
        self._timeout_s = timeout_s
        self._sleep = sleep
        self._clock = clock

    async def __aenter__(self) -> ImageServer:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the HTTP client if this instance opened it."""
        if self._own and self._client is not None:
            await self._client.aclose()

    async def info(self) -> ServiceInfo:
        """The service description: pixel type, size, extent, largest image."""
        response = await self._send("GET", self.url, params={"f": "json"})
        return parse_info(response.content)

    async def attribute_table(self) -> list[dict[str, Any]]:
        """The raster attribute table: what each pixel value means."""
        response = await self._send("GET", f"{self.url}/rasterAttributeTable", params={"f": "json"})
        return parse_attribute_table(response.content)

    async def export(
        self,
        grid: Grid,
        dest: Path,
        *,
        pixel_type: str = "U8",
        interpolation: Interpolation = "RSP_NearestNeighbor",
        dtype: str = "uint8",
        nodata: float | None = 255,
        valid_range: tuple[float, float] | None = None,
        tile_px: int | Literal["auto"] = DEFAULT_TILE_PX,
        concurrency: int | Literal["auto"] = 3,
        on_tile: Callable[[int, int], None] | None = None,
        on_event: Callable[[Event], None] | None = None,
        tags: Mapping[str, str] | None = None,
        skip_empty: bool = False,
        skip_px: int | None = None,
        resume: bool = False,
        cog: bool = False,
        bands: int | None = None,
        band_ids: Sequence[int] | None = None,
        valid_band: int | None = 1,
    ) -> Export:
        """``grid`` of this service as a GeoTIFF at ``dest``, written atomically.

        Tiles are requested ``concurrency`` at a time and pasted as they
        arrive; ``on_tile(done, total)`` reports progress. ``valid_range``
        counts the valid pixels (e.g. ``(0, 100)`` for a percentage layer
        that uses 254 and 255 as sentinels); without it, every pixel that is
        not ``nodata`` counts.

        The file records where it came from as GeoTIFF metadata: ``source``
        (the service URL), ``interpolation``, ``pixel_type``, ``valid_range``,
        ``created`` (UTC), ``software``, ``valid_px`` and, when the service
        name carries a year, ``edition`` (``2018``). ``tags`` adds to
        them, or overrides them.

        ``skip_empty`` first asks for one overview of the grid,
        ``tile_px // 64`` times coarser, and sends no request for a tile with
        no valid overview pixel on it or next to it: such tiles are filled
        with ``nodata``. Most of a coastal country's box is sea, so this saves
        most requests; but a feature smaller than an overview pixel and
        surrounded by no data (a rock off the coast) can be missed, which is
        why it is off by default.

        ``skip_px`` makes that decision on sub-tiles of ``skip_px`` instead of
        on whole request tiles, and merges the non-empty ones back into
        requests as large as ``tile_px``: the request size and the skip
        granularity become two knobs. A national box at 100 m whose every
        2048 px tile touches some land still skips its open sea with
        ``skip_px=256``. The overview is then ``skip_px // 64`` times coarser.

        ``resume`` keeps every checked tile in ``<dest>.tiles/``, named after
        its request: a run that fails keeps them, and the next run with the
        same arguments reuses them instead of asking again. The directory is
        deleted once the GeoTIFF is whole.

        Multi-band services (``info().band_count > 1``): pass ``bands`` (how
        many the service returns) to write every band, or ``band_ids``
        (0-based) to ask for a subset, written in that order. Each tile is
        checked to hold that many bands. ``valid_band`` (1-based, in the file
        written) is the band valid pixels are counted on, and the one
        ``skip_empty`` judges; ``None`` counts a pixel only when every band
        holds data there.

        ``cog`` writes a Cloud-Optimized GeoTIFF, with overviews built by
        nearest neighbour, still whole or not at all (:class:`Mosaic`).

        ``tile_px="auto"`` asks the service for the largest image it allows
        and uses it, capped at :data:`~imageserver_export.adaptive.AUTO_TILE_CAP`;
        ``concurrency="auto"`` starts at 2 requests in flight and adapts
        (:class:`~imageserver_export.adaptive.Aimd`): one more after a window
        at a stable speed, half as many on a 429/503 or a request over twice
        the best time per pixel. Each decision goes to ``on_event`` as an
        :class:`~imageserver_export.adaptive.Event`.
        """
        count = len(band_ids) if band_ids is not None else (bands or 1)
        if bands is not None and band_ids is not None and bands != len(band_ids):
            raise ValueError("bands is the number of band_ids: pass one of the two")
        if skip_empty and nodata is None:
            raise ValueError("skip_empty needs a nodata value to fill the empty tiles with")
        provenance = {
            "source": self.url,
            "interpolation": interpolation,
            "pixel_type": pixel_type,
            "created": datetime.now(UTC).isoformat(timespec="seconds"),
            "software": f"imageserver-export {version('imageserver-export')}",
        }
        if (year := edition(self.url)) is not None:
            provenance["edition"] = year
        if valid_range is not None:
            provenance["valid_range"] = f"{valid_range[0]:g},{valid_range[1]:g}"
        provenance.update(tags or {})

        def tell(kind: Literal["tile_px", "concurrency"], value: int, reason: str) -> None:
            if on_event is not None:
                on_event(Event(kind, value, reason))

        if tile_px == "auto":
            info = await self.info()
            tile_px = auto_tile_px(info)
            tell(
                "tile_px",
                tile_px,
                f"the service allows {info.max_width}x{info.max_height} px per request",
            )
        aimd = Aimd() if concurrency == "auto" else None
        gate = Gate(aimd.limit if aimd is not None else int(concurrency))
        if aimd is not None:
            tell("concurrency", aimd.limit, "the starting point of the adaptive loop")

        def adapt(reason: str | None) -> None:
            if reason is not None and aimd is not None:
                gate.limit = aimd.limit  # applied as soon as a request leaves the gate
                tell("concurrency", aimd.limit, reason)

        def busy(status: int) -> None:
            if aimd is not None:
                adapt(aimd.busy(status))

        tiles = plan(grid, tile_px=tile_px)
        cache = dest.with_name(f"{dest.name}.tiles") if resume else None
        reused = 0

        def params_for(tile: Tile, on: Grid) -> dict[str, str]:
            return export_params(
                tile.bounds(on),
                width=tile.width,
                height=tile.height,
                crs=on.crs,
                pixel_type=pixel_type,
                interpolation=interpolation,
                band_ids=band_ids,
            )

        async def fetch(params: dict[str, str]) -> bytes:
            async with gate:
                start = self._clock()
                response = await self._send(
                    "GET",
                    f"{self.url}/exportImage",
                    params=params,
                    timeout=self._timeout_s,
                    watch=busy if aimd is not None else None,
                )
                if aimd is not None and response.status_code == 200:
                    w, h = (int(v) for v in params["size"].split(","))
                    adapt(aimd.success(self._clock() - start, w * h))
            ctype = response.headers.get("content-type", "")
            return check_image(response.status_code, ctype, response.content)

        async def one(tile: Tile) -> tuple[Tile, bytes]:
            nonlocal reused
            params = params_for(tile, grid)
            if cache is None:
                return tile, await fetch(params)
            key = json.dumps([self.url, params], sort_keys=True).encode()
            path = cache / f"{hashlib.sha256(key).hexdigest()[:24]}.tif"
            if path.exists():
                reused += 1
                return tile, await asyncio.to_thread(path.read_bytes)
            image = await fetch(params)
            # A tile fetched is kept whole even if the export is cancelled meanwhile.
            write = asyncio.ensure_future(asyncio.to_thread(atomic_write, path, image))
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise
            return tile, image

        empty: list[Tile] = []
        if skip_empty:
            step = tile_px if skip_px is None else skip_px
            if not 1 <= step <= tile_px:
                raise ValueError("skip_px must be between 1 and tile_px")
            factor = max(1, step // 64)
            overview = Grid(
                crs=grid.crs,
                left=grid.left,
                top=grid.top,
                res=grid.res * factor,
                width=math.ceil(grid.width / factor),
                height=math.ceil(grid.height / factor),
            )
            stack = await self._overview(overview, fetch, params_for, tile_px=tile_px)
            mask = valid_pixels(
                stack, valid_band=valid_band, valid_range=valid_range, nodata=nodata
            )
            tiles, empty = split(grid, mask, factor, tile_px=tile_px, skip_px=step)
        total = len(tiles) + len(empty)

        with Mosaic(
            dest,
            grid,
            dtype=dtype,
            nodata=nodata,
            valid_range=valid_range,
            tags=provenance,
            count=count,
            valid_band=valid_band,
            cog=cog,
        ) as mosaic:
            for done, tile in enumerate(empty, 1):
                await asyncio.to_thread(mosaic.fill, tile)
                if on_tile is not None:
                    on_tile(done, total)
            pending = [asyncio.ensure_future(one(t)) for t in tiles]
            try:
                for done, future in enumerate(asyncio.as_completed(pending), len(empty) + 1):
                    tile, image = await future
                    await asyncio.to_thread(mosaic.paste, tile, image)
                    if on_tile is not None:
                        on_tile(done, total)
            except BaseException:
                for p in pending:
                    p.cancel()
                # Settle every request before the error surfaces: no write left running.
                await asyncio.gather(*pending, return_exceptions=True)
                raise
        if cache is not None:
            shutil.rmtree(cache, ignore_errors=True)
        return Export(
            path=dest,
            tiles=total,
            width=grid.width,
            height=grid.height,
            valid_px=mosaic.valid_px,
            skipped=len(empty),
            reused=reused,
        )

    async def _overview(
        self,
        overview: Grid,
        fetch: Callable[[dict[str, str]], Awaitable[bytes]],
        params_for: Callable[[Tile, Grid], dict[str, str]],
        *,
        tile_px: int,
    ) -> Any:
        """The overview grid as one ``(bands, rows, cols)`` array, in as many requests as needed."""
        import numpy as np

        out: Any = None
        for tile in plan(overview, tile_px=tile_px):
            stack = read_bands(await fetch(params_for(tile, overview)))
            if stack.shape[1:] != (tile.height, tile.width):
                raise ImageServerError(
                    f"the service returned {stack.shape[2]}x{stack.shape[1]} pixels "
                    f"for a {tile.width}x{tile.height} overview tile"
                )
            if out is None:
                out = np.empty((stack.shape[0], overview.height, overview.width), stack.dtype)
            out[
                :,
                tile.row_off : tile.row_off + tile.height,
                tile.col_off : tile.col_off + tile.width,
            ] = stack
        return out

    async def _send(
        self,
        method: str,
        url: str,
        *,
        watch: Callable[[int], None] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        if self._send_hook is not None:
            response = await self._send_hook(method, url, **kwargs)
            if watch is not None and response.status_code in BUSY_STATUS:
                watch(response.status_code)
            return response
        assert self._client is not None
        policy = self._policy
        if watch is not None:
            policy = _Watched(policy.retries, policy.backoff_s, watch=watch)
        response = await send(self._client, method, url, policy=policy, sleep=self._sleep, **kwargs)
        if policy.should_retry(response):
            response.raise_for_status()  # still busy after the last try
        return response


async def list_services(folder_url: str, client: httpx.AsyncClient | None = None) -> list[str]:
    """The ImageServer names in a folder (``…/rest/services/<folder>``)."""
    own = client is None
    http = client or httpx.AsyncClient(follow_redirects=True)
    try:
        response = await http.get(folder_url.rstrip("/"), params={"f": "json"})
        response.raise_for_status()
        return parse_services(response.content)
    finally:
        if own:
            await http.aclose()
