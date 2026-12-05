"""Answers about a layer, in plain data: what it is, a value at a place, a box summed up.

:class:`Explorer` gathers the questions an assistant, a notebook or a tool
server asks of an ImageServer, each one call returning plain dicts and lists
(JSON-ready)::

    async with Explorer(output=Path("exports")) as explore:
        await explore.list_layers()
        await explore.describe_layer("HRL_ImperviousnessDensity_2018")
        await explore.sample_point("HRL_ImperviousnessDensity_2018", 9.19, 45.46)
        await explore.area_summary("HRL_ImperviousnessDensity_2018", [9.0, 45.4, 9.2, 45.5],
                                   valid_range=[0, 100])
        await explore.export_area("HRL_ImperviousnessDensity_2018", [9.0, 45.4, 9.2, 45.5],
                                  res=100, name="milan")

A ``service`` is either the name of one of the European Environment Agency's
open Copernicus Land layers (``HRL_ImperviousnessDensity_2018``) or the full
URL of any ImageServer. Every number (a value, a mean, a share, a class
count) is computed here, never left to whoever words the answer: see
:data:`ANSWER_RULES`. Only :meth:`Explorer.export_area` writes, and only into
the output folder; areas are capped in pixels, so one call can never ask a
server for a continent at 10 m.

Bad arguments raise :class:`ValueError`, service refusals
:class:`~imageserver_export.errors.ImageServerError`, and network failures
:class:`httpx.HTTPError`: a tool server turns these into the error it shows.
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from types import TracebackType
from typing import Any

import httpx
import numpy as np
import numpy.typing as npt
from limen_common import BBox

from imageserver_export.catalog import default_range, eea_layer
from imageserver_export.client import ImageServer, list_services
from imageserver_export.grid import Grid
from imageserver_export.mosaic import valid_mask
from imageserver_export.service import EEA_FOLDER, EEA_URL, edition, eea

ANSWER_RULES: str = """\
Rasters from ArcGIS ImageServers. By default, the European Environment
Agency's open Copernicus Land Monitoring Service layers of Europe at 10 m:
sealed soil (HRL_ImperviousnessDensity_2018), tree cover
(HRL_TreeCoverDensity_2018), forest type (HRL_DominantLeafType2018),
grassland, water and wetness, small woody features. A `service` is one of
those names (list_layers) or the full URL of any ImageServer.

Start with describe_layer: it says the pixel type, the native resolution and
what each value means; its `catalog` entry, when the layer has one, is the
reviewed kind, valid range and sentinels. Percentage layers use 0-100 and
keep sentinels in the same band (254 unclassifiable, 255 no data): a layer
in the catalog gets its valid_range by default, for any other pass
valid_range [0, 100] so they stay out of every mean. Boxes are [min_lon, min_lat, max_lon, max_lat].
sample_point gives the value at a place; area_summary the mean, the valid
share and the class counts of a box; export_area writes a GeoTIFF.

Report the numbers these functions return; do not compute your own. Credit
the EEA layers as "© European Union, Copernicus Land Monitoring Service,
European Environment Agency (EEA)".
"""
"""The rules for whoever words answers from these data.

