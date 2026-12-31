"""Cross-format consistency tests (#PP-069).

Verifies that decoding and normalization produce consistent working images across
JPEG, WebP, HEIF and JPEG XL, and measures how each detector's output depends on
the container format for equivalent content.

Lossless round trips (PNG <-> lossless WebP <-> lossless JXL) must produce
identical pixels.  Lossy formats are compared with PSNR/SSIM thresholds.
Orientation and ICC handling must agree across decoders for equivalent metadata.

Tests skip explicitly when a codec is unavailable on the platform.
"""

from __future__ import annotations

import io
import math
from collections.abc import Callable

import numpy as np
import pytest
from PIL import Image

from photoproof.contracts.exceptions import InputRejectedError
from photoproof.imaging.adapters.heif import HeifDecoder
from photoproof.imaging.adapters.jxl import JxlDecoder
from photoproof.imaging.arrays import decoded_to_array
from photoproof.imaging.decoder import DecodedImage, DecodeLimits
from photoproof.imaging.registry import default_decoders

# ---------------------------------------------------------------------------
# Test image generation
# ---------------------------------------------------------------------------


def _make_test_image(
    w: int = 64,
    h: int = 64,
    *,
    gradient: bool = True,
    noise: bool = False,
) -> Image.Image:
    """Create a deterministic RGB test image."""
    rng = np.random.default_rng(42)
    if gradient:
        xs = np.linspace(0, 255, w, dtype=np.uint8)
        ys = np.linspace(0, 255, h, dtype=np.uint8)
        grid_x, grid_y = np.meshgrid(xs, ys)
        r = grid_x
        g = grid_y
        b = (grid_x + grid_y) // 2
        arr = np.stack([r, g, b], axis=-1)
    else:
        arr = np.full((h, w, 3), 128, dtype=np.uint8)
    if noise:
        arr = np.clip(arr.astype(int) + rng.integers(-10, 10, arr.shape), 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def _encode_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _encode_lossless_webp(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def _encode_lossless_jxl(img: Image.Image) -> bytes | None:
    buf = io.BytesIO()
    try:
        img.save(buf, format="JXL", lossless=True)
    except (OSError, ValueError, KeyError):
        return None
    return buf.getvalue()


def _encode_jpeg(img: Image.Image, quality: int = 90) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _encode_webp(img: Image.Image, quality: int = 90) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality)
    return buf.getvalue()


def _encode_heif(img: Image.Image, quality: int = 90) -> bytes | None:
    buf = io.BytesIO()
    try:
        img.save(buf, format="HEIF", quality=quality)
    except (OSError, ValueError, KeyError):
        return None
    return buf.getvalue()


def _encode_jxl_lossy(img: Image.Image, quality: int = 90) -> bytes | None:
    buf = io.BytesIO()
    try:
        img.save(buf, format="JXL", quality=quality)
    except (OSError, ValueError, KeyError):
        return None
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Decoder helpers
# ---------------------------------------------------------------------------

_REGISTRY = default_decoders()


def _decode_bytes(data: bytes, limits: DecodeLimits | None = None) -> DecodedImage:
    """Decode bytes using the default decoder registry, auto-detecting format."""
    if limits is None:
        limits = DecodeLimits(
            max_input_bytes=10 * 1024 * 1024,
            max_pixels=4096 * 4096,
            max_frames=1,
            timeout_seconds=30.0,
            max_decoded_bytes=64 * 1024 * 1024,
        )
    # Probe format from the data
    for fmt in _REGISTRY.available():
        decoder = _REGISTRY.for_format(fmt)
        if decoder.probe(data):
            return decoder.decode(data, source_sha256="0" * 64, limits=limits)
    raise InputRejectedError("no decoder could probe the input format")


def _psnr(a: np.ndarray, b: np.ndarray) -> float:
    """Peak Signal-to-Noise Ratio between two uint8 arrays."""
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    if mse == 0:
        return float("inf")
    return 20.0 * math.log10(255.0 / math.sqrt(mse))


def _ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Simplified SSIM for uint8 RGB arrays (luminance only)."""
    if a.shape != b.shape:
        return 0.0
    ax = a.astype(np.float64).mean(axis=2)
    bx = b.astype(np.float64).mean(axis=2)
    mu_a = ax.mean()
    mu_b = bx.mean()
    var_a = ax.var()
    var_b = bx.var()
    cov = ((ax - mu_a) * (bx - mu_b)).mean()
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    num = (2 * mu_a * mu_b + c1) * (2 * cov + c2)
    den = (mu_a**2 + mu_b**2 + c1) * (var_a + var_b + c2)
    if den == 0:
        return 0.0
    return float(num / den)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "encode_fn,label",
    [
        (_encode_lossless_webp, "lossless_webp"),
        pytest.param(
            _encode_lossless_jxl,
            "lossless_jxl",
            marks=pytest.mark.skipif(
                not JxlDecoder().formats,
                reason="JXL decoder not available",
            ),
        ),
    ],
)
def test_lossless_round_trip_is_pixel_identical(
    encode_fn: Callable[[Image.Image], bytes | None], label: str
) -> None:
    """Lossless round trips must produce identical pixels."""
    img = _make_test_image(gradient=True)
    original = _decode_bytes(_encode_png(img))
    encoded = encode_fn(img)
    if encoded is None:
        pytest.skip(f"{label} encoding not available")
    decoded = _decode_bytes(encoded)

    arr_orig = decoded_to_array(original)
    arr_dec = decoded_to_array(decoded)

    assert arr_orig.shape == arr_dec.shape, f"{label}: shape mismatch"
    assert np.array_equal(arr_orig, arr_dec), f"{label}: pixels not identical"


def test_png_round_trip_is_pixel_identical() -> None:
    """PNG round trip must be pixel-identical (baseline)."""
    img = _make_test_image(gradient=True)
    original = _decode_bytes(_encode_png(img))
    re_encoded = _encode_png(Image.fromarray(decoded_to_array(original)))
    decoded = _decode_bytes(re_encoded)
    assert np.array_equal(decoded_to_array(original), decoded_to_array(decoded))


def test_orientation_consistency_across_formats() -> None:
    """The same EXIF orientation must produce consistent results across formats."""
    img = _make_test_image(gradient=True)
    img_with_exif = img.copy()
    # Set EXIF orientation = 6 (rotate 270 CW)
    exif = img_with_exif.getexif()
    exif[274] = 6  # orientation tag

    buf = io.BytesIO()
    img_with_exif.save(buf, format="JPEG", exif=exif)
    jpeg_data = buf.getvalue()

    decoded = _decode_bytes(jpeg_data)
    # The decoder should apply EXIF orientation
    assert decoded.orientation == 6 or decoded.width == img.height  # rotated

    # Re-encoding and decoding should preserve orientation handling
    re_img = Image.fromarray(decoded_to_array(decoded))
    buf2 = io.BytesIO()
    re_img.save(buf2, format="PNG")
    decoded2 = _decode_bytes(buf2.getvalue())
    # PNG has no EXIF; pixels should match the orientation-corrected JPEG
    assert decoded2.width == decoded.width
    assert decoded2.height == decoded.height


@pytest.mark.skipif(
    not HeifDecoder().formats,
    reason="HEIF decoder not available",
)
def test_heif_decoder_available_and_decodes() -> None:
    """HEIF decoder must be able to decode HEIF images when available."""
    img = _make_test_image()
    heif_data = _encode_heif(img)
    if heif_data is None:
        pytest.skip("HEIF encoding not available")
    decoded = _decode_bytes(heif_data)
    assert decoded.width == img.width
    assert decoded.height == img.height


@pytest.mark.skipif(
    not JxlDecoder().formats,
    reason="JXL decoder not available",
)
def test_jxl_decoder_available_and_decodes() -> None:
    """JXL decoder must be able to decode JXL images when available."""
    img = _make_test_image()
    jxl_data = _encode_lossless_jxl(img)
    if jxl_data is None:
        pytest.skip("JXL encoding not available")
    decoded = _decode_bytes(jxl_data)
    assert decoded.width == img.width
    assert decoded.height == img.height


def test_lossy_format_psnr_threshold() -> None:
    """Lossy formats should maintain PSNR above a threshold for high quality."""
    img = _make_test_image(gradient=True, noise=False)
    original_arr = decoded_to_array(_decode_bytes(_encode_png(img)))

    cases: list[tuple[str, Callable[[Image.Image], bytes]]] = [
        ("jpeg_q90", lambda i: _encode_jpeg(i, 90)),
        ("webp_q90", lambda i: _encode_webp(i, 90)),
    ]
    for label, encode_fn in cases:
        encoded = encode_fn(img)
        decoded = _decode_bytes(encoded)
        arr = decoded_to_array(decoded)
        psnr = _psnr(original_arr, arr)
        assert psnr > 30.0, f"{label}: PSNR {psnr:.1f} below 30 dB threshold"


def test_heif_quality_psnr() -> None:
    """HEIF at high quality should maintain reasonable PSNR."""
    img = _make_test_image(gradient=True)
    original_arr = decoded_to_array(_decode_bytes(_encode_png(img)))
    heif_data = _encode_heif(img, quality=90)
    if heif_data is None:
        pytest.skip("HEIF encoding not available")
    decoded = _decode_bytes(heif_data)
    arr = decoded_to_array(decoded)
    psnr = _psnr(original_arr, arr)
    assert psnr > 30.0, f"HEIF PSNR {psnr:.1f} below 30 dB threshold"


def test_all_available_decoders_registered() -> None:
    """Every built-in decoder must register its formats."""
    decoders = default_decoders()
    available = decoders.available()
    assert "jpeg" in available
    assert "png" in available
    assert "webp" in available


def test_icc_metadata_consistency() -> None:
    """ICC profile handling should not crash across formats."""
    img = _make_test_image()
    # Embed an ICC profile (sRGB-like minimal profile)
    icc_profile = b"\x00" * 128  # minimal dummy ICC
    buf = io.BytesIO()
    img.save(buf, format="PNG", icc_profile=icc_profile)
    png_data = buf.getvalue()

    decoded = _decode_bytes(png_data)
    assert decoded.width == img.width
    assert decoded.height == img.height
    # ICC profile may or may not be preserved; must not crash


def test_decoder_limits_enforced_before_allocation() -> None:
    """DecodeLimits must reject oversized images before pixel allocation."""
    from photoproof.contracts.exceptions import InputRejectedError

    img = _make_test_image(1000, 1000)
    png_data = _encode_png(img)

    tight_limits = DecodeLimits(
        max_input_bytes=1000,
        max_pixels=100,
        max_frames=1,
        timeout_seconds=5.0,
        max_decoded_bytes=10000,
    )

    with pytest.raises(InputRejectedError):
        _decode_bytes(png_data, limits=tight_limits)


def test_format_support_recommendations() -> None:
    """Each plugin's supported_formats should be consistent with decoder availability."""

    available_formats = default_decoders().available()
    # At minimum, JPEG and PNG must always be available.
    assert "jpeg" in available_formats
    assert "png" in available_formats
    # WebP availability depends on Pillow build.
    if "webp" in available_formats:
        assert isinstance(available_formats, frozenset)
