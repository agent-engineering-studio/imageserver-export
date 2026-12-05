"""``imageserver-export``: the library from a shell, no new logic.

::

    imageserver-export layers                          # the EEA layers
    imageserver-export info HRL_ImperviousnessDensity_2018
    imageserver-export export HRL_ImperviousnessDensity_2018 \\
        --bbox 8.95,45.33,9.45,45.62 --res 100 --valid-range 0,100 milan.tif
    imageserver-export aggregate milan.tif --factor 10 --out milan_1km.tif

A layer name means an EEA layer; a URL means any ImageServer. Progress goes
to stderr; ``--json`` prints the result as JSON on stdout. Bad arguments
exit with 2, a service or network failure with 1.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from imageserver_export.aggregate import aggregate
from imageserver_export.catalog import default_range
from imageserver_export.client import ImageServer, list_services
from imageserver_export.errors import ImageServerError
from imageserver_export.explore import DTYPES, check_range, service_url
from imageserver_export.grid import Grid
from imageserver_export.service import EEA_FOLDER, EEA_URL, edition


def _numbers(text: str, count: int, what: str) -> tuple[float, ...]:
    try:
        values = tuple(float(v) for v in text.split(","))
    except ValueError:
        values = ()
    if len(values) != count:
        raise argparse.ArgumentTypeError(f"{what} is {count} numbers separated by commas")
    return values


def _bbox(text: str) -> tuple[float, ...]:
    x0, y0, x1, y1 = _numbers(text, 4, "--bbox")
    if not (x0 < x1 and y0 < y1):
        raise argparse.ArgumentTypeError("--bbox is xmin,ymin,xmax,ymax with min < max")
    return (x0, y0, x1, y1)


def _range(text: str) -> tuple[float, float]:
    low, high = _numbers(text, 2, "--valid-range")
    return (low, high)


def _ids(text: str) -> list[int]:
    try:
        return [int(v) for v in text.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError("--band-ids is band indexes separated by commas") from None


def _int_or_auto(text: str) -> int | str:
    if text == "auto":
        return text
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a whole number, or auto") from None


def parser() -> argparse.ArgumentParser:
    """The command line, for ``--help`` and for the docs."""
    top = argparse.ArgumentParser(
        prog="imageserver-export",
        description="Export ArcGIS ImageServer rasters (the EEA's Copernicus Land layers, "
        "or any ImageServer URL) to aligned, atomic GeoTIFFs.",
    )
    sub = top.add_subparsers(dest="command", required=True)

    layers = sub.add_parser("layers", help="the ImageServer layers of a folder (EEA by default)")
    layers.add_argument("--folder", default=f"{EEA_URL}/{EEA_FOLDER}", help="folder URL")
    layers.add_argument("--json", action="store_true", help="a JSON list on stdout")

    info = sub.add_parser("info", help="what a service says about itself")
    info.add_argument("service", help="an EEA layer name or an ImageServer URL")
    info.add_argument("--json", action="store_true", help="JSON on stdout")

    export = sub.add_parser("export", help="an area of a service as a GeoTIFF")
    export.add_argument("service", help="an EEA layer name or an ImageServer URL")
    export.add_argument("dest", type=Path, help="the GeoTIFF to write")
    export.add_argument("--bbox", type=_bbox, required=True, help="xmin,ymin,xmax,ymax")
    export.add_argument("--bbox-crs", type=int, default=4326, help="EPSG of --bbox (4326)")
    export.add_argument("--res", type=float, required=True, help="pixel side in CRS units")
    export.add_argument("--crs", type=int, default=3035, help="EPSG of the raster (3035)")
    export.add_argument("--valid-range", type=_range, help="low,high: the valid values")
    export.add_argument("--nodata", type=float, default=255, help="the no-data value (255)")
    export.add_argument("--pixel-type", help="pixelType to ask for (default: the service's)")
    export.add_argument("--tile-px", type=_int_or_auto, default=2048, help="tile side, or auto")
    export.add_argument("--concurrency", type=_int_or_auto, default=3, help="number, or auto")
    export.add_argument("--resume", action="store_true", help="keep tiles across failed runs")
    export.add_argument("--skip-empty", action="store_true", help="no request for empty tiles")
    export.add_argument("--skip-px", type=int, help="decide emptiness on sub-tiles of this side")
    export.add_argument("--cog", action="store_true", help="a Cloud-Optimized GeoTIFF")
    export.add_argument("--bands", type=int, help="how many bands to write")
    export.add_argument("--band-ids", type=_ids, help="0-based bands to ask for, e.g. 2,1,0")
    export.add_argument("--json", action="store_true", help="the summary as JSON on stdout")

    agg = sub.add_parser("aggregate", help="mean and valid share of coarse cells")
    agg.add_argument("path", type=Path, help="a GeoTIFF")
    agg.add_argument("--factor", type=int, required=True, help="cell side, in pixels")
    agg.add_argument("--out", type=Path, required=True, help="the 2-band GeoTIFF to write")
    agg.add_argument("--valid-range", type=_range, help="low,high: the valid values")
    agg.add_argument("--json", action="store_true", help="the summary as JSON on stdout")
    return top


def _print(found: Any, as_json: bool, text: str) -> None:
    print(json.dumps(found, indent=2, default=str) if as_json else text)


def _progress(done: int, total: int) -> None:
    print(f"\r{done}/{total} tiles", end="" if done < total else "\n", file=sys.stderr)


async def _run(args: argparse.Namespace, client: httpx.AsyncClient) -> None:
    if args.command == "layers":
        names = [n.rsplit("/", 1)[-1] for n in await list_services(args.folder, client)]
        _print(names, args.json, "\n".join(names))
        return
    if args.command == "aggregate":
        write_aggregate(args.path, args.factor, args.out, valid_range=args.valid_range)
        found = {"path": str(args.out), "factor": args.factor}
        _print(found, args.json, f"wrote {args.out}")
        return
    server = ImageServer(service_url(args.service), client)
    info = await server.info()
    if args.command == "info":
        found = asdict(info) | {"url": server.url, "edition": edition(server.url)}
        lines = [f"{k}: {v}" for k, v in found.items()]
        _print(found, args.json, "\n".join(lines))
        return
    grid = Grid.from_bounds(args.bbox, args.bbox_crs, res=args.res, crs=args.crs)
    pixel_type = args.pixel_type or info.pixel_type
    result = await server.export(
        grid,
        args.dest,
        pixel_type=pixel_type,
        dtype=DTYPES.get(pixel_type, "float64"),
        nodata=args.nodata,
        valid_range=check_range(default_range(server.url, args.valid_range)),
        tile_px=args.tile_px,
        concurrency=args.concurrency,
        on_tile=_progress,
        skip_empty=args.skip_empty,
        skip_px=args.skip_px,
        resume=args.resume,
        cog=args.cog,
        bands=args.bands,
        band_ids=args.band_ids,
    )
    found = asdict(result) | {"valid_fraction": round(result.valid_fraction, 4)}
    _print(
        found,
        args.json,
        f"wrote {result.path}: {result.width}x{result.height} px, "
        f"{result.valid_fraction:.1%} valid, {result.skipped} of {result.tiles} tiles skipped",
    )


def write_aggregate(
    path: Path, factor: int, out: Path, *, valid_range: tuple[float, float] | None = None
) -> None:
    """:func:`~imageserver_export.aggregate.aggregate` as a GeoTIFF.

    Band 1 the mean, band 2 the valid share; float32, NaN where a cell has no
    valid pixel; written through ``<out>.part``.
    """
    import rasterio

    cells = aggregate(path, factor, valid_range=valid_range)
    part = out.with_name(f"{out.name}.part")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with rasterio.open(
            part,
            "w",
            driver="GTiff",
            width=cells.grid.width,
            height=cells.grid.height,
            count=2,
            dtype="float32",
            crs=f"EPSG:{cells.grid.crs}",
            transform=cells.grid.transform,
            nodata=float("nan"),
            compress="deflate",
        ) as dst:
            dst.write(cells.mean, 1)
            dst.write(cells.valid_fraction, 2)
            dst.set_band_description(1, "mean")
            dst.set_band_description(2, "valid_fraction")
            dst.update_tags(source=str(path), factor=str(factor))
        part.replace(out)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def main(argv: Sequence[str] | None = None, *, client: httpx.AsyncClient | None = None) -> int:
    """Run the command line; the exit code."""
    args = parser().parse_args(argv)

    async def go() -> None:
        http = client or httpx.AsyncClient(follow_redirects=True)
        try:
            await _run(args, http)
        finally:
            if client is None:
                await http.aclose()

    try:
        asyncio.run(go())
    except (ImageServerError, httpx.HTTPError, OSError) as exc:
        print(f"imageserver-export: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"imageserver-export: {exc}", file=sys.stderr)
        return 2
    return 0
