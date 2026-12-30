"""Tests for photoproof.core.reporting.

Regression tests for the forensic report safety fix:
- A report never claims an image is "authentic".
- Failed detectors are unavailable evidence, not manipulation.
- Skipped detectors are unavailable evidence, not manipulation.
- Heuristic scores are never calibrated probabilities.
- Clean results require sufficient coverage.
"""

import pytest

from photoproof.core.reporting import build_report, render_html, render_json
from photoproof.core.reporting.model import Report


def _base_manifest() -> dict:
    return {
        "run_id": "run-123",
        "status": "COMPLETED",
        "profile": "default",
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "application": {
            "name": "photoproof",
            "version": "0.8.0",
            "plugin_api_version": "1.2.0",
        },
        "pipeline_fingerprint": "abc123",
        "computational_fingerprint": "def456",
        "random_seed": 42,
        "effective_settings": {"foo": "bar"},
        "inputs": [
            {
                "path": "tests/fixtures/target.jpg",
                "sha256": "aaaa",
                "size_bytes": 1024,
                "mime_type": "image/jpeg",
            }
        ],
        "executions": {},
        "artifacts": [],
        "blocked_reasons": [],
    }


def test_build_report_from_manifest() -> None:
    """build_report produces a Report from a manifest."""
    manifest = _base_manifest()
    report = build_report(manifest)
    assert isinstance(report, Report)
    assert report.report_version == 1
    assert report.run_id == "run-123"
    assert report.status == "COMPLETED"


def test_build_report_summary() -> None:
    """The summary reflects execution states."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "copymove.sift_keypoints": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {"max_keypoints": 20000},
            "summary": {"num_keypoints": 100},
        },
        "copymove.matching": {
            "state": "failed",
            "failure_category": "timeout",
            "message": "keypoint matching exceeded time limit",
            "config": {},
            "summary": {},
        },
    }
    report = build_report(manifest)
    assert report.summary.detectors_run == 2
    assert report.summary.detectors_completed == 1
    assert report.summary.detectors_failed == 1
    assert report.summary.findings_suspected == 0
    assert report.summary.evidence_unavailable >= 1


def test_failed_detector_is_unavailable_not_manipulation() -> None:
    """A failed detector produces unavailable_evidence, not suspected_manipulation."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "copymove.matching": {
            "state": "failed",
            "failure_category": "timeout",
            "message": "keypoint matching exceeded time limit",
            "config": {},
            "summary": {},
        },
    }
    report = build_report(manifest)
    grouped = report.findings_by_category
    # Failed detector -> unavailable_evidence, never manipulation_indicated
    assert any(
        f.category == "unavailable_evidence" and f.detector == "copymove.matching"
        for f in grouped.get("unavailable_evidence", [])
    )
    assert len(grouped.get("manipulation_indicated", [])) == 0
    # Assessment should be inconclusive, not authentic
    assert report.summary.assessment == "inconclusive"


def test_skipped_detector_is_unavailable_not_manipulation() -> None:
    """A skipped detector produces unavailable_evidence, not suspected_manipulation."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "noise.variance_map": {
            "state": "skipped",
            "failure_category": "dependency_unavailable",
            "message": "numpy not available",
            "config": {},
            "summary": {},
        },
    }
    report = build_report(manifest)
    grouped = report.findings_by_category
    # Skipped detector -> unavailable_evidence, never manipulation_indicated
    assert any(
        f.category == "unavailable_evidence" and f.detector == "noise.variance_map"
        for f in grouped.get("unavailable_evidence", [])
    )
    assert len(grouped.get("manipulation_indicated", [])) == 0
    assert report.summary.assessment == "inconclusive"


def test_clean_completed_run_with_sufficient_coverage() -> None:
    """Completed run, all detectors succeed, no findings -> no indicators found."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "metadata.exif": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {},
            "summary": {"manipulation_indicated": False, "differences_found": False},
        },
        "compression.ela": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {},
            "summary": {"manipulation_indicated": False, "differences_found": False},
        },
    }
    report = build_report(manifest)
    assert report.summary.assessment == "no_indicators_found_with_sufficient_coverage"
    assert len(report.findings_by_category.get("manipulation_indicated", [])) == 0
    assert len(report.findings_by_category.get("differences_found", [])) == 0


