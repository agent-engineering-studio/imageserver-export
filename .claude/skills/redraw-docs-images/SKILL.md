---
name: redraw-docs-images
description: Use when the README or documentation images (banner, Milan map, tiles and sentinel diagrams in docs/images) need to be redrawn or checked - runs docs/make_images.py against the live EEA server and checks the README still points to every file.
---

# Redraw the documentation images

1. Draw them from a real export (needs the live EEA server; the export goes to
   a temporary folder unless a `DATA_DIR` is given):

   ```bash
   uv run --group docs python docs/make_images.py
   ```

   If the server answers with an outage page, stop and say so: keep the old
   images rather than committing broken ones.

2. Check the README and the docs still point to every file, and nothing points
   to a file that is gone:

   ```bash
   ls docs/images
   grep -on 'docs/images/[a-z0-9.-]*' README.md docs/*.md | sort -u
   ```

   The README uses absolute `raw.githubusercontent.com/.../main/docs/images/...`
   URLs (PyPI renders the README too): keep that form.

3. Look at the PNG (read it as an image) and at the diff of the SVGs before
   committing; then `uv run --group docs zensical build` to see the site
   still builds. Commit as `docs: redraw the README images`.
