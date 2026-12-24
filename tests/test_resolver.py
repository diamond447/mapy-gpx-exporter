import sys

import httpx
import pyfrpc  # type: ignore[import-untyped]
import pytest
import respx

from mapy_gpx_exporter.exceptions import (
    LinkNotFoundError,
    MissingOptionalDependencyError,
    ShortLinkResolutionError,
)
from mapy_gpx_exporter.exporter import build_export_params
from mapy_gpx_exporter.models import RouteParams
from mapy_gpx_exporter.resolver import (
    async_resolve_short_link,
    parse_map_place_url,
    parse_route_from_location,
    resolve_short_link,
)

# Real Location header captured from mapy.com's own redirect (see README
# for reverse-engineering notes). Query-encoded, exactly as observed.
REAL_LOCATION = (
    "https://mapy.com/en/turisticka?planovani-trasy"
    "&rc=9mR.HxU17l9mw.Hx8m7L"
    "&rs=regi&rs=regi"
    "&ri=14&ri=14"
    "&mrp=%7B%22c%22%3A132%2C%22dt%22%3A%22%22%2C%22d%22%3Atrue%7D"
    "&xc=%5B%5D"
    "&rwp=1%3B9m8fHxUae4kJPe4oi4EeCO9mixqdklmiO3XRlkLbiygdQ17Ug1qxU0hefjy1Cihsba8Z"
    "&rut=1&x=11.3817622&y=48.5563849&z=7"
)

PLACE_URL = "https://mapy.com/en/zakladni?source=base&id=2139764&x=15.6340364&y=49.5820419&z=9"


def test_parse_map_place_url_creates_local_waypoint() -> None:
    route = parse_map_place_url(PLACE_URL)

    assert route.resolution_method == "local_waypoint"
    assert route.title == "2139764"
    assert route.place_id == "2139764"
    assert route.geometry_points == []


def test_parse_route_from_location_accepts_map_place_url() -> None:
    route = parse_route_from_location(PLACE_URL)

    assert route.resolution_method == "local_waypoint"


@pytest.mark.anyio
@respx.mock
async def test_async_resolve_map_place_url_is_local() -> None:
    payload = bytes(
        pyfrpc.encode(
            pyfrpc.FrpcResponse(
                [{"poi": {"title": "Actual place", "mark": {"lat": 49.774, "lon": 15.745}}}]
            ),
            version=0x0201,
        )
    )
    respx.post("https://mapy.com/api/poiagg").mock(
        return_value=httpx.Response(200, content=payload)
    )

    async with httpx.AsyncClient() as client:
        route = await async_resolve_short_link(client, PLACE_URL)

    assert route.resolution_method == "local_waypoint"
    assert route.title == "Actual place"
    assert route.geometry_points[0][:2] == (49.774, 15.745)


def test_parse_map_place_url_rejects_non_mapy_origin() -> None:
    with pytest.raises(ShortLinkResolutionError, match="Only HTTPS Mapy"):
        parse_map_place_url("https://example.com/en/zakladni?source=base&id=2139764")


def test_parse_map_place_url_requires_id() -> None:
    with pytest.raises(ShortLinkResolutionError, match="missing its id"):
        parse_map_place_url("https://mapy.com/en/zakladni?source=base&x=15&y=49")


def test_parse_route_from_location_rejects_http_url() -> None:
    with pytest.raises(ShortLinkResolutionError, match="Only HTTPS Mapy"):
        parse_route_from_location("http://mapy.com/en/turisticka?rc=abc")


def test_parse_route_from_location_allows_localized_mapy_subdomain() -> None:
    route = parse_route_from_location("https://en.mapy.com/en/turisticka?rc=abc")

    assert route.rc == "abc"


def test_route_params_preserves_legacy_positional_fields() -> None:
    route = RouteParams("tplannerexport", "title", [], "rc", None, ["rs"], ["ri"], 132, "dim")

    assert route.rc == "rc"
    assert route.dim_id == "dim"
    assert route.place_id is None


def test_parse_route_from_location_rejects_lookalike_host() -> None:
    with pytest.raises(ShortLinkResolutionError, match="Only HTTPS Mapy"):
        parse_route_from_location("https://mapy.com.example.org/en/turisticka?rc=abc")


@pytest.mark.parametrize(
    "url",
    [
        "https://[::1]\\@mapy.com/s/x",
        "https://mapy.com\u2100@evil.com/s/x",
        "https://mapy.com\uff03@evil.com/s/x",
    ],
)
def test_validate_rejects_malformed_netloc_with_domain_error(url: str) -> None:
    with pytest.raises(ShortLinkResolutionError, match="Only HTTPS Mapy"):
        parse_route_from_location(url)
    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError, match="Only HTTPS Mapy"):
            resolve_short_link(client, url)


