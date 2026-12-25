# mapy-gpx-exporter
[![CI](https://github.com/diamond447/mapy-gpx-exporter/actions/workflows/ci.yml/badge.svg)](https://github.com/diamond447/mapy-gpx-exporter/actions/workflows/ci.yml)

Export GPX files from [Mapy.com](https://mapy.com) route and place links — one
link or a whole batch, from the command line or as a Python library.

## Why

Mapy.com's web UI lets you export a planned route as GPX, but there's no
public API for it and no way to batch-export a list of saved routes. This
library reverse-engineers the two requests the "Export → GPX" button makes
and wraps them in a clean, typed, tested client.

## How it works

1. **Map Places**: Links such as `https://mapy.com/en/zakladni?source=base&id=...` are resolved
   through Mapy.com's public POI endpoint. The endpoint supplies the place's canonical position
   (the `x`/`y` query parameters are only viewport coordinates). Object line geometry is decoded
   into a local GPX track with its segments preserved. When the separate Mapy elevation profile
   endpoint returns a validated profile, elevations are interpolated onto the track points;
   otherwise the track remains 2D. Objects without line geometry become a GPX waypoint.
2. **Anonymous Routes**: `GET https://mapy.com/s/{id}` — Mapy.com replies with a plain **HTTP
   301** redirect; the full route state (waypoint geometry, routing
   profile) is embedded in the `Location` header's query string. We decode the proprietary `rc` parameter string and re-encode it as absolute chunks to `GET https://mapy.com/api/tplannerexport`, which returns the GPX file.
3. **Saved Routes (dim links)**: If the link is a saved route, the geometry is stored server-side. We call Mapy.com's FastRPC API the way its web app does (`https://mapy.com/api/mapybox-ng/`, a small codec is in `_frpc.py`), locally decode the proprietary 5-bit delta-encoded geometry, interpolate elevations, and manually construct the GPX file locally. Recorded and imported tracks are saved without a profile; their elevations come from the same profile endpoint as for map places, in parts of 40 km, and the track stays 2D when a part fails.

This is an unofficial client built against publicly observable network
behavior, not a documented or officially supported API. It does not
bypass any authentication, paywall, or rate limiting; it only automates
the same request an anonymous browser session makes when you click
"Export → Save". Endpoint behavior may change without notice — see
[Limitations](#limitations).

## Install

```bash
uv tool install mapy-gpx-exporter   # the mapy-gpx command
uv add mapy-gpx-exporter            # the library, in a uv project
```

`pipx install` and `pip install` work too. It is plain Python (3.11 or newer) and runs on
Linux, macOS and Windows.

## CLI usage

```bash
# single route
mapy-gpx export https://mapy.com/s/mukekodezu -o route.gpx

# single map place (decodes its object geometry locally)
mapy-gpx export 'https://mapy.com/en/zakladni?source=base&id=2139764&x=15.6340364&y=49.5820419&z=9' -o place.gpx

# batch: one link per line in links.txt
mapy-gpx batch links.txt --out-dir ./gpx --concurrency 5
```

`-` stands for the standard input or output: `mapy-gpx export mapy.com/s/mukekodezu -o - | gzip > route.gpx.gz`.
Messages go to the standard error. A planned route has no name, so the track gets the name of its file.

Example output:

```console
$ mapy-gpx export https://mapy.com/s/mukekodezu -o route.gpx
Saved route.gpx
```

Batch filenames are derived safely from each URL's path; query strings and
fragments are ignored. If a filename collides with another route or an
existing file, a deterministic suffix is added (`name-2.gpx`, `name-3.gpx`,
and so on), so existing output is never overwritten.

Every file is written as soon as it is downloaded. To finish a batch that was
interrupted or had failures, run it again with `--skip-existing`: it only
fetches the links of the same list whose file is missing. Add new links at the
end: links without an id in their path get their file names by position.

## Library usage

```python
from mapy_gpx_exporter import MapyGpxClient

with MapyGpxClient() as client:
    gpx_bytes = client.fetch_gpx("https://mapy.com/s/mukekodezu")

with open("route.gpx", "wb") as f:
    f.write(gpx_bytes)
```

Batch export, async:

```python
import asyncio
from mapy_gpx_exporter import AsyncMapyGpxClient


async def main():
    urls = ["https://mapy.com/s/mukekodezu", "https://mapy.com/s/another"]
    async with AsyncMapyGpxClient(max_concurrent=5) as client:
        results = await client.fetch_many(urls)
    for url, result in results:
        if isinstance(result, Exception):
            print(f"failed: {url}: {result}")
        else:
            print(f"ok: {url} ({len(result)} bytes)")


asyncio.run(main())
```

Every error is a `MapyGpxError`; `LinkNotFoundError` means that the route or place was deleted.

To send the requests through your own `httpx.Client` (with other limits, a proxy or a cache),
use the two steps the clients are made of. It must not follow redirects:

```python
import httpx
from mapy_gpx_exporter import export_gpx, resolve_short_link

with httpx.Client(timeout=30) as http:
    route = resolve_short_link(http, "https://mapy.com/s/mukekodezu")
    gpx_bytes = export_gpx(http, route)
```

## Limitations

- Only tested against the "planned route" (`turisticka`/planner) and activity traces.
- `source=base` object links are resolved through Mapy.com's public POI and elevation-profile
  endpoints. Their line geometry is exported as a track with elevations when the profile is
  available and validated; objects without line geometry are exported as waypoints.
- A shared alternative of a route that Mapy.com can no longer compute is exported as the default
  route; Mapy.com does not report the difference.
- No authentication support — routes that require a logged-in session and are strictly private won't export.
- This relies on an undocumented, unofficial endpoint and reverse-engineered formats. Mapy.com can
  change it at any time without notice.

## Development

```bash
uv sync --extra dev
uv run pytest
uv run pytest -m live   # the same against the real Mapy.com, a few requests
uv run ruff check .
uv run mypy src
uv run pre-commit install
```

## License

MIT
