# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- The weekly live contract no longer needs a model or the `ANTHROPIC_API_KEY`
  secret: on a failure `.github/scripts/live-triage.sh` opens or updates the
  one `live-contract` issue with the failed tests and the errors the server
  answered with.

## [0.5.0] - 2026-12-05

### Added

- A reviewed layer catalog, `imageserver_export.catalog`: `Layer` (kind,
  year, native `res` and `crs`, `valid_range`, `sentinels` and their meaning),
  `CATALOG` by service name, `eea_layer(name_or_eea_url)` and
  `default_range(service, valid_range)`. `Explorer.area_summary()`,
  `Explorer.export_area()` and `imageserver-export export` use the layer's
  `valid_range` when the caller passes none, so sentinels stay out of every
  mean without asking; `Explorer.describe_layer()` returns the entry as
  `catalog` (`None` for a layer without one), and `ANSWER_RULES` point to it.
  The catalog holds only `HRL_ImperviousnessDensity_2018` (0-100; 254
  unclassifiable, 255 no data) for now: the other layers wait for the EEA
  server, to be recorded and reviewed. ([#3])
- The `live` workflow says when the EEA server is back. A daily probe asks
  for one service description (`?f=json`); a 200 that is JSON counts as up,
  an outage page does not. When the server is up, every open issue labelled
  `waits-for-eea` gets one comment with the scripts it needs, and the label
  is removed (`.github/scripts/eea-back.sh`). A passing weekly contract run
  does the same and closes the open `live-contract` issue.
- `tests/live/repeat_window.py` (#5) and `tests/live/record_layers.py` (#3):
  the scripts those issues need once the server answers.

## [0.4.0] - 2026-12-03

### Added

- `edition(service)`: the year in a service's name (`"2018"`), `None` when it
  has none. Every export records it as the `edition` GeoTIFF tag;
  `Explorer.describe_layer()` and `Explorer.export_area()` return it. ([#16])
- `Grid.from_bounds(bounds, src_crs, *, res, crs=3035)`: a box in any CRS,
  reprojected with densified edges and snapped outward; `Grid.from_lonlat` is
  now `from_bounds` from EPSG:4326. ([#10])
- Multi-band exports: `export(..., bands=n)` writes every band of the
  service, `band_ids=[...]` (0-based, sent as `bandIds`) asks for a subset in
  that order; each tile is checked to hold that many bands. `valid_band`
  (1-based, default 1) is the band valid pixels are counted and `skip_empty`
  judged on; `None` counts a pixel only when every band holds data.
  `Mosaic(..., count=1, valid_band=1)`, `read_bands()`, `valid_pixels()`,
  `export_params(..., band_ids=None)`. ([#10])
- `export(..., skip_empty=True, skip_px=256)`: decide emptiness on sub-tiles
  of `skip_px` and merge the non-empty ones back into requests as large as
  `tile_px`; the overview is `skip_px // 64` times coarser. On Italy at 100 m
  with `tile_px=2048` the per-tile decision skipped 0 of 42 tiles. Pixels
  are identical to a full export. `merge()` and `split()`, pure. ([#6])
- `export(..., tile_px="auto")`: the largest image the service allows
  (`maxImageWidth`/`maxImageHeight`), capped at `AUTO_TILE_CAP` = 4096 px.
  `export(..., concurrency="auto")`: an AIMD loop (`Aimd`) from 2 to 8
  requests in flight, one more after a window at a stable speed per pixel,
  halved on a 429/503 (also those retried) or a request over twice the best
  time per pixel. Each decision goes to the new `on_event(Event(kind, value,
  reason))`. `Gate`, `auto_tile_px()`; `ImageServer(..., clock=time.monotonic)`
  times the requests. Both opt-in. ([#7])
- `export(..., cog=True)` / `Mosaic(..., cog=True)`: a Cloud-Optimized
  GeoTIFF, with overviews by nearest neighbour down to one 256 px block, IFDs
  before the data; the `.part` is rewritten before the rename, so still a
  file or nothing. `to_cog(src, dst)`. ([#9])
- `imageserver-export`, a command line over the library (argparse, no new
  dependency): `layers`, `info`, `export` (every export option, `--bbox-crs`
  for a box in another CRS) and `aggregate` (a 2-band GeoTIFF: mean, valid
  share). A layer name means an EEA layer, a URL any ImageServer; progress
  on stderr, `--json` on stdout; exit 2 for bad arguments, 1 for a service
  or network failure. ([#8])
- `tests/live/`: the contract with the live EEA server (layers listed, each
  description parsed, a Milan export's size, CRS and valid share within a
  tolerance, attribute tables with `Value` and labels, a bad request still an
  `ImageServerError`). Marked `live`, excluded by default; the `live`
  workflow runs it weekly and on demand, records every `?f=json`, and on a
  failure lets Claude open or update one `live-contract` issue with a
  diagnosis (words only; it needs the `ANTHROPIC_API_KEY` secret). ([#4])
- `CLAUDE.md` (the invariants) and three Claude Code skills in
  `.claude/skills/`: `add-layer`, `redraw-docs-images`, `release`. ([#11])

### Changed

- The library depends on [limen-common](https://github.com/agent-engineering-studio/limen-common)
  (`limen-common[http]>=0.1.1`), the building blocks shared by the Limen
  libraries. ([#16])
- `ImageServer` retries with `limen_common.http.send`: the same statuses as
  before (429, 500, 502, 503, 504) and transport errors, still
  `httpx.HTTPStatusError` when the service is busy after the last try; but a
  `Retry-After` in seconds is now honoured and no wait is longer than 30 s.
- `resume` writes its tiles with `limen_common.atomic_write` (`.part`, fsync,
  rename): a tile already being written when a run fails is kept whole.
- `check_bbox()` returns a `limen_common.BBox` (still the tuple
  `(min_lon, min_lat, max_lon, max_lat)`).
- The coverage gate is 100 % (`fail_under`), as `make check` already promised. ([#11])

[#4]: https://github.com/agent-engineering-studio/imageserver-export/issues/4
[#6]: https://github.com/agent-engineering-studio/imageserver-export/issues/6
[#7]: https://github.com/agent-engineering-studio/imageserver-export/issues/7
[#8]: https://github.com/agent-engineering-studio/imageserver-export/issues/8
[#9]: https://github.com/agent-engineering-studio/imageserver-export/issues/9
[#10]: https://github.com/agent-engineering-studio/imageserver-export/issues/10
[#11]: https://github.com/agent-engineering-studio/imageserver-export/issues/11
[#16]: https://github.com/agent-engineering-studio/imageserver-export/issues/16
[#3]: https://github.com/agent-engineering-studio/imageserver-export/issues/3

## [0.3.0] - 2026-11-29

### Removed

- The MCP server: `imageserver_export.mcp_server`, the `imageserver-mcp`
  command and the `mcp` extra. Its tools are now plain Python (below), for a
  tool server that lives outside this library to call.

### Added

- `Explorer(client=None, *, output=None, summary_max_px=4_000_000,
  export_max_px=25_000_000)` in `imageserver_export.explore`, with
  `list_layers()`, `describe_layer()`, `attribute_table()`, `sample_point()`,
  `area_summary()` and `export_area()`: each answer one call, as plain data;
  areas capped in pixels; only `export_area` writes, into `output`.
- `ANSWER_RULES`: the rules for whoever words answers from these data.
- `service_url()`, `label_of()`, `value_labels()`, `read_area()`,
  `summarize()`, `check_bbox()`, `check_range()`, `check_pixels()`,
  `check_name()`.

### Changed

- The documentation site is built with [Zensical](https://zensical.org/)
  (configured in `zensical.toml`) instead of MkDocs Material.

## [0.2.0] - 2026-11-04

### Added

- Provenance in every export: the GeoTIFF records `source` (the service URL),
  `interpolation`, `pixel_type`, `valid_range`, `created` (UTC), `software`
  and `valid_px` as metadata tags. `export(..., tags={...})` adds to them;
  `Mosaic(..., tags=...)` writes them when the mosaic is whole.
- `export(..., skip_empty=True)`: one coarse overview first, then no request
  for the tiles with no data on or next to them, filled with `nodata`.
  Off by default: a feature smaller than an overview pixel can be missed.
- `export(..., resume=True)`: checked tiles are kept in `<dest>.tiles/` and
  reused by the next run after a failure; deleted once the file is whole.
- `Export.skipped` and `Export.reused`.
- `aggregate(path, factor, valid_range=...)`: the mean and the valid share
  of each `factor` x `factor` cell, read one strip at a time.
- `Mosaic.fill(tile)`, `occupied()`, `valid_mask()`, `read_band()`.
- `imageserver-mcp`, an MCP server for AI agents (`pip install
  "imageserver-export[mcp]"`): `list_layers`, `describe_layer`,
  `attribute_table`, `sample_point`, `area_summary`, `export_area`. Every
  number is computed by the library; areas are capped in pixels; only
  `export_area` writes, into the output folder. stdio or streamable HTTP
  (`/mcp`, `/health`).

## [0.1.0] - 2026-11-03

### Added

- `ImageServer.export(grid, dest)`: an area of any ArcGIS ImageServer as one
  tiled, compressed GeoTIFF, written to `.part` and renamed only when whole.
- `Grid.from_lonlat` / `Grid.snap`: a target grid on whole pixels, reprojected
  with densified edges; `plan()` cuts it into tiles the server accepts.
- `export_params` / `check_image`: one `exportImage` request, and the JSON
  error an ImageServer sends with HTTP 200.
- `ImageServer.info()`, `attribute_table()`, `list_services()`, and `eea(name)`
  for the European Environment Agency's open Copernicus Land layers.
- `send=`: route every request through your own HTTP layer.
