import sys

import httpx
import pyfrpc  # type: ignore[import-untyped]
import pytest
import respx

from mapy_gpx_exporter import MissingOptionalDependencyError
from mapy_gpx_exporter.decoder import decode_mapy_geometry
from mapy_gpx_exporter.exceptions import ShortLinkResolutionError
from mapy_gpx_exporter.exporter import build_local_gpx
from mapy_gpx_exporter.frpc_resolver import async_resolve_dim_link, resolve_dim_link
from mapy_gpx_exporter.place_resolver import _altitude_parts, add_altitude


@respx.mock
def test_resolve_dim_link_success() -> None:
    # Mock a basic pyfrpc response
    mock_data = {
        "like": {
            "data": {
                "route": [
                    {"geometry": "q0000q0000", "source": "coor", "id": "1.1,2.2"},
                    {
                        "geometry": (
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                        ),
                        "source": "stre",
                        "id": 12345,
                    },
                    {"geometry": "q0000q0000", "source": "coor", "id": "3.3,4.4"},
                ]
            }
        }
    }

    mock_payload = bytes(pyfrpc.encode(pyfrpc.FrpcResponse([mock_data]), version=0x0201))

    respx.post("https://mapy.com/api/mapybox-ng/").mock(
        return_value=httpx.Response(200, content=mock_payload)
    )

    with httpx.Client() as client:
        route = resolve_dim_link(
            client,
            "https://mapy.com/en/turisticka?planovani-trasy&dim=123456789012345678901234",
            "123456789012345678901234",
        )

    assert route.resolution_method == "local_decode"
    assert len(route.geometry_points) > 0
    # No profile in the response: an unknown elevation, not a route at sea level.
    assert all(len(point) == 2 for point in route.geometry_points)
    assert b"<ele>" not in build_local_gpx(route)
    assert route.profile_code == 132


@respx.mock
def test_resolve_dim_link_invalid_dim_length() -> None:
    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError, match="dim_id must be exactly 24 characters"):
            resolve_dim_link(client, "https://mapy.com/invalid", "123")


@pytest.mark.parametrize(
    "dim_id", ["\u00e9" * 24, "12345678901234567890123/", "1234567890123456789012 4"]
)
def test_resolve_dim_link_rejects_non_ascii_alnum_dim(dim_id: str) -> None:
    # A multi-byte dim_id would desynchronise the hard-coded FRPC length byte.
    with respx.mock(assert_all_called=False) as router:
        route = router.post("https://mapy.com/api/mapybox-ng/")
        with httpx.Client() as client:
            with pytest.raises(ShortLinkResolutionError, match="ASCII letters and digits"):
                resolve_dim_link(client, "https://mapy.com/invalid", dim_id)
        assert not route.called


@respx.mock
def test_resolve_dim_link_missing_pyfrpc_does_not_make_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "pyfrpc", None)

    with httpx.Client() as client:
        with pytest.raises(MissingOptionalDependencyError) as exc_info:
            resolve_dim_link(
                client,
                "https://mapy.com/en/turisticka?planovani-trasy&dim=123456789012345678901234",
                "123456789012345678901234",
            )

    assert str(exc_info.value) == (
        "Saved routes and map places require the optional FRPC dependency. Install it with:\n"
        'uv pip install "mapy-gpx-exporter[frpc]"\n\n'
        "Alternatively, use pip:\n"
        'pip install "mapy-gpx-exporter[frpc]"'
    )
    assert not respx.calls


@respx.mock
def test_resolve_dim_link_http_error() -> None:
    respx.post("https://mapy.com/api/mapybox-ng/").mock(return_value=httpx.Response(500))
    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError, match="Failed to fetch mapybox-ng FRPC"):
            resolve_dim_link(client, "https://mapy.com/invalid", "123456789012345678901234")


@respx.mock
def test_resolve_dim_link_no_geometries() -> None:
    mock_payload = bytes(
        pyfrpc.encode(pyfrpc.FrpcResponse([{"like": {"data": {"route": []}}}]), version=0x0201)
    )
    respx.post("https://mapy.com/api/mapybox-ng/").mock(
        return_value=httpx.Response(200, content=mock_payload)
    )

    with httpx.Client() as client:
        with pytest.raises(ShortLinkResolutionError, match="Unknown route data structure"):
            resolve_dim_link(client, "https://mapy.com/s/mock", "123456789012345678901234")


