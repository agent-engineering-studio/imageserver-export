"""Issue #3: record every EEA layer and draft the catalog a person reviews.

For each ImageServer of ``GioLandPublic`` this writes, under ``--out``
(``tests/live/recorded`` by default):

- ``<name>.json``: the service description (``?f=json``), sorted keys;
- ``<name>.rat.json``: its raster attribute table, when it has one;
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
from pathlib import Path
from typing import Any

import httpx

from imageserver_export import EEA_FOLDER, EEA_URL, edition, eea, label_of, list_services
from imageserver_export.service import parse_info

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


async def record(out: Path) -> list[dict[str, Any]]:
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    async with httpx.AsyncClient(follow_redirects=True, timeout=120) as http:
        names = [n.rsplit("/", 1)[-1] for n in await list_services(f"{EEA_URL}/{EEA_FOLDER}", http)]
        for name in sorted(names):
            url = eea(name)
            description = (await http.get(url, params={"f": "json"})).raise_for_status().json()
            _dump(out / f"{name}.json", description)
            rows: list[dict[str, Any]] = []
            if description.get("hasRasterAttributeTable"):
                rat = await http.get(f"{url}/rasterAttributeTable", params={"f": "json"})
                table = rat.raise_for_status().json()
                _dump(out / f"{name}.rat.json", table)
                rows = [dict(f.get("attributes") or {}) for f in table.get("features", [])]
            entries.append(draft(name, description, rows))
            print(f"{name}: {entries[-1]['kind']}", file=sys.stderr)
    _dump(out / "catalog_draft.json", entries)
    return entries


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    args.add_argument("--out", type=Path, default=Path(__file__).parent / "recorded")
    entries = asyncio.run(record(args.parse_args().out))
    print(f"{len(entries)} layers recorded", file=sys.stderr)


if __name__ == "__main__":
    main()
