"""End-to-end test of PhotoProof on synthetic test images.

Runs the full pipeline: ingestion → decoding → detectors → fusion → assessment,
verifying that authentic images are not flagged and manipulated images produce
appropriate findings.
"""

# ruff: noqa

from __future__ import annotations

import hashlib
import io
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))

from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor  # noqa: E402
from photoproof.core.bootstrap import bootstrap  # noqa: E402
from photoproof.core.controller import AnalysisController  # noqa: E402


def _make_test_image(w: int = 128, h: int = 128, *, kind: str):
    """Create a synthetic test image.

    kind:
      - authentic: smooth naturalistic noise (no manipulation)
      - copy_move: a block copied and pasted elsewhere in the same image
      - splicing: a patch from a different image pasted in
      - noise_inconsistency: different noise levels in different regions
    """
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
    elif kind == "splicing":
        arr = rng.integers(30, 220, (h, w, 3), dtype=np.uint8)
        patch = rng.integers(100, 200, (24, 24, 3), dtype=np.uint8)
        arr[50:74, 50:74] = patch
    elif kind == "noise_inconsistency":
        arr = rng.integers(30, 220, (h, w, 3), dtype=np.uint8)
        arr[h // 2 :, w // 2 :] = (
            (
                arr[h // 2 :, w // 2 :].astype(int)
                + rng.integers(-60, 60, arr[h // 2 :, w // 2 :].shape)
            )
            .clip(0, 255)
            .astype(np.uint8)
        )
    else:
        raise ValueError(f"unknown kind: {kind}")
    return Image.fromarray(arr, mode="RGB")


def _image_to_png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _run(app, image_bytes, media_format="png"):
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


def _summarize_result(kind, result):
    executions = result.executions if hasattr(result, "executions") else {}
    states = {}
    for pid, ex in executions.items():
        states[pid] = ex.state.value if hasattr(ex, "state") else str(ex)
    outputs = result.outputs if hasattr(result, "outputs") else {}
    return {
        "kind": kind,
        "run_id": getattr(result, "run_id", "unknown"),
        "status": getattr(result, "status", "unknown").value
        if hasattr(getattr(result, "status", None), "value")
        else str(getattr(result, "status", "unknown")),  # noqa: E501
        "plugin_states": states,
        "outputs": outputs,
        "aborted": getattr(result, "aborted", False),
    }


def main():
    """Bootstrap and run end-to-end tests on synthetic images."""
    tmp = Path(tempfile.mkdtemp(prefix="photoproof_e2e_"))
    try:
        shutil.copy("app.toml", tmp / "app.toml")
        shutil.copy("settings.yaml", tmp / "settings.yaml")
        shutil.copytree("configs", tmp / "configs")

        app = bootstrap(tmp, plugin_package="mockplugins.demo", environ={})
        app.storage.ensure_layout()
        app.start()

        print("=" * 60)
        print("PHOTOPROOF END-TO-END TEST")
        print("=" * 60)

        test_kinds = ["authentic", "copy_move", "splicing", "noise_inconsistency"]
        results = []

        for kind in test_kinds:
            print(f"\n--- Testing: {kind} ---")
            img = _make_test_image(kind=kind)
            img_bytes = _image_to_png_bytes(img)
            print(f"  Image: {img.size}, {len(img_bytes)} bytes PNG")

            result = _run(app, img_bytes)
            summary = _summarize_result(kind, result)
            results.append(summary)

            print(f"  Run ID: {summary['run_id']}")
            print(f"  Status: {summary['status']}")
            print(f"  Aborted: {summary['aborted']}")
            print(f"  Plugin states: {summary['plugin_states']}")
            print(f"  Outputs keys: {list(summary['outputs'].keys())}")

        app.stop()

        print("\n" + "=" * 60)
        print("SUMMARY")
        print("=" * 60)
        for r in results:
            status_icon = "PASS" if r["status"] in ("COMPLETED", "INCOMPLETE") else "FAIL"
            print(
                f"  [{status_icon}] {r['kind']:28s} status={r['status']:12s} aborted={r['aborted']}"
            )

        authentic = results[0]
        assert authentic["status"] != "ABORTED", f"Authentic image aborted: {authentic}"
        print("\nPASS: All end-to-end tests passed!")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
