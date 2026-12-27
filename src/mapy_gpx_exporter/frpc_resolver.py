"""Resolve shortened mapy.com/s/{id} links that contain 'dim' (saved routes) using FRPC."""

import re
import typing
from dataclasses import replace

import httpx

from . import _frpc
from .decoder import decode_mapy_geometry, interpolate_elevation
from .exceptions import ShortLinkResolutionError
from .models import GeometryPoint, RouteParams
from .place_resolver import add_altitude

_SAVED_URL = "https://mapy.com/api/mapybox-ng/"


def _parse_dim_response(data: typing.Any, dim_id: str) -> RouteParams:
    try:

        def find_all_keys(obj: typing.Any, key: str) -> list[typing.Any]:
            results = []
            if isinstance(obj, dict):
                if key in obj:
                    results.append(obj[key])
                for v in obj.values():
                    results.extend(find_all_keys(v, key))
            elif isinstance(obj, list):
                for item in obj:
                    results.extend(find_all_keys(item, key))
            return results

        # 1. Title
        title_candidates = find_all_keys(data, "title")
        title = title_candidates[0] if title_candidates else ""

        # 2. Elevation profile (sznAltitude)
        szn_candidates = find_all_keys(data, "sznAltitude")
        szn_altitude = []
        if szn_candidates and isinstance(szn_candidates[0], dict) and "data" in szn_candidates[0]:
            szn_altitude = szn_candidates[0]["data"]

        # 3. Route string or list
        route_candidates = find_all_keys(data, "route")

        route_str = ""
        route_list = []

        for cand in route_candidates:
            if isinstance(cand, str) and len(cand) > 100:
                route_str = cand
                break
            elif (
                isinstance(cand, list)
                and len(cand) > 0
                and isinstance(cand[0], dict)
                and "geometry" in cand[0]
            ):
                route_list = cand
                break

        # 1. Look for a parent object containing BOTH 'route' (list) and 'geometry' (str).
        # This is the hallmark of a Type 1 "planned route" disguised as a dim link.
        def find_parent_geom(obj: typing.Any) -> str | None:
            if isinstance(obj, dict):
                has_route = "route" in obj and isinstance(obj["route"], list)
                has_geom = "geometry" in obj and isinstance(obj["geometry"], str)
                if has_route and has_geom and len(obj["geometry"]) > 0:
                    return str(obj["geometry"])
                for v in obj.values():
                    res = find_parent_geom(v)
                    if res:
                        return res
            elif isinstance(obj, list):
                for v in obj:
                    res = find_parent_geom(v)
                    if res:
                        return res
            return None

        parent_geom = find_parent_geom(data)

        geometry_points = []
        if parent_geom:
            geometry_points = decode_mapy_geometry(parent_geom)
        else:
            if route_str:
                # Type 3 (Activity): single route string. Requires a mark.
                mark_candidates = find_all_keys(data, "mark")
                if mark_candidates and isinstance(mark_candidates[0], dict):
                    geometry_points = decode_mapy_geometry(route_str)
            elif route_list:
                # Type 2 (Planned Route): list of waypoints.
                for wp in route_list:
                    geom = wp.get("geometry", "")
                    if geom:
                        geometry_points.extend(decode_mapy_geometry(geom))

        # Extract total length for sanity checks
        length_candidates = find_all_keys(data, "totalLength")
        total_length = length_candidates[0] if length_candidates else None

        if not geometry_points:
            raise ShortLinkResolutionError(
                "Unknown route data structure: missing both explicit geometry and route nodes."
            )

        # Interpolate elevation and apply drift sanity check
        interpolated_points = interpolate_elevation(geometry_points, szn_altitude, total_length)
        # Without a profile the interpolation returns sea level everywhere; a GPX that
        # says 0 m reads as a flat route, one without <ele> as an unknown profile.
        track: list[GeometryPoint] = [*interpolated_points] if szn_altitude else [*geometry_points]

    except Exception as exc:  # noqa: BLE001 - FRPC payload is untyped/undocumented;
        # any parsing failure (KeyError, TypeError, IndexError, ...) should surface
        # as a domain error, not leak internal exception types to callers.
        raise ShortLinkResolutionError(
            f"Failed to extract route geometry from FRPC: {exc}"
        ) from exc

    if not track:
        raise ShortLinkResolutionError(
            f"No valid geometry points found in the FRPC response for dim={dim_id}."
        )

    return RouteParams(
        resolution_method="local_decode",
        title=title,
        geometry_points=track,
        # The saved route does not say which profile planned it, and a locally built GPX
        # does not use one: 132 (hiking) is only RouteParams' default.
        profile_code=132,
    )


def resolve_dim_link(client: httpx.Client, location: str, dim_id: str) -> RouteParams:
    """Resolve a mapy.com 'dim' link (saved document) into RouteParams.

    Mapy.com saved routes store their geometry on the server and use FastRPC
    to hydrate them in the browser. This sends the same request.

    Args:
        client: An httpx.Client for pooling.
        location: The full mapy.com URL containing the dim parameter.
        dim_id: The document ID (e.g. 69039f733c8bfe32fe7ecc52).

    Raises:
        ShortLinkResolutionError: If the FRPC request fails or geometry is missing.
    """
    if not re.fullmatch("[0-9A-Za-z]{24}", dim_id):
        raise ShortLinkResolutionError("dim_id must be 24 ASCII letters and digits")
    data = _frpc.call(client, _SAVED_URL, location, "like.detail", dim_id, {"lang": ["en"]})
    route = _parse_dim_response(data, dim_id)
    if any(len(point) >= 3 for point in route.geometry_points):
        return route
    # Recorded and imported tracks are saved without a profile.
    return replace(route, geometry_points=add_altitude(client, location, route.geometry_points))
