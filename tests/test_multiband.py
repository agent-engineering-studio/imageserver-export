from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import rasterio
from conftest import tiff
from rasterio.warp import transform_bounds

from imageserver_export import (
    Grid,
    ImageServer,
    ImageServerError,
    Mosaic,
    export_params,
    read_band,
    read_bands,
    valid_pixels,
)

URL = "https://example.org/arcgis/rest/services/RGB/ImageServer"
GRID = Grid(crs=3035, left=0.0, top=1000.0, res=100.0, width=7, height=5)


async def _sleep(_s: float) -> None:
    return None


def _bands(count: int, requests: list[httpx.Request]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        w, h = (int(v) for v in request.url.params["size"].split(","))
        ids = request.url.params.get("bandIds")
        n = len(ids.split(",")) if ids else count
        return httpx.Response(
            200, content=tiff(w, h, 10, count=n), headers={"content-type": "image/tiff"}
        )

    return handler


def _server(handler: Any) -> ImageServer:
    return ImageServer(URL, httpx.AsyncClient(transport=httpx.MockTransport(handler)), sleep=_sleep)


async def test_every_band_is_written_and_checked(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    async with _server(_bands(3, requests)) as s:
        result = await s.export(GRID, tmp_path / "rgb.tif", tile_px=4, bands=3)
        with pytest.raises(ImageServerError, match="in 3 band"):
            await s.export(GRID, tmp_path / "bad.tif", bands=2)
    assert result.valid_px == 35 and "bandIds" not in requests[0].url.params
    with rasterio.open(tmp_path / "rgb.tif") as r:
        assert r.count == 3 and [int(r.read(b)[0, 0]) for b in (1, 2, 3)] == [10, 11, 12]
    assert not (tmp_path / "bad.tif").exists()


async def test_band_ids_ask_for_a_subset_and_valid_band_chooses(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    async with _server(_bands(4, requests)) as s:
        # Band 2 of the file holds 11, outside (0, 10): no valid pixel on it.
        on_two = await s.export(
            GRID, tmp_path / "a.tif", band_ids=[3, 0], valid_range=(0, 10), valid_band=2
        )
        on_all = await s.export(
            GRID, tmp_path / "b.tif", band_ids=[3, 0], valid_range=(0, 10), valid_band=None
        )
        on_one = await s.export(GRID, tmp_path / "c.tif", band_ids=[3, 0], valid_range=(0, 10))
        with pytest.raises(ValueError, match="pass one of the two"):
            await s.export(GRID, tmp_path / "d.tif", bands=3, band_ids=[0])
    assert requests[0].url.params["bandIds"] == "3,0"
    assert (on_two.valid_px, on_all.valid_px, on_one.valid_px) == (0, 0, 35)


async def test_skip_empty_judges_the_chosen_band(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    async with _server(_bands(2, requests)) as s:
        result = await s.export(
            GRID,
            tmp_path / "a.tif",
            tile_px=64,
            bands=2,
            valid_range=(0, 10),
            valid_band=2,
            skip_empty=True,
        )
    assert result.skipped == 1 and len(requests) == 1
    with rasterio.open(tmp_path / "a.tif") as r:
        assert r.count == 2 and (r.read() == 255).all()


async def test_a_wrong_overview_size_raises(tmp_path: Path) -> None:
    def small(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=tiff(3, 3, count=2), headers={"content-type": "x"})

    async with _server(small) as s:
        with pytest.raises(ImageServerError, match="overview tile"):
            await s.export(GRID, tmp_path / "a.tif", bands=2, skip_empty=True)


def test_band_helpers_and_checks(tmp_path: Path) -> None:
    image = tiff(2, 2, 5, count=2)
    assert read_bands(image).shape == (2, 2, 2) and int(read_band(image)[0, 0]) == 5
    stack = np.array([[[1, 300]], [[300, 300]]])
    assert valid_pixels(stack, valid_band=1, valid_range=(0, 100), nodata=None).tolist() == [
        [True, False]
    ]
    assert not valid_pixels(stack, valid_band=None, valid_range=(0, 100), nodata=None).any()
    with pytest.raises(ValueError, match="count"):
        Mosaic(tmp_path / "a.tif", GRID, count=0)
    with pytest.raises(ValueError, match="valid_band"):
        Mosaic(tmp_path / "a.tif", GRID, count=2, valid_band=3)
    assert export_params((0, 0, 1, 1), width=1, height=1, crs=3035, band_ids=[2])["bandIds"] == "2"
    for bad in ([], [-1]):
        with pytest.raises(ValueError, match="band_ids"):
            export_params((0, 0, 1, 1), width=1, height=1, crs=3035, band_ids=bad)


def test_grid_from_bounds_in_any_crs() -> None:
    # UTM 32N box around Milan, to LAEA Europe: densified, then snapped outward.
    utm = (500_000.0, 5_020_000.0, 540_000.0, 5_050_000.0)
    grid = Grid.from_bounds(utm, 32632, res=100)
    corners = Grid.snap(transform_bounds(32632, 3035, *utm, densify_pts=0), res=100, crs=3035)
    assert grid.crs == 3035 and grid.width >= corners.width and grid.height >= corners.height
    same = Grid.from_bounds((1.0, 2.0, 250.0, 260.0), 3035, res=100)
    assert same.bounds == (0.0, 0.0, 300.0, 300.0)
    assert Grid.from_lonlat((9.0, 45.0, 9.1, 45.1), res=100) == Grid.from_bounds(
        (9.0, 45.0, 9.1, 45.1), 4326, res=100
    )
