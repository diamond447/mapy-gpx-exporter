"""The part of FastRPC 2.1 that Mapy.com's web app speaks: encode a call, decode its answer.

A value starts with a byte that holds its type (upper five bits) and, for most types, how
many bytes of a little-endian number follow, less one. The number is the value itself, or
the length of a string, a list or a struct.
"""

from __future__ import annotations

import struct
from typing import Any

import httpx

from .exceptions import LinkNotFoundError, ShortLinkResolutionError

_HEADER = b"\xca\x11\x02\x01"  # magic number, version 2.1
_CALL, _ANSWER, _FAULT = 0x0D, 0x0E, 0x0F
_BOOL, _DOUBLE, _STRING, _DATETIME, _BINARY = 0x02, 0x03, 0x04, 0x05, 0x06
_POSITIVE, _NEGATIVE, _STRUCT, _LIST, _NULL = 0x07, 0x08, 0x0A, 0x0B, 0x0C


def _number(kind: int, value: int) -> bytes:
    data = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "little")
    return bytes([kind << 3 | len(data) - 1]) + data


def _encode(value: Any) -> bytes:
    if isinstance(value, int):
        return _number(_POSITIVE, value)
    if isinstance(value, str):
        text = value.encode()
        return _number(_STRING, len(text)) + text
    if isinstance(value, dict):
        items = (bytes([len(key)]) + key.encode() + _encode(item) for key, item in value.items())
        return _number(_STRUCT, len(value)) + b"".join(items)
    return _number(_LIST, len(value)) + b"".join(map(_encode, value))


def encode_call(method: str, *args: Any) -> bytes:
    """Encode a call with str, int (not negative), dict (ASCII keys) and list arguments."""
    name = method.encode()
    return _HEADER + bytes([_CALL << 3, len(name)]) + name + b"".join(map(_encode, args))


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.position = 0

    def take(self, count: int) -> bytes:
        end = self.position + count
        if end > len(self.data):
            raise ValueError("it ends too early")
        chunk = self.data[self.position : end]
        self.position = end
        return chunk

    def value(self) -> Any:
        head = self.take(1)[0]
        kind, extra = head >> 3, head & 7
        if kind == _BOOL:
            return bool(extra & 1)
        if kind == _NULL:
            return None
        if kind == _DOUBLE:
            return struct.unpack("<d", self.take(8))[0]
        if kind == _DATETIME:  # nothing here reads one
            self.take(10)
            return None
        if kind not in {_POSITIVE, _NEGATIVE, _STRING, _BINARY, _STRUCT, _LIST}:
            raise ValueError(f"unknown type {kind:#04x}")
        number = int.from_bytes(self.take(extra + 1), "little")
        if kind == _POSITIVE:
            return number
        if kind == _NEGATIVE:
            return -number
        if kind == _LIST:
            return [self.value() for _ in range(number)]
        if kind == _STRUCT:
            return {self.key(): self.value() for _ in range(number)}
        data = self.take(number)
        return data.decode(errors="replace") if kind == _STRING else data

    def key(self) -> str:
        return self.take(self.take(1)[0]).decode(errors="replace")


def decode_answer(content: bytes) -> Any:
    """Decode an answer, or raise the domain error when it is a fault or not FastRPC."""
    try:
        if not content.startswith(_HEADER):
            raise ValueError(f"it starts with {content[:16]!r}")
        reader = _Reader(content[len(_HEADER) :])
        kind = reader.take(1)[0] >> 3
        if kind == _FAULT:
            raise ValueError(f"error {reader.value()}: {reader.value()}")
        if kind != _ANSWER:
            raise ValueError("it is not an answer")
        return reader.value()
    except (ValueError, RecursionError) as exc:
        raise ShortLinkResolutionError(f"Unexpected FastRPC answer from Mapy.com: {exc}") from exc


def call(client: httpx.Client, url: str, referer: str, method: str, *args: Any) -> Any:
    """Send a call the way the web app does and return what it answers."""
    try:
        response = client.post(
            url,
            headers={
                "Accept": "application/x-frpc",
                "Content-Type": "application/x-frpc",
                "Origin": "https://mapy.com",
                "Referer": referer,
            },
            content=encode_call(method, *args),
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise ShortLinkResolutionError(f"Request to {url} failed: {exc}") from exc
    data = decode_answer(response.content)
    # The status that counts is in the answer; the HTTP one is 200 for a deleted route too.
    if isinstance(data, dict) and data.get("status", 200) != 200:
        if data["status"] == 404:
            raise LinkNotFoundError(f"Mapy.com has nothing behind {referer}")
        reason = data.get("statusMessage", "")
        raise ShortLinkResolutionError(f"Mapy.com refused {referer}: {data['status']} {reason}")
    return data
