"""The FastRPC codec against pyfrpc, an independent implementation of the protocol."""

from datetime import UTC, datetime
from typing import Any

import pyfrpc  # type: ignore[import-untyped]
import pytest

from mapy_gpx_exporter._frpc import decode_answer, encode_call
from mapy_gpx_exporter.exceptions import ShortLinkResolutionError


@pytest.mark.parametrize("number", [0, 1, 255, 256, 2139764, 2**32, 2**63])
def test_encode_call(number: int) -> None:
    args = ("base", number, {"lang": ["en"], "count": 100}, "ž" * 300)
    expected = pyfrpc.encode(pyfrpc.FrpcCall("detail", args), version=0x0201)
    assert encode_call("detail", *args) == bytes(expected)


def test_decode_answer() -> None:
    data: Any = [
        {"title": "Vůznice", "alt": 341.5, "none": None, "yes": True, "no": False},
        [0, -1, 300, -(2**40)],
        "x" * 70_000,
        b"\xff\x00",
        [],
        {},
    ]
    assert decode_answer(_answer(data)) == data
    # Dates are skipped: what follows them has to be read right.
    assert decode_answer(_answer([datetime(2026, 1, 2, tzinfo=UTC), 7])) == [None, 7]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "it starts with b''"),
        (b"<html>", "it starts with b'<html>'"),
        (b"\xca\x11\x02\x01", "ends too early"),
        (b"\xca\x11\x02\x01\x70\x20\x09abc", "ends too early"),
        (b"\xca\x11\x02\x01\x70\xf8", "unknown type"),
        (b"\xca\x11\x02\x01\x70" + b"\x58\x01" * 50_000, "recursion"),
        (bytes(pyfrpc.encode(pyfrpc.FrpcFault(404, "no such document"), 0x0201)), "404: no such"),
        (bytes(pyfrpc.encode(pyfrpc.FrpcCall("detail", []), 0x0201)), "not an answer"),
    ],
)
def test_a_bad_answer_is_the_domain_error(content: bytes, message: str) -> None:
    with pytest.raises(ShortLinkResolutionError, match=message):
        decode_answer(content)


def _answer(data: Any) -> bytes:
    return bytes(pyfrpc.encode(pyfrpc.FrpcResponse(data), version=0x0201))
