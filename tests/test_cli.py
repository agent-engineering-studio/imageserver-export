from __future__ import annotations

import json
from pathlib import Path

import httpx
import numpy as np
import pytest
import rasterio
from conftest import tiff

import imageserver_export.cli as cli
from imageserver_export.cli import main

INFO = {
    "name": "HRL_ImperviousnessDensity_2018",
    "pixelType": "U8",
    "pixelSizeX": 10,
    "pixelSizeY": 10,
    "extent": {"xmin": 0, "ymin": 0, "xmax": 1, "ymax": 1},
    "spatialReference": {"wkid": 3035},
}
BOX = "9.0,45.4,9.02,45.42"


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if "/Nope/" in path:
        return httpx.Response(200, json={"error": {"message": "no such layer"}})
    if path.endswith("/exportImage"):
        w, h = (int(v) for v in request.url.params["size"].split(","))
        return httpx.Response(200, content=tiff(w, h, 30), headers={"content-type": "image/tiff"})
    if path.endswith("/ImageServer"):
        return httpx.Response(200, json=INFO)
    if path.endswith("/GioLandPublic"):
        return httpx.Response(
            200,
            json={"services": [{"name": "GioLandPublic/HRL_X_2018", "type": "ImageServer"}]},
        )
    raise AssertionError(path)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(_handler))


def test_layers_and_info(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["layers"], client=_client()) == 0
    assert capsys.readouterr().out == "HRL_X_2018\n"
    assert main(["layers", "--json"], client=_client()) == 0
    assert json.loads(capsys.readouterr().out) == ["HRL_X_2018"]
    assert main(["info", "HRL_ImperviousnessDensity_2018", "--json"], client=_client()) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["pixel_type"] == "U8" and found["edition"] == "2018"
    assert main(["info", "https://e.org/rest/services/A/ImageServer"], client=_client()) == 0
    assert "pixel_type: U8" in capsys.readouterr().out


def test_export_prints_progress_and_a_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "milan.tif"
    args = ["export", "HRL_ImperviousnessDensity_2018", str(dest), "--bbox", BOX, "--res", "100"]
    assert (
        main([*args, "--valid-range", "0,100", "--json", "--tile-px", "10"], client=_client()) == 0
    )
    out = capsys.readouterr()
    found = json.loads(out.out)
    assert found["valid_fraction"] == 1.0 and found["path"] == str(dest)
    assert "tiles" in out.err and out.err.endswith("\n")
    with rasterio.open(dest) as r:
        assert r.crs.to_epsg() == 3035 and r.tags()["valid_range"] == "0,100"
    assert (
        main([*args, "--cog", "--tile-px", "auto", "--concurrency", "auto"], client=_client()) == 0
    )
    assert capsys.readouterr().out.startswith(f"wrote {dest}:")
    with rasterio.open(dest) as r:  # the catalog's range, without --valid-range
        assert r.tags()["valid_range"] == "0,100"
    utm = ["--bbox", "500000,5030000,502000,5032000", "--bbox-crs", "32632"]
    assert main([*args[:3], *utm, "--res", "100", "--band-ids", "0"], client=_client()) == 0


def test_aggregate_writes_mean_and_share(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "a.tif"
    src.write_bytes(tiff(4, 4, 40))
    out = tmp_path / "km" / "a_1km.tif"
    assert main(["aggregate", str(src), "--factor", "2", "--out", str(out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"path": str(out), "factor": 2}
    with rasterio.open(out) as r:
        assert r.count == 2 and r.descriptions == ("mean", "valid_fraction")
        assert np.allclose(r.read(1), 40) and np.allclose(r.read(2), 1)
    assert main(["aggregate", str(src), "--factor", "2", "--out", str(out)]) == 0
    assert capsys.readouterr().out == f"wrote {out}\n"


def test_a_failed_aggregate_leaves_no_part(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "a.tif"
    src.write_bytes(tiff(4, 4, 40))
    real = rasterio.open

    def broken(path: object, mode: str = "r", **k: object) -> object:
        if mode != "w":
            return real(path, mode, **k)
        Path(str(path)).write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(rasterio, "open", broken)
    with pytest.raises(OSError, match="disk full"):
        cli.write_aggregate(src, 2, tmp_path / "b.tif")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.tif"]


def test_errors_exit_with_a_message(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["info", "Nope"], client=_client()) == 1
    assert "no such layer" in capsys.readouterr().err
    no_res = ["export", "X", str(tmp_path / "a.tif"), "--bbox", BOX, "--res", "0"]
    assert main(no_res, client=_client()) == 2
    assert "res must be positive" in capsys.readouterr().err
    for wrong in (
        ["export", "X", "a.tif", "--bbox", "1,2,3", "--res", "1"],
        ["export", "X", "a.tif", "--bbox", "1,1,0,0", "--res", "1"],
        ["export", "X", "a.tif", "--bbox", "a,b,c,d", "--res", "1"],
        ["export", "X", "a.tif", "--bbox", BOX, "--res", "1", "--tile-px", "big"],
        ["export", "X", "a.tif", "--bbox", BOX, "--res", "1", "--band-ids", "r,g"],
    ):
        with pytest.raises(SystemExit) as exit_:
            main(wrong)
        assert exit_.value.code == 2
    capsys.readouterr()


def test_main_opens_its_own_client(monkeypatch: pytest.MonkeyPatch) -> None:
    real = httpx.AsyncClient

    def mocked(**kw: object) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(_handler))

    monkeypatch.setattr(httpx, "AsyncClient", mocked)
    assert main(["layers"]) == 0
