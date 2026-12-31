"""Tests for AnalysisController.submit() — durable job queue submission.

Covers profile resolution, idempotency, run_id consistency between submit
and worker execution, event ordering (RUN_CREATED after durable submission),
and blacklist override authorisation.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from photoproof.contracts.analysis import AnalysisRequest, AnalysisResult, InputDescriptor
from photoproof.contracts.enums import RunStatus
from photoproof.contracts.events import EventType
from photoproof.contracts.exceptions import InputRejectedError, PolicyError
from photoproof.core.bootstrap import Application
from photoproof.core.config.policy import BlacklistOverride, OverrideOrigin
from photoproof.core.controller import AnalysisController
from photoproof.core.services.jobs import JobQueue

TARGET = InputDescriptor(role="target", sha256="a" * 64, size=10)
REFERENCE = InputDescriptor(role="reference", sha256="b" * 64, size=10)
Factory = Callable[..., Application]


def _submit(app: Application, **fields: object) -> AnalysisResult:
    override = fields.pop("override", None)
    request = AnalysisRequest(target=TARGET, **fields)
    return AnalysisController(app).submit(request, override=override)


def test_submit_returns_queued(make_app: Factory) -> None:
    """submit() returns QUEUED with a run_id and no manifest path."""
    app = make_app()
    result = _submit(app)
    assert result.status is RunStatus.QUEUED
    assert isinstance(result.run_id, str) and len(result.run_id) > 0
    assert result.manifest_path is None
    assert result.plugins == ()
    assert result.outputs == {}
    assert result.cache_hit is False


def test_submit_emits_run_created(make_app: Factory) -> None:
    """RUN_CREATED is emitted exactly once, after durable queue submission."""
    app = make_app()
    seen: list[EventType] = []
    app.bus.subscribe(lambda e: seen.append(e.type))
    _submit(app)
    assert EventType.RUN_CREATED in seen
    # RUN_CREATED must be the only run-level event (no RUN_STARTED yet)
    assert seen.count(EventType.RUN_CREATED) == 1
    assert EventType.RUN_STARTED not in seen


def test_submit_creates_database_run_record(make_app: Factory) -> None:
    """RUN_CREATED persists a run record in the database."""
    app = make_app()
    result = _submit(app)
    db = app.database()
    run = db.get_run(result.run_id)
    assert run is not None
    assert run["status"] == "CREATED"


def test_submit_idempotent_same_job(make_app: Factory) -> None:
    """Same request submitted twice returns the same run_id and job."""
    app = make_app()
    first = _submit(app)
    second = _submit(app)
    assert first.run_id == second.run_id
    assert first.status is RunStatus.QUEUED
    assert second.status is RunStatus.QUEUED

    # Underlying job queue also deduplicates: same request content = same client_token
    # = same job_id. Different client token creates a different job.
    queue = JobQueue(app.database(), app.settings.jobs)
    request = AnalysisRequest(target=TARGET)
    job_id_1 = queue.submit(request, "client-x")
    job_id_2 = queue.submit(request, "client-x")
    assert job_id_1 == job_id_2

    job_id_3 = queue.submit(request, "client-y")
    assert job_id_3 != job_id_1


def test_submit_comparison_requires_reference(make_app: Factory, app_root: Path) -> None:
    """Comparison profile without a reference image is rejected."""
    from helpers import write_profile

    write_profile(
        app_root,
        "comparison",
        mode="comparison",
        required_plugins=["demo.comparison"],
        required_outputs=[],
    )
    app = make_app()
    with pytest.raises(InputRejectedError, match="requires a reference"):
        _submit(app, profile="comparison")


def test_submit_single_rejects_reference(make_app: Factory, app_root: Path) -> None:
    """Single-image profile with a reference image is rejected."""
    from helpers import write_profile

    write_profile(
        app_root,
        "strict",
        mode="single",
        required_plugins=["demo.source"],
        required_outputs=[],
    )
    app = make_app()
    with pytest.raises(InputRejectedError, match="does not accept"):
        _submit(app, profile="strict", reference=REFERENCE)


def test_submit_blacklist_override_is_audited(make_app: Factory, app_root: Path) -> None:
    """Authorized blacklist bypass emits POLICY_OVERRIDE."""
    from helpers import update_settings

    update_settings(
        app_root,
        plugins={"blacklist": ["demo.source"]},
        features={"flags": {"plugin.demo.source": True}},
    )
    app = make_app()
    seen: list[EventType] = []
    app.bus.subscribe(lambda e: seen.append(e.type))
    result = _submit(app, override=BlacklistOverride(OverrideOrigin.LOCAL_CLI))
    assert result.status is RunStatus.QUEUED
    assert EventType.POLICY_OVERRIDE in seen
    assert EventType.RUN_CREATED in seen


def test_submit_web_origin_cannot_bypass(make_app: Factory, app_root: Path) -> None:
    """Web origin blacklist bypass is rejected."""
    from helpers import update_settings

    update_settings(app_root, plugins={"blacklist": ["demo.source"]})
    app = make_app()
    with pytest.raises(PolicyError):
        _submit(app, override=BlacklistOverride(OverrideOrigin.WEB))


def test_submit_run_id_consistency_with_worker(make_app: Factory) -> None:
    """The worker uses the same run_id that submit() generated.

    The run_id is embedded in the request via model_copy, so when the worker
    deserializes the job payload and calls analyze(), it uses the same run_id.
    """
    app = make_app()
    result = _submit(app)
    run_id = result.run_id

    # Verify the job was durably stored with this run_id embedded in the payload
    db = app.database()
    queue = JobQueue(db, app.settings.jobs)
    job = queue.claim("worker-test")
    assert job is not None
    assert job.request.run_id == run_id

    # Complete the job so it doesn't block future claims
    queue.complete(job.job_id, claim=job)

    # Now run analyze() directly with the same run_id to confirm it uses it
    request = AnalysisRequest(target=TARGET, run_id=run_id)
    analyze_result = AnalysisController(app).analyze(request)
    assert analyze_result.run_id == run_id


def test_submit_no_detectors(make_app: Factory) -> None:
    """submit() with no detectors installed returns QUEUED (worker will resolve)."""
    app = make_app("mockplugins.none")
    result = _submit(app)
    assert result.status is RunStatus.QUEUED


def test_submit_run_created_before_queue_submission(make_app: Factory) -> None:
    """RUN_CREATED is only emitted after the job is durably submitted.

    If queue submission fails, no RUN_CREATED event should be observable.
    This is tested indirectly: submit succeeds, so RUN_CREATED is emitted.
    A failure-injection test would mock the queue to raise and verify no
    event is emitted — covered by test_submit_queue_failure_no_event.
    """
    app = make_app()
    seen: list[EventType] = []
    app.bus.subscribe(lambda e: seen.append(e.type))
    _submit(app)
    # RUN_CREATED must appear in the event stream
    assert EventType.RUN_CREATED in seen


def test_submit_queue_failure_no_event(make_app: Factory, monkeypatch: pytest.MonkeyPatch) -> None:
    """If queue submission fails, no RUN_CREATED event is emitted.

    The durable queue submission happens before RUN_CREATED, so a failure
    leaves no observable creation event for a job that was never persisted.
    """
    app = make_app()
    seen: list[EventType] = []
    app.bus.subscribe(lambda e: seen.append(e.type))

    def failing_submit(self: object, request: AnalysisRequest, client_token: str) -> str:  # type: ignore[no-untyped-def]
        raise RuntimeError("queue is down")

    monkeypatch.setattr(JobQueue, "submit", failing_submit)

    with pytest.raises(RuntimeError, match="queue is down"):
        _submit(app)

    # No RUN_CREATED should have been emitted
    assert EventType.RUN_CREATED not in seen