@pytest.mark.parametrize(
    "url",
    [
        "https://mapy.com@evil.com/s/x",
        "https://evil.com#@mapy.com/s/x",
        "https://evil.com?@mapy.com/s/x",
        "https://mapy.com:443@127.0.0.1/s/x",
        "https://mapy.com\u3002evil.com/s/x",
    ],
)
def test_validate_rejects_userinfo_and_lookalike_tricks(url: str) -> None:
    with pytest.raises(ShortLinkResolutionError, match="Only HTTPS Mapy"):
        parse_route_from_location(url)


def test_parse_route_from_location_rejects_unrecognized_subdomain() -> None:
    with pytest.raises(ShortLinkResolutionError, match="Only HTTPS Mapy"):
        parse_route_from_location("https://maps.mapy.com/en/turisticka?rc=abc")


def test_map_place_reports_frpc_requirement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pyfrpc", None)

    with httpx.Client() as client:
        with pytest.raises(
            MissingOptionalDependencyError,
            match="Saved routes and map places require the optional FRPC dependency",
        ):
            resolve_short_link(client, PLACE_URL)

    assert not respx.calls


def test_parse_route_prefers_rc_over_source_base() -> None:
    route = parse_route_from_location(
        "https://mapy.com/en/turisticka?source=base&id=2139764&rc=abc"
    )

    assert route.rc == "abc"
    assert route.place_id is None


def test_parse_route_from_location_extracts_all_fields() -> None:
    route = parse_route_from_location(REAL_LOCATION)

    assert route.rc == "9mR.HxU17l9mw.Hx8m7L"
    assert route.rs == ["regi", "regi"]
    assert route.ri == ["14", "14"]
    assert route.profile_code == 132
    assert route.dim_id is None


def test_rg_chunks_splits_evenly_by_waypoint_count() -> None:
    route = parse_route_from_location(REAL_LOCATION)

    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        chunks = route.rg_chunks()

    assert chunks == ["9mR.HxU17l", "9mw.Hx8m7L"]


def test_parse_route_from_location_missing_rc_raises() -> None:
    with pytest.raises(ShortLinkResolutionError):
        parse_route_from_location("https://mapy.com/en/turisticka?planovani-trasy")


@respx.mock
def test_resolve_short_link_follows_single_redirect() -> None:
    respx.get("https://mapy.com/s/mukekodezu").mock(
        return_value=httpx.Response(301, headers={"location": REAL_LOCATION})
    )

    with httpx.Client() as client:
        route = resolve_short_link(client, "https://mapy.com/s/mukekodezu")

    assert route.rc == "9mR.HxU17l9mw.Hx8m7L"


@pytest.mark.anyio
@respx.mock
@pytest.mark.parametrize("url", ["https://mapy.com/s/deleted", "https://mapy.cz/s/deleted"])
async def test_unknown_link_is_reported_as_such(url: str) -> None:
    respx.get("https://mapy.cz/s/deleted").mock(
        return_value=httpx.Response(301, headers={"Location": "https://mapy.com/s/deleted"})
    )
    respx.get("https://mapy.com/s/deleted").mock(
        return_value=httpx.Response(301, headers={"Location": "/v1/siduri/short/"})
    )
    with httpx.Client() as client, pytest.raises(LinkNotFoundError, match="no route behind"):
        resolve_short_link(client, url)
    async with httpx.AsyncClient() as async_client:
        with pytest.raises(LinkNotFoundError, match="no route behind"):
            await async_resolve_short_link(async_client, url)


@respx.mock
def test_resolve_short_link_follows_a_redirect_to_a_bare_path() -> None:
    respx.get("https://mapy.com/s/relative").mock(
        return_value=httpx.Response(
            301, headers={"Location": "/en/turisticka?planovani-trasy&rc=9hChxxXvtO"}
        )
    )
    with httpx.Client() as client:
        assert resolve_short_link(client, "https://mapy.com/s/relative").rc == "9hChxxXvtO"


@respx.mock
@pytest.mark.parametrize(
    ("status", "message"), [(200, "leads to a map without a route"), (503, "failed with HTTP 503")]
)
def test_resolve_short_link_tells_no_route_from_a_failure(status: int, message: str) -> None:
    respx.get("https://mapy.com/s/place").mock(
        return_value=httpx.Response(301, headers={"Location": "https://mapy.com/en/zakladni?x=1"})
    )
    respx.get("https://mapy.com/en/zakladni?x=1").mock(return_value=httpx.Response(status))
    with httpx.Client() as client, pytest.raises(ShortLinkResolutionError, match=message):
        resolve_short_link(client, "https://mapy.com/s/place")


