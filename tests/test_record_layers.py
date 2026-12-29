"""Offline recorder contracts. The responses below are synthetic, not EEA evidence."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from typing import Any

import httpx
import pytest

from imageserver_export import ImageServerError

RECORDER = Path(__file__).parent / "live" / "record_layers.py"
LAYER = "SyntheticLayer_2018"
FOLDER = {"services": [{"name": f"GioLandPublic/{LAYER}", "type": "ImageServer"}]}
DESCRIPTION = {
    "name": LAYER,
    "pixelType": "U8",
    "pixelSizeX": 10,
    "pixelSizeY": 10,
    "spatialReference": {"wkid": 3857},
    "extent": {"xmin": 0, "ymin": 0, "xmax": 100, "ymax": 100},
    "hasRasterAttributeTable": True,
}
RAT = {"features": [{"attributes": {"Value": 0, "Class_name": "sample"}}]}


def mock_recorder(
    monkeypatch: pytest.MonkeyPatch,
    *,
    folder: Any = FOLDER,
    description: Any = DESCRIPTION,
    rat: Any = RAT,
) -> Any:
    module = runpy.run_path(str(RECORDER))
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rasterAttributeTable"):
            payload = rat
        elif request.url.path.endswith("/ImageServer"):
            payload = description
        else:
            payload = folder
        if isinstance(payload, str):
            return httpx.Response(200, text=payload)
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler))
    )
    return module["record"]


async def test_complete_recording_preserves_raw_inventory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = mock_recorder(monkeypatch)
    dest = tmp_path / "snapshot"
    entries = await record(dest)
    assert len(entries) == 1 and entries[0]["reviewed"] is False
    assert entries[0]["label_field"] == "Class_name"
    assert json.loads((dest / "services.json").read_text()) == FOLDER
    assert json.loads((dest / f"{LAYER}.json").read_text()) == DESCRIPTION
    assert json.loads((dest / f"{LAYER}.rat.json").read_text()) == RAT
    assert json.loads((dest / "catalog_draft.json").read_text()) == entries
    with pytest.raises(FileExistsError):
        await record(dest)


@pytest.mark.parametrize(
    "overrides",
    [
        {"folder": "<html>temporary outage</html>"},
        {"folder": {"services": []}},
        {"description": {"error": {"message": "unavailable"}}},
        {"rat": {"error": {"message": "unavailable"}}},
        {"rat": {"features": []}},
    ],
)
async def test_failed_recording_is_not_published(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, overrides: dict[str, Any]
) -> None:
    record = mock_recorder(monkeypatch, **overrides)
    dest = tmp_path / "snapshot"
    with pytest.raises(ImageServerError):
        await record(dest)
    assert not dest.exists()
    assert not list(tmp_path.iterdir())
