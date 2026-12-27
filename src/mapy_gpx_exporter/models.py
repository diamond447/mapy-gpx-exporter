"""Data models describing a Mapy.com planner route."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Literal

GeometryPoint = tuple[float, float] | tuple[float, float, float]


@dataclass(frozen=True)
class RouteParams:
    """Parameters needed to re-request a route export from Mapy.com.

    These are extracted from the ``Location`` header returned when a
    shortened ``mapy.com/s/{id}`` link is resolved (HTTP 301, no JS
    execution required).
    """

    resolution_method: Literal["tplannerexport", "local_decode", "local_waypoint"] = (
        "tplannerexport"
    )
    """Which method should be used to export the GPX file."""

    title: str = ""
    """The title of the route."""

    geometry_points: list[GeometryPoint] = field(default_factory=list)
    """Decoded route geometry as (lat, lon, ele), or (lat, lon) without an elevation profile."""

    rc: str = ""
    """Concatenated per-waypoint geometry codes (Mapy.com's own encoding,
    not standard polyline)."""

    rg: list[str] | None = None
    """Pre-chunked geometry codes (used by dim link resolution). If provided,
    this overrides the splitting of rc."""

    rs: list[str] = field(default_factory=list)
    """Per-waypoint source type, e.g. ``"regi"`` for a geocoded point."""

    ri: list[str] = field(default_factory=list)
    """Per-waypoint internal index/id. Same length as ``rs``."""

    profile_code: int = 132
    """Routing profile id (``mrp.c`` in the URL), e.g. 132 = recommended
    cycling route. Determines which activity profile the export uses."""

    dim_id: str | None = None
    """Document ID for 'dim' (saved route) links. If present, the route
    must be resolved via FRPC."""

    place_id: str | None = None
    """Object ID for a ``source=base`` place link, resolved via POI FRPC."""

    geometry_segments: list[list[GeometryPoint]] = field(default_factory=list)
    """Decoded geometry grouped into source segments, when boundaries matter.

    Points contain ``(lat, lon)`` when no elevation profile is available and
    ``(lat, lon, ele)`` when the profile was resolved successfully.
    """

    planner_options: list[tuple[str, str]] = field(default_factory=list)
    """Further planner settings of the shared route, named as ``tplannerexport``
    expects them. Above all ``rp_aw``: which of the offered alternatives was shared.
    Without them the export is the default route between the waypoints."""

    def rg_chunks(self) -> list[str]:
        """Split ``rc`` back into one absolute geometry code per waypoint.

        Mapy.com sends the waypoints as repeated ``rg`` query params when
        planning a route, but the shortened link concatenates them into a
        single ``rc`` string which may use relative delta encodings. We decode
        the entire string into points, and then explicitly encode each point
        as an independent absolute 10-character chunk.
        """
        if self.rg is not None:
            return self.rg

        if not self.rc:
            return []

        try:
            from .decoder import DecodingException, decode_mapy_geometry, encode_mapy_geometry

            pts = decode_mapy_geometry(self.rc)
            return encode_mapy_geometry(pts)
        except DecodingException as exc:
            warnings.warn(
                f"decode/encode round-trip failed, falling back to naive split: {exc}", stacklevel=2
            )
            # Fallback to naive splitting if decoding fails for some reason
            num_points = len(self.ri) or len(self.rs) or 1
            chunk_size = len(self.rc) // num_points
            if chunk_size == 0:
                return [self.rc]
            return [self.rc[i : i + chunk_size] for i in range(0, len(self.rc), chunk_size)]
