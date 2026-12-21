"""Try a request again when the server is briefly busy or the connection drops.

Every request this package sends only reads, so sending one twice is safe.
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

import httpx

ATTEMPTS = 3
MAX_DELAY = 30.0
_BUSY = frozenset({429, 502, 503, 504})


def _delay(attempt: int, response: httpx.Response | None) -> float:
    """Seconds before the next attempt: what the server asks for, else 1, 2, ... plus jitter."""
    if response is not None:
        try:
            return min(MAX_DELAY, max(0.0, float(response.headers["Retry-After"])))
        except (KeyError, ValueError):
            pass  # not sent, or a date
    return min(MAX_DELAY, 2.0 ** (attempt - 1)) + random.uniform(0, 0.5)


# In send() rather than in a transport: a client given its own transport ignores the
# proxy settings of the environment.
class RetryClient(httpx.Client):
    def send(self, request: httpx.Request, **options: Any) -> httpx.Response:
        for attempt in range(1, ATTEMPTS):
            response = None
            try:
                response = super().send(request, **options)
            except httpx.TransportError:
                pass
            else:
                if response.status_code not in _BUSY:
                    return response
                response.close()
            time.sleep(_delay(attempt, response))
        return super().send(request, **options)


class AsyncRetryClient(httpx.AsyncClient):
    async def send(self, request: httpx.Request, **options: Any) -> httpx.Response:
        for attempt in range(1, ATTEMPTS):
            response = None
            try:
                response = await super().send(request, **options)
            except httpx.TransportError:
                pass
            else:
                if response.status_code not in _BUSY:
                    return response
                await response.aclose()
            await asyncio.sleep(_delay(attempt, response))
        return await super().send(request, **options)
