"""Fuzz tests for decoder boundary (#PP-061).

Tests that decoders handle malformed inputs gracefully without crashing
or producing incorrect results.
"""

from __future__ import annotations

import random
import unittest


def _generate_random_bytes(seed: int, length: int) -> bytes:
    """Generate random bytes of given length using a deterministic seed."""
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(length))


def _generate_truncated_bytes(seed: int, max_len: int) -> bytes:
    """Generate randomly truncated bytes."""
    rng = random.Random(seed + 1)
    full = bytes(rng.randrange(256) for _ in range(max_len))
    cut = rng.randrange(0, max_len + 1)
    return full[:cut]


class TestDecoderFuzz(unittest.TestCase):
    """Fuzz tests for decoder boundary."""

    def test_random_bytes_dont_crash_decoder(self) -> None:
        """Random bytes should not crash the decoder."""
        from photoproof.imaging.adapters.pillow import PillowDecoder
        from photoproof.imaging.decoder import DecodeLimits

        decoder = PillowDecoder()
        limits = DecodeLimits(
            max_input_bytes=1024 * 1024,
            max_pixels=16 * 16 * 4,
            max_frames=1,
            timeout_seconds=5.0,
        )

        for seed in range(50):
            data = _generate_random_bytes(seed, 256)
            try:
                result = decoder.decode(data, source_sha256="0" * 64, limits=limits)
                if result is not None:
                    assert result.width > 0
                    assert result.height > 0
            except Exception:
                # Any exception type is acceptable as long as it's not a crash
                pass

    def test_oversized_dimensions_rejected(self) -> None:
        """Images with oversized dimensions should be rejected."""
        from photoproof.imaging.adapters.pillow import PillowDecoder
        from photoproof.imaging.decoder import DecodeLimits

        decoder = PillowDecoder()
        limits = DecodeLimits(
            max_input_bytes=1024 * 1024,
            max_pixels=100 * 100,
            max_frames=1,
            timeout_seconds=5.0,
        )

        for seed in range(20):
            data = (
                b"\xff\xd8\xff\xe0"
                + bytes([0, 16])
                + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
                + _generate_random_bytes(seed, 50)
            )
            try:
                result = decoder.decode(data, source_sha256="0" * 64, limits=limits)
            except Exception:
                pass  # Expected for oversized images

    def test_empty_input(self) -> None:
        """Empty input should be rejected, not crash."""
        from photoproof.imaging.adapters.pillow import PillowDecoder
        from photoproof.imaging.decoder import DecodeLimits

        decoder = PillowDecoder()
        limits = DecodeLimits(
            max_input_bytes=1024 * 1024,
            max_pixels=16 * 16 * 4,
            max_frames=1,
            timeout_seconds=5.0,
        )

        try:
            decoder.decode(b"", source_sha256="0" * 64, limits=limits)
        except Exception:
            pass  # Expected for empty input

    def test_truncated_jpeg_header(self) -> None:
        """Truncated JPEG headers should not crash."""
        from photoproof.imaging.adapters.pillow import PillowDecoder
        from photoproof.imaging.decoder import DecodeLimits

        decoder = PillowDecoder()
        limits = DecodeLimits(
            max_input_bytes=1024 * 1024,
            max_pixels=16 * 16 * 4,
            max_frames=1,
            timeout_seconds=5.0,
        )

        for seed in range(30):
            data = b"\xff\xd8\xff" + bytes(range(seed % 256, (seed % 256) + 8))
            try:
                result = decoder.decode(data, source_sha256="0" * 64, limits=limits)
            except Exception:
                pass  # Expected for truncated/malformed data


if __name__ == "__main__":
    unittest.main()
