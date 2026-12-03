from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import tiff

from imageserver_export import Grid, ImageServer
from imageserver_export.adaptive import AUTO_TILE_CAP, Aimd, Event, Gate, auto_tile_px
from imageserver_export.service import parse_info

URL = "https://example.org/arcgis/rest/services/Layer/ImageServer"
GRID = Grid(crs=3035, left=0.0, top=1000.0, res=100.0, width=10, height=10)
INFO = {
    "name": "Layer",
    "pixelType": "U8",
    "pixelSizeX": 10,
    "pixelSizeY": 10,
    "maxImageWidth": 5,
    "maxImageHeight": 4,
    "extent": {"xmin": 0, "ymin": 0, "xmax": 1, "ymax": 1},
}


async def _sleep(_s: float) -> None:
    return None


def _image(request: httpx.Request) -> httpx.Response:
    w, h = (int(v) for v in request.url.params["size"].split(","))
    return httpx.Response(200, content=tiff(w, h, 7), headers={"content-type": "image/tiff"})


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_aimd_adds_one_per_window_and_halves() -> None:
    aimd = Aimd(start=2, ceiling=4)
    assert aimd.success(1.0, 100) is None
    assert aimd.success(1.0, 100) == "2 answers in a row at a stable speed" and aimd.limit == 3
    for _ in range(3):
        aimd.success(0.5, 100)
    assert aimd.limit == 4
    for _ in range(10):
        assert aimd.success(0.5, 100) is None  # at the ceiling
    assert "2.4x" in (aimd.success(1.2, 100) or "") and aimd.limit == 2
    assert aimd.busy(429) == "the server answered HTTP 429" and aimd.limit == 1
    assert aimd.busy(503) is None and aimd.limit == 1  # at the floor
    # Judged per pixel: a small edge tile at the same speed is no slower.
    assert aimd.success(0.05, 10) == "1 answer in a row at a stable speed"
    assert aimd.best == 0.005
    with pytest.raises(ValueError, match="floor"):
        Aimd(start=0)


def test_auto_tile_px_is_capped() -> None:
    info = parse_info(json.dumps(INFO))
    assert auto_tile_px(info) == 4
    big = parse_info(json.dumps(INFO | {"maxImageWidth": 15000, "maxImageHeight": 15000}))
    assert auto_tile_px(big) == AUTO_TILE_CAP
    with pytest.raises(ValueError, match="concurrency"):
        Gate(0)


async def test_gate_lets_in_as_many_as_its_limit() -> None:
    gate = Gate(1)
    order: list[str] = []

    async def job(name: str) -> None:
        async with gate:
            order.append(f"in {name}")
            await asyncio.sleep(0)
            order.append(f"out {name}")

    await asyncio.gather(job("a"), job("b"))
    assert order == ["in a", "out a", "in b", "out b"]


async def test_auto_tile_px_and_concurrency_report_their_decisions(tmp_path: Path) -> None:
    clock = _Clock()
    busy = [503]
    sizes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/exportImage"):
            sizes.append(request.url.params["size"])
            clock.now += 1.0
            if busy:
                return httpx.Response(busy.pop())
            return _image(request)
        return httpx.Response(200, json=INFO)

    events: list[Event] = []
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with ImageServer(URL, client, sleep=_sleep, clock=clock) as s:
        result = await s.export(
            GRID,
            tmp_path / "a.tif",
            tile_px="auto",
            concurrency="auto",
            on_event=events.append,
        )
    await client.aclose()
    assert result.tiles == 9 and sizes[1] == "4,4"  # 4 px: the smaller of 5 and 4
    assert events[0] == Event("tile_px", 4, "the service allows 5x4 px per request")
    assert events[1] == Event("concurrency", 2, "the starting point of the adaptive loop")
    assert events[2] == Event("concurrency", 1, "the server answered HTTP 503")
    assert any(e.kind == "concurrency" and e.value == 2 for e in events[3:])


async def test_auto_concurrency_watches_a_send_hook_too(tmp_path: Path) -> None:
    calls: list[int] = []

    async def send(method: str, url: str, **kw: Any) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, request=httpx.Request(method, url))
        return _image(httpx.Request(method, url, params=kw["params"]))

    events: list[Event] = []
    s = ImageServer(URL, send=send)
    with pytest.raises(Exception, match="429"):
        await s.export(GRID, tmp_path / "a.tif", concurrency="auto", on_event=events.append)
    assert events[-1] == Event("concurrency", 1, "the server answered HTTP 429")
    plain = ImageServer(URL, send=send)
    assert (await plain.export(GRID, tmp_path / "b.tif", concurrency=2)).tiles == 1