def test_manipulation_indicating_artifact() -> None:
    """Artifact flagging manipulation_indicated produces a finding."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "copymove.mask": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {},
            "summary": {"manipulation_indicated": True, "differences_found": False},
        },
    }
    manifest["artifacts"] = [
        {
            "plugin_id": "copymove.mask",
            "sha256": "deadbeef",
            "manipulation_indicated": True,
            "description": "Copy-move region localized",
        }
    ]
    report = build_report(manifest)
    grouped = report.findings_by_category
    assert len(grouped.get("manipulation_indicated", [])) >= 1
    assert report.summary.assessment == "manipulation_indicated"


def test_measured_difference_artifact() -> None:
    """An artifact that explicitly flags differences_found produces a differences_found finding."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "comparison.ssim": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {},
            "summary": {"manipulation_indicated": False, "differences_found": True},
        },
    }
    manifest["artifacts"] = [
        {
            "plugin_id": "comparison.ssim",
            "sha256": "cafebeef",
            "differences_found": True,
            "description": "Measured pixel differences in overlap region",
        }
    ]
    report = build_report(manifest)
    grouped = report.findings_by_category
    assert len(grouped.get("differences_found", [])) >= 1
    assert report.summary.assessment == "differences_found"


def test_anomaly_score_never_creates_confirmed_finding() -> None:
    """A raw anomaly_score above 0.5 never produces a confirmed_difference finding."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "compression.ela": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {},
            "summary": {"manipulation_indicated": False, "differences_found": False},
        },
    }
    manifest["artifacts"] = [
        {
            "plugin_id": "compression.ela",
            "sha256": "deadbeef",
            "anomaly_score": 0.95,
            "description": "High ELA anomaly score",
        }
    ]
    report = build_report(manifest)
    # anomaly_score alone should NOT create a confirmed_difference finding
    assert len(report.findings_by_category.get("differences_found", [])) == 0
    assert len(report.findings_by_category.get("manipulation_indicated", [])) == 0
    assert report.summary.assessment == "no_indicators_found_with_sufficient_coverage"


def test_no_detectors() -> None:
    """A NO_DETECTORS run produces a no_detectors assessment."""
    manifest = _base_manifest()
    manifest["status"] = "NO_DETECTORS"
    manifest["executions"] = {}
    manifest["artifacts"] = []
    manifest["blocked_reasons"] = []
    report = build_report(manifest)
    assert report.summary.assessment == "no_detectors"
    assert "no forensic detectors" in " ".join(report.summary.reasons).lower()


def test_blocked() -> None:
    """A BLOCKED run produces a blocked assessment."""
    manifest = _base_manifest()
    manifest["status"] = "BLOCKED"
    manifest["executions"] = {}
    manifest["artifacts"] = []
    manifest["blocked_reasons"] = ["preflight failed: missing decoders"]
    report = build_report(manifest)
    assert report.summary.assessment == "blocked"


def test_findings_have_traceability() -> None:
    """Every finding references manifest paths and/or artifact hashes."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "copymove.matching": {
            "state": "failed",
            "failure_category": "timeout",
            "message": "keypoint matching exceeded time limit",
            "config": {},
            "summary": {},
        },
    }
    manifest["artifacts"] = [
        {
            "plugin_id": "copymove.mask",
            "sha256": "deadbeef",
            "manipulation_indicated": True,
            "description": "Copy-move region localized",
        }
    ]
    report = build_report(manifest)
    for finding in report.findings:
        assert finding.manifest_path or finding.artifact_sha256, (
            f"finding {finding.title} has no traceability"
        )


