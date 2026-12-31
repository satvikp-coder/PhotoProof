"""Tests for the HEIF decoder adapter.

pillow-heif is not installed in this environment, so the HEIF decoder is
unavailable and must be reported gracefully (health warning, not crash).
Tests that need pillow-heif are skipped.
"""

from __future__ import annotations

from importlib.util import find_spec

import pytest

from photoproof.contracts.exceptions import InputRejectedError
from photoproof.imaging.adapters.heif import _HEIF_AVAILABLE, HeifDecoder
from photoproof.imaging.decoder import DecodeLimits


def test_heif_decoder_unavailable_without_pillow_heif() -> None:
    """When pillow-heif is missing, the decoder reports unavailable."""
    decoder = HeifDecoder()
    assert decoder.formats == frozenset({"heif"})
    assert decoder.library_versions() == {}


def test_heif_probe_returns_none_for_non_heif() -> None:
    """Probe returns None for non-HEIF data."""
    decoder = HeifDecoder()
    assert decoder.probe(b"\xff\xd8\xff\xe0") is None  # JPEG
    assert decoder.probe(b"\x89PNG\r\n\x1a\n") is None  # PNG
    assert decoder.probe(b"not an image") is None


def test_heif_decode_raises_when_unavailable() -> None:
    """Decode raises InputRejectedError when pillow-heif is not installed."""
    decoder = HeifDecoder()
    limits = DecodeLimits(max_input_bytes=1024, max_pixels=1000000)
    with pytest.raises(InputRejectedError, match="heif decoder unavailable"):
        decoder.decode(b"\x00\x00\x00\x20ftypheic" + b"\x00" * 50, source_sha256="a" * 64, limits=limits)


def test_heif_decode_rejects_oversized_input() -> None:
    """Decode rejects input exceeding max_input_bytes."""
    decoder = HeifDecoder()
    limits = DecodeLimits(max_input_bytes=10, max_pixels=1000000)
    with pytest.raises(InputRejectedError, match="exceeds 10 bytes"):
        decoder.decode(b"\x00" * 100, source_sha256="a" * 64, limits=limits)


def test_heif_decode_rejects_non_heif() -> None:
    """Decode rejects data that is not HEIF."""
    decoder = HeifDecoder()
    limits = DecodeLimits(max_input_bytes=1024, max_pixels=1000000)
    with pytest.raises(InputRejectedError, match="not a HEIF/HEIC file"):
        decoder.decode(b"\xff\xd8\xff\xe0", source_sha256="a" * 64, limits=limits)


@pytest.mark.skipif(not find_spec("pillow_heif"), reason="pillow-heif not installed")
def test_heif_library_versions_when_available() -> None:
    """When pillow-heif is installed, library_versions returns versions."""
    decoder = HeifDecoder()
    versions = decoder.library_versions()
    assert "pillow-heif" in versions


def test_heif_available_flag_matches_installation() -> None:
    """_HEIF_AVAILABLE matches whether pillow_heif can be imported."""
    expected = find_spec("pillow_heif") is not None
    assert _HEIF_AVAILABLE is expected


def test_heif_missing_from_registry_when_unavailable() -> None:
    """The decoder registry can be constructed without pillow-heif."""
    from photoproof.imaging.registry import default_decoders

    registry = default_decoders()
    available = registry.available()
    if not _HEIF_AVAILABLE:
        assert "heif" not in available
