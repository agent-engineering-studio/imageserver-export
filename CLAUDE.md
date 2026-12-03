# imageserver-export

Export ArcGIS ImageServer rasters (the EEA's Copernicus Land layers, or any
ImageServer) to aligned, atomic GeoTIFFs. Async client over pure pieces.

## Invariants

- **Nearest neighbour by default.** `RSP_NearestNeighbor` everywhere a value
  is resampled (requests, COG overviews): bilinear invents valid values next
  to sentinels (255 no data next to 0-100 percentages).
- **A file or nothing.** Every raster is written to `<dest>.part` and renamed
  only when whole; on any error the `.part` is deleted. Same for resume tiles
  (`limen_common.atomic_write`) and COG rewrites.
- **Grids on whole pixels.** Tile bounds are exact multiples of `res`
  (`Grid.snap` grows outward); boxes are reprojected with densified edges.
- **The library computes every number** (`Explorer`, `ANSWER_RULES`); `None`
  means "not measured", never 0 or NaN.
- **100 % test coverage, `mypy --strict`, ruff** clean: `make check` is the gate,
  the same as CI. Tests never touch the network (`httpx.MockTransport`); the
  live tests are in `tests/live`, marked `live`, run weekly.
- Shared building blocks come from `limen-common` (retry policy, `BBox`,
  `atomic_write`): do not write another one here.

## Commands

```bash
make check                               # ruff, mypy, pytest --cov (100 %)
uv run pytest -m live tests/live         # the live EEA contract
uv run --group docs zensical build       # the docs site
```

Commits: Conventional Commits. Every PR fills the Limen epic line of the template.
Skills in `.claude/skills/`: `add-layer`, `redraw-docs-images`, `release`.
