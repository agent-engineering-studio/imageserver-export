"""Issue #3: record every EEA layer and draft the catalog a person reviews.

For each ImageServer of ``GioLandPublic`` this writes, under ``--out``
(``tests/live/recorded`` by default):

- ``<name>.json``: the service description (``?f=json``), sorted keys;
- ``<name>.rat.json``: its raster attribute table, when it has one;
- ``services.json``: the folder listing used to define the recorded inventory;
- ``catalog_draft.json``: one guessed entry per layer (kind, valid range,
  sentinels and their labels, label field, native pixel, year).

The draft is a guess from those files and nothing more: a person reads it
against the product documentation, fixes it, and commits the catalog. The
recordings stay, so the catalog test checks the entries against them and the
weekly live run diffs the live descriptions against them.

::

    uv run python tests/live/record_layers.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

from imageserver_export import EEA_FOLDER, EEA_URL, ImageServerError, edition, eea, label_of
from imageserver_export.service import parse_attribute_table, parse_info, parse_services

#: Labels that mark a value as "not a measurement".
_SENTINEL = re.compile(r"no ?data|unclassif|outside|not mapped|nodata|masked", re.I)


def _dump(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def draft(name: str, description: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A guessed catalog entry: every field for a person to check."""
    info = parse_info(json.dumps(description))
    labels = {int(r["Value"]): label_of(r) for r in rows if "Value" in r}
    sentinels = {v: lab for v, lab in labels.items() if lab and _SENTINEL.search(lab)}
    measured = sorted(v for v in labels if v not in sentinels)
    field = next((k for r in rows for k in r if k.lower() in ("class_name", "classname")), None)
    if "change" in name.lower():
        kind = "change"
    elif measured and measured[0] == 0 and measured[-1] == 100 and len(measured) >= 100:
        kind = "percentage"
    elif labels:
        kind = "categorical"
    else:
        kind = "continuous"
    return {
        "name": name,
        "kind": kind,
        "valid_range": [measured[0], measured[-1]] if measured else None,
        "sentinels": {str(v): lab for v, lab in sorted(sentinels.items())},
        "label_field": field,
        "pixel_type": info.pixel_type,
        "pixel_size": list(info.pixel_size),
        "crs": info.crs,
        "year": edition(name),
        "copyright": info.copyright,
        "reviewed": False,
    }


async def _snapshot(out: Path, http: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Record a complete, validated service inventory in a staging directory."""
    entries = []
    response = await http.get(f"{EEA_URL}/{EEA_FOLDER}", params={"f": "json"})
    raw = response.raise_for_status().content
    names = [name.rsplit("/", 1)[-1] for name in parse_services(raw)]
    if not names or len(names) != len(set(names)):
        raise ImageServerError("empty or duplicate EEA ImageServer inventory")
    _dump(out / "services.json", json.loads(raw))
    for name in sorted(names):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ImageServerError(f"unsafe service name: {name!r}")
        url = eea(name)
        response = await http.get(url, params={"f": "json"})
        raw = response.raise_for_status().content
        info = parse_info(raw)
        description = json.loads(raw)
        _dump(out / f"{name}.json", description)
        rows: list[dict[str, Any]] = []
        if info.has_attribute_table:
            response = await http.get(f"{url}/rasterAttributeTable", params={"f": "json"})
            raw = response.raise_for_status().content
            rows = parse_attribute_table(raw)
            if not rows or any("Value" not in row for row in rows):
                raise ImageServerError(f"{name}: raster attribute table has no valid Value rows")
            _dump(out / f"{name}.rat.json", json.loads(raw))
        entries.append(draft(name, description, rows))
        print(f"{name}: {entries[-1]['kind']}", file=sys.stderr)
    _dump(out / "catalog_draft.json", entries)
    return entries


async def record(out: Path) -> list[dict[str, Any]]:
    """Publish a snapshot only if every advertised service was recorded.

    An existing output is never changed. Use a fresh directory for each run,
    then review the raw metadata and product documentation before committing.
    """
    out = out.resolve()
    if out.exists():
        raise FileExistsError(f"choose a new recording directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        staged = Path(tmp) / "snapshot"
        staged.mkdir()
        async with httpx.AsyncClient(follow_redirects=True, timeout=120) as http:
            entries = await _snapshot(staged, http)
        staged.rename(out)
    return entries


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    args.add_argument("--out", type=Path, default=Path(__file__).parent / "recorded")
    entries = asyncio.run(record(args.parse_args().out))
    print(f"{len(entries)} layers recorded", file=sys.stderr)


if __name__ == "__main__":
    main()
