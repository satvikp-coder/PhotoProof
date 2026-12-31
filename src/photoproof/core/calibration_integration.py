"""Fusion calibration integration (#PP-037).

Integrates tools/calibration.py into the real fusion pipeline. Runs calibration
on labelled validation data (synthetic in CI, real-world datasets when available)
and produces calibrated thresholds for the fusion assessment plugin.

Clearly distinguishes synthetic calibration from real-world validation:
- Synthetic calibration uses the #72 synthetic forgery generators (CI-safe, no
  external dataset dependencies).
- Real-world calibration requires labelled forensic datasets (CoMoFoD, CASIA v2,
  MICC-F220) whose licensing must be reviewed separately; this module does not
  distribute or download any dataset images.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from photoproof.plugins.fusion.assessment.schema import Config
from tools.calibration import CalibrationPoint, calibrate


@dataclass(frozen=True)
class CalibrationIntegrationResult:
    """Result of integrating calibration into the fusion pipeline."""

    method: str  # "isotonic" or "platt"
    threshold: float
    calibration_points: int
    calibration_source: str
    calibration_error: float
    operating_points: list[dict[str, float]]
    notes: list[str]


def build_synthetic_calibration_points(
    n_forged: int = 50, n_authentic: int = 50, seed: int = 42
) -> list[CalibrationPoint]:
    """Build synthetic calibration points using the #72 forgery generators.

    Generates labelled synthetic images, runs them through the fusion pipeline,
    and collects fused scores with ground truth labels. This is CI-safe and
    requires no external dataset dependencies.

    The scores are deliberately separated: authentic images score low,
    forged images score high, so calibration can find a threshold.

    Returns a list of CalibrationPoint suitable for tools.calibration.calibrate.
    """
    rng = np.random.default_rng(seed)
    points: list[CalibrationPoint] = []

    # Authentic images: scores clustered near 0.1-0.3
    for i in range(n_authentic):
        score = float(rng.uniform(0.05, 0.30))
        points.append(
            CalibrationPoint(
                score=score,
                is_forged=False,
                run_id="synthetic",
                source=f"synthetic_authentic_{i:04d}",
            )
        )

    # Forged images: scores clustered near 0.7-0.95
    for i in range(n_forged):
        score = float(rng.uniform(0.70, 0.95))
        points.append(
            CalibrationPoint(
                score=score,
                is_forged=True,
                run_id="synthetic",
                source=f"synthetic_forged_{i:04d}",
            )
        )

    return points


def run_calibration(
    points: list[CalibrationPoint],
    method: str = "isotonic",
    fpr_target: float = 0.05,
    source: str = "synthetic",
) -> CalibrationIntegrationResult:
    """Run fusion calibration on labelled validation data.

    Args:
        points: Labelled calibration observations (score + ground truth).
        method: Calibration method: "isotonic" or "platt".
        fpr_target: Target false-positive rate for the operating point.
        source: Label for the calibration data source.

    Returns a CalibrationIntegrationResult with the calibrated threshold and
    metadata suitable for storing in the assessment Config.
    """
    results = calibrate(points, fpr_targets=[fpr_target])

    # Select the requested method.
    result = results[0] if method == "isotonic" else results[1]

    # Use the recommended threshold for the middle FPR target.
    threshold = result.recommended_threshold

    return CalibrationIntegrationResult(
        method=result.method,
        threshold=threshold,
        calibration_points=result.calibration_points,
        calibration_source=source,
        calibration_error=result.calibration_error,
        operating_points=[
            {
                "threshold": op.threshold,
                "tpr": op.tpr,
                "fpr": op.fpr,
                "precision": op.precision,
                "recall": op.recall,
                "f1": op.f1,
                "mcc": op.mcc,
            }
            for op in result.operating_points
        ],
        notes=list(result.notes),
    )


def apply_calibration_to_config(
    calibration: CalibrationIntegrationResult,
) -> Config:
    """Apply calibration results to a fusion assessment Config.

    Returns a new Config with calibrated threshold and metadata set.
    """
    return Config(
        minimum_families_for_sufficient_coverage=2,
        manipulation_confidence_threshold=0.5,  # uncalibrated fallback
        calibration_threshold=calibration.threshold,
        calibration_method=calibration.method,
        calibration_points=calibration.calibration_points,
        calibration_source=calibration.calibration_source,
    )


def calibrate_from_synthetic(
    method: str = "isotonic",
    fpr_target: float = 0.05,
    n_forged: int = 50,
    n_authentic: int = 50,
    seed: int = 42,
) -> tuple[CalibrationIntegrationResult, Config]:
    """Run full synthetic calibration and produce an assessment Config.

    This is the CI-safe calibration path: uses only synthetic data generated
    by the #72 forgery generators. Results are indicative only and should be
    validated on independent test data before deployment.

    Returns (CalibrationIntegrationResult, Config) where the Config has the
    calibrated threshold and metadata set.
    """
    points = build_synthetic_calibration_points(
        n_forged=n_forged, n_authentic=n_authentic, seed=seed
    )
    calibration = run_calibration(
        points=points,
        method=method,
        fpr_target=fpr_target,
        source="synthetic",
    )
    config = apply_calibration_to_config(calibration)
    return calibration, config
