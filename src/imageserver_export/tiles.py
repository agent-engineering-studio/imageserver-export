"""Cutting a grid into requests the service accepts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from imageserver_export.grid import Bounds, Grid

if TYPE_CHECKING:
    import numpy as np

#: Default tile side: well under the 4,100 px most services allow, so one
#: failed request costs a few MB, not the whole export.
DEFAULT_TILE_PX = 2048


@dataclass(frozen=True, slots=True)
class Tile:
    """A window of the target grid, in pixels."""

    col_off: int
    row_off: int
    width: int
    height: int

    def bounds(self, grid: Grid) -> Bounds:
        """The tile's box in the grid's CRS: whole pixels by construction."""
        x0 = grid.left + self.col_off * grid.res
        y1 = grid.top - self.row_off * grid.res
        return (x0, y1 - self.height * grid.res, x0 + self.width * grid.res, y1)


def plan(grid: Grid, *, tile_px: int = DEFAULT_TILE_PX) -> list[Tile]:
    """Tiles that cover the grid exactly once, edge tiles clamped to the grid."""
    if tile_px < 1:
        raise ValueError("tile_px must be ≥ 1")
    return [
        Tile(
            col_off=col,
            row_off=row,
            width=min(tile_px, grid.width - col),
            height=min(tile_px, grid.height - row),
        )
        for row in range(0, grid.height, tile_px)
        for col in range(0, grid.width, tile_px)
    ]


def occupied(tile: Tile, valid: np.ndarray, factor: int) -> bool:
    """Whether a tile may hold data, judged on an overview ``factor`` times coarser.

    ``valid`` marks the overview pixels that hold data. The tile's footprint
    on the overview is grown by one overview pixel on every side, so data
    sampled just across a tile edge still keeps the tile.
    """
    r0 = max(tile.row_off // factor - 1, 0)
    c0 = max(tile.col_off // factor - 1, 0)
    r1 = (tile.row_off + tile.height - 1) // factor + 2
    c1 = (tile.col_off + tile.width - 1) // factor + 2
    return bool(valid[r0:r1, c0:c1].any())


def merge(cells: set[tuple[int, int]], k: int) -> list[tuple[int, int, int, int]]:
    """Rectangles of whole cells covering ``cells`` once, none crossing a ``k`` x ``k`` block.

    ``cells`` are ``(row, col)`` indexes; each rectangle is ``(row0, col0,
    row1, col1)``, ends excluded. Greedy: in each block, a run of cells along
    a row grows down while the rows below hold the same run. Few rectangles,
    never one larger than ``k`` x ``k`` cells.
    """
    if k < 1:
        raise ValueError("k must be ≥ 1")
    left = set(cells)
    out: list[tuple[int, int, int, int]] = []
    for r, c in sorted(cells):
        if (r, c) not in left:
            continue
        stop_c = (c // k + 1) * k
        c1 = c + 1
        while c1 < stop_c and (r, c1) in left:
            c1 += 1
        stop_r = (r // k + 1) * k
        r1 = r + 1
        while r1 < stop_r and all((r1, j) in left for j in range(c, c1)):
            r1 += 1
        for i in range(r, r1):
            for j in range(c, c1):
                left.discard((i, j))
        out.append((r, c, r1, c1))
    return out


def split(
    grid: Grid, valid: np.ndarray, factor: int, *, tile_px: int, skip_px: int
) -> tuple[list[Tile], list[Tile]]:
    """The tiles to request and the tiles to fill, deciding emptiness per ``skip_px`` sub-tile.

    The grid is cut into sub-tiles of ``skip_px``; those with no valid
    overview pixel on or next to them (:func:`occupied`) are to fill, the
    others are merged back into requests as large as ``tile_px`` allows
    (:func:`merge`). ``tile_px`` is rounded down to a whole number of
    sub-tiles. With ``skip_px == tile_px`` this is the per-tile decision.
    """
    if not 1 <= skip_px <= tile_px:
        raise ValueError("skip_px must be between 1 and tile_px")
    subs = plan(grid, tile_px=skip_px)
    keep = {
        (s.row_off // skip_px, s.col_off // skip_px) for s in subs if occupied(s, valid, factor)
    }
    empty = [s for s in subs if (s.row_off // skip_px, s.col_off // skip_px) not in keep]
    requests = []
    for r0, c0, r1, c1 in merge(keep, tile_px // skip_px):
        row_off, col_off = r0 * skip_px, c0 * skip_px
        requests.append(
            Tile(
                col_off=col_off,
                row_off=row_off,
                width=min(c1 * skip_px, grid.width) - col_off,
                height=min(r1 * skip_px, grid.height) - row_off,
            )
        )
    return requests, empty
