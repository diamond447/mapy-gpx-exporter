"""Resolve shortened mapy.com/s/{id} links into route parameters.

Mapy.com serves a plain HTTP 301 redirect for short links; the full route
state (waypoint geometry, routing profile, ...) is embedded in the
``Location`` header's query string. Place links are resolved through Mapy.com's
public POI endpoint; no JavaScript execution is required.
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urljoin, urlparse

import httpx

from .exceptions import LinkNotFoundError, ShortLinkResolutionError
from .models import RouteParams
from .place_resolver import async_resolve_map_place, resolve_map_place

_REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
_MAPY_BASE_HOSTS = {"mapy.com", "mapy.cz"}
# Long route states are stored server-side and linked by ``sid``; the web app
# reads them back from this endpoint (``Mapy.ProviderSID.getData``).
_SID_ENDPOINT = "https://mapy.com/api/sm/long/"
_SID_PATTERN = re.compile(r"[0-9A-Za-z]{1,64}")


def _validate_mapy_url(location: str) -> str:
    """Return the link in ASCII, as it can go into a header, or raise a domain error."""
    location = location.strip()
    try:
        parsed = urlparse(location)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        ascii_url = str(httpx.URL(location))
    except (ValueError, httpx.InvalidURL) as exc:
        # urllib rejects malformed netlocs (e.g. bad IPv6 brackets or
        # NFKC-normalising characters) with ValueError; keep the domain error.
        raise ShortLinkResolutionError(
            f"Only HTTPS Mapy.com/Mapy.cz URLs are supported: {location}"
        ) from exc
    host_parts = hostname.split(".")
    is_base_host = hostname in _MAPY_BASE_HOSTS
    is_localized_host = (
        len(host_parts) == 3
        and host_parts[1] == "mapy"
        and host_parts[2] in {"com", "cz"}
        and (host_parts[0] == "www" or len(host_parts[0]) == 2 and host_parts[0].isalpha())
    )
    if parsed.scheme != "https" or not (is_base_host or is_localized_host):
        raise ShortLinkResolutionError(
            f"Only HTTPS Mapy.com/Mapy.cz URLs are supported: {location}"
        )
    return ascii_url


def _query_value(pairs: list[tuple[str, str]], key: str) -> str | None:
    return next((value for name, value in pairs if name == key), None)


def _redirect_target(short_url: str, response: httpx.Response) -> str | None:
    location = response.headers.get("location")
    if not location:
        return None
    # Mapy.com sends some working links to a bare path ("/en/turisticka?...&rc=..."), and
    # unknown or deleted ones to the path of its shortener ("/v1/siduri/short/").
    try:
        target = urljoin(str(response.url), location)
    except ValueError as exc:
        raise ShortLinkResolutionError(f"Invalid redirect from {short_url}") from exc
    target = _validate_mapy_url(target)
    if urlparse(target).path.startswith("/v1/siduri/"):
        raise LinkNotFoundError(f"Mapy.com has no route behind {short_url}")
    return target


def _is_map_place_url(location: str) -> bool:
    pairs = parse_qsl(urlparse(location).query, keep_blank_values=True)
    return _query_value(pairs, "source") == "base"


def _is_route_target(location: str) -> bool:
    pairs = parse_qsl(urlparse(location).query, keep_blank_values=True)
    return any(name in {"rc", "dim", "sid"} for name, _ in pairs) or _is_map_place_url(location)


def _sid_request(location: str) -> str | None:
    """The stored-state URL for a ``sid`` link without inline route data, else None."""

    pairs = parse_qsl(urlparse(location).query, keep_blank_values=True)
    names = {name for name, _ in pairs}
    sid = _query_value(pairs, "sid")
    if sid is None or names & {"rc", "dim"}:
        return None
    if not _SID_PATTERN.fullmatch(sid):
        raise ShortLinkResolutionError(f"Unsupported saved route id in {location}")
    return _SID_ENDPOINT + sid


def _sid_location(location: str, response: httpx.Response) -> str:
    """Apply the stored state (a relative ``?rc=...`` URL) to the ``sid`` link."""

    try:
        stored = response.json().get("url") if response.status_code == 200 else None
    except (ValueError, AttributeError):
        stored = None
    if not isinstance(stored, str) or not stored:
        raise ShortLinkResolutionError(
            f"Saved route lookup for {location} failed with HTTP {response.status_code}"
        )
    expanded = _validate_mapy_url(urljoin(location, stored))
    if "sid" in {name for name, _ in parse_qsl(urlparse(expanded).query)}:
        raise ShortLinkResolutionError(f"Saved route for {location} points to another saved route")
    return expanded


def _expand_sid(client: httpx.Client, location: str) -> str:
    url = _sid_request(location)
    if url is None:
        return location
    try:
        response = client.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise ShortLinkResolutionError(f"Request to {url} failed: {exc}") from exc
    return _sid_location(location, response)


async def _async_expand_sid(client: httpx.AsyncClient, location: str) -> str:
    url = _sid_request(location)
    if url is None:
        return location
    try:
        response = await client.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise ShortLinkResolutionError(f"Request to {url} failed: {exc}") from exc
    return _sid_location(location, response)


def parse_map_place_url(location: str) -> RouteParams:
    """Parse a Mapy.com place URL into a locally-exported GPX waypoint.

    Place links (for example ``/en/zakladni?source=base&id=...&x=...&y=...``)
    identify the object in their query string. The viewport ``x``/``y`` values
    are deliberately ignored; the resolver fetches the object's canonical
    position from Mapy.com's public POI endpoint.
    """
    _validate_mapy_url(location)
    pairs = parse_qsl(urlparse(location).query, keep_blank_values=True)
    place_id = _query_value(pairs, "id")

    if not place_id:
        raise ShortLinkResolutionError(f"Map place URL is missing its id parameter: {location}")

    return RouteParams(
        resolution_method="local_waypoint",
        title=place_id,
        place_id=place_id,
    )


# Routing profiles of the old Mapy.cz planner (links from before about 2020) and
# their current codes, as Mapy.com's own web app translates them. The export
# endpoint rejects the old codes with "ERROR 500 - <code>".
LEGACY_PROFILE_CODES = {
    1: 111,  # car, fast
    2: 114,  # car, short
    11: 121,  # bike
    12: 121,
    24: 121,
    13: 122,  # road bike
    21: 131,  # on foot, fast
    22: 132,  # on foot, hiking
    32: 132,
    31: 141,  # ski
    41: 141,
    43: 144,
}


def _parse_profile_code(pairs: list[tuple[str, str]]) -> int:
    """Extract the routing profile code from the 'mrp' query parameter, if present."""
    profile_code = 132
    mrp_raw = next((v for k, v in pairs if k == "mrp"), None)
    if mrp_raw:
        try:
            profile_code = int(json.loads(mrp_raw).get("c", profile_code))
        except (ValueError, AttributeError, TypeError, OverflowError) as exc:
            raise ShortLinkResolutionError(
                f"Could not parse 'mrp' JSON in redirect target: {mrp_raw!r}"
            ) from exc
    return LEGACY_PROFILE_CODES.get(profile_code, profile_code)


def _parse_planner_options(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Translate the rest of the shared planner state for ``tplannerexport``.

    The same translation as in Mapy.com's own web app, when it downloads a GPX:
    ``rwp`` is the chosen alternative, ``rt`` a planned round trip and ``rbf`` the
    avoid/allow flags. ``xc`` lists the countries to avoid.
    """
    options: list[tuple[str, str]] = []
    if alternative := _query_value(pairs, "rwp"):
        options.append(("rp_aw", alternative))

    trip_raw = next((value for name, value in pairs if name == "rt" and value), None)
    if trip_raw:
        try:
            trip = json.loads(trip_raw)
            criterion = int(trip["t"])
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise ShortLinkResolutionError(
                f"Could not parse 'rt' JSON in redirect target: {trip_raw!r}"
            ) from exc
        options.append(("tp_c", str(LEGACY_PROFILE_CODES.get(criterion, criterion))))
        if waypoints := trip.get("twp"):
            options.append(("tp_w", str(waypoints)))
        options.append(("tp_i", str(trip.get("ti") or 0)))

    flags = _query_value(pairs, "rbf") or ""
    options.extend(("rbf", flag) for flag in flags.split(",") if flag)

    countries_raw = _query_value(pairs, "xc")
    if countries_raw:
        try:
            countries = json.loads(countries_raw)
        except ValueError:
            countries = None
        if isinstance(countries, list):
            options.extend(("xc", str(country)) for country in countries)
    return options


