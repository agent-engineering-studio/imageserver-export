from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import rasterio
from limen_common import BBox

from imageserver_export import ANSWER_RULES, Explorer
from imageserver_export.explore import (
    check_bbox,
    check_name,
    check_pixels,
    check_range,
    label_of,
    service_url,
    summarize,
)
from imageserver_export.grid import Grid

#: The values the fake service returns, cycling over the pixels of each tile.
PATTERN = (10, 30, 254, 255)


def _tiff(width: int, height: int) -> bytes:
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    band = np.resize(np.array(PATTERN, dtype="uint8"), width * height).reshape(height, width)
    with MemoryFile() as mem:
        with mem.open(
            driver="GTiff",
            width=width,
            height=height,
            count=1,
            dtype="uint8",
            crs="EPSG:3035",
            transform=from_origin(0, 0, 10, 10),
        ) as dst:
            dst.write(band, 1)
        return bytes(mem.read())


def _api(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/GioLandPublic"):
        services = [
            {"name": "GioLandPublic/HRL_ImperviousnessDensity_2018", "type": "ImageServer"},
            {"name": "GioLandPublic/Other", "type": "MapServer"},
        ]
        return httpx.Response(200, json={"services": services})
    if "Broken" in path:
        raise httpx.ConnectError("down", request=request)
    if path.endswith("/exportImage"):
        w, h = (int(v) for v in request.url.params["size"].split(","))
        return httpx.Response(200, content=_tiff(w, h), headers={"content-type": "image/tiff"})
    if path.endswith("/rasterAttributeTable"):
        rows = [
            {"Value": 10, "Class_name": "10% imperviousness value"},
            {"Value": 30, "Class_name": "30% imperviousness value"},
            {"Value": 254, "class_name": "unclassifiable"},
            {"Value": 255, "Class_name": ""},
        ]
        return httpx.Response(200, json={"features": [{"attributes": r} for r in rows]})
    if path.endswith("/ImageServer"):
        return httpx.Response(
            200,
            json={
                "name": "HRL_ImperviousnessDensity_2018",
                "pixelType": "U8",
                "pixelSizeX": 10,
                "pixelSizeY": 10,
                "extent": {"xmin": 0, "ymin": 0, "xmax": 1, "ymax": 1},
                "spatialReference": {"wkid": 3035},
                "hasRasterAttributeTable": "Plain" not in path,
            },
        )
    raise AssertionError(path)


def _explorer(tmp_path: Path | None = None, **kw: Any) -> Explorer:
    client = httpx.AsyncClient(transport=httpx.MockTransport(_api))
    return Explorer(client, output=tmp_path, **kw)


BOX = [9.0, 45.4, 9.2, 45.5]


async def test_layers_description_and_table() -> None:
    explore = _explorer()
    assert await explore.list_layers() == ["HRL_ImperviousnessDensity_2018"]
    found = await explore.describe_layer("HRL_ImperviousnessDensity_2018")
    assert found["pixel_type"] == "U8" and found["crs"] == 3035 and found["edition"] == "2018"
    assert found["url"].endswith("/GioLandPublic/HRL_ImperviousnessDensity_2018/ImageServer")
    assert found["catalog"]["kind"] == "percentage"
    assert found["catalog"]["valid_range"] == [0, 100]
    assert found["value_labels"] == {
        "10": "10% imperviousness value",
        "30": "30% imperviousness value",
        "254": "unclassifiable",
    }
    plain = await explore.describe_layer("https://e.org/rest/services/Plain/ImageServer/")
    assert plain["value_labels"] == {} and plain["edition"] is None
    assert plain["catalog"] is None
    assert len(await explore.attribute_table("X", limit=2)) == 2
    with pytest.raises(ValueError, match="limit"):
        await explore.attribute_table("X", limit=0)


async def test_sample_point_gives_the_value_and_its_label() -> None:
    explore = _explorer()
    found = await explore.sample_point("HRL_ImperviousnessDensity_2018", lon=9.19, lat=45.46)
    assert found == {"value": 10, "label": "10% imperviousness value", "res": 10, "crs": 3035}
    coarse = await explore.sample_point("X", lon=9.19, lat=45.46, res=100)
    assert coarse["res"] == 100
    with pytest.raises(ValueError, match="degrees"):
        await explore.sample_point("X", lon=200, lat=45)


async def test_area_summary_keeps_sentinels_out_of_the_mean() -> None:
    found = await _explorer().area_summary("X", BOX, res=100, valid_range=[0, 100])
    assert found["valid_fraction"] == pytest.approx(0.5, abs=0.01)
    assert found["mean"] == pytest.approx(20, abs=0.5) and (found["min"], found["max"]) == (10, 30)
    labels = {c["value"]: c["label"] for c in found["classes"]}
    assert labels[10] == "10% imperviousness value" and labels[255] is None
    assert found["crs"] == 3035 and found["width"] * found["height"] == found["pixels"]


async def test_a_catalogued_layer_gets_its_valid_range_by_default(tmp_path: Path) -> None:
    explore = _explorer(tmp_path)
    imd = "HRL_ImperviousnessDensity_2018"
    found = await explore.area_summary(imd, BOX, res=100)
    assert found["valid_fraction"] == pytest.approx(0.5, abs=0.01)
    assert found["mean"] == pytest.approx(20, abs=0.5)
    written = await explore.export_area(imd, BOX, res=200, name="imd")
    with rasterio.open(written["path"]) as r:
        assert r.tags()["valid_range"] == "0,100"


async def test_areas_are_capped_and_arguments_checked(tmp_path: Path) -> None:
    explore = _explorer(tmp_path, summary_max_px=100, export_max_px=100)
    with pytest.raises(ValueError, match=r"over the limit of 100: use a smaller box or res ≥"):
        await explore.area_summary("X", BOX)
    with pytest.raises(ValueError, match="over the limit"):
        await explore.export_area("X", BOX, res=10, name="a")
    with pytest.raises(ValueError, match="min_lon"):
        await explore.area_summary("X", [1, 2, 3])
    with pytest.raises(ValueError, match="degrees"):
        await explore.area_summary("X", [10, 45, 9, 46])
    with pytest.raises(ValueError, match="valid_range"):
        await explore.area_summary("X", BOX, valid_range=[5, 1])
    with pytest.raises(ValueError, match="EEA layer name"):
        await explore.describe_layer("  ")
    with pytest.raises(httpx.ConnectError):
        await explore.describe_layer("Broken")


async def test_export_area_writes_only_into_the_output_folder(tmp_path: Path) -> None:
    explore = _explorer(tmp_path)
    found = await explore.export_area("X", BOX, res=200, name="milan.tif", valid_range=[0, 100])
    path = Path(found["path"])
    assert path == (tmp_path / "milan.tif").resolve() and path.exists()
    assert found["valid_fraction"] == pytest.approx(0.5, abs=0.01) and found["skipped"] == 0
    assert found["edition"] is None
    with rasterio.open(path) as r:
        assert r.crs.to_epsg() == 3035 and r.tags()["valid_range"] == "0,100"
    for bad in ("../escape", "", ".hidden", "a/b"):
        with pytest.raises(ValueError, match="plain file name"):
            await explore.export_area("X", BOX, res=200, name=bad)


def test_pure_helpers() -> None:
    assert service_url("https://e.org/x/ImageServer/") == "https://e.org/x/ImageServer"
    assert label_of({"ClassName": "a"}) == "a" and label_of({"Value": 1}) is None
    assert check_bbox([1, 2, 3, 4]) == BBox(1.0, 2.0, 3.0, 4.0) == (1.0, 2.0, 3.0, 4.0)
    assert check_range(None) is None and check_range([0, 100]) == (0.0, 100.0)
    grid = Grid(crs=3035, left=0, top=10, res=1, width=10, height=10)
    assert check_pixels(grid, 100) is grid
    assert check_name("milan") == "milan"
    floats = summarize(np.array([[0.5, np.nan]]), valid_range=None, nodata=None)
    assert "classes" not in floats and floats["valid_pixels"] == 2
    empty = summarize(np.full((2, 2), 255, dtype="uint8"), valid_range=(0, 100), nodata=255)
    assert empty["valid_pixels"] == 0 and "mean" not in empty
    assert (
        summarize(np.zeros((0, 0), dtype="uint8"), valid_range=None, nodata=None)["valid_fraction"]
        == 0.0
    )


async def test_own_client_is_closed_and_a_given_one_is_not() -> None:
    client = httpx.AsyncClient()
    async with Explorer(client):
        pass
    assert not client.is_closed
    await client.aclose()
    async with Explorer() as explore:
        pass
    assert explore.client.is_closed
    assert explore.output == Path("imageserver-exports")


def test_answer_rules_name_the_explorer_methods() -> None:
    for name in ("list_layers", "describe_layer", "sample_point", "area_summary", "export_area"):
        assert name in ANSWER_RULES and hasattr(Explorer, name)
    assert "tool" not in ANSWER_RULES.lower()
