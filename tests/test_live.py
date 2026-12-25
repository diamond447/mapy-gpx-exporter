"""Asks the real Mapy.com, a few requests: `uv run pytest -m live`.

The rest of the tests check this package against answers recorded once, so they stay green
when Mapy.com changes. These run weekly in live.yml.
"""

from collections.abc import Iterator

import pytest

from mapy_gpx_exporter import LinkNotFoundError, MapyGpxClient

pytestmark = pytest.mark.live


@pytest.fixture
def client() -> Iterator[MapyGpxClient]:
    with MapyGpxClient(timeout=30) as mapy:
        yield mapy


def test_planned_route(client: MapyGpxClient) -> None:
    gpx = client.fetch_gpx("https://mapy.com/s/mukekodezu")
    assert gpx.count(b"<trkpt") > 100
    assert gpx.count(b"<ele>") > 100


def test_place_with_a_line_has_elevations(client: MapyGpxClient) -> None:
    gpx = client.fetch_gpx("https://mapy.cz/turisticka?source=base&id=2086403")
    assert gpx.count(b"<trkpt") == gpx.count(b"<ele>") > 1


def test_deleted_links(client: MapyGpxClient) -> None:
    with pytest.raises(LinkNotFoundError):
        client.fetch_gpx("https://mapy.com/s/neexistuje123")
    # The endpoint of saved routes. No public one is known to stay, so ask for none.
    with pytest.raises(LinkNotFoundError):
        client.fetch_gpx(f"https://mapy.com/turisticka?dim={'0' * 24}")