Meant for whoever builds an assistant or a tool server on :class:`Explorer`:
pass it as the system prompt or the server instructions. The names it uses
(``list_layers``, ``describe_layer``, ``sample_point``, ``area_summary``,
``export_area``) are the methods of :class:`Explorer`.
"""

#: Pixel types of ``pixelType`` and the numpy dtype that holds them.
DTYPES: dict[str, str] = {
    "U1": "uint8",
    "U2": "uint8",
    "U4": "uint8",
    "U8": "uint8",
    "S8": "int8",
    "U16": "uint16",
    "S16": "int16",
    "U32": "uint32",
    "S32": "int32",
    "F32": "float32",
    "F64": "float64",
}
#: The most pixels :meth:`Explorer.area_summary` reads, by default.
SUMMARY_MAX_PX = 4_000_000
#: The most pixels :meth:`Explorer.export_area` writes, by default.
EXPORT_MAX_PX = 25_000_000
#: The most classes :func:`summarize` lists, largest first.
TOP_CLASSES = 30


def service_url(service: str) -> str:
    """The URL of ``service``: an EEA layer name, or already a URL.

    Raises:
        ValueError: ``service`` is blank.
    """
    service = service.strip()
    if not service:
        raise ValueError("service is an EEA layer name or an ImageServer URL")
    if service.startswith(("http://", "https://")):
        return service.rstrip("/")
    return eea(service)


def label_of(row: Mapping[str, Any]) -> str | None:
    """The class label of an attribute-table row (``Class_name`` or ``class_name``)."""
    return next(
        (str(v) for k, v in row.items() if k.lower() in ("class_name", "classname") and v), None
    )


def check_bbox(bbox: Sequence[float]) -> BBox:
    """``bbox`` as a :class:`limen_common.BBox` (west, south, east, north), checked.

    The box shared by every Limen library; it is still a tuple
    ``(min_lon, min_lat, max_lon, max_lat)``, so callers that unpack it keep working.

    Raises:
        ValueError: not four numbers, or not a box in degrees.
    """
    if len(bbox) != 4:
        raise ValueError("bbox is [min_lon, min_lat, max_lon, max_lat]")
    x0, y0, x1, y1 = (float(v) for v in bbox)
    if not (-180 <= x0 < x1 <= 180 and -90 <= y0 < y1 <= 90):
        raise ValueError(f"bbox is [min_lon, min_lat, max_lon, max_lat] in degrees: {list(bbox)}")
    return BBox.of(x0, y0, x1, y1)


def check_range(valid_range: Sequence[float] | None) -> tuple[float, float] | None:
    """``valid_range`` as ``(low, high)``, checked; ``None`` stays ``None``.

    Raises:
        ValueError: not two numbers with ``low <= high``.
    """
    if valid_range is None:
        return None
    if len(valid_range) != 2 or valid_range[0] > valid_range[1]:
        raise ValueError("valid_range is [low, high]")
    return (float(valid_range[0]), float(valid_range[1]))


def check_pixels(grid: Grid, max_px: int) -> Grid:
    """``grid`` itself if it has at most ``max_px`` pixels.

    Raises:
        ValueError: too many pixels; the message names a resolution that fits.
    """
    if grid.width * grid.height > max_px:
        coarser = grid.res * math.ceil(math.sqrt(grid.width * grid.height / max_px))
        raise ValueError(
            f"{grid.width}x{grid.height} pixels at {grid.res:g} m is over the limit of "
            f"{max_px:,}: use a smaller box or res ≥ {coarser:g}"
        )
    return grid


def check_name(name: str) -> str:
    """``name`` if it is a plain file name: no folders, not hidden, not empty.

    Raises:
        ValueError: otherwise.
    """
    if not name or Path(name).name != name or name.startswith("."):
        raise ValueError("name is a plain file name, without folders")
    return name


def summarize(
    band: npt.NDArray[Any], *, valid_range: tuple[float, float] | None, nodata: float | None
) -> dict[str, Any]:
    """Valid share, mean, min, max and class counts of a band: the numbers to report.

    ``pixels``, ``valid_pixels`` and ``valid_fraction`` always; ``mean``,
    ``min`` and ``max`` when a pixel is valid; for integer bands ``classes``,
    the :data:`TOP_CLASSES` most common values with their ``pixels`` and
    ``share``, largest first.
    """
    mask = valid_mask(band, valid_range=valid_range, nodata=nodata)
    values = band[mask]
    out: dict[str, Any] = {
        "pixels": int(band.size),
        "valid_pixels": int(values.size),
        "valid_fraction": round(float(values.size) / band.size, 4) if band.size else 0.0,
    }
    if values.size:
        out |= {
            "mean": round(float(values.mean()), 3),
            "min": float(values.min()),
            "max": float(values.max()),
        }
    if band.dtype.kind in "iu":
        classes, counts = np.unique(band, return_counts=True)
        order = np.argsort(counts)[::-1][:TOP_CLASSES]
        out["classes"] = [
            {
                "value": int(classes[i]),
                "pixels": int(counts[i]),
                "share": round(float(counts[i]) / band.size, 4),
            }
            for i in order
        ]
    return out


async def value_labels(server: ImageServer) -> dict[int, str]:
    """The label of each value of a thematic layer, from its attribute table.

    Empty when the layer has no attribute table; rows with no label are left out.
    """
    info = await server.info()
    rows = await server.attribute_table() if info.has_attribute_table else []
    return {
        int(r["Value"]): label for r in rows if "Value" in r and (label := label_of(r)) is not None
    }


async def read_area(
    server: ImageServer,
    grid: Grid,
    *,
    valid_range: tuple[float, float] | None = None,
    nodata: float | None = None,
) -> npt.NDArray[Any]:
    """The band of ``grid`` from ``server``, in memory, through a temporary GeoTIFF."""
    import rasterio

    info = await server.info()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "area.tif"
        await server.export(
            grid,
            path,
            pixel_type=info.pixel_type,
            dtype=DTYPES.get(info.pixel_type, "float64"),
            nodata=nodata,
            valid_range=valid_range,
        )
        with rasterio.open(path) as src:
            band: npt.NDArray[Any] = src.read(1)
            return band


class Explorer:
    """The questions to ask of ImageServer layers, each one call returning plain data.

    ``client`` defaults to one the explorer opens and closes itself
    (:meth:`aclose`, or ``async with``). :meth:`export_area` writes into
    ``output`` (default ``./imageserver-exports``). Value labels are read once
    per service and kept.
    """

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        output: Path | None = None,
        summary_max_px: int = SUMMARY_MAX_PX,
        export_max_px: int = EXPORT_MAX_PX,
    ) -> None:
        self._own = client is None
        self.client = client or httpx.AsyncClient(follow_redirects=True)
        self.output = output or Path("imageserver-exports")
        self.summary_max_px = summary_max_px
        self.export_max_px = export_max_px
        self._labels: dict[str, dict[int, str]] = {}

    async def __aenter__(self) -> Explorer:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the HTTP client, if the explorer opened it."""
        if self._own:
            await self.client.aclose()

    def open(self, service: str) -> ImageServer:
        """The :class:`ImageServer` of ``service`` (an EEA layer name or a URL)."""
        return ImageServer(service_url(service), self.client)

    async def labels(self, server: ImageServer) -> dict[int, str]:
        """:func:`value_labels` of ``server``, read once and kept."""
        if server.url not in self._labels:
            self._labels[server.url] = await value_labels(server)
        return self._labels[server.url]

    async def list_layers(self, folder_url: str = f"{EEA_URL}/{EEA_FOLDER}") -> list[str]:
        """The ImageServer layers of a folder; by default the EEA's Copernicus Land layers."""
        names = await list_services(folder_url, self.client)
        return [n.rsplit("/", 1)[-1] for n in names]

    async def describe_layer(self, service: str) -> dict[str, Any]:
        """What a layer is: pixel type, native resolution, CRS, extent, URL, edition, labels.

        ``edition`` is the year in the layer's name (``"2018"``), ``None`` when it has none;
        ``catalog`` the reviewed :class:`~imageserver_export.catalog.Layer` entry, ``None``
        when the layer has none.
        """
        server = self.open(service)
        info = await server.info()
        layer = eea_layer(server.url)
        found = asdict(info) | {
            "url": server.url,
            "edition": edition(server.url),
            "catalog": layer.as_dict() if layer else None,
        }
        found["value_labels"] = {str(k): v for k, v in (await self.labels(server)).items()}
        return found

    async def attribute_table(self, service: str, limit: int = 200) -> list[dict[str, Any]]:
        """The raster attribute table of a thematic layer: every row, up to ``limit`` (1-5000)."""
        if not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        return (await self.open(service).attribute_table())[:limit]

    async def sample_point(
        self, service: str, lon: float, lat: float, res: float | None = None
    ) -> dict[str, Any]:
        """The pixel value at a place, with its label: ``{value, label, res, crs}``.

        ``res`` is the pixel side in metres, in LAEA Europe (default: the
        service's pixel size, 10 m for the EEA layers).
        """
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ValueError("lon and lat are in degrees")
        server = self.open(service)
        info = await server.info()
        from rasterio.warp import transform

        size = res or info.pixel_size[0]
        xs, ys = transform(4326, 3035, [lon], [lat])
        # The one pixel of a grid of ``size`` (on whole multiples) that holds the point.
        grid = Grid(
            crs=3035,
            left=math.floor(xs[0] / size) * size,
            top=(math.floor(ys[0] / size) + 1) * size,
            res=size,
            width=1,
            height=1,
        )
        band = await read_area(server, grid)
        value = band[0, 0].item()
        label = (await self.labels(server)).get(int(value)) if band.dtype.kind in "iu" else None
        return {"value": value, "label": label, "res": size, "crs": grid.crs}

    async def area_summary(
        self,
        service: str,
        bbox: Sequence[float],
        res: float = 100,
        valid_range: Sequence[float] | None = None,
        nodata: float | None = 255,
    ) -> dict[str, Any]:
        """Mean, min, max, valid share and class counts of a box, at ``res`` metres.

        :func:`summarize` of the box, with a ``label`` on each class and the
        ``width``, ``height``, ``res`` and ``crs`` of the grid read.
        ``valid_range`` defaults to the catalog's for the layer
        (:func:`~imageserver_export.catalog.default_range`); pass [0, 100] for
        other percentage layers, so sentinels stay out of the mean.
        """
        server = self.open(service)
        valid = check_range(default_range(server.url, valid_range))
        grid = check_pixels(Grid.from_lonlat(check_bbox(bbox), res=res), self.summary_max_px)
        found = summarize(
            await read_area(server, grid, valid_range=valid, nodata=nodata),
            valid_range=valid,
            nodata=nodata,
        )
        names = await self.labels(server)
        for row in found.get("classes", []):
            row["label"] = names.get(row["value"])
        return found | {"width": grid.width, "height": grid.height, "res": res, "crs": grid.crs}

    async def export_area(
        self,
        service: str,
        bbox: Sequence[float],
        res: float,
        name: str,
        valid_range: Sequence[float] | None = None,
        skip_empty: bool = False,
    ) -> dict[str, Any]:
        """Write a box of a layer as a GeoTIFF ``<name>.tif`` in the output folder.

        LAEA Europe (EPSG:3035), nearest neighbour, written whole or not at
        all. Returns ``{path, width, height, tiles, skipped, valid_fraction, crs,
        edition}``; ``edition`` is the year in the layer's name, ``None`` without one.
        ``valid_range`` defaults to the catalog's for the layer.
        """
        check_name(name)
        server = self.open(service)
        valid = check_range(default_range(server.url, valid_range))
        grid = check_pixels(Grid.from_lonlat(check_bbox(bbox), res=res), self.export_max_px)
        info = await server.info()
        dest = self.output / f"{name.removesuffix('.tif')}.tif"
        result = await server.export(
            grid,
            dest,
            pixel_type=info.pixel_type,
            dtype=DTYPES.get(info.pixel_type, "float64"),
            valid_range=valid,
            skip_empty=skip_empty,
        )
        return {
            "path": str(result.path.resolve()),
            "width": result.width,
            "height": result.height,
            "tiles": result.tiles,
            "skipped": result.skipped,
            "valid_fraction": round(result.valid_fraction, 4),
            "crs": grid.crs,
            "edition": edition(server.url),
        }
