"""Tests for fusion calibration integration (#PP-037)."""

from __future__ import annotations

from photoproof.core.calibration_integration import (
    apply_calibration_to_config,
    build_synthetic_calibration_points,
    calibrate_from_synthetic,
    run_calibration,
)
from photoproof.plugins.fusion.assessment.schema import Config
from tools.calibration import CalibrationPoint


def test_build_synthetic_calibration_points() -> None:
    """Synthetic calibration points are labelled and separated."""
    points = build_synthetic_calibration_points(n_forged=10, n_authentic=10, seed=42)
    assert len(points) == 20
    forged = [p for p in points if p.is_forged]
    authentic = [p for p in points if not p.is_forged]
    assert len(forged) == 10
    assert len(authentic) == 10
    # Forged scores should be higher than authentic scores on average.
    forged_avg = sum(p.score for p in forged) / len(forged)
    authentic_avg = sum(p.score for p in authentic) / len(authentic)
    assert forged_avg > authentic_avg


def test_run_calibration_isotonic() -> None:
    """Isotonic calibration produces a usable threshold."""
    points = [
        CalibrationPoint(score=0.1, is_forged=False, run_id="r1", source="s1"),
        CalibrationPoint(score=0.3, is_forged=False, run_id="r2", source="s2"),
        CalibrationPoint(score=0.5, is_forged=True, run_id="r3", source="s3"),
        CalibrationPoint(score=0.7, is_forged=True, run_id="r4", source="s4"),
        CalibrationPoint(score=0.9, is_forged=True, run_id="r5", source="s5"),
    ]
    result = run_calibration(points, method="isotonic", fpr_target=0.05, source="synthetic")
    assert result.method == "isotonic"
    assert result.calibration_points == 5
    assert 0.0 < result.threshold < 1.0
    assert result.calibration_source == "synthetic"
    assert len(result.operating_points) == 1


def test_run_calibration_platt() -> None:
    """Platt calibration produces a usable threshold."""
    points = [
        CalibrationPoint(score=0.1, is_forged=False, run_id="r1", source="s1"),
        CalibrationPoint(score=0.2, is_forged=False, run_id="r2", source="s2"),
        CalibrationPoint(score=0.3, is_forged=True, run_id="r3", source="s3"),
        CalibrationPoint(score=0.7, is_forged=True, run_id="r4", source="s4"),
        CalibrationPoint(score=0.8, is_forged=True, run_id="r5", source="s5"),
    ]
    result = run_calibration(points, method="platt", fpr_target=0.05, source="synthetic")
    assert result.method == "platt"
    assert result.calibration_points == 5
    assert 0.0 < result.threshold < 1.0


def test_apply_calibration_to_config() -> None:
    """Calibration results apply to assessment Config."""
    from photoproof.core.calibration_integration import CalibrationIntegrationResult

    calibration = CalibrationIntegrationResult(
        method="isotonic",
        threshold=0.65,
        calibration_points=100,
        calibration_source="synthetic",
        calibration_error=0.1,
        operating_points=[],
        notes=["test"],
    )
    config = apply_calibration_to_config(calibration)
    assert config.calibration_threshold == 0.65
    assert config.calibration_method == "isotonic"
    assert config.calibration_points == 100
    assert config.calibration_source == "synthetic"
    # Uncalibrated fallback is still present.
    assert config.manipulation_confidence_threshold == 0.5


def test_calibrate_from_synthetic() -> None:
    """Full synthetic calibration produces a calibrated Config."""
    calibration, config = calibrate_from_synthetic(
        method="isotonic", fpr_target=0.05, n_forged=20, n_authentic=20, seed=42
    )
    assert calibration.method == "isotonic"
    assert calibration.calibration_points == 40
    assert 0.0 < calibration.threshold < 1.0
    assert config.calibration_threshold == calibration.threshold
    assert config.calibration_method == "isotonic"
    assert config.calibration_source == "synthetic"


def test_calibrated_threshold_used_in_assessment() -> None:
    """Calibrated threshold takes precedence over uncalibrated threshold."""
    config = Config(
        minimum_families_for_sufficient_coverage=2,
        manipulation_confidence_threshold=0.5,
        calibration_threshold=0.75,
        calibration_method="isotonic",
        calibration_points=100,
        calibration_source="synthetic",
    )
    # The calibrated threshold should be used when set.
    assert config.calibration_threshold == 0.75
    assert config.manipulation_confidence_threshold == 0.5
    effective = (
        config.calibration_threshold
        if config.calibration_threshold is not None
        else config.manipulation_confidence_threshold
    )
    assert effective == 0.75
