"""Tests for the historical run replay feature (PP-054).

Covers replay of a completed run, environment verification mismatch detection,
and fingerprint comparison.
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor
from photoproof.core.controller import AnalysisController
from photoproof.core.replay import ReplayResult, ReplayService, replay_format_text


def _create_run(app: Any) -> str:
    """Create a real analysis run with stored evidence and return its run_id."""
    controller = AnalysisController(app)

    # Create a small JPEG file as evidence
    img = Image.new("RGB", (10, 10), color="red")
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    data = buf.getvalue()

    # Write to temp file and ingest
    with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)

    try:
        ingested, _ = app.ingestion().ingest_path(tmp_path, role="target")
    finally:
        tmp_path.unlink(missing_ok=True)

    request = AnalysisRequest(
        target=InputDescriptor(
            role="target",
            sha256=ingested.sha256,
            size=ingested.size,
            media_format=ingested.media_format,
        )
    )
    result = controller.analyze(request)
    return result.run_id


def test_replay_format_text_queued() -> None:
    """replay_format_text produces readable output for a failed replay."""
    result = ReplayResult(
        original_run_id="abc123",
        replay_run_id=None,
        fingerprints_match=False,
        diff=None,
        environment_match=False,
        environment_diffs=["plugin demo.source: implementation digest changed"],
        manifest_path=None,
        error="cannot load manifest",
    )
    text = replay_format_text(result)
    assert "Replay of run abc123" in text
    assert "status: failed" in text
    assert "environment match: False" in text
    assert "fingerprints match: False" in text
    assert "cannot load manifest" in text


def test_replay_format_text_matched() -> None:
    """replay_format_text shows readable output when fingerprints match."""
    result = ReplayResult(
        original_run_id="run-001",
        replay_run_id="run-002",
        fingerprints_match=True,
        diff={},
        environment_match=True,
        environment_diffs=[],
        manifest_path=str(Path("tmp") / "ARE" / "manifests" / "run-002.json"),
        error=None,
    )
    text = replay_format_text(result)
    assert "status: replayed" in text
    assert "replay run ID: run-002" in text
    assert "environment match: True" in text
    assert "fingerprints match: True" in text


def test_replay_format_text_with_diff() -> None:
    """replay_format_text shows diff details when fingerprints differ."""
    result = ReplayResult(
        original_run_id="run-001",
        replay_run_id="run-002",
        fingerprints_match=False,
        diff={
            "outputs": {
                "outputs": (
                    {"key": "old"},
                    {"key": "new"},
                )
            }
        },
        environment_match=True,
        environment_diffs=[],
        manifest_path=None,
        error=None,
    )
    text = replay_format_text(result)
    assert "fingerprints match: False" in text
    assert "outputs:" in text
    assert "{'key': 'old'}" in text
    assert "{'key': 'new'}" in text


def test_replay_nonexistent_run(make_app: Any) -> None:
    """Replaying a non-existent run returns an error result."""
    app = make_app()
    try:
        service = ReplayService(app)
        result = service.replay("nonexistent-run-id")
        assert result.original_run_id == "nonexistent-run-id"
        assert result.replay_run_id is None
        assert result.error is not None
        assert "not found" in result.error or "cannot load manifest" in result.error
    finally:
        app.stop()


def test_replay_verify_only_returns_environment(make_app: Any) -> None:
    """--verify-only returns environment info without re-executing."""
    app = make_app()
    try:
        run_id = _create_run(app)

        # Now replay with verify_only
        service = ReplayService(app)
        replay_result = service.replay(run_id, verify_only=True)
        assert replay_result.original_run_id == run_id
        assert replay_result.replay_run_id is None
        # Environment should match (same app instance)
        assert replay_result.environment_match is True
    finally:
        app.stop()


def test_replay_full_cycle(make_app: Any) -> None:
    """Full replay cycle: run → replay → fingerprints match."""
    app = make_app()
    try:
        original_run_id = _create_run(app)

        # Replay it
        service = ReplayService(app)
        replay_result = service.replay(original_run_id)

        assert replay_result.original_run_id == original_run_id
        assert replay_result.replay_run_id is not None
        assert replay_result.replay_run_id != original_run_id
        # Same environment → fingerprints should match
        assert replay_result.environment_match is True
        assert replay_result.fingerprints_match is True
        assert replay_result.error is None
        assert replay_result.manifest_path is not None
    finally:
        app.stop()


def test_replay_different_environment_detected(make_app: Any) -> None:
    """Replay with modified plugin metadata reports environment mismatch."""
    app = make_app()
    try:
        original_run_id = _create_run(app)

        # Modify a plugin's implementation digest to simulate environment change
        for plugin in app.registry:
            if plugin.metadata.id == "demo.source":
                # Simulate a changed implementation
                object.__setattr__(
                    plugin,
                    "implementation_sha256",
                    "0" * 64,
                )

        # Replay - should detect environment mismatch
        service = ReplayService(app)
        replay_result = service.replay(original_run_id)

        assert replay_result.environment_match is False
        assert len(replay_result.environment_diffs) > 0
        assert "demo.source" in str(replay_result.environment_diffs)
    finally:
        app.stop()


def test_replay_manifest_diff_categories(make_app: Any) -> None:
    """Replay manifest diff is empty when fingerprints match (same environment)."""
    app = make_app()
    try:
        original_run_id = _create_run(app)

        # Replay
        service = ReplayService(app)
        replay_result = service.replay(original_run_id)

        assert replay_result.replay_run_id is not None
        # Fingerprints should match (same environment, same code)
        assert replay_result.fingerprints_match is True
        # No diff when fingerprints match
        assert replay_result.diff == {} or replay_result.diff is None
    finally:
        app.stop()
