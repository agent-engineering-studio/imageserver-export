from __future__ import annotations

import dataclasses
import json

import pytest

from imageserver_export import CATALOG, Layer, default_range, eea, eea_layer

IMD = "HRL_ImperviousnessDensity_2018"


def test_an_entry_is_found_by_name_or_eea_url() -> None:
    layer = eea_layer(IMD)
    assert layer is CATALOG[IMD]
    assert eea_layer(eea(IMD)) is layer and eea_layer(f" {eea(IMD)}/ ") is layer
    assert layer.kind == "percentage" and layer.valid_range == (0, 100)
    assert dict(layer.sentinels) == {254: "unclassifiable", 255: "no data"}
    assert (layer.res, layer.crs, layer.year) == (10, 3035, "2018")
    assert layer.label_field == "Class_name" and layer.units == "percent"
    assert layer.attribution and "European Environment Agency" in layer.attribution


def test_no_entry_is_none() -> None:
    assert eea_layer("HRL_Unknown_2018") is None
    assert eea_layer(f"https://e.org/rest/services/GioLandPublic/{IMD}/ImageServer") is None


def test_default_range_prefers_the_callers() -> None:
    assert default_range(IMD, None) == (0, 100)
    assert default_range(IMD, [0, 50]) == [0, 50]
    assert default_range("https://e.org/x/ImageServer", None) is None


def test_entries_are_frozen_and_json_ready() -> None:
    layer = CATALOG[IMD]
    with pytest.raises(dataclasses.FrozenInstanceError):
        layer.kind = "change"  # type: ignore[misc]
    with pytest.raises(TypeError):
        CATALOG["x"] = layer  # type: ignore[index]
    found = json.loads(json.dumps(layer.as_dict()))
    assert found["valid_range"] == [0, 100] and found["sentinels"]["255"] == "no data"
    classes = Layer(name="c", kind="categorical", year="2018", res=10, crs=3035, valid_range=None)
    assert classes.as_dict()["valid_range"] is None and classes.as_dict()["sentinels"] == {}
    assert classes.as_dict()["label_field"] is None and classes.as_dict()["units"] is None
    assert classes.as_dict()["attribution"] is None
    assert found["label_field"] == "Class_name" and found["units"] == "percent"
