"""Processor wiring for the visual sharpness plugin.

Calls the pure algorithm in
:mod:`photoproof.plugins.visual.sharpness.algorithm` and returns typed outputs
matching ``METADATA.outputs``. Large map arrays are persisted as content-addressed
NPY artifacts; only the ArtifactRef is returned in outputs.
"""

from __future__ import annotations

import io

import numpy as np

from photoproof.contracts.artifacts import ArtifactRef
from photoproof.contracts.exceptions import InputRejectedError, NotApplicableError
from photoproof.contracts.plugins import PluginContext
from photoproof.plugins.visual.sharpness.algorithm import (
    analyze_sharpness,
    sharpness_result_to_dict,
)
from photoproof.plugins.visual.sharpness.schema import Config


def _write_npy_artifact(ctx: PluginContext, name: str, data: np.ndarray) -> ArtifactRef:
    """Persist a NumPy array as an NPY artifact and return its ArtifactRef."""
    buffer = io.BytesIO()
    np.save(buffer, data, allow_pickle=False)
    return ctx.write_artifact(name, buffer.getvalue(), "application/x-npy")


def run(ctx: PluginContext) -> dict[str, object]:
    """Run sharpness analysis on the decoded image.

    Reads ``image.working`` (normalized pixels) and returns
    ``visual.sharpness_map`` and ``visual.sharpness_anomaly``.
    """
    if "image.working" not in ctx.inputs:
        raise NotApplicableError("visual.sharpness requires image.working; not declared in inputs")

    image_array = ctx.inputs["image.working"]
    if not isinstance(image_array, np.ndarray):
        raise InputRejectedError(
            "visual.sharpness: image.working must be a NumPy array, "
            f"got {type(image_array).__name__}"
        )

    config = ctx.config if isinstance(ctx.config, Config) else Config()
    block = int(getattr(config, "block", 32))
    contrast_normalize = bool(getattr(config, "contrast_normalize", True))

    result = analyze_sharpness(
        image_array,
        block=block,
        contrast_normalize=contrast_normalize,
    )
    output = sharpness_result_to_dict(result)

    map_ref = _write_npy_artifact(ctx, "sharpness_map.npy", output["sharpness_map"])
    anomaly_ref = _write_npy_artifact(ctx, "sharpness_anomaly.npy", output["anomaly_map"])

    return {
        "visual.sharpness_map": map_ref,
        "visual.sharpness_anomaly": anomaly_ref,
    }
