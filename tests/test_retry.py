import asyncio
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import httpx
import pytest

from mapy_gpx_exporter import _retry
from mapy_gpx_exporter._retry import AsyncRetryClient, RetryClient


class Server(HTTPServer):
    answers: list[int]
    seen: list[bytes]


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_POST(self) -> None:
        self.server.seen.append(self.rfile.read(int(self.headers["Content-Length"])))
        status = self.server.answers.pop(0)
        if status == 0:  # drop the connection
            self.connection.close()
            return
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    monkeypatch.setattr(_retry, "_delay", lambda attempt, response: 0.0)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    httpd = Server(("127.0.0.1", 0), Handler)
    httpd.seen = []
    Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def post(server: Server, use_async: bool) -> int:
    url = f"http://127.0.0.1:{server.server_port}/"
    if not use_async:
        with RetryClient() as client:
            return client.post(url, content=b"body").status_code

    async def send() -> int:
        async with AsyncRetryClient() as client:
            return (await client.post(url, content=b"body")).status_code

    return asyncio.run(send())


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize(
    ("answers", "status"),
    [
        ([200], 200),
        ([429, 0, 200], 200),
        ([503, 503, 503], 503),  # the last answer reaches the caller
        ([404], 404),
        ([500], 500),
    ],
)
def test_retries_only_what_can_pass(
    server: Server, use_async: bool, answers: list[int], status: int
) -> None:
    server.answers = list(answers)
    assert post(server, use_async) == status
    assert server.seen == [b"body"] * len(answers)


@pytest.mark.parametrize("use_async", [False, True])
def test_gives_up_on_a_dead_connection(server: Server, use_async: bool) -> None:
    server.answers = [0, 0, 0]
    with pytest.raises(httpx.TransportError):
        post(server, use_async)
    assert len(server.seen) == 3


def test_delay_follows_retry_after() -> None:
    def wait(attempt: int, value: str | None) -> float:
        headers = {} if value is None else {"Retry-After": value}
        return _retry._delay(attempt, httpx.Response(429, headers=headers))

    assert wait(1, "7") == 7
    assert wait(1, "3600") == _retry.MAX_DELAY
    assert 1 <= wait(1, None) <= 1.5
    assert 2 <= wait(2, "Wed, 21 Oct 2026 07:28:00 GMT") <= 2.5
    assert 1 <= _retry._delay(1, None) <= 1.5


def test_the_proxy_of_the_environment_still_applies(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.answers = [200]
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{server.server_port}")
    with RetryClient() as client:
        assert client.post("http://mapy.invalid/", content=b"body").status_code == 200
