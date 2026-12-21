import tomllib
from pathlib import Path

from mapy_gpx_exporter import __version__
from mapy_gpx_exporter.client import _DEFAULT_HEADERS

PYPROJECT = Path(__file__).parents[1] / "pyproject.toml"


def test_version_is_the_one_in_pyproject() -> None:
    released = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert __version__ == released
    assert _DEFAULT_HEADERS["User-Agent"].startswith(f"mapy-gpx-exporter/{released} ")
