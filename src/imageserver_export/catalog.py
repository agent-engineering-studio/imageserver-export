"""What each EEA layer's values mean: a reviewed table, never decided at run time.

Every EEA layer has its own conventions: percentage layers keep their
sentinels (254 unclassifiable, 255 no data) in the same band as the 0-100
values, others are categorical or change masks. :data:`CATALOG` holds one
:class:`Layer` per layer checked by a person; :func:`eea_layer` finds the
entry of a layer name or of its EEA URL, and :func:`default_range` gives the
``valid_range`` an export or a summary uses when the caller passes none.

The table is partial on purpose (issue #3): an entry goes in only once its
values are checked against the service description and the product
documentation. A layer without an entry gets ``None``, and every default
stays what it was.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from imageserver_export.service import EEA_FOLDER, EEA_URL

Kind = Literal["percentage", "categorical", "change"]


@dataclass(frozen=True, slots=True)
class Layer:
    """The conventions of one EEA layer.

    ``valid_range`` is the closed range of measured values (``None`` for
    layers whose values are classes); ``sentinels`` maps each value that is
    not a measurement to its meaning; ``res`` and ``crs`` are the product's
    native pixel side in metres and CRS (the services report 10 in EPSG:3857,
    the product is 10 m in EPSG:3035).
    """

    name: str
    kind: Kind
    year: str
    res: float
    crs: int
    valid_range: tuple[float, float] | None
    sentinels: Mapping[int, str] = field(default_factory=lambda: MappingProxyType({}))
    label_field: str | None = None
    units: str | None = None
    attribution: str | None = None

    def as_dict(self) -> dict[str, object]:
        """The entry as plain JSON-ready data (sentinel keys as strings)."""
        return {
            "name": self.name,
            "kind": self.kind,
            "year": self.year,
            "res": self.res,
            "crs": self.crs,
            "valid_range": list(self.valid_range) if self.valid_range else None,
            "sentinels": {str(k): v for k, v in self.sentinels.items()},
            "label_field": self.label_field,
            "units": self.units,
            "attribution": self.attribution,
        }


def _percentage(name: str, year: str) -> Layer:
    return Layer(
        name=name,
        kind="percentage",
        year=year,
        res=10,
        crs=3035,
        valid_range=(0, 100),
        sentinels=MappingProxyType({254: "unclassifiable", 255: "no data"}),
        # Verified for the existing IMD service (the README records its RAT).
        label_field="Class_name",
        units="percent",
        attribution=(
            "© European Union, Copernicus Land Monitoring Service, "
            "European Environment Agency (EEA)"
        ),
    )


#: The reviewed entries, by service name.
CATALOG: Mapping[str, Layer] = MappingProxyType(
    {layer.name: layer for layer in (_percentage("HRL_ImperviousnessDensity_2018", "2018"),)}
)


def eea_layer(service: str) -> Layer | None:
    """The :data:`CATALOG` entry of an EEA layer name or EEA URL; ``None`` otherwise.

    A URL counts only on the EEA folder (``…/GioLandPublic/<name>/ImageServer``):
    the same name on another server is another service.
    """
    service = service.strip().rstrip("/")
    if service.startswith(("http://", "https://")):
        prefix = f"{EEA_URL}/{EEA_FOLDER}/"
        if not service.startswith(prefix):
            return None
        service = service.removeprefix(prefix).removesuffix("/ImageServer")
    return CATALOG.get(service)


def default_range(service: str, valid_range: Sequence[float] | None) -> Sequence[float] | None:
    """``valid_range`` if given, else the catalog's for ``service``, else ``None``."""
    if valid_range is not None:
        return valid_range
    layer = eea_layer(service)
    return layer.valid_range if layer else None