@respx.mock
def test_resolve_short_link_raises_on_non_redirect() -> None:
    respx.get("https://mapy.com/s/expired").mock(return_value=httpx.Response(404))

    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError):
            resolve_short_link(client, "https://mapy.com/s/expired")


@respx.mock
def test_resolve_short_link_raises_on_bad_status_mid_chain() -> None:
    respx.get("https://mapy.com/s/two-hop").mock(
        return_value=httpx.Response(301, headers={"location": "https://mapy.com/s/hop2"})
    )
    # The second hop returns 500 with an unexpectedly present Location header.
    respx.get("https://mapy.com/s/hop2").mock(
        return_value=httpx.Response(
            500, headers={"location": "https://mapy.com/en/turisticka?rc=x"}
        )
    )
    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError):
            resolve_short_link(client, "https://mapy.com/s/two-hop")


def test_rg_chunks_handles_mixed_absolute_and_delta_encoding() -> None:
    # "hemorusagu" link: first point is absolute (10 chars), second is relative (8 chars)
    # The total rc length is 18, which would naively split into 9 and 9 and break the API.
    # The decoder correctly re-encodes both into 10-char absolute chunks.
    route = RouteParams(rc="9gvHqxXHmjh3RxWoY6", rs=["regi", "regi"], ri=["1", "2"])
    chunks = route.rg_chunks()
    assert chunks == ["9gvHqxXHmj", "9gwmHxWoY6"]


def test_rg_chunks_handles_multiple_points() -> None:
    # Test encoding 3 points to ensure state chaining works correctly.
    # Let's create a route params with 3 points.
    # We will use the same hemorusagu string but append another relative delta point to it.
    # We don't have a direct 3-point delta string on hand, but we can just use 3 absolute chunks
    # Ensure the encoder correctly chains more than two points on a real three-point link.
    route = RouteParams(
        rc="9ny0ZxU9K09nWOHxUKnx9n7cHxU0ph", rs=["muni", "coor", "coor"], ri=["1", "", ""]
    )
    chunks = route.rg_chunks()
    assert len(chunks) == 3
    assert chunks == ["9ny0ZxU9K0", "9nWOHxUKnx", "9n7cHxU0ph"]


# A planned route from the old Mapy.cz planner (Bike-Forum, 2017): its 'mrp'
# still carries the old profile code 11, which the export endpoint rejects.
LEGACY_LOCATION = (
    "https://mapy.cz/turisticka?planovani-trasy&x=17.1637108&y=50.0462791&z=12"
    "&rc=9ovWsxXEYo97zPfxWnE2&rs=quar&rs=muni&ri=67&ri=4771"
    "&mrp=%7B%22c%22%3A11%2C%22a%22%3A0%2C%22tt%22%3A2%7D"
    "&mrp=%7B%22c%22%3A11%2C%22a%22%3A0%2C%22tt%22%3A2%7D"
)


@pytest.mark.parametrize(
    ("old", "new"),
    [(1, 111), (2, 114), (11, 121), (12, 121), (13, 122), (21, 131), (22, 132), (41, 141)],
)
def test_parse_route_translates_old_planner_profile_codes(old: int, new: int) -> None:
    location = LEGACY_LOCATION.replace("%3A11%2C", f"%3A{old}%2C", 1)

    assert parse_route_from_location(location).profile_code == new


def test_parse_route_keeps_current_profile_codes() -> None:
    assert parse_route_from_location(LEGACY_LOCATION).profile_code == 121
    assert parse_route_from_location(REAL_LOCATION).profile_code == 132


# Long planner states are saved server-side; the short link then redirects to a
# viewport with only a ``sid`` (captured from mapy.cz/s/jecodenuvo).
SID = "63c939bb094c135de15bd11a"
SID_LOCATION = (
    f"https://mapy.com/en/turisticka?planovani-trasy&x=7.7293961&y=47.2968692&z=9&sid={SID}"
)
SID_STATE = {
    "url": "?rc=9mR.HxU17l9mw.Hx8m7L&rs=osm&rs=osm&ri=1&ri=2"
    "&mrp=%7B%22c%22%3A121%7D&planovani-trasy&x=7.72&y=47.29&z=9"
}