def parse_route_from_location(location: str) -> RouteParams:
    """Parse a Mapy.com planner URL (the redirect target) into RouteParams.

    Pure function, no I/O — used by both the sync and async resolvers so
    the parsing logic (and its tests) only exist once.
    """
    _validate_mapy_url(location)
    parsed = urlparse(location)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)

    rc = _query_value(pairs, "rc") or ""
    dim = _query_value(pairs, "dim")

    if dim:
        # We return a RouteParams with dim_id set.
        # This keeps `parse_route_from_location` pure.
        return RouteParams(dim_id=dim, profile_code=_parse_profile_code(pairs))

    if rc:
        rs = [v for k, v in pairs if k == "rs"]
        ri = [v for k, v in pairs if k == "ri"]
        return RouteParams(
            rc=rc,
            rs=rs,
            ri=ri,
            profile_code=_parse_profile_code(pairs),
            planner_options=_parse_planner_options(pairs),
        )

    if _is_map_place_url(location):
        return parse_map_place_url(location)

    raise ShortLinkResolutionError(
        f"Redirect target has no 'rc', 'dim', or supported place parameters: {location}"
    )


def resolve_short_link(client: httpx.Client, short_url: str, lang: str = "en") -> RouteParams:
    """Resolve a ``https://mapy.com/s/{id}`` link into :class:`RouteParams`.

    Args:
        client: An ``httpx.Client`` (reused across calls for connection
            pooling). Must NOT have ``follow_redirects=True`` set, since we
            need to inspect the redirect ourselves rather than follow it.
        short_url: The shortened share link, e.g.
            ``"https://mapy.com/s/mukekodezu"``.

    Returns:
        Parsed :class:`RouteParams` ready to pass to
        :func:`mapy_gpx_exporter.exporter.export_gpx`.

    Raises:
        MissingOptionalDependencyError: If the link needs FRPC support and
            pyfrpc is not installed.
        ShortLinkResolutionError: If the link doesn't redirect as expected,
            or the redirect target is missing required route parameters.
    """
    short_url = _validate_mapy_url(short_url)

    # If the user pasted a long link directly, it might already contain the parameters.
    # Long links return 200 OK because they are the actual SPA HTML page.
    if _is_route_target(short_url):
        short_url = _expand_sid(client, short_url)
        params = parse_route_from_location(short_url)
        if params.dim_id:
            from .frpc_resolver import resolve_dim_link

            return resolve_dim_link(client, short_url, dim_id=params.dim_id)
        if params.place_id:
            return resolve_map_place(client, short_url, params.place_id, lang=lang)
        return params

    try:
        response = client.get(short_url, follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ShortLinkResolutionError(f"Request to {short_url} failed: {exc}") from exc

    if response.status_code not in _REDIRECT_STATUS_CODES:
        raise ShortLinkResolutionError(
            f"Expected a redirect from {short_url}, got HTTP {response.status_code}"
        )

    location = _redirect_target(short_url, response)

    # Follow redirects until we get the actual route parameters or hit a max limit
    redirects = 0
    while location and not _is_route_target(location) and redirects < 5:
        try:
            response = client.get(location, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise ShortLinkResolutionError(f"Request to {location} failed: {exc}") from exc

        if response.status_code not in _REDIRECT_STATUS_CODES:
            raise ShortLinkResolutionError(
                f"{short_url} leads to a map without a route"
                if response.status_code == 200
                else f"Request to {location} failed with HTTP {response.status_code}"
            )

        location = _redirect_target(short_url, response)
        redirects += 1

    if not location:
        raise ShortLinkResolutionError(
            f"Redirect from {short_url} had no Location header with route parameters."
        )

    location = _expand_sid(client, location)
    params = parse_route_from_location(location)

    if params.dim_id:
        from .frpc_resolver import resolve_dim_link

        return resolve_dim_link(client, location, dim_id=params.dim_id)
    if params.place_id:
        return resolve_map_place(client, location, params.place_id, lang=lang)

    return params


async def async_resolve_short_link(
    client: httpx.AsyncClient, short_url: str, lang: str = "en"
) -> RouteParams:
    """Async equivalent of resolve_short_link.

    Raises:
        MissingOptionalDependencyError: If the link needs FRPC support and
            pyfrpc is not installed.
        ShortLinkResolutionError: If the link doesn't redirect as expected,
            or the redirect target is missing required route parameters.
    """
    short_url = _validate_mapy_url(short_url)

    if _is_route_target(short_url):
        short_url = await _async_expand_sid(client, short_url)
        params = parse_route_from_location(short_url)
        if params.dim_id:
            from .frpc_resolver import async_resolve_dim_link

            return await async_resolve_dim_link(client, short_url, dim_id=params.dim_id)
        if params.place_id:
            return await async_resolve_map_place(client, short_url, params.place_id, lang=lang)
        return params

    try:
        response = await client.get(short_url, follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ShortLinkResolutionError(f"Request to {short_url} failed: {exc}") from exc

    if response.status_code not in _REDIRECT_STATUS_CODES:
        raise ShortLinkResolutionError(
            f"Expected a redirect from {short_url}, got HTTP {response.status_code}"
        )

    location = _redirect_target(short_url, response)

    redirects = 0
    while location and not _is_route_target(location) and redirects < 5:
        try:
            response = await client.get(location, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise ShortLinkResolutionError(f"Request to {location} failed: {exc}") from exc

        if response.status_code not in _REDIRECT_STATUS_CODES:
            raise ShortLinkResolutionError(
                f"{short_url} leads to a map without a route"
                if response.status_code == 200
                else f"Request to {location} failed with HTTP {response.status_code}"
            )

        location = _redirect_target(short_url, response)
        redirects += 1

    if not location:
        raise ShortLinkResolutionError(
            f"Redirect from {short_url} had no Location header with route parameters."
        )

    location = await _async_expand_sid(client, location)
    params = parse_route_from_location(location)

    if params.dim_id:
        from .frpc_resolver import async_resolve_dim_link

        return await async_resolve_dim_link(client, location, dim_id=params.dim_id)
    if params.place_id:
        return await async_resolve_map_place(client, location, params.place_id, lang=lang)

    return params
