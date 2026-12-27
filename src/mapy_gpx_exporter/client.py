"""High-level sync + async client combining resolve + export steps."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from ._retry import RetryClient
from ._version import VERSION
from .exporter import export_gpx
from .models import RouteParams
from .resolver import resolve_short_link

_DEFAULT_HEADERS = {
    "User-Agent": f"mapy-gpx-exporter/{VERSION} (+https://github.com/diamond447/mapy-gpx-exporter)",
}


class MapyGpxClient:
    """Synchronous client for exporting GPX files from mapy.com share links."""

    def __init__(self, timeout: float = 10.0) -> None:
        self._client = RetryClient(headers=_DEFAULT_HEADERS, timeout=timeout)

    def __enter__(self) -> MapyGpxClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def resolve(self, short_url: str, lang: str = "en") -> RouteParams:
        return resolve_short_link(self._client, short_url, lang=lang)

    def export(self, route: RouteParams, lang: str = "en") -> bytes:
        return export_gpx(self._client, route, lang=lang)

    def fetch_gpx(self, short_url: str, lang: str = "en", name: str = "") -> bytes:
        """Resolve a share link and download its GPX in one call.

        *name* is what the track is called when it has no name of its own: a planned
        route has none and Mapy.com calls every one of them "export".
        """
        route = self.resolve(short_url, lang=lang)
        if name and not route.title:
            route = replace(route, title=name)
        return self.export(route, lang=lang)


class AsyncMapyGpxClient:
    """The same client for asyncio, with up to *max_concurrent* links at a time.

    The work is done by threads, so there is only one implementation of it.
    """

    def __init__(self, timeout: float = 10.0, max_concurrent: int = 5) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        self._client = MapyGpxClient(timeout=timeout)
        self._threads = ThreadPoolExecutor(max_concurrent, thread_name_prefix="mapy-gpx")

    async def __aenter__(self) -> AsyncMapyGpxClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self._threads.shutdown(wait=False, cancel_futures=True)
        self._client.close()

    async def fetch_gpx(self, short_url: str, lang: str = "en", name: str = "") -> bytes:
        """Resolve a share link and download its GPX in one call."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._threads, self._client.fetch_gpx, short_url, lang, name
        )

    async def fetch_many(self, short_urls: list[str]) -> list[tuple[str, bytes | Exception]]:
        """Fetch GPX for many links concurrently (bounded by max_concurrent).

        Returns a list of (url, result) pairs where result is either the
        GPX bytes or the Exception raised for that particular URL — so one
        bad link doesn't abort the whole batch.
        """

        async def _one(url: str) -> tuple[str, bytes | Exception]:
            try:
                return url, await self.fetch_gpx(url)
            except Exception as exc:  # noqa: BLE001 - intentionally broad for batch results
                return url, exc

        return await asyncio.gather(*(_one(url) for url in short_urls))


def save_gpx(content: bytes, path: str | Path) -> None:
    Path(path).write_bytes(content)
