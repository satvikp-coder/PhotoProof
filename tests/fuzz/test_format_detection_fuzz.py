"""Fuzz tests for format detection (#PP-061).

These tests use property-based fuzzing to find edge cases in format detection,
decoder boundary, and metadata parsing. They run deterministically with a fixed
seed for reproducibility.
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


def _generate_sig_and_garbage(sig: bytes, seed: int, extra_len: int = 32) -> bytes:
    """Generate bytes starting with a known signature followed by garbage."""
    rng = random.Random(seed + 2)
    garbage = bytes(rng.randrange(256) for _ in range(extra_len))
    return sig + garbage


class TestFormatDetectionFuzz(unittest.TestCase):
    """Fuzz tests for format detection boundary."""

    def test_random_bytes_dont_crash(self) -> None:
        """Random bytes of various sizes should not crash detect_format."""
        from photoproof.imaging.formats import detect_format

        for seed in range(100):
            for length in [0, 1, 2, 3, 4, 8, 16, 32, 64, 128, 256, 512, 1024]:
                data = _generate_random_bytes(seed, length)
                try:
                    result = detect_format(data)
                    # Should return None or a valid format string
                    assert result is None or result in {
                        "jpeg",
                        "png",
                        "webp",
                        "heif",
                        "avif",
                        "jxl",
                        "tiff",
                    }
                except Exception as e:
                    self.fail(
                        f"detect_format raised {type(e).__name__} for seed={seed}, len={length}: {e}"
                    )

    def test_known_signatures_with_garbage(self) -> None:
        """Known format signatures followed by garbage should not crash."""
        from photoproof.imaging.formats import detect_format

        signatures = {
            b"\xff\xd8\xff": "jpeg",
            b"\x89PNG\r\n\x1a\n": "png",
            b"RIFF": "webp",
            b"\x00\x00\x00\x0cJXL ": "jxl",
            b"II*\x00": "tiff",
            b"MM\x00*": "tiff",
        }

        for seed in range(50):
            for sig, expected_fmt in signatures.items():
                data = _generate_sig_and_garbage(sig, seed, 64)
                try:
                    result = detect_format(data)
                    if result is not None:
                        assert result in {"jpeg", "png", "webp", "heif", "avif", "jxl", "tiff"}
                except Exception as e:
                    self.fail(
                        f"detect_format raised {type(e).__name__} for sig={sig!r}, seed={seed}: {e}"
                    )

    def test_truncated_bytes(self) -> None:
        """Truncated files should not crash detection."""
        from photoproof.imaging.formats import detect_format

        for seed in range(50):
            for max_len in range(0, 64):
                data = _generate_truncated_bytes(seed, max_len)
                try:
                    result = detect_format(data)
                    assert result is None or result in {
                        "jpeg",
                        "png",
                        "webp",
                        "heif",
                        "avif",
                        "jxl",
                        "tiff",
                    }
                except Exception as e:
                    self.fail(
                        f"detect_format raised {type(e).__name__} for seed={seed}, len={max_len}: {e}"
                    )


if __name__ == "__main__":
    unittest.main()
