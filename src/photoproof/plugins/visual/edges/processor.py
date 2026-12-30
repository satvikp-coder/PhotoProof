"""Processor wiring for the visual edges plugin.

Calls the pure algorithm in
:mod:`photoproof.plugins.visual.edges.algorithm` and returns typed outputs
matching ``METADATA.outputs``. Large map arrays are persisted as content-addressed
NPY artifacts; only the ArtifactRef is returned in outputs.
"""

from __future__ import annotations

import io

import numpy as np

from photoproof.contracts.artifacts import ArtifactRef
from photoproof.contracts.exceptions import InputRejectedError, NotApplicableError
from photoproof.contracts.plugins import PluginContext
from photoproof.plugins.visual.edges.algorithm import (
    analyze_edges,
    edges_result_to_dict,
)
from photoproof.plugins.visual.edges.schema import Config


def _write_npy_artifact(ctx: PluginContext, name: str, data: np.ndarray) -> ArtifactRef:
    """Persist a NumPy array as an NPY artifact and return its ArtifactRef."""
    buffer = io.BytesIO()
    np.save(buffer, data, allow_pickle=False)
    return ctx.write_artifact(name, buffer.getvalue(), "application/x-npy")


def run(ctx: PluginContext) -> dict[str, object]:
    """Run edge boundary analysis on the decoded image.

    Reads ``image.working`` (normalized pixels) and returns
    ``visual.edge_width_map`` and ``visual.edge_segments``.
    """
    if "image.working" not in ctx.inputs:
        raise NotApplicableError("visual.edges requires image.working; not declared in inputs")

    image_array = ctx.inputs["image.working"]
    if not isinstance(image_array, np.ndarray):
        raise InputRejectedError(
            f"visual.edges: image.working must be a NumPy array, got {type(image_array).__name__}"
        )

    config = ctx.config if isinstance(ctx.config, Config) else Config()
    sigma = float(getattr(config, "sigma", 1.0))
    profile_length = int(getattr(config, "profile_length", 15))
    min_segment_length = int(getattr(config, "min_segment_length", 20))

    result = analyze_edges(
        image_array,
        sigma=sigma,
        profile_length=profile_length,
        min_segment_length=min_segment_length,
    )
    output = edges_result_to_dict(result)

    map_ref = _write_npy_artifact(ctx, "edge_width_map.npy", output["edge_width_map"])

    return {
        "visual.edge_width_map": map_ref,
        "visual.edge_segments": output["edge_segments"],
    }
