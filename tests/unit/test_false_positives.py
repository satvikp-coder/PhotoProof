"""False positive and robustness evaluation (#PP-068).

Measures how often PhotoProof flags *authentic* images as suspicious, and how
detections change under benign processing (recompression, resizing, sharpening,
denoising, social-media-like pipelines), per detector and after fusion.

Uses only synthetic in-house generated images - no external datasets required.
"""

from __future__ import annotations

import io
from typing import Any

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor
from photoproof.core.controller import AnalysisController


def _make_authentic_image(w: int = 128, h: int = 128, *, texture: str = "natural") -> Image.Image:
    """Generate a synthetic authentic (no manipulation) image.

    Args:
        w, h: Dimensions.
        texture: "natural" (smooth noise), "flat" (uniform), "textured" (high freq).
    """
    rng = np.random.default_rng(42)
    if texture == "flat":
        arr = np.full((h, w, 3), 128, dtype=np.uint8)
    elif texture == "textured":
        arr = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
    else:  # natural
        base = rng.integers(0, 256, (h // 4, w // 4, 3)).astype(np.float64)
        base = np.repeat(np.repeat(base, 4, axis=0), 4, axis=1)[:h, :w]
        noise = rng.normal(0, 15, (h, w, 3))
        arr = np.clip(base + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def _encode_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _encode_jpeg(img: Image.Image, quality: int = 90) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _apply_benign_processing(img: Image.Image, kind: str) -> Image.Image:
    """Apply benign processing that should not trigger manipulation flags.

    Args:
        kind: "recompress_jpeg", "resize_down", "resize_up", "sharpen",
              "denoise", "grayscale", "brightness", "social_media".
    """
    if kind == "recompress_jpeg":
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        buf.seek(0)
        return Image.open(buf).convert("RGB")
    if kind == "resize_down":
        return img.resize((img.width // 2, img.height // 2), Image.Resampling.LANCZOS)
    if kind == "resize_up":
        small = img.resize((img.width // 2, img.height // 2), Image.Resampling.LANCZOS)
        return small.resize((img.width, img.height), Image.Resampling.LANCZOS)
    if kind == "sharpen":
        return img.filter(ImageFilter.SHARPEN)
    if kind == "denoise":
        return img.filter(ImageFilter.GaussianBlur(radius=1))
    if kind == "grayscale":
        return ImageOps.grayscale(img).convert("RGB")
    if kind == "brightness":
        arr = np.asarray(img, dtype=np.float64)
        arr = np.clip(arr * 1.1 + 10, 0, 255).astype(np.uint8)
        return Image.fromarray(arr, mode="RGB")
    if kind == "social_media":
        # Simulate social media: resize down, recompress JPEG, resize up
        small = img.resize((img.width // 2, img.height // 2), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        small.save(buf, format="JPEG", quality=80)
        buf.seek(0)
        reopened = Image.open(buf).convert("RGB")
        return reopened.resize((img.width, img.height), Image.Resampling.LANCZOS)
    return img


def _image_to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _run_analysis(app: Any, image_bytes: bytes, media_format: str = "png") -> Any:
    """Run PhotoProof analysis on image bytes and return the result."""
    import hashlib

    sha = hashlib.sha256(image_bytes).hexdigest()
    request = AnalysisRequest(
        target=InputDescriptor(
            role="target",
            sha256=sha,
            size=len(image_bytes),
            media_format=media_format,
        ),
        profile=None,
        use_cache=False,
    )
    controller = AnalysisController(app)
    return controller.analyze(request)


def _is_manipulation_indicated(result: Any) -> bool:
    """Check if the fusion result indicates manipulation."""
    for plugin in result.plugins:
        if "fusion" in plugin.plugin_id and plugin.summary:
            summary = plugin.summary
            if isinstance(summary, dict):
                category = summary.get("category", "")
                if category in ("manipulation_indicated", "differences_found"):
                    return True
    # Also check artifacts
    for artifact in result.outputs.values() if isinstance(result.outputs, dict) else []:
        if isinstance(artifact, dict) and artifact.get("manipulation_indicated") is True:
            return True
    return False


# ------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------


def test_authentic_images_not_flagged(make_app: Any) -> None:
    """Authentic images should not be flagged as manipulation (low false positive rate)."""
    app = make_app()
    try:
        n_total = 0
        n_flagged = 0
        for texture in ("natural", "flat", "textured"):
            for _ in range(3):
                img = _make_authentic_image(texture=texture)
                result = _run_analysis(app, _image_to_png_bytes(img))
                n_total += 1
                if _is_manipulation_indicated(result):
                    n_flagged += 1
        fpr = n_flagged / n_total if n_total > 0 else 0.0
        # With conservative fusion, authentic images should rarely be flagged.
        assert fpr < 0.5, f"false positive rate {fpr:.2f} too high ({n_flagged}/{n_total})"
    finally:
        app.stop()


def test_benign_recompression_does_not_increase_fp(make_app: Any) -> None:
    """JPEG recompression of authentic images should not create false positives."""
    app = make_app()
    try:
        n_total = 0
        n_flagged = 0
        for _quality in (85, 90, 95):
            for _ in range(3):
                img = _make_authentic_image(texture="natural")
                processed = _apply_benign_processing(img, "recompress_jpeg")
                # Re-encode as PNG for pipeline input
                buf = io.BytesIO()
                processed.save(buf, format="PNG")
                result = _run_analysis(app, buf.getvalue())
                n_total += 1
                if _is_manipulation_indicated(result):
                    n_flagged += 1
        fpr = n_flagged / n_total if n_total > 0 else 0.0
        assert fpr < 0.5, f"recompression FP rate {fpr:.2f} too high ({n_flagged}/{n_total})"
    finally:
        app.stop()


def test_benign_resize_does_not_create_fp(make_app: Any) -> None:
    """Resize up/down of authentic images should not create false positives."""
    app = make_app()
    try:
        n_total = 0
        n_flagged = 0
        for kind in ("resize_down", "resize_up"):
            for _ in range(3):
                img = _make_authentic_image(texture="natural")
                processed = _apply_benign_processing(img, kind)
                buf = io.BytesIO()
                processed.save(buf, format="PNG")
                result = _run_analysis(app, buf.getvalue())
                n_total += 1
                if _is_manipulation_indicated(result):
                    n_flagged += 1
        fpr = n_flagged / n_total if n_total > 0 else 0.0
        assert fpr < 0.5, f"resize FP rate {fpr:.2f} too high ({n_flagged}/{n_total})"
    finally:
        app.stop()


def test_benign_denoise_sharpen_does_not_create_fp(make_app: Any) -> None:
    """Denoise and sharpen of authentic images should not create false positives."""
    app = make_app()
    try:
        n_total = 0
        n_flagged = 0
        for kind in ("denoise", "sharpen", "brightness", "grayscale", "social_media"):
            for _ in range(2):
                img = _make_authentic_image(texture="natural")
                processed = _apply_benign_processing(img, kind)
                buf = io.BytesIO()
                processed.save(buf, format="PNG")
                result = _run_analysis(app, buf.getvalue())
                n_total += 1
                if _is_manipulation_indicated(result):
                    n_flagged += 1
        fpr = n_flagged / n_total if n_total > 0 else 0.0
        assert fpr < 0.5, f"benign processing FP rate {fpr:.2f} too high ({n_flagged}/{n_total})"
    finally:
        app.stop()


def test_false_positive_rate_reported(make_app: Any) -> None:
    """The evaluation produces a reportable false positive rate."""
    app = make_app()
    try:
        n_total = 10
        n_flagged = 0
        for _i in range(n_total):
            img = _make_authentic_image(texture="natural")
            result = _run_analysis(app, _image_to_png_bytes(img))
            if _is_manipulation_indicated(result):
                n_flagged += 1
        fpr = n_flagged / n_total
        # Just verify we can compute and report the metric
        assert 0.0 <= fpr <= 1.0
        print(f"False positive rate: {fpr:.2%} ({n_flagged}/{n_total})")
    finally:
        app.stop()


__all__ = []
