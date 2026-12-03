---
name: add-layer
description: Use when adding, documenting or checking a new ImageServer layer of the EEA (GioLandPublic) in this repository - reads the service description and attribute table, drafts its entry for the README table (and the layer catalog once it exists), records its ?f=json for the live contract test, and runs the live test for it.
---

# Add a layer

A layer is documented only from what the live server says, and reviewed by a
person: nothing about a layer is decided by a model at run time.

1. **Read what the server says.** With `NAME` the service name:

   ```bash
   uv run imageserver-export info NAME --json
   curl -s "https://image.discomap.eea.europa.eu/arcgis/rest/services/GioLandPublic/NAME/ImageServer/rasterAttributeTable?f=json" | head -c 4000
   ```

   If the server answers with an HTML page (an outage notice), stop and say so:
   do not draft from memory.

2. **Draft the entry**, from those two answers only:
   - kind: percentage (0-100), categorical (classes in the attribute table) or change mask;
   - `valid_range`, and every sentinel value with its meaning (254 unclassifiable, 255 no data, ...);
   - the label field (`Class_name` or `class_name`: `label_of()` reads both);
   - native resolution: the product's own (10 m in EPSG:3035 for the HRLs), not
     the `pixelSize` the service reports in EPSG:3857;
   - edition: `edition(NAME)`;
   - near-duplicates in the folder (`imageserver-export layers`): say which one to use.

3. **Add it to the README table** under "The open maps of Europe" (layer, what
   each pixel says, native pixel). If `src/imageserver_export/catalog.*`
   exists (issue #3), add the entry there too, in the same style as the others.

4. **Record and test it live.** Add `NAME` to `README_LAYERS` in
   `tests/live/test_eea_contract.py` if it is in the README table, then:

   ```bash
   LIVE_RECORD_DIR=tests/live/recorded uv run pytest -m live tests/live -k NAME
   ```

   Commit the new `tests/live/recorded/NAME.json`: the weekly workflow diffs against it.

5. `make check`, then open a PR (`docs:` or `feat:` in the title) that lists
   what was read from the server and what a person must confirm.
