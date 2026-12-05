"""Export ArcGIS ImageServer rasters to aligned, atomic GeoTIFF mosaics.

Pure pieces (:mod:`~imageserver_export.service`, :mod:`~imageserver_export.grid`,
:mod:`~imageserver_export.tiles`, :mod:`~imageserver_export.request`), the
mosaic writer (:mod:`~imageserver_export.mosaic`), an async client over
them (:class:`ImageServer`), coarse cells from a fine raster
(:func:`aggregate`), and plain-data answers about a layer (:class:`Explorer`,
with :data:`ANSWER_RULES` for whoever words them).
"""

from importlib.metadata import version

from imageserver_export.adaptive import AUTO_TILE_CAP, Aimd, Event, Gate, auto_tile_px
from imageserver_export.aggregate import Aggregate, aggregate
from imageserver_export.catalog import CATALOG, Layer, default_range, eea_layer
from imageserver_export.client import Export, ImageServer, Send, list_services
from imageserver_export.errors import ImageServerError
from imageserver_export.explore import (
    ANSWER_RULES,
    Explorer,
    check_bbox,
    check_name,
    check_pixels,
    check_range,
    label_of,
    read_area,
    service_url,
    summarize,
    value_labels,
)
from imageserver_export.grid import Bounds, Grid
from imageserver_export.mosaic import (
    Mosaic,
    read_band,
    read_bands,
    to_cog,
    valid_mask,
    valid_pixels,
)
from imageserver_export.request import Interpolation, check_image, export_params
from imageserver_export.service import (
    EEA_FOLDER,
    EEA_URL,
    ServiceInfo,
    edition,
    eea,
    parse_attribute_table,
    parse_info,
    parse_services,
)
from imageserver_export.tiles import DEFAULT_TILE_PX, Tile, merge, occupied, plan, split

__version__ = version("imageserver-export")

__all__ = [
    "ANSWER_RULES",
    "AUTO_TILE_CAP",
    "CATALOG",
    "DEFAULT_TILE_PX",
    "EEA_FOLDER",
    "EEA_URL",
    "Aggregate",
    "Aimd",
    "Bounds",
    "Event",
    "Explorer",
    "Export",
    "Gate",
    "Grid",
    "ImageServer",
    "ImageServerError",
    "Interpolation",
    "Layer",
    "Mosaic",
    "Send",
    "ServiceInfo",
    "Tile",
    "__version__",
    "aggregate",
    "auto_tile_px",
    "check_bbox",
    "check_image",
    "check_name",
    "check_pixels",
    "check_range",
    "default_range",
    "edition",
    "eea",
    "eea_layer",
    "export_params",
    "label_of",
    "list_services",
    "merge",
    "occupied",
    "parse_attribute_table",
    "parse_info",
    "parse_services",
    "plan",
    "read_area",
    "read_band",
    "read_bands",
    "service_url",
    "split",
    "summarize",
    "to_cog",
    "valid_mask",
    "valid_pixels",
    "value_labels",
]
