"""Writing tiles into one GeoTIFF that exists only when it is whole."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any

from imageserver_export.errors import ImageServerError
from imageserver_export.grid import Grid
from imageserver_export.tiles import Tile

if TYPE_CHECKING:
    import numpy as np


def valid_mask(
    band: np.ndarray, *, valid_range: tuple[float, float] | None, nodata: float | None
) -> np.ndarray:
    """Which pixels hold data: inside ``valid_range``, else not ``nodata``, else all."""
    import numpy as np

    if valid_range is not None:
        low, high = valid_range
        mask: np.ndarray = (band >= low) & (band <= high)
        return mask
    if nodata is not None:
        return np.asarray(band != nodata)
    return np.ones(band.shape, dtype=bool)


def read_band(image: bytes) -> np.ndarray:
    """The first band of a GeoTIFF held in memory."""
    from rasterio.io import MemoryFile

    with MemoryFile(image) as mem, mem.open() as src:
        band: np.ndarray = src.read(1)
    return band


def read_bands(image: bytes) -> np.ndarray:
    """Every band of a GeoTIFF held in memory: an array of ``(bands, rows, cols)``."""
    from rasterio.io import MemoryFile

    with MemoryFile(image) as mem, mem.open() as src:
        bands: np.ndarray = src.read()
    return bands


def valid_pixels(
    bands: np.ndarray,
    *,
    valid_band: int | None,
    valid_range: tuple[float, float] | None,
    nodata: float | None,
) -> np.ndarray:
    """Which pixels of ``(bands, rows, cols)`` hold data, judged on one band or on all.

    ``valid_band`` is 1-based (the GeoTIFF band number); ``None`` keeps a pixel
    only when every band holds data there (:func:`valid_mask` on each).
    """
    import numpy as np

    if valid_band is not None:
        return valid_mask(bands[valid_band - 1], valid_range=valid_range, nodata=nodata)
    return np.asarray(valid_mask(bands, valid_range=valid_range, nodata=nodata).all(axis=0))


def to_cog(src: Path, dst: Path) -> None:
    """Rewrite the GeoTIFF ``src`` as a Cloud-Optimized GeoTIFF at ``dst``.

    Overviews halve the size down to one 256 px block, by nearest
    neighbour; blocks of 256 px, deflate, metadata tags kept.
    """
    from rasterio.shutil import copy

    copy(
        src,
        dst,
        driver="COG",
        BLOCKSIZE=256,
        COMPRESS="DEFLATE",
        OVERVIEWS="AUTO",
        OVERVIEW_RESAMPLING="NEAREST",
        RESAMPLING="NEAREST",
        BIGTIFF="IF_SAFER",
    )


class Mosaic:
    """A tiled, compressed GeoTIFF on ``grid``, written to ``<path>.part``.

    Used as a context manager: on a clean exit the ``.part`` is renamed to
    ``path``; on an exception it is deleted. A half-written raster that a
    later reader takes for a whole one is worse than no raster.

    ``tags`` are written as GeoTIFF metadata when the mosaic is whole,
    together with ``valid_px``: where the pixels came from travels with them.

    ``count`` bands are written; ``valid_px`` counts the pixels valid on band
    ``valid_band`` (1-based), or on every band when it is ``None``.

    ``cog`` writes a Cloud-Optimized GeoTIFF: once the ``.part`` is whole,
    overviews are built by nearest neighbour (averaging would blend the 255
    "no data" sentinel into the percentages) and the file is rewritten with
    its overviews and IFDs in COG order, still before the rename. A reader
    can then take a national raster straight from object storage
    (GDAL ``/vsicurl/``, QGIS, web viewers), one window and one zoom at a time.
    """

    def __init__(
        self,
        path: Path,
        grid: Grid,
        *,
        dtype: str = "uint8",
        nodata: float | None = 255,
        valid_range: tuple[float, float] | None = None,
        tags: Mapping[str, str] | None = None,
        count: int = 1,
        valid_band: int | None = 1,
        cog: bool = False,
    ) -> None:
        if count < 1:
            raise ValueError("count must be ≥ 1")
        if valid_band is not None and not 1 <= valid_band <= count:
            raise ValueError(f"valid_band is a band number from 1 to {count}, or None")
        self.path = path
        self.partial = path.with_name(f"{path.name}.part")
        self.grid = grid
        self.dtype = dtype
        self.nodata = nodata
        self.valid_range = valid_range
        self.tags = dict(tags or {})
        self.count = count
        self.valid_band = valid_band
        self.cog = cog
        self.valid_px = 0
        self._dst: Any = None

    def __enter__(self) -> Mosaic:
        import rasterio

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._dst = rasterio.open(
            self.partial,
            "w",
            driver="GTiff",
            width=self.grid.width,
            height=self.grid.height,
            count=self.count,
            dtype=self.dtype,
            crs=f"EPSG:{self.grid.crs}",
            transform=self.grid.transform,
            nodata=self.nodata,
            tiled=True,
            blockxsize=256,
            blockysize=256,
            compress="deflate",
            BIGTIFF="IF_SAFER",
        )
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._dst is not None:
            if exc_type is None:
                self._dst.update_tags(**self.tags, valid_px=str(self.valid_px))
            self._dst.close()
        if exc_type is not None:
            self.partial.unlink(missing_ok=True)
            return
        if self.cog:
            cog = self.path.with_name(f"{self.path.name}.cog.part")
            try:
                to_cog(self.partial, cog)
            except BaseException:
                cog.unlink(missing_ok=True)
                self.partial.unlink(missing_ok=True)
                raise
            self.partial.unlink()
            cog.replace(self.path)
        else:
            self.partial.replace(self.path)

    def paste(self, tile: Tile, image: bytes) -> int:
        """Write one tile into its window, every band; the number of valid pixels in it.

        A tile whose size or band count differs from the one asked for
        raises: pasting it would shift the data by however many pixels the
        service got wrong, or mix bands up.
        """
        import numpy as np
        from rasterio.windows import Window

        bands = read_bands(image)
        if bands.shape != (self.count, tile.height, tile.width):
            raise ImageServerError(
                f"the service returned {bands.shape[2]}x{bands.shape[1]} pixels "
                f"in {bands.shape[0]} band(s) for a {tile.width}x{tile.height} tile "
                f"in {self.count}"
            )
        bands = bands.astype(self.dtype, copy=False)
        self._dst.write(bands, window=Window(tile.col_off, tile.row_off, tile.width, tile.height))
        valid = int(
            np.count_nonzero(
                valid_pixels(
                    bands,
                    valid_band=self.valid_band,
                    valid_range=self.valid_range,
                    nodata=self.nodata,
                )
            )
        )
        self.valid_px += valid
        return valid

    def fill(self, tile: Tile) -> None:
        """Write ``nodata`` into a tile's window, every band: a tile known to hold no data."""
        import numpy as np
        from rasterio.windows import Window

        if self.nodata is None:
            raise ValueError("filling a tile needs a nodata value")
        bands = np.full((self.count, tile.height, tile.width), self.nodata, dtype=self.dtype)
        self._dst.write(bands, window=Window(tile.col_off, tile.row_off, tile.width, tile.height))