@pytest.mark.anyio
@respx.mock
async def test_async_resolve_dim_link_success() -> None:
    mock_data = {
        "like": {
            "data": {
                "route": [
                    {"geometry": "q0000q0000", "source": "coor", "id": "1.1,2.2"},
                    {
                        "geometry": (
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                            "q0000q0000q0000q0000q0000q0000q0000q0000q0000q0000"
                        ),
                        "source": "stre",
                        "id": 12345,
                    },
                    {"geometry": "q0000q0000", "source": "coor", "id": "3.3,4.4"},
                ]
            }
        }
    }

    mock_payload = bytes(pyfrpc.encode(pyfrpc.FrpcResponse([mock_data]), version=0x0201))

    respx.post("https://mapy.com/api/mapybox-ng/").mock(
        return_value=httpx.Response(200, content=mock_payload)
    )

    async with httpx.AsyncClient() as client:
        route = await async_resolve_dim_link(
            client,
            "https://mapy.com/en/turisticka?planovani-trasy&dim=123456789012345678901234",
            "123456789012345678901234",
        )

    assert route.resolution_method == "local_decode"
    assert len(route.geometry_points) > 0
    assert route.profile_code == 132


@pytest.mark.anyio
@respx.mock
async def test_async_resolve_dim_link_missing_pyfrpc_does_not_make_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "pyfrpc", None)

    async with httpx.AsyncClient() as client:
        with pytest.raises(MissingOptionalDependencyError) as exc_info:
            await async_resolve_dim_link(
                client,
                "https://mapy.com/en/turisticka?planovani-trasy&dim=123456789012345678901234",
                "123456789012345678901234",
            )

    assert 'uv pip install "mapy-gpx-exporter[frpc]"' in str(exc_info.value)
    assert 'pip install "mapy-gpx-exporter[frpc]"' in str(exc_info.value)
    assert not respx.calls


def _straight_track(kilometres: int) -> list[tuple[float, float]]:
    return [(49.0 + step / 111.195, 16.0) for step in range(kilometres + 1)]


def _profile_response(request: httpx.Request) -> httpx.Response:
    """Answer like the profile service: a climb of 1 m per km of the asked path."""
    geometry = pyfrpc.decode(request.content).args[0]
    path = decode_mapy_geometry(geometry)
    samples = [
        {"lat": lat, "lon": lon, "alt": (lat - 49.0) * 111.195 + 100, "dist": 0 if i == 0 else 1000}
        for i, (lat, lon) in enumerate(path)
    ]
    body = {"altitude": {"data": samples, "length": 1000.0 * (len(path) - 1)}}
    return httpx.Response(
        200, content=bytes(pyfrpc.encode(pyfrpc.FrpcResponse([body]), version=0x0201))
    )


@respx.mock
def test_altitude_of_a_long_track_is_asked_in_parts() -> None:
    call = respx.post("https://mapy.com/api/altitude").mock(side_effect=_profile_response)
    track = _straight_track(100)
    with httpx.Client() as client:
        result = add_altitude(client, "https://mapy.com/", [*track], pyfrpc)

    assert call.call_count == 3
    assert [point[:2] for point in result] == track
    elevations = [point[2] for point in result if len(point) == 3]
    assert elevations == pytest.approx([100 + step for step in range(101)], abs=0.1)


@respx.mock
def test_altitude_with_a_missing_part_is_left_out() -> None:
    answers = iter([_profile_response, lambda _: httpx.Response(503), _profile_response])
    respx.post("https://mapy.com/api/altitude").mock(
        side_effect=lambda request: next(answers)(request)
    )
    track = _straight_track(100)
    with httpx.Client() as client:
        assert add_altitude(client, "https://mapy.com/", [*track], pyfrpc) == track


def test_altitude_parts_have_no_short_rest() -> None:
    track = [*_straight_track(80), (49.0 + 80.0004 / 111.195, 16.0)]
    parts = _altitude_parts(track)
    assert [len(part) - 1 for part in parts] == pytest.approx([27, 27, 27], abs=1)


def test_altitude_parts_after_a_gap_have_no_short_rest() -> None:
    before = [(49.0 + 2 * i / 111_195, 16.0) for i in range(500)]
    track = [*before, *[(lat + 1, lon) for lat, lon in before]]
    assert min(len(part) for part in _altitude_parts(track)) > 400
