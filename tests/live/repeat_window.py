"""Issue #5: does the EEA server return the same pixels for the same request?

Two exports of Italy at 100 m (2026-11-04) differed in two pixels, row
13012, cols 7918-7919 of the grid, 240 in one run and a valid value in the
other. This script asks for those pixels ``--runs`` times in two ways:

- ``window``: a 64 x 64 request centred on them;
- ``tile``: the very 2048 px tile the national export asked for.

and prints, for each way, the values the two pixels took and how many pixels
of the request ever changed. Same values every time in both ways: the
server is deterministic and the November difference was transient. Changes
in ``tile`` only: an effect of the request's extent. Changes in both: the
server is not deterministic there, and the live test keeps tolerances.

::

    uv run python tests/live/repeat_window.py --runs 10 --json report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import rasterio

from imageserver_export import Grid, ImageServer, eea

LAYER = "HRL_ImperviousnessDensity_2018"
#: Limen's Italy box, at 100 m in EPSG:3035: a grid of 10882 x 13195.
ITALY = (6.627, 35.494, 18.519, 47.092)
RES = 100
#: The pixels that differed (row, col) in the national grid.
PIXELS = [(13012, 7918), (13012, 7919)]
TILE_PX = 2048


def sub_grid(grid: Grid, row: int, col: int, height: int, width: int) -> Grid:
    """The part of ``grid`` from pixel (``row``, ``col``), ``height`` x ``width``."""
    return Grid(
        crs=grid.crs,
        left=grid.left + col * grid.res,
        top=grid.top - row * grid.res,
        res=grid.res,
        width=width,
        height=height,
    )


def requests(grid: Grid) -> dict[str, tuple[Grid, int, int]]:
    """Each way of asking: its grid and the offset of the first pixel in it."""
    row, col = PIXELS[0]
    w_row, w_col = row - 32, col - 32
    t_row, t_col = row // TILE_PX * TILE_PX, col // TILE_PX * TILE_PX
    t_h = min(TILE_PX, grid.height - t_row)
    t_w = min(TILE_PX, grid.width - t_col)
    return {
        "window": (sub_grid(grid, w_row, w_col, 64, 64), row - w_row, col - w_col),
        "tile": (sub_grid(grid, t_row, t_col, t_h, t_w), row - t_row, col - t_col),
    }


async def run(runs: int) -> dict[str, Any]:
    grid = Grid.from_lonlat(ITALY, res=RES)
    report: dict[str, Any] = {"layer": LAYER, "grid": [grid.width, grid.height], "runs": runs}
    async with (
        httpx.AsyncClient(follow_redirects=True, timeout=180) as http,
        ImageServer(eea(LAYER), http) as server,
    ):
        for name, (sub, r0, c0) in requests(grid).items():
            arrays = []
            for i in range(runs):
                with tempfile.TemporaryDirectory() as tmp:
                    dest = Path(tmp) / f"{name}-{i}.tif"
                    # One request for the whole sub-grid, as the export sent it.
                    await server.export(sub, dest, valid_range=(0, 100), tile_px=TILE_PX)
                    with rasterio.open(dest) as src:
                        arrays.append(src.read(1))
                print(f"{name}: run {i + 1}/{runs}", file=sys.stderr)
            stack = np.stack(arrays)
            changed = (stack != stack[0]).any(axis=0)
            first_row, first_col = PIXELS[0]
            values = {
                f"{r},{c}": dict(
                    Counter(int(v) for v in stack[:, r0 + r - first_row, c0 + c - first_col])
                )
                for r, c in PIXELS
            }
            report[name] = {
                "shape": list(stack.shape[1:]),
                "pixels_that_changed": int(changed.sum()),
                "values_of_the_two_pixels": values,
                "values_240_seen": int((stack == 240).any(axis=0).sum()),
            }
    return report


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    args.add_argument("--runs", type=int, default=10)
    args.add_argument("--json", type=Path, help="write the report here too")
    ns = args.parse_args()
    report = asyncio.run(run(ns.runs))
    text = json.dumps(report, indent=2)
    print(text)
    if ns.json:
        ns.json.write_text(text + "\n")


if __name__ == "__main__":
    main()
