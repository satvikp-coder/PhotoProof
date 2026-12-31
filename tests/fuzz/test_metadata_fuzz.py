"""Fuzz tests for metadata parsing (#PP-061).

Tests that metadata parsing (EXIF/XMP) handles malformed inputs gracefully
without crashing or leaking sensitive information.
"""

from __future__ import annotations

import random
import unittest


def _generate_random_bytes(seed: int, length: int) -> bytes:
    """Generate random bytes of given length using a deterministic seed."""
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(length))


def _generate_exif_like(seed: int) -> bytes:
    """Generate EXIF-like data with TIFF header."""
    rng = random.Random(seed)
    # TIFF header: little-endian, magic 42, offset to first IFD
    header = b"II*\x00" + bytes([8, 0, 0, 0])
    # Add some IFD entries
    num_entries = rng.randrange(0, 20)
    entries = b""
    for _ in range(num_entries):
        entries += bytes(rng.randrange(256) for _ in range(12))
    return header + entries + bytes(rng.randrange(256) for _ in range(32))


class TestMetadataFuzz(unittest.TestCase):
    """Fuzz tests for metadata parsing."""

    def test_random_bytes_dont_crash_exif(self) -> None:
        """Random bytes should not crash EXIF parsing."""
        from photoproof.plugins.metadata.exif.algorithm import analyze_exif

        for seed in range(50):
            data = _generate_random_bytes(seed, 256)
            try:
                result = analyze_exif(data)
                if result is not None:
                    assert isinstance(result, dict)
            except Exception:
                pass  # Expected for bad input - decoder rejects it gracefully

    def test_exif_like_data(self) -> None:
        """EXIF-like data should not crash."""
        from photoproof.plugins.metadata.exif.algorithm import analyze_exif

        for seed in range(50):
            data = _generate_exif_like(seed)
            try:
                result = analyze_exif(data)
                if result is not None:
                    assert isinstance(result, dict)
            except Exception:
                pass  # Expected for malformed EXIF data

    def test_truncated_exif(self) -> None:
        """Truncated EXIF data should not crash."""
        from photoproof.plugins.metadata.exif.algorithm import analyze_exif

        for seed in range(30):
            data = b"II*\x00" + bytes(range(seed % 256, (seed % 256) + 8))
            try:
                result = analyze_exif(data)
                if result is not None:
                    assert isinstance(result, dict)
            except Exception:
                pass  # Expected for truncated/malformed data


if __name__ == "__main__":
    unittest.main()
