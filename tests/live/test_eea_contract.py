"""The contract with the EEA server, checked against the live service.

Excluded by default (``-m "not live"`` in ``pyproject.toml``); the weekly
``live`` workflow runs it with ``uv run pytest -m live tests/live``. It checks
what this library and its README rely on: the layers are listed, each
description parses, a small export comes back with the expected size, CRS
and a valid share within a tolerance, the attribute table still has a
``Value`` and a label column, and a bad request is still an
:class:`ImageServerError`.

The server is not perfectly deterministic (issue #5): assertions use
tolerances, never exact pixel hashes.

With ``LIVE_RECORD_DIR`` set, the ``?f=json`` of every layer is written
there, so the workflow can diff it against the last recording.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import rasterio

from imageserver_export import (
    EEA_FOLDER,
    EEA_URL,
    Grid,
    ImageServer,
    ImageServerError,
    eea,
    label_of,
    list_services,
)

pytestmark = pytest.mark.live

#: The layers the README names.
README_LAYERS = [
    "HRL_ImperviousnessDensity_2018",
    "HRL_TreeCoverDensity_2018",
    "HRL_DominantLeafType2018",
    "HRL_Grassland_2018",
    "HRL_WaterWetness_2018",
    "HRL_SmallWoodyFeatures_2018_005m",
    "HRL_ImperviousnessChange_15_18",
]
#: Milan and its belt: all land, the README's quick start.
MILAN = (8.95, 45.33, 9.45, 45.62)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(follow_redirects=True, timeout=120) as http:
        yield http


async def test_the_readme_layers_are_listed(client: httpx.AsyncClient) -> None:
    names = {n.rsplit("/", 1)[-1] for n in await list_services(f"{EEA_URL}/{EEA_FOLDER}", client)}
    missing = sorted(set(README_LAYERS) - names)
    assert not missing, f"no longer listed: {missing}"


@pytest.mark.parametrize("name", README_LAYERS)
async def test_every_description_parses(client: httpx.AsyncClient, name: str) -> None:
    server = ImageServer(eea(name), client)
    info = await server.info()
    assert info.pixel_type and info.max_width >= 1000 and info.max_height >= 1000
    record = os.environ.get("LIVE_RECORD_DIR")
    if record:
        raw = await client.get(eea(name), params={"f": "json"})
        folder = Path(record)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.json").write_text(
            json.dumps(raw.json(), indent=2, sort_keys=True) + "\n"
        )


async def test_a_small_export_has_the_expected_shape(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    grid = Grid.from_lonlat(MILAN, res=100)
    async with ImageServer(eea("HRL_ImperviousnessDensity_2018"), client) as server:
        result = await server.export(grid, tmp_path / "milan.tif", valid_range=(0, 100))
    assert (result.width, result.height) == (grid.width, grid.height)
    with rasterio.open(result.path) as src:
        assert src.crs.to_epsg() == 3035 and src.count == 1
    # All land: measured 2026-11 at ~100 %; a drop under 98 % means a change.
    assert result.valid_fraction > 0.98


async def test_the_attribute_table_has_values_and_labels(client: httpx.AsyncClient) -> None:
    for name in ("HRL_ImperviousnessDensity_2018", "HRL_WaterWetness_2018"):
        rows = await ImageServer(eea(name), client).attribute_table()
        assert rows and all("Value" in r for r in rows), name
        assert sum(label_of(r) is not None for r in rows) >= len(rows) // 2, name


async def test_a_bad_request_is_still_an_image_server_error(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    # Far larger than any maxImageWidth: the server refuses with HTTP 200 and JSON.
    grid = Grid(crs=3035, left=4_000_000, top=2_500_000, res=1, width=30_000, height=30_000)
    async with ImageServer(eea("HRL_ImperviousnessDensity_2018"), client) as server:
        with pytest.raises(ImageServerError):
            await server.export(grid, tmp_path / "too-big.tif", tile_px=30_000)
    assert not (tmp_path / "too-big.tif").exists()
