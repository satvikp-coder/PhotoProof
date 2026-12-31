"""Tests for fusion calibration (#PP-037)."""

from __future__ import annotations

from tools.calibration import (
    CalibrationPoint,
    calibrate,
    generate_calibration_report,
)


def test_calibrate_isotonic_basic() -> None:
    """Isotonic calibration produces monotonic mapping."""
    points = [
        CalibrationPoint(score=0.1, is_forged=False, run_id="r1", source="s1"),
        CalibrationPoint(score=0.3, is_forged=False, run_id="r2", source="s2"),
        CalibrationPoint(score=0.5, is_forged=True, run_id="r3", source="s3"),
        CalibrationPoint(score=0.7, is_forged=True, run_id="r4", source="s4"),
        CalibrationPoint(score=0.9, is_forged=True, run_id="r5", source="s5"),
    ]
    results = calibrate(points, fpr_targets=[0.05, 0.10])
    assert len(results) == 2
    iso = results[0]
    assert iso.method == "isotonic"
    assert iso.calibration_points == 5
    assert iso.recommended_threshold > 0
    assert iso.recommended_fpr_target in (0.05, 0.10)


def test_calibrate_platt_basic() -> None:
    """Platt calibration produces calibrated probabilities."""
    points = [
        CalibrationPoint(score=0.1, is_forged=False, run_id="r1", source="s1"),
        CalibrationPoint(score=0.2, is_forged=False, run_id="r2", source="s2"),
        CalibrationPoint(score=0.3, is_forged=True, run_id="r3", source="s3"),
        CalibrationPoint(score=0.7, is_forged=True, run_id="r4", source="s4"),
        CalibrationPoint(score=0.8, is_forged=True, run_id="r5", source="s5"),
    ]
    results = calibrate(points, fpr_targets=[0.05, 0.10])
    platt = results[1]
    assert platt.method == "platt"
    assert platt.calibration_points == 5
    assert platt.recommended_threshold > 0


def test_calibrate_empty() -> None:
    """Empty calibration data returns empty results gracefully."""
    results = calibrate([], fpr_targets=[0.05])
    assert len(results) == 2
    for r in results:
        assert r.calibration_points == 0
        assert r.operating_points == []
        assert r.calibration_error == 0.0


def test_calibrate_report_generation() -> None:
    """Calibration report generation produces readable text."""
    points = [
        CalibrationPoint(score=0.2, is_forged=False, run_id="r1", source="s1"),
        CalibrationPoint(score=0.8, is_forged=True, run_id="r2", source="s2"),
    ]
    results = calibrate(points, fpr_targets=[0.05])
    report = generate_calibration_report(results)
    assert "Fusion Calibration Report" in report
    lines = report.split("\n")
    assert any("Isotonic" in line for line in lines)
    assert "Calibration error" in report
    assert "Recommended threshold" in report


def test_calibrate_multiple_targets() -> None:
    """Multiple FPR targets produce multiple operating points."""
    points = [
        CalibrationPoint(score=i / 20.0, is_forged=i > 10, run_id=f"r{i}", source="s")
        for i in range(1, 21)
    ]
    results = calibrate(points, fpr_targets=[0.01, 0.05, 0.10, 0.20])
    iso = results[0]
    assert len(iso.operating_points) == 4
    thresholds = [op.threshold for op in iso.operating_points]
    assert len(set(thresholds)) > 1


def test_calibrate_report_contains_metrics() -> None:
    """Report contains all metric values."""
    points = [
        CalibrationPoint(score=0.1, is_forged=False, run_id="r1", source="s1"),
        CalibrationPoint(score=0.9, is_forged=True, run_id="r2", source="s2"),
    ]
    results = calibrate(points, fpr_targets=[0.05])
    report = generate_calibration_report(results)
    assert "TPR" in report
    assert "FPR" in report
    assert "Precision" in report
    assert "Recall" in report
    assert "F1" in report
    assert "MCC" in report
