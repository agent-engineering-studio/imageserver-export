from __future__ import annotations

from pathlib import Path

import httpx
import numpy as np
import pytest
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

import imageserver_export.mosaic as mosaic_module
from imageserver_export import Grid, ImageServer

GRID = Grid(crs=3035, left=0.0, top=60_000.0, res=100.0, width=600, height=520)


async def _sleep(_s: float) -> None:
    return None


def _checker(request: httpx.Request) -> httpx.Response:
    """A checkerboard of 0, 100 and the 255 sentinel: averaging would invent values."""
    w, h = (int(v) for v in request.url.params["size"].split(","))
    rows, cols = np.indices((h, w))
    band = np.choose((rows + cols) % 3, [0, 100, 255]).astype("uint8")
    with MemoryFile() as mem:
        with mem.open(
            driver="GTiff",
            width=w,
            height=h,
            count=1,
            dtype="uint8",
            crs="EPSG:3035",
            transform=from_origin(0, 0, 100, 100),
        ) as dst:
            dst.write(band, 1)
        body = bytes(mem.read())
    return httpx.Response(200, content=body, headers={"content-type": "image/tiff"})


def _server() -> ImageServer:
    client = httpx.AsyncClient(transport=httpx.MockTransport(_checker))
    return ImageServer("https://e.org/rest/services/L_2018/ImageServer", client, sleep=_sleep)


async def test_cog_has_nearest_overviews_in_cog_order(tmp_path: Path) -> None:
    dest = tmp_path / "a.tif"
    async with _server() as s:
        result = await s.export(GRID, dest, tile_px=300, valid_range=(0, 100), cog=True)
        await s.export(GRID, tmp_path / "plain.tif", tile_px=300, valid_range=(0, 100))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.tif", "plain.tif"]
    with rasterio.open(dest) as cog, rasterio.open(tmp_path / "plain.tif") as plain:
        assert cog.tags(ns="IMAGE_STRUCTURE")["LAYOUT"] == "COG"
        assert cog.block_shapes == [(256, 256)] and cog.overviews(1) == [2, 4]
        assert np.array_equal(cog.read(1), plain.read(1))
        assert cog.tags()["valid_px"] == str(result.valid_px) and cog.tags()["edition"] == "2018"
        assert cog.nodata == 255 and cog.crs.to_epsg() == 3035
        overview = cog.read(1, out_shape=(260, 300))
        assert set(np.unique(overview)) <= {0, 100, 255}  # nearest: no blended value
        assert plain.overviews(1) == []
    # The ghost header GDAL writes for a COG: the IFDs come before the data.
    head = dest.read_bytes()[:1024]
    assert b"LAYOUT=IFDS_BEFORE_DATA" in head and b"KNOWN_INCOMPATIBLE_EDITION=NO" in head


async def test_a_failed_cog_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(src: Path, dst: Path) -> None:
        dst.write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(mosaic_module, "to_cog", broken)
    async with _server() as s:
        with pytest.raises(OSError, match="disk full"):
            await s.export(GRID, tmp_path / "a.tif", tile_px=300, cog=True)
    assert list(tmp_path.iterdir()) == []