def test_findings_by_category() -> None:
    """Findings are grouped into the new categories."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "copymove.matching": {
            "state": "failed",
            "failure_category": "timeout",
            "message": "timeout",
            "config": {},
            "summary": {},
        },
    }
    manifest["artifacts"] = [
        {
            "plugin_id": "copymove.mask",
            "sha256": "deadbeef",
            "manipulation_indicated": True,
            "description": "Copy-move region localized",
        }
    ]
    report = build_report(manifest)
    grouped = report.findings_by_category
    assert "manipulation_indicated" in grouped
    assert "differences_found" in grouped
    assert "unavailable_evidence" in grouped


def test_render_html_deterministic() -> None:
    """Rendering the same report twice gives the same HTML."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "metadata.exif": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {},
            "summary": {"manipulation_indicated": False, "differences_found": False},
        },
    }
    report = build_report(manifest)
    html1 = render_html(report)
    html2 = render_html(report)
    assert html1 == html2
    assert "run-123" in html1
    assert "PhotoProof Forensic Report" in html1


def test_render_json_deterministic() -> None:
    """Rendering the same report twice gives the same JSON."""
    manifest = _base_manifest()
    report = build_report(manifest)
    json1 = render_json(report)
    json2 = render_json(report)
    assert json1 == json2
    assert '"run_id": "run-123"' in json1


def test_no_authentic_verdict_possible() -> None:
    """No code path can produce an 'authentic' assessment."""
    # Test all status values
    for status in ["COMPLETED", "NO_DETECTORS", "BLOCKED", "ABORTED", "INCOMPLETE", "UNKNOWN"]:
        manifest = _base_manifest()
        manifest["status"] = status
        report = build_report(manifest)
        assert report.summary.assessment != "authentic", (
            f"status={status} produced 'authentic' assessment"
        )

    # Test COMPLETED with all combinations of states
    for state in ["completed", "failed", "skipped", "dependency_unavailable"]:
        manifest = _base_manifest()
        manifest["executions"] = {
            "test.detector": {
                "state": state,
                "failure_category": None,
                "message": None,
                "config": {},
                "summary": {},
            },
        }
        report = build_report(manifest)
        assert report.summary.assessment != "authentic", (
            f"state={state} produced 'authentic' assessment"
        )


def test_insufficient_coverage_is_inconclusive() -> None:
    """A COMPLETED run with no completed detectors is inconclusive."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "detector.a": {
            "state": "failed",
            "failure_category": "error",
            "message": "boom",
            "config": {},
            "summary": {},
        },
        "detector.b": {
            "state": "skipped",
            "failure_category": "dependency_unavailable",
            "message": "missing dep",
            "config": {},
            "summary": {},
        },
    }
    report = build_report(manifest)
    assert report.summary.assessment == "inconclusive"


def test_report_no_suspected_manipulation_category() -> None:
    """The old 'suspected_manipulation' category no longer exists."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "copymove.matching": {
            "state": "failed",
            "failure_category": "timeout",
            "message": "timeout",
            "config": {},
            "summary": {},
        },
    }
    report = build_report(manifest)
    grouped = report.findings_by_category
    assert "suspected_manipulation" not in grouped
    assert "confirmed_difference" not in grouped


def test_report_limitations_mention_uncalibrated_scores() -> None:
    """Limitations always note that heuristic scores are not calibrated probabilities."""
    manifest = _base_manifest()
    report = build_report(manifest)
    limitations_text = " ".join(report.limitations)
    assert "calibrated probability" in limitations_text
    assert "indicative, not conclusive" in limitations_text


def test_malformed_manifest_raises() -> None:
    """A non-dict manifest raises ValueError."""
    with pytest.raises(ValueError):
        build_report("not a dict")  # type: ignore[arg-type]


def test_missing_run_id_raises() -> None:
    """A manifest without run_id raises ValueError."""
    with pytest.raises(ValueError):
        build_report({"status": "COMPLETED"})  # type: ignore[arg-type]


def test_html_does_not_contain_authentic() -> None:
    """Rendered HTML never contains the word 'authentic' as a verdict."""
    manifest = _base_manifest()
    manifest["executions"] = {
        "metadata.exif": {
            "state": "completed",
            "failure_category": None,
            "message": None,
            "config": {},
            "summary": {"manipulation_indicated": False, "differences_found": False},
        },
    }
    report = build_report(manifest)
    html = render_html(report)
    assert "authentic" not in html.lower()
