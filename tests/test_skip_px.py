from __future__ import annotations

from pathlib import Path

import httpx
import numpy as np
import pytest
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from imageserver_export import Grid, ImageServer, Tile, merge, split

# A 64 x 48 grid of sea (255) with two islands of data: what the service holds.
GRID = Grid(crs=3035, left=0.0, top=4800.0, res=100.0, width=64, height=48)
TRUTH = np.full((48, 64), 255, dtype="uint8")
TRUTH[2:5, 3:6] = 40  # top-left
TRUTH[40:44, 50:60] = 80  # bottom-right


async def _sleep(_s: float) -> None:
    return None


def _service(requests: list[str]) -> httpx.MockTransport:
    """exportImage of any box of TRUTH, by nearest neighbour at any resolution."""

    def handler(request: httpx.Request) -> httpx.Response:
        x0, _, x1, y1 = (float(v) for v in request.url.params["bbox"].split(","))
        w, h = (int(v) for v in request.url.params["size"].split(","))
        requests.append(f"{w}x{h}")
        res = (x1 - x0) / w
        cols = ((x0 + (np.arange(w) + 0.5) * res - GRID.left) / GRID.res).astype(int)
        rows = ((GRID.top - (y1 - (np.arange(h) + 0.5) * res)) / GRID.res).astype(int)
        band = TRUTH[np.clip(rows, 0, 47)][:, np.clip(cols, 0, 63)]
        with MemoryFile() as mem:
            with mem.open(
                driver="GTiff",
                width=w,
                height=h,
                count=1,
                dtype="uint8",
                crs="EPSG:3035",
                transform=from_origin(x0, y1, res, res),
            ) as dst:
                dst.write(band, 1)
            body = bytes(mem.read())
        return httpx.Response(200, content=body, headers={"content-type": "image/tiff"})

    return httpx.MockTransport(handler)


async def _export(path: Path, **kw: object) -> tuple[int, int, list[str]]:
    requests: list[str] = []
    client = httpx.AsyncClient(transport=_service(requests))
    async with ImageServer("https://e.org/rest/services/X/ImageServer", client, sleep=_sleep) as s:
        result = await s.export(GRID, path, valid_range=(0, 100), **kw)  # type: ignore[arg-type]
    await client.aclose()
    return result.skipped, result.tiles, requests


async def test_skip_px_skips_below_the_tile_size_with_identical_pixels(tmp_path: Path) -> None:
    _, _, full = await _export(tmp_path / "full.tif", tile_px=32)
    whole, _, _ = await _export(tmp_path / "tile.tif", tile_px=32, skip_empty=True)
    skipped, tiles, fine = await _export(
        tmp_path / "fine.tif", tile_px=32, skip_empty=True, skip_px=8
    )
    # Per tile, the two islands keep two whole 32 x 32 tiles; per 8 px sub-tile,
    # far fewer pixels are asked for (the overview requests come first).
    assert len(full) == 4 and whole == 2 and skipped > 0
    data = fine[len(fine) - (tiles - skipped) :]
    pixels_sent = sum(int(w) * int(h) for w, h in (r.split("x") for r in data))
    assert pixels_sent < 32 * 32 < 2 * 32 * 32
    with rasterio.open(tmp_path / "full.tif") as a, rasterio.open(tmp_path / "fine.tif") as b:
        assert np.array_equal(a.read(1), TRUTH) and np.array_equal(b.read(1), TRUTH)
    with pytest.raises(ValueError, match="skip_px"):
        await _export(tmp_path / "bad.tif", tile_px=32, skip_empty=True, skip_px=64)


def test_merge_covers_each_cell_once_within_blocks() -> None:
    cells = {(0, 0), (0, 1), (1, 0), (1, 1), (0, 2), (3, 3), (2, 3)}
    rects = merge(cells, 2)
    covered = [(i, j) for r0, c0, r1, c1 in rects for i in range(r0, r1) for j in range(c0, c1)]
    assert sorted(covered) == sorted(cells)
    assert (0, 0, 2, 2) in rects and (0, 2, 1, 3) in rects and (2, 3, 4, 4) in rects
    assert all(r1 - r0 <= 2 and c1 - c0 <= 2 for r0, c0, r1, c1 in rects)
    with pytest.raises(ValueError, match="k"):
        merge(cells, 0)


def test_split_clamps_edge_tiles() -> None:
    grid = Grid(crs=3035, left=0.0, top=500.0, res=100.0, width=5, height=5)
    valid = np.ones((5, 5), dtype=bool)
    requests, empty = split(grid, valid, 1, tile_px=4, skip_px=2)
    assert empty == [] and Tile(4, 4, 1, 1) in requests
    assert sum(t.width * t.height for t in requests) == 25
    with pytest.raises(ValueError, match="skip_px"):
        split(grid, valid, 1, tile_px=4, skip_px=0)
