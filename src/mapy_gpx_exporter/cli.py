"""Command-line interface: `mapy-gpx export ...` / `mapy-gpx batch ...`."""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import typer
from rich.console import Console
from rich.markup import escape
from rich.progress import Progress

from .client import AsyncMapyGpxClient, MapyGpxClient
from .exceptions import MapyGpxError

app = typer.Typer(help="Export GPX files from mapy.com route planner links.")
# Messages go to stderr, so that `-o -` can write the GPX to stdout.
console = Console(stderr=True, soft_wrap=True)


def _slug_from_url(url: str) -> str:
    """Return a safe, portable GPX filename for a share URL.

    Only the URL path is used for the route identifier.  Query strings and
    fragments are deliberately ignored because they are not part of the
    route's name and may contain characters that are unsafe in filenames.
    """
    try:
        path = urlsplit(url).path.rstrip("/")
    except ValueError:  # such a line only fails its own download
        path = ""
    name = unquote(path.rsplit("/", 1)[-1])
    if path == "/s":
        name = ""
    if name.lower().endswith(".gpx"):
        name = name[:-4]

    # Keep the portable subset shared by common operating systems.  Replacing
    # rather than dropping characters makes distinct hostile names predictable
    # while preventing separators and control characters from escaping out_dir.
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    name = name.rstrip(" .")

    reserved = {"con", "prn", "aux", "nul"}
    reserved.update(f"com{number}" for number in range(1, 10))
    reserved.update(f"lpt{number}" for number in range(1, 10))
    stem = name.split(".", 1)[0].casefold()
    if not name or name in {".", ".."} or stem in reserved:
        name = "route"

    return f"{name}.gpx"


def _collision_path(path: Path, reserved: set[Path], *, reuse: bool = False) -> Path:
    """Choose a deterministic path, reserving it for this batch.

    It is one that no file has yet, unless *reuse* is set: then the same list of
    links gets the same paths every time.
    """
    candidate = path
    suffix = 2
    while candidate in reserved or (not reuse and candidate.exists()):
        candidate = path.with_name(f"{path.stem}-{suffix}{path.suffix}")
        suffix += 1
    reserved.add(candidate)
    return candidate


def _write_exclusive(path: Path, content: bytes) -> None:
    """Create *path* and write bytes without ever overwriting an existing file."""
    created = False
    try:
        with path.open("xb") as output:
            created = True
            output.write(content)
    except OSError:
        # Remove a partial file produced by a failed write, but never remove a
        # file that existed before this operation or won a race with us.
        if created:
            try:
                path.unlink()
            except OSError:
                pass
        raise


def _read_links(path: Path) -> list[str]:
    data = sys.stdin.buffer.read() if str(path) == "-" else path.read_bytes()
    # Windows: PowerShell's `>` writes UTF-16, Notepad can put a mark before UTF-8.
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    lines = (line.strip() for line in data.decode(encoding, errors="replace").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


@app.command()
def export(
    url: str = typer.Argument(..., help="A Mapy.com route or source=base place link."),
    out: Path = typer.Option(
        None, "--out", "-o", help="Output .gpx file path, or - for the standard output."
    ),
) -> None:
    """Export a single route to a GPX file."""
    out = out or Path(_slug_from_url(url))
    name = Path(_slug_from_url(url)).stem if str(out) == "-" else out.stem
    try:
        with MapyGpxClient() as client:
            content = client.fetch_gpx(url, name=name)
    except MapyGpxError as exc:
        console.print(f"Error: {exc}", markup=False)
        raise typer.Exit(code=1) from exc

    if str(out) == "-":
        sys.stdout.buffer.write(content)
        return
    try:
        out.write_bytes(content)
    except OSError as exc:
        console.print(f"Error: could not write {out}: {exc}", markup=False)
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Saved[/green] {out}")


@app.command()
def batch(
    links_file: Path = typer.Argument(
        ..., help="Text file with one share link per line, or - for the standard input."
    ),
    out_dir: Path = typer.Option(Path("./gpx"), "--out-dir", "-o"),
    concurrency: int = typer.Option(5, "--concurrency", "-c"),
    skip_existing: bool = typer.Option(
        False,
        "--skip-existing",
        help="Leave out links whose file is already there, to finish an earlier run.",
    ),
) -> None:
    """Export many routes concurrently to a directory."""
    if concurrency < 1:
        console.print("[red]Error:[/red] --concurrency must be at least 1")
        raise typer.Exit(code=1)

    try:
        urls = _read_links(links_file)
    except OSError as exc:
        console.print(f"Error: could not read input file {links_file}: {exc}", markup=False)
        raise typer.Exit(code=1) from exc

    if not urls:
        console.print("[yellow]No links found in file.[/yellow]")
        raise typer.Exit(code=1)

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        console.print(f"Error: could not create output directory {out_dir}: {exc}", markup=False)
        raise typer.Exit(code=1) from exc

    # Names are given out before the downloads, so they do not depend on which is faster.
    reserved_paths: set[Path] = set()
    jobs = [
        (url, _collision_path(out_dir / _slug_from_url(url), reserved_paths, reuse=skip_existing))
        for url in urls
    ]
    if skip_existing:
        jobs = [(url, path) for url, path in jobs if not path.exists()]
        if len(jobs) < len(urls):
            console.print(f"{len(urls) - len(jobs)} already there, skipped.")

    async def _run(progress: Progress) -> int:
        task = progress.add_task("Exporting...", total=len(jobs))
        failures = 0

        async def _one(client: AsyncMapyGpxClient, url: str, path: Path) -> None:
            nonlocal failures
            problem = ""
            try:
                content = await client.fetch_gpx(url, name=path.stem)
            except Exception as exc:  # noqa: BLE001 - one bad link must not end the batch
                problem = str(exc) or type(exc).__name__
            else:
                try:
                    # Written at once: an interrupted batch keeps what it has.
                    _write_exclusive(path, content)
                except OSError as exc:
                    problem = f"could not write {path}: {exc}"
            if problem:
                progress.console.print(f"[red]FAILED[/red] {escape(url)}: {escape(problem)}")
                failures += 1
            progress.advance(task)

        async with AsyncMapyGpxClient(max_concurrent=concurrency) as client:
            await asyncio.gather(*(_one(client, url, path) for url, path in jobs))
        return failures

    with Progress(console=console) as progress:
        failures = asyncio.run(_run(progress))

    console.print(
        f"[green]{len(jobs) - failures} succeeded[/green], "
        f"[red]{failures} failed[/red] out of {len(jobs)}."
    )
    if failures:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
