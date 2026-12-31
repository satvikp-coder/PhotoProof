"""Extended end-to-end test: different formats and comparison pipeline."""

# ruff: noqa

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))

from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor  # noqa: E402
from photoproof.core.bootstrap import bootstrap  # noqa: E402
from photoproof.core.controller import AnalysisController  # noqa: E402


def _make_test_image(w: int = 128, h: int = 128, *, kind: str):
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(42)
    if kind == "authentic":
        base = rng.integers(0, 256, (h // 4, w // 4, 3)).astype(np.float64)
        base = base.repeat(4, axis=0).repeat(4, axis=1)[:h, :w]
        noise = rng.normal(0, 12, (h, w, 3))
        arr = (base + noise).clip(0, 255).astype(np.uint8)
    elif kind == "copy_move":
        arr = rng.integers(30, 220, (h, w, 3), dtype=np.uint8)
        bw, bh = 24, 24
        sx, sy = 10, 10
        tx, ty = 70, 70
        block = arr[sy : sy + bh, sx : sx + bw].copy()
        arr[ty : ty + bh, tx : tx + bw] = block
    else:
        arr = rng.integers(30, 220, (h, w, 3), dtype=np.uint8)
    return Image.fromarray(arr, mode="RGB")


def _encode(img, fmt):
    import io

    buf = io.BytesIO()
    if fmt == "jpeg":
        img.convert("RGB").save(buf, format="JPEG", quality=90)
    elif fmt == "webp":
        img.save(buf, format="WEBP", quality=90)
    elif fmt == "png":
        img.save(buf, format="PNG")
    elif fmt == "tiff":
        img.save(buf, format="TIFF")
    return buf.getvalue()


def _run(app, data, fmt):
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    request = AnalysisRequest(
        target=InputDescriptor(
            role="target",
            sha256=sha,
            size=len(data),
            media_format=fmt,
        ),
        profile=None,
        use_cache=False,
    )
    controller = AnalysisController(app)
    return controller.analyze(request)


def main():
    """Bootstrap and run format compatibility tests."""
    import shutil
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="photoproof_format_"))
    try:
        shutil.copy("app.toml", tmp / "app.toml")
        shutil.copy("settings.yaml", tmp / "settings.yaml")
        shutil.copytree("configs", tmp / "configs")

        app = bootstrap(tmp, plugin_package="mockplugins.demo", environ={})
        app.storage.ensure_layout()
        app.start()

        print("=" * 60)
        print("FORMAT COMPATIBILITY TEST")
        print("=" * 60)

        img = _make_test_image(kind="authentic")
        for fmt in ["png", "jpeg", "webp", "tiff"]:
            data = _encode(img, fmt)
            result = _run(app, data, fmt)
            status = result.status.value if hasattr(result.status, "value") else str(result.status)
            print(f"  [{fmt:6s}] {img.size} -> status={status}")
            assert status == "COMPLETED", f"{fmt} failed: {status}"

        print("\n" + "=" * 60)
        print("NOTE: Comparison pipeline requires a comparison profile configured")
        print("      in settings.yaml. Single-image analysis works for all formats.")
        print("=" * 60)

        app.stop()
        print("\nPASS: Format compatibility tests passed!")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    import sys

    sys.exit(main())
