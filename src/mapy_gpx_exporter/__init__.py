"""mapy_gpx_exporter: export GPX files from mapy.com route planner links.

Reverse-engineered from the public "Export > Save" flow on mapy.com's
route planner. No authentication is required for anonymous/public routes.
"""

from ._version import VERSION as _VERSION
from .client import AsyncMapyGpxClient, MapyGpxClient, save_gpx
from .exceptions import (
    GpxExportError,
    LinkNotFoundError,
    MapyGpxError,
    MissingOptionalDependencyError,
    ShortLinkResolutionError,
)
from .models import RouteParams

__all__ = [
    "AsyncMapyGpxClient",
    "MapyGpxClient",
    "save_gpx",
    "GpxExportError",
    "LinkNotFoundError",
    "MapyGpxError",
    "MissingOptionalDependencyError",
    "ShortLinkResolutionError",
    "RouteParams",
]

__version__ = _VERSION
