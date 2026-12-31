"""Tests for the evaluation harness (#PP-066).

Tests run against the photoproof controller using the make_app fixture
and the synthetic dataset generator.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.datasets.synthetic import SyntheticDatasetGenerator
from tools.evaluate import EvaluationRunner


def test_evaluation_runner_creates_from_app(make_app: Any) -> None:
    """EvaluationRunner can be constructed from an Application."""
    app = make_app()
    try:
        import tempfile

        from tools.datasets.synthetic import SyntheticDatasetGenerator

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "dataset"
            gen = SyntheticDatasetGenerator(root, seed=42)
            gen.generate(count_per_category=1)
            runner = EvaluationRunner(app, dataset=gen)
            assert runner.app is app
            assert runner.dataset is gen
    finally:
        app.stop()


def test_evaluation_run_all(make_app: Any, tmp_path: Path) -> None:
    """Run evaluation over a synthetic dataset and verify results."""
    app = make_app()
    try:
        root = tmp_path / "dataset"
        gen = SyntheticDatasetGenerator(root, seed=42)
        manifest = gen.generate(count_per_category=2)

        runner = EvaluationRunner(app, dataset=gen, profile=None)
        results = runner.run_all()

        assert len(results) == len(manifest.samples)
        for s in results:
            assert s.sample_id
            assert s.category
            assert s.status
            assert s.runtime_seconds >= 0
            assert 0.0 <= s.pixel_iou <= 1.0
            assert 0.0 <= s.pixel_f1 <= 1.0
            assert -1.0 <= s.pixel_mcc <= 1.0
    finally:
        app.stop()


def test_evaluation_aggregate(make_app: Any, tmp_path: Path) -> None:
    """Aggregate evaluation results into an EvaluationReport."""
    app = make_app()
    try:
        root = tmp_path / "dataset"
        gen = SyntheticDatasetGenerator(root, seed=42)
        gen.generate(count_per_category=2)

        runner = EvaluationRunner(app, dataset=gen, profile=None)
        runner.run_all()
        report = runner.aggregate()

        assert report.dataset_name == "synthetic-forensic"
        assert report.total_samples > 0
        assert report.authentic_samples > 0
        assert report.forged_samples > 0
        assert 0.0 <= report.image_tpr <= 1.0
        assert 0.0 <= report.image_fpr <= 1.0
        assert 0.0 <= report.image_precision <= 1.0
        assert 0.0 <= report.image_recall <= 1.0
        assert 0.0 <= report.image_f1 <= 1.0
        assert 0.0 <= report.pixel_iou_mean <= 1.0
        assert 0.0 <= report.pixel_f1_mean <= 1.0
        assert -1.0 <= report.pixel_mcc_mean <= 1.0
        assert report.by_category
        assert report.seed == 42
    finally:
        app.stop()


def test_evaluation_report_writes_files(make_app: Any, tmp_path: Path) -> None:
    """Evaluation report writes JSONL, JSON summary, and Markdown."""
    app = make_app()
    try:
        root = tmp_path / "dataset"
        gen = SyntheticDatasetGenerator(root, seed=42)
        gen.generate(count_per_category=2)

        runner = EvaluationRunner(app, dataset=gen, profile=None)
        runner.run_all()
        report = runner.aggregate()

        out_dir = tmp_path / "output"
        runner.write_report(report, out_dir)

        assert (out_dir / "samples.jsonl").is_file()
        assert (out_dir / "summary.json").is_file()
        assert (out_dir / "report.md").is_file()

        # Verify summary JSON
        import json

        summary = json.loads((out_dir / "summary.json").read_text())
        assert summary["dataset_name"] == "synthetic-forensic"
        assert summary["total_samples"] > 0
        assert "image_tpr" in summary
        assert "pixel_iou_mean" in summary

        # Verify Markdown
        md = (out_dir / "report.md").read_text()
        assert "# Evaluation Report: synthetic-forensic" in md
        assert "Image-level metrics" in md
        assert "Pixel-level metrics" in md
        assert "Per-category breakdown" in md
    finally:
        app.stop()


def test_sample_result_metrics_in_range(make_app: Any, tmp_path: Path) -> None:
    """All sample metrics are within valid ranges."""
    app = make_app()
    try:
        root = tmp_path / "dataset"
        gen = SyntheticDatasetGenerator(root, seed=42)
        gen.generate(count_per_category=1)

        runner = EvaluationRunner(app, dataset=gen, profile=None)
        results = runner.run_all()

        for s in results:
            assert 0.0 <= s.pixel_iou <= 1.0
            assert 0.0 <= s.pixel_f1 <= 1.0
            assert -1.0 <= s.pixel_mcc <= 1.0
            # For successfully processed images, pixel counts should sum to image area
            if s.status != "INPUT_ERROR":
                assert s.pixel_tp + s.pixel_fp + s.pixel_fn + s.pixel_tn > 0
    finally:
        app.stop()
