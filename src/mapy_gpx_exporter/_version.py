"""The installed package's version; pyproject.toml is the only place that states it."""

from importlib.metadata import PackageNotFoundError, version

try:
    VERSION = version("mapy-gpx-exporter")
except PackageNotFoundError:  # a source tree on sys.path, never installed
    VERSION = "0+unknown"
