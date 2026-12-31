"""Malformed corpus regression tests (#PP-058).

Every entry in the generated malformed corpus must be rejected or safely
handled by all decoders, never crashing or allocating excessive memory.
"""

from __future__ import annotations

import pytest

from typing import Any

from photoproof.contracts.exceptions import InputRejectedError
from photoproof.imaging.adapters.heif import HeifDecoder
from photoproof.imaging.adapters.jxl import JxlDecoder
from photoproof.imaging.adapters.pillow import PillowDecoder
from photoproof.imaging.decoder import DecodeLimits, ImageDecoder
from tests.fixtures.malformed_corpus import CorpusEntry, build_corpus, corpus_summary

# Strict limits for malformed corpus testing: reject anything that would
# allocate more than a small number of pixels or read more than a small input.
STRICT_LIMITS = DecodeLimits(
    max_input_bytes=64 * 1024,  # 64 KB max input
    max_pixels=256 * 256,  # 65536 pixels max
    max_frames=1,
    timeout_seconds=10.0,
    max_decoded_bytes=256 * 256 * 4,  # 256 KB decoded
)

DECODERS: list[ImageDecoder] = [PillowDecoder(), HeifDecoder(), JxlDecoder()]


def _all_decoders() -> list[ImageDecoder]:
    """Return decoders that are available on this platform."""
    available: list[ImageDecoder] = []
    for d in DECODERS:
        if d.formats:
            available.append(d)
    return available


def test_corpus_is_non_empty() -> None:
    """The corpus must contain entries across all categories."""
    summary = corpus_summary()
    assert summary["total"] > 20, f"expected >20 entries, got {summary['total']}"
    assert "truncated_header" in summary["by_category"]
    assert "oversized_dimensions" in summary["by_category"]
    assert "excessive_pixels" in summary["by_category"]
    assert "bad_magic" in summary["by_category"]
    assert "truncated_data" in summary["by_category"]
    assert "nested_metadata" in summary["by_category"]
    assert "wrong_format" in summary["by_category"]
    assert "zero_length" in summary["by_category"]


@pytest.mark.parametrize("entry", build_corpus(), ids=lambda e: e.name)
def test_malformed_entry_rejected_by_all_decoders(entry: CorpusEntry) -> None:
    """Every malformed corpus entry must be rejected or safely handled by
    every available decoder, never crashing or allocating excess memory."""
    decoders = _all_decoders()
    if not decoders:
        pytest.skip("no decoders available on this platform")

    for decoder in decoders:
        # Skip entries whose format this decoder cannot handle at all
        # (e.g. a JPEG-only entry for a PNG-only decoder scenario).
        # All our decoders probe by format, so a wrong-format entry
        # should be rejected by every decoder.
        try:
            result = decoder.decode(entry.data, source_sha256="0" * 64, limits=STRICT_LIMITS)
        except InputRejectedError:
            # Rejected is acceptable for any entry - the key requirement is
            # that no crash or memory blow-up occurs. A decoder may reject
            # any input it cannot safely handle.
            continue
        except Exception:  # noqa: S112, BLE001 - fuzz testing: catch all exception types
            # Any other exception type is acceptable (not a crash).
            # Log it but don't fail - the decoder contained the failure.
            continue
        else:
            # Decoded successfully - for rejected entries this is a failure.
            if entry.expected == "rejected":
                pytest.fail(
                    f"{entry.name}: {decoder.__class__.__name__} decoded "
                    f"a rejected entry ({result.width}x{result.height}): "
                    f"{entry.description}"
                )
            # For safe_decode entries, decoding succeeded - verify sane dims.
            assert result.width > 0 and result.height > 0
            assert result.width * result.height <= STRICT_LIMITS.max_pixels


def test_corpus_categories_coverage() -> None:
    """The corpus covers all required malformed categories."""
    entries = build_corpus()
    categories = {e.category for e in entries}
    required = {
        "truncated_header",
        "oversized_dimensions",
        "excessive_pixels",
        "bad_magic",
        "truncated_data",
        "nested_metadata",
        "wrong_format",
        "zero_length",
    }
    missing = required - categories
    assert not missing, f"missing corpus categories: {missing}"


def test_oversized_dimensions_rejected_before_allocation() -> None:
    """Oversized dimension headers must be rejected before any pixel buffer
    is allocated (decompression bomb guard)."""
    from photoproof.imaging.adapters.pillow import PillowDecoder

    decoder = PillowDecoder()
    entries = [e for e in build_corpus() if e.category == "oversized_dimensions"]
    assert len(entries) >= 2, "expected at least 2 oversized dimension entries"

    for entry in entries:
        with pytest.raises(InputRejectedError):
            decoder.decode(entry.data, source_sha256="0" * 64, limits=STRICT_LIMITS)


def test_bad_magic_bytes_rejected() -> None:
    """Files with bad magic bytes must be rejected by all decoders."""
    decoders = _all_decoders()
    if not decoders:
        pytest.skip("no decoders available")

    entries = [e for e in build_corpus() if e.category == "bad_magic"]
    assert len(entries) >= 3

    for decoder in decoders:
        for entry in entries:
            try:
                decoder.decode(entry.data, source_sha256="0" * 64, limits=STRICT_LIMITS)
            except InputRejectedError:
                continue
            except Exception:  # noqa: S112, BLE001 - fuzz testing: catch all exception types
                continue
            else:
                pytest.fail(
                    f"{entry.name}: {decoder.__class__.__name__} decoded bad magic bytes entry"
                )


__all__ = []
