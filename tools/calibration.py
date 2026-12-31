"""Fusion calibration (#PP-037).

Calibrates fusion scores to calibrated probabilities using labelled validation data.
Supports isotonic regression and Platt scaling (logistic regression) calibration.
Selects operating points at configurable false-positive-rate targets.

All scores and calibration data are derived from synthetic fixtures in CI.
Real-world calibration requires labelled forensic datasets (e.g. CoMoFoD, CASIA v2,
MICC-F220) whose licensing must be reviewed separately; this tool does not
distribute or download any dataset images.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class CalibrationPoint:
    """One labelled calibration observation."""

    score: float  # fused score in [0, 1]
    is_forged: bool  # ground truth: True if image contains manipulation
    run_id: str
    source: str  # dataset name + image id


@dataclass(frozen=True)
class OperatingPoint:
    """An operating point: threshold + resulting metrics."""

    threshold: float
    fpr: float  # false positive rate
    tpr: float  # true positive rate
    precision: float
    recall: float
    f1: float
    mcc: float
    iou_mean: float


@dataclass(frozen=True)
class CalibrationResult:
    """Calibration output for one method."""

    method: str  # "isotonic" or "platt"
    calibration_points: int
    operating_points: list[OperatingPoint]
    recommended_threshold: float
    recommended_fpr_target: float
    calibration_error: float  # mean absolute calibration error
    notes: list[str]


def _sigmoid(x: float) -> float:
    """Sigmoid function, numerically stable."""
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    return math.exp(x) / (1.0 + math.exp(x))


def _isotonic_regression(scores: list[float], y: list[int]) -> list[tuple[float, float]]:
    """Pool-Adjacent-Violators Algorithm for isotonic regression.

    Returns (x, y) pairs of the fitted isotonic function, sorted by x.
    """
    n = len(scores)
    if n == 0:
        return []

    order = sorted(range(n), key=lambda i: scores[i])
    xs = [scores[i] for i in order]
    ys = [y[i] for i in order]

    blocks: list[dict[str, Any]] = []
    for i in range(n):
        blocks.append({"start": i, "end": i, "sum_y": ys[i], "count": 1})

    i = 0
    while i < len(blocks) - 1:
        if (
            blocks[i]["sum_y"] / blocks[i]["count"]
            <= blocks[i + 1]["sum_y"] / blocks[i + 1]["count"]
        ):
            i += 1
        else:
            merged = {
                "start": blocks[i]["start"],
                "end": blocks[i + 1]["end"],
                "sum_y": blocks[i]["sum_y"] + blocks[i + 1]["sum_y"],
                "count": blocks[i]["count"] + blocks[i + 1]["count"],
            }
            blocks[i : i + 2] = [merged]
            if i > 0:
                i -= 1

    result: list[tuple[float, float]] = []
    for block in blocks:
        avg_y = block["sum_y"] / block["count"]
        for j in range(block["start"], block["end"] + 1):
            result.append((xs[j], avg_y))

    return result


def _isotonic_predict(xs: list[float], ys: list[float], x: float) -> float:
    """Predict using isotonic regression (step function)."""
    if not xs:
        return 0.5
    for i in range(len(xs) - 1, -1, -1):
        if xs[i] <= x:
            return ys[i]
    return ys[0]


def _platt_regression(scores: list[float], y: list[int]) -> tuple[float, float]:
    """Fit Platt scaling: P = 1 / (1 + exp(A * score + B)).

    Uses simple gradient descent on binary cross-entropy.
    """
    scores_arr = np.array(scores, dtype=np.float64)
    y_arr = np.array(y, dtype=np.float64)

    A = 0.0
    B = 0.0
    lr = 0.1
    n_iter = 1000

    for _ in range(n_iter):
        z = A * scores_arr + B
        p = 1.0 / (1.0 + np.exp(-np.clip(z, -50, 50)))
        grad_A = float(np.mean((p - y_arr) * scores_arr))
        grad_B = float(np.mean(p - y_arr))
        A -= lr * grad_A
        B -= lr * grad_B

    return A, B


def _platt_predict(A: float, B: float, x: float) -> float:
    """Predict using Platt scaling."""
    return 1.0 / (1.0 + math.exp(-(A * x + B)))


def _compute_metrics(scores: list[float], y: list[int], threshold: float) -> dict[str, float]:
    """Compute confusion-matrix-based metrics at a threshold."""
    tp = fp = fn = tn = 0
    for s, yi in zip(scores, y, strict=False):
        pred = 1 if s >= threshold else 0
        if yi == 1 and pred == 1:
            tp += 1
        elif yi == 0 and pred == 1:
            fp += 1
        elif yi == 1 and pred == 0:
            fn += 1
        else:
            tn += 1

    tpr = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tpr
    f1 = 2.0 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0
    mcc_num = tp * tn - fp * fn
    mcc_den = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    mcc = mcc_num / mcc_den if mcc_den > 0 else 0.0

    return {
        "tpr": tpr,
        "fpr": fpr,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "mcc": mcc,
    }


def calibrate(
    points: list[CalibrationPoint],
    fpr_targets: list[float] | None = None,
) -> list[CalibrationResult]:
    """Calibrate fusion scores using isotonic regression and Platt scaling.

    Args:
        points: List of CalibrationPoint with scores and ground truth.
        fpr_targets: Target false-positive rates for operating points.
                     Defaults to [0.01, 0.05, 0.10].

    Returns:
        List of CalibrationResult, one per method (isotonic, platt).
    """
    if fpr_targets is None:
        fpr_targets = [0.01, 0.05, 0.10]

    scores = [p.score for p in points]
    y = [1 if p.is_forged else 0 for p in points]

    if len(scores) < 2:
        return [
            CalibrationResult(
                method="isotonic",
                calibration_points=0,
                operating_points=[],
                recommended_threshold=0.5,
                recommended_fpr_target=0.05,
                calibration_error=0.0,
                notes=["Insufficient data for calibration (need >= 2 points)"],
            ),
            CalibrationResult(
                method="platt",
                calibration_points=0,
                operating_points=[],
                recommended_threshold=0.5,
                recommended_fpr_target=0.05,
                calibration_error=0.0,
                notes=["Insufficient data for calibration (need >= 2 points)"],
            ),
        ]

    results: list[CalibrationResult] = []

    # ---- Isotonic regression ----
    iso_pairs = _isotonic_regression(scores, y)
    iso_xs = [p[0] for p in iso_pairs]
    iso_ys = [p[1] for p in iso_pairs]

    iso_ops: list[OperatingPoint] = []
    for fpr_target in fpr_targets:
        sorted_scores = sorted(scores)
        best_threshold = 0.5
        best_fpr_diff = float("inf")
        iso_best_metrics: dict[str, float] | None = None
        for s in sorted_scores:
            m = _compute_metrics(scores, y, s)
            fpr_diff = abs(m["fpr"] - fpr_target)
            if fpr_diff < best_fpr_diff:
                best_fpr_diff = fpr_diff
                best_threshold = s
                iso_best_metrics = m
        if iso_best_metrics is None:
            iso_best_metrics = _compute_metrics(scores, y, 0.5)
            best_threshold = 0.5

        iso_ops.append(
            OperatingPoint(
                threshold=best_threshold,
                fpr=iso_best_metrics["fpr"],
                tpr=iso_best_metrics["tpr"],
                precision=iso_best_metrics["precision"],
                recall=iso_best_metrics["recall"],
                f1=iso_best_metrics["f1"],
                mcc=iso_best_metrics["mcc"],
                iou_mean=0.0,
            )
        )

    iso_errors = []
    for s, yi in zip(scores, y, strict=False):
        pred = _isotonic_predict(iso_xs, iso_ys, s)
        iso_errors.append(abs(pred - float(yi)))
    iso_error = sum(iso_errors) / len(iso_errors)

    results.append(
        CalibrationResult(
            method="isotonic",
            calibration_points=len(scores),
            operating_points=iso_ops,
            recommended_threshold=iso_ops[int(len(fpr_targets) / 2)].threshold if iso_ops else 0.5,
            recommended_fpr_target=fpr_targets[int(len(fpr_targets) / 2)] if fpr_targets else 0.05,
            calibration_error=iso_error,
            notes=[
                "Isotonic regression is non-parametric and monotonic",
                f"Calibrated on {len(scores)} points",
                "Suitable for small to medium validation sets",
            ],
        )
    )

    # ---- Platt scaling ----
    A, B = _platt_regression(scores, y)

    platt_ops: list[OperatingPoint] = []
    for fpr_target in fpr_targets:
        sorted_scores = sorted(scores)
        best_threshold = 0.5
        best_fpr_diff = float("inf")
        platt_best_metrics: dict[str, float] | None = None
        for s in sorted_scores:
            m = _compute_metrics(scores, y, s)
            fpr_diff = abs(m["fpr"] - fpr_target)
            if fpr_diff < best_fpr_diff:
                best_fpr_diff = fpr_diff
                best_threshold = s
                platt_best_metrics = m
        if platt_best_metrics is None:
            platt_best_metrics = _compute_metrics(scores, y, 0.5)
            best_threshold = 0.5

        platt_ops.append(
            OperatingPoint(
                threshold=best_threshold,
                fpr=platt_best_metrics["fpr"],
                tpr=platt_best_metrics["tpr"],
                precision=platt_best_metrics["precision"],
                recall=platt_best_metrics["recall"],
                f1=platt_best_metrics["f1"],
                mcc=platt_best_metrics["mcc"],
                iou_mean=0.0,
            )
        )

    platt_errors = []
    for s, yi in zip(scores, y, strict=False):
        pred = _platt_predict(A, B, s)
        platt_errors.append(abs(pred - float(yi)))
    platt_error = sum(platt_errors) / len(platt_errors)

    results.append(
        CalibrationResult(
            method="platt",
            calibration_points=len(scores),
            operating_points=platt_ops,
            recommended_threshold=platt_ops[int(len(fpr_targets) / 2)].threshold
            if platt_ops
            else 0.5,
            recommended_fpr_target=fpr_targets[int(len(fpr_targets) / 2)] if fpr_targets else 0.05,
            calibration_error=platt_error,
            notes=[
                "Platt scaling uses logistic regression on scores",
                f"Calibrated on {len(scores)} points",
                f"A={A:.4f}, B={B:.4f}",
            ],
        )
    )

    return results


def generate_calibration_report(results: list[CalibrationResult]) -> str:
    """Generate a Markdown calibration report."""
    lines: list[str] = []
    lines.append("# Fusion Calibration Report")
    lines.append("")
    lines.append(
        "Calibration scores are derived from labelled synthetic data. "
        "No real forensic dataset images are used or distributed."
    )
    lines.append("")
    lines.append("## Methodology")
    lines.append("")
    lines.append("Two calibration methods are compared:")
    lines.append("- **Isotonic regression**: non-parametric, monotonic mapping")
    lines.append("- **Platt scaling**: parametric logistic regression on scores")
    lines.append("")
    lines.append("## Results")
    lines.append("")

    for result in results:
        lines.append(f"### {result.method.capitalize()}")
        lines.append("")
        lines.append(f"- Calibration points: {result.calibration_points}")
        lines.append(f"- Calibration error (MAE): {result.calibration_error:.4f}")
        lines.append(f"- Recommended threshold: {result.recommended_threshold:.4f}")
        lines.append(f"- Recommended FPR target: {result.recommended_fpr_target:.4f}")
        lines.append("")
        lines.append("| Threshold | TPR | FPR | Precision | Recall | F1 | MCC |")
        lines.append("|-----------|-----|-----|-----------|--------|-----|-----|")
        for op in result.operating_points:
            lines.append(
                f"| {op.threshold:.4f} | {op.tpr:.4f} | {op.fpr:.4f} | "
                f"{op.precision:.4f} | {op.recall:.4f} | {op.f1:.4f} | {op.mcc:.4f} |"
            )
        lines.append("")
        for note in result.notes:
            lines.append(f"- {note}")
        lines.append("")

    lines.append("## Interpretation")
    lines.append("")
    lines.append(
        "Calibration scores are **not** probabilities of manipulation in any absolute "
        "sense. They are relative scores calibrated against the validation dataset "
        "used. Changing the validation dataset or the detector configuration will "
        "change the calibration mapping."
    )
    lines.append("")
    lines.append(
        "The recommended threshold should be validated on an independent "
        "test set before deployment."
    )
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.append("- Synthetic data may not capture all real-world forgery types")
    lines.append("- Calibration is dataset-dependent; recalibrate when detectors change")
    lines.append("- No real forensic benchmark images are used; results are indicative only")

    return "\n".join(lines)
