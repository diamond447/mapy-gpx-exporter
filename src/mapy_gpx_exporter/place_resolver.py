"""Resolve Mapy.com ``source=base`` links to POI geometry and elevation data."""

from __future__ import annotations

import math
import re
import typing
from dataclasses import replace
from itertools import pairwise

import httpx

from . import _frpc
from .decoder import (
    decode_mapy_geometry,
    encode_mapy_geometry,
    haversine_distance,
    interpolate_elevation,
)
from .exceptions import ShortLinkResolutionError
from .models import GeometryPoint, RouteParams

_POI_URL = "https://mapy.com/api/poiagg"
_ALTITUDE_URL = "https://mapy.com/api/altitude"
# The profile service returns 100 samples however long the path is. Over 40 km that
# is one per 400 m, which gives about the climb Mapy.com's own GPX export gives;
# shorter parts count every ripple of the terrain model, longer ones miss hills.
_ALTITUDE_PART_M = 40_000


def _parse_response(data: typing.Any, place_id: str) -> RouteParams:
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    poi = data.get("poi") if isinstance(data, dict) else None
    if not isinstance(poi, dict):
        raise ShortLinkResolutionError(
            f"Mapy.com POI response for source=base&id={place_id} has no POI data."
        )

    title = str(poi.get("title") or place_id)

    geom = poi.get("geom")
    geometry_data = geom.get("data") if isinstance(geom, dict) else None
    if geometry_data:
        if not isinstance(geometry_data, list) or not all(
            isinstance(segment, str) for segment in geometry_data
        ):
            raise ShortLinkResolutionError(
                f"Mapy.com POI response for source=base&id={place_id} has invalid geometry."
            )
        try:
            geometry_segments = [decode_mapy_geometry(segment) for segment in geometry_data]
        except Exception as exc:  # noqa: BLE001 - decoder errors vary by malformed payload.
            raise ShortLinkResolutionError(
                f"Failed to decode Mapy.com POI geometry for source=base&id={place_id}: {exc}"
            ) from exc
        geometry_segments = [
            [(lat, lon) for lat, lon in segment] for segment in geometry_segments if segment
        ]
        if not geometry_segments:
            raise ShortLinkResolutionError(
                f"Mapy.com POI response for source=base&id={place_id} has empty geometry."
            )
        return RouteParams(
            resolution_method="local_decode",
            title=title,
            geometry_segments=typing.cast(list[list[GeometryPoint]], geometry_segments),
            place_id=place_id,
        )

    mark = poi.get("mark")
    if not isinstance(mark, dict):
        raise ShortLinkResolutionError(
            f"Mapy.com POI response for source=base&id={place_id} has no position."
        )

    try:
        latitude = float(mark["lat"])
        longitude = float(mark["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ShortLinkResolutionError(
            f"Mapy.com POI response for source=base&id={place_id} has an invalid position."
        ) from exc

    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ShortLinkResolutionError(
            f"Mapy.com POI response for source=base&id={place_id} has an invalid position."
        )

    return RouteParams(
        resolution_method="local_waypoint",
        title=title,
        geometry_points=[(latitude, longitude, 0.0)],
        place_id=place_id,
    )


def _extract_altitude_profile(
    data: typing.Any,
) -> tuple[list[dict[str, typing.Any]], float | None]:
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    altitude = data.get("altitude") if isinstance(data, dict) else None
    if not isinstance(altitude, dict):
        return [], None
    samples = altitude.get("data")
    if not isinstance(samples, list) or len(samples) < 2:
        return [], None
    valid_samples: list[dict[str, typing.Any]] = []
    try:
        for sample in samples:
            if not isinstance(sample, dict):
                return [], None
            alt = float(sample["alt"])
            dist = float(sample["dist"])
            if not all(math.isfinite(value) for value in (alt, dist)) or dist < 0:
                return [], None
            normalized: dict[str, typing.Any] = {"alt": alt, "dist": dist}
            if "lat" in sample and "lon" in sample:
                lat = float(sample["lat"])
                lon = float(sample["lon"])
                if (
                    not all(math.isfinite(value) for value in (lat, lon))
                    or not -90 <= lat <= 90
                    or not -180 <= lon <= 180
                ):
                    return [], None
                normalized.update(lat=lat, lon=lon)
            valid_samples.append(normalized)
        total_length = altitude.get("length")
        total = float(total_length) if total_length is not None else None
        if total is not None and (not math.isfinite(total) or total <= 0):
            total = None
    except (KeyError, TypeError, ValueError):
        return [], None
    return valid_samples, total


def _enrich_altitude(
    geometry_segment: list[GeometryPoint],
    data: typing.Any,
) -> list[GeometryPoint]:
    """Apply a validated altitude response to a POI path.

    This helper is intentionally best-effort. A POI's 2D geometry remains a
    valid export when the separate profile service is unavailable or returns
    data that cannot be validated by the distance sanity check.
    """
    fallback = list(geometry_segment)
    try:
        samples, total_length = _extract_altitude_profile(data)
        points = list(geometry_segment)
        if not samples or not points:
            return fallback

        # The profile service returns the coordinates of its first and last
        # samples. Requiring them to match the requested path prevents adding
        # elevations from a stale or malformed response to this object.
        if all("lat" in sample and "lon" in sample for sample in samples):
            if (
                haversine_distance(points[0][0], points[0][1], samples[0]["lat"], samples[0]["lon"])
                > 100
                or haversine_distance(
                    points[-1][0], points[-1][1], samples[-1]["lat"], samples[-1]["lon"]
                )
                > 100
            ):
                return fallback

        elevated = interpolate_elevation(
            [(point[0], point[1]) for point in points], samples, total_length
        )
        return [(lat, lon, ele) for lat, lon, ele in elevated]
    except Exception:  # noqa: BLE001 - optional enrichment must not break 2D export.
        return fallback


def _resolve_altitude_segment(
    client: httpx.Client, location: str, geometry_segment: list[GeometryPoint]
) -> list[GeometryPoint]:
    if len(geometry_segment) < 2:
        return list(geometry_segment)
    # The web client sends one complete path as a Mapy geometry string.
    # Absolute chunks preserve the exact coordinates without relying on the
    # relative encoding at a segment boundary.
    geometry = "".join(encode_mapy_geometry([(point[0], point[1]) for point in geometry_segment]))
    try:
        data = _frpc.call(client, _ALTITUDE_URL, location, "profile", geometry, {"count": 100})
    except ShortLinkResolutionError:  # optional enrichment must not break 2D export
        return list(geometry_segment)
    return _enrich_altitude(geometry_segment, data)


def _altitude_parts(track: list[GeometryPoint]) -> list[list[GeometryPoint]]:
    """Cut a track into parts of equal length that share their boundary points.

    A short rest would not do: the service rounds coordinates, so the length it reports
    for a few metres differs too much from ours and its elevations are refused.
    """
    steps = [haversine_distance(a[0], a[1], b[0], b[1]) for a, b in pairwise(track)]
    total = sum(steps)
    part_length = total / max(1, math.ceil(total / _ALTITUDE_PART_M))
    parts: list[list[GeometryPoint]] = [[track[0]]]
    length = 0.0
    boundary = part_length
    for (previous, point), step in zip(pairwise(track), steps, strict=True):
        if length >= boundary > 0:
            parts.append([previous])
            while boundary <= length:  # a gap in the recording can span several parts
                boundary += part_length
        parts[-1].append(point)
        length += step
    return parts


def _has_altitude(part: list[GeometryPoint]) -> bool:
    return all(len(point) >= 3 for point in part)


def _join_altitude_parts(parts: list[list[GeometryPoint]]) -> list[GeometryPoint]:
    return parts[0] + [point for part in parts[1:] for point in part[1:]]


def add_altitude(
    client: httpx.Client, location: str, track: list[GeometryPoint]
) -> list[GeometryPoint]:
    """Look up the elevations of a track that came without any, or return it as it is."""
    if len(track) < 2:
        return track
    parts = []
    for part in _altitude_parts(track):
        parts.append(_resolve_altitude_segment(client, location, part))
        # A profile with holes is worse than none, so the first failure decides.
        if not _has_altitude(parts[-1]):
            return track
    return _join_altitude_parts(parts)


def resolve_map_place(
    client: httpx.Client, location: str, place_id: str, lang: str = "en"
) -> RouteParams:
    """Fetch a place's canonical position from Mapy.com's public POI endpoint."""
    number = int(place_id) if re.fullmatch("[0-9]{1,18}", place_id) else place_id
    data = _frpc.call(client, _POI_URL, location, "detail", "base", number, {"lang": [lang]})
    route = _parse_response(data, place_id)
    if route.geometry_segments:
        segments = [
            _resolve_altitude_segment(client, location, segment)
            for segment in route.geometry_segments
        ]
        return replace(route, geometry_segments=segments)
    return route