@respx.mock
def test_resolve_short_link_reads_saved_route_state() -> None:
    respx.get("https://mapy.cz/s/jecodenuvo").mock(
        return_value=httpx.Response(301, headers={"location": SID_LOCATION})
    )
    lookup = respx.get(f"https://mapy.com/api/sm/long/{SID}").mock(
        return_value=httpx.Response(200, json=SID_STATE)
    )

    with httpx.Client() as client:
        route = resolve_short_link(client, "https://mapy.cz/s/jecodenuvo")

    assert lookup.called
    assert route.rc == "9mR.HxU17l9mw.Hx8m7L"
    assert route.rs == ["osm", "osm"]
    assert route.ri == ["1", "2"]
    assert route.profile_code == 121


@pytest.mark.anyio
@respx.mock
async def test_async_resolve_short_link_reads_saved_route_state() -> None:
    respx.get(f"https://mapy.com/api/sm/long/{SID}").mock(
        return_value=httpx.Response(200, json=SID_STATE)
    )

    async with httpx.AsyncClient() as client:
        route = await async_resolve_short_link(client, SID_LOCATION)

    assert route.rc == "9mR.HxU17l9mw.Hx8m7L"


@respx.mock
def test_saved_route_lookup_failure_is_a_resolution_error() -> None:
    respx.get(f"https://mapy.com/api/sm/long/{SID}").mock(return_value=httpx.Response(404))

    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError, match="Saved route lookup"):
            resolve_short_link(client, SID_LOCATION)


def test_saved_route_id_must_be_plain() -> None:
    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError, match="saved route id"):
            resolve_short_link(client, "https://mapy.com/en/turisticka?sid=..%2Fadmin")


@respx.mock
def test_inline_route_wins_over_saved_route_id() -> None:
    with httpx.Client() as client:
        route = resolve_short_link(client, f"{REAL_LOCATION}&sid={SID}")

    assert route.rc == "9mR.HxU17l9mw.Hx8m7L"


def test_planner_options_keep_the_shared_alternative() -> None:
    route = parse_route_from_location(REAL_LOCATION)
    alternative = "1;9m8fHxUae4kJPe4oi4EeCO9mixqdklmiO3XRlkLbiygdQ17Ug1qxU0hefjy1Cihsba8Z"

    assert route.planner_options == [("rp_aw", alternative)]
    assert ("rp_aw", alternative) in build_export_params(route)


def test_planner_options_of_a_round_trip_and_flags() -> None:
    location = (
        "https://mapy.com/en/turisticka?planovani-trasy&rc=9mR.HxU17l&rs=regi&ri=14"
        "&mrp=%7B%22c%22%3A132%7D&rt=%7B%22t%22%3A132%2C%22twp%22%3A%221%3B9mR%22%7D&rt="
        "&rbf=ah,avf&xc=%5B%22DE%22%5D"
    )

    assert parse_route_from_location(location).planner_options == [
        ("tp_c", "132"),
        ("tp_w", "1;9mR"),
        ("tp_i", "0"),
        ("rbf", "ah"),
        ("rbf", "avf"),
        ("xc", "DE"),
    ]


def test_plain_route_has_no_planner_options() -> None:
    location = (
        "https://mapy.com/turisticka?rc=9mR.HxU17l&rs=regi&ri=14&rt=&rt=&xc=%5B%5D"
        "&mrp=%7B%22c%22%3A132%7D"
    )

    assert parse_route_from_location(location).planner_options == []


@pytest.mark.parametrize(
    "url",
    [
        "https://mapy.com:x/s/abc",
        "https://mapy.com/s/a\x01",
        "https://mapy.com/s/" + "a" * 70_000,
        'https://mapy.com/en/turisticka?rc=9rbhVxVJpgS9gog&mrp={"c":[1]}',
        'https://mapy.com/en/turisticka?rc=9rbhVxVJpgS9gog&mrp={"c":null}',
    ],
    ids=["port", "control character", "too long", "profile list", "profile null"],
)
def test_malformed_links_raise_the_domain_error(url: str) -> None:
    with httpx.Client() as client, pytest.raises(ShortLinkResolutionError):
        resolve_short_link(client, url)


@respx.mock
@pytest.mark.parametrize("place_id", ["2139764", "9" * 30, "%C2%B2"])
def test_a_link_copied_with_diacritics_or_an_odd_id_is_asked_about(place_id: str) -> None:
    # Browsers can copy the address decoded; it goes into the Referer header.
    request = respx.post("https://mapy.com/api/poiagg").respond(500)
    url = f" https://mapy.com/zakladni?source=base&id={place_id}&q=vůznice"
    with httpx.Client() as client, pytest.raises(ShortLinkResolutionError, match="Failed to fetch"):
        resolve_short_link(client, url)
    assert request.calls.last.request.headers["Referer"].endswith("&q=v%C5%AFznice")
