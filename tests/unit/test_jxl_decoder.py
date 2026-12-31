"""Tests for the JPEG XL decoder adapter.

No JPEG XL binding is installed in this environment, so the decoder is
unavailable and must be reported gracefully.
"""

from __future__ import annotations

from importlib.util import find_spec

import pytest

from photoproof.contracts.exceptions import InputRejectedError
from photoproof.imaging.adapters.jxl import _JXL_AVAILABLE, JxlDecoder
from photoproof.imaging.decoder import DecodeLimits


def test_jxl_decoder_unavailable_without_binding() -> None:
    """When no JPEG XL binding is installed, the decoder reports unavailable."""
    decoder = JxlDecoder()
    assert decoder.formats == frozenset({"jxl"})
    assert decoder.library_versions() == {}


def test_jxl_probe_returns_none_for_non_jxl() -> None:
    """Probe returns None for non-JXL data."""
    decoder = JxlDecoder()
    assert decoder.probe(b"\xff\xd8\xff\xe0") is None  # JPEG
    assert decoder.probe(b"\x89PNG\r\n\x1a\n") is None  # PNG
    assert decoder.probe(b"not an image") is None


def test_jxl_decode_raises_when_unavailable() -> None:
    """Decode raises InputRejectedError when no JPEG XL binding is installed."""
    decoder = JxlDecoder()
    limits = DecodeLimits(max_input_bytes=1024, max_pixels=1000000)
    with pytest.raises(InputRejectedError, match="jpeg xl decoder unavailable"):
        decoder.decode(
            b"\x00\x00\x00\x0cJXL \x0d\x0a\x87\x0a", source_sha256="a" * 64, limits=limits
        )


def test_jxl_decode_rejects_oversized_input() -> None:
    """Decode rejects input exceeding max_input_bytes."""
    decoder = JxlDecoder()
    limits = DecodeLimits(max_input_bytes=10, max_pixels=1000000)
    with pytest.raises(InputRejectedError, match="exceeds 10 bytes"):
        decoder.decode(b"\x00" * 100, source_sha256="a" * 64, limits=limits)


def test_jxl_decode_rejects_non_jxl() -> None:
    """Decode rejects data that is not JPEG XL."""
    decoder = JxlDecoder()
    limits = DecodeLimits(max_input_bytes=1024, max_pixels=1000000)
    with pytest.raises(InputRejectedError, match="not a JPEG XL file"):
        decoder.decode(b"\xff\xd8\xff\xe0", source_sha256="a" * 64, limits=limits)


def test_jxl_available_flag_matches_installation() -> None:
    """_JXL_AVAILABLE matches whether a JPEG XL binding can be imported."""
    expected = find_spec("pillow_jxl") is not None or find_spec("jxl") is not None
    assert _JXL_AVAILABLE is expected


def test_jxl_missing_from_registry_when_unavailable() -> None:
    """The decoder registry can be constructed without a JPEG XL binding."""
    from photoproof.imaging.registry import default_decoders

    registry = default_decoders()
    available = registry.available()
    if not _JXL_AVAILABLE:
        assert "jxl" not in available
