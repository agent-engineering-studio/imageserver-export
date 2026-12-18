# Layer catalog

The reviewed catalog contains the 2018 Imperviousness Density service. Its
percentage range, sentinel values, label field, native resolution, units and
attribution are explicit; unknown service names do not inherit them.

## Recording additional layers for review

Run the offline-tested metadata recorder only when EEA is available, using a
**new** output directory each time:

```bash
uv run python tests/live/record_layers.py --out tests/live/recorded-YYYY-MM-DD
```

It records the folder inventory, service descriptions and advertised raster
attribute tables, then publishes the directory atomically. HTML or ArcGIS JSON
errors, an empty inventory or a malformed attribute table do not publish a
partial snapshot; an existing recording is not overwritten. The draft is
not the catalog: all entries remain `reviewed: false`. Before extending the
catalog, review the raw metadata against the official product documentation
(including native CRS, resolution, unit and licence). Unknown sentinels must
not be guessed. Commit a verified snapshot for later contract testing.

On 18 December 2026 the public EEA folder returned the EEA's temporary
disruption HTML page. No fresh service metadata was retrieved. The remaining
catalog entries and repeated raster-window experiment (#5) remain incomplete;
the offline synthetic fixtures are not a recording of real EEA data.

::: imageserver_export.catalog
