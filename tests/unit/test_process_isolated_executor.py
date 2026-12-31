"""Tests for ProcessIsolatedExecutor (#52).

Tests process isolation, timeout enforcement, crash recovery, cancellation
and graceful shutdown of the process-isolated plugin executor.

Plugins bake their behaviour into their processor module so the spawned child
can import it directly without relying on shared parent state.
"""

from __future__ import annotations

import multiprocessing as mp
import uuid
from pathlib import Path

from photoproof.contracts.enums import ExecutionState as S
from photoproof.contracts.enums import FailureCategory, RunStatus
from photoproof.core.config.policy import DecisionSource, PolicyDecision
from photoproof.core.config.validator import Profile
from photoproof.core.events.bus import EventBus
from photoproof.core.pipeline.discovery import DiscoveredPlugin
from photoproof.core.pipeline.executor import ProcessIsolatedExecutor
from photoproof.core.pipeline.planner import ExecutionPlan, plan
from photoproof.core.pipeline.registry import PluginRegistry


def _make_meta(
    pid: str,
    *,
    priority: int = 10,
    required: bool = False,
    inputs: tuple[str, ...] | None = None,
    requires: tuple[str, ...] | None = None,
    after: tuple[str, ...] | None = None,
    supported_formats: tuple[str, ...] | None = None,
    entry_point: str = "processor:run",
) -> dict:
    base = {
        "id": pid,
        "name": pid,
        "description": "test plugin",
        "version": "1.0.0",
        "api_version": "1.0.0",
        "priority": priority,
        "outputs": [pid + ".out"],
        "entry_point": entry_point,
    }
    if inputs is not None:
        base["inputs"] = inputs
    if requires is not None:
        base["requires"] = requires
    if after is not None:
        base["after"] = after
    if supported_formats is not None:
        base["supported_formats"] = supported_formats
    return base


def _make_registry(
    tmp_path: Path,
    *plugins: tuple,  # (plugin_id, behaviour_code) or (plugin_id, behaviour_code, meta_overrides)
) -> PluginRegistry:
    """Create a plugin registry with behaviour baked into each processor module."""
    root_name = f"test_plugins_{uuid.uuid4().hex[:8]}"
    base = tmp_path / "plugin_roots" / root_name
    base.mkdir(parents=True)
    (base / "__init__.py").write_text("")
    entries = []
    for index, plugin_spec in enumerate(plugins):
        if len(plugin_spec) == 2:
            pid, behaviour_code = plugin_spec
            overrides = {}
        else:
            pid, behaviour_code, overrides = plugin_spec
        directory = base / f"p{index}"
        directory.mkdir()
        (directory / "__init__.py").write_text("")
        (directory / "processor.py").write_text(behaviour_code)
        raw = _make_meta(pid, entry_point="processor:run", **(overrides or {}))
        entries.append(DiscoveredPlugin(f"{root_name}.p{index}", index, raw, directory))
    import sys

    if str(base.parent) not in sys.path:
        sys.path.insert(0, str(base.parent))
    return PluginRegistry(entries, host_api="1.0.0")


def _setup(
    tmp_path: Path,
    settings,
    *plugins: tuple[str, str, dict | None],
    required: tuple[str, ...] = (),
) -> ExecutionPlan:
    registry = _make_registry(tmp_path, *plugins)
    decisions = {p.id: PolicyDecision(p.id, True, DecisionSource.DEFAULT, "") for p in registry}
    profile = Profile(name="t", description="t", mode="single", required_plugins=required)
    return plan(registry, decisions, profile=profile, settings=settings)


def _states(report) -> dict[str, S]:
    return {pid: ex.state for pid, ex in report.executions.items()}


def _make_executor(
    tmp_path: Path,
    settings,
    default_timeout_seconds: float | None = None,
    on_required_failure: str | None = None,
    **kwargs,
) -> ProcessIsolatedExecutor:
    return ProcessIsolatedExecutor(
        bus=EventBus(),
        on_required_failure=on_required_failure or settings.failure_policy.on_required_failure,
        default_timeout_seconds=default_timeout_seconds
        or settings.scheduling.default_plugin_timeout_seconds,
        app_root=tmp_path,
        **kwargs,
    )


def _run(
    tmp_path: Path,
    settings,
    *plugins: tuple,
    run_inputs: dict | None = None,
    required: tuple[str, ...] = (),
    default_timeout_seconds: float | None = None,
    on_required_failure: str | None = None,
    **executor_kwargs,
):
    execution_plan = _setup(tmp_path, settings, *plugins, required=required)
    executor = _make_executor(
        tmp_path,
        settings,
        default_timeout_seconds=default_timeout_seconds,
        on_required_failure=on_required_failure,
        **executor_kwargs,
    )
    report = executor.execute(
        execution_plan,
        run_id="r1",
        run_inputs=run_inputs or {"input.target": {"sha256": "0" * 64}},
        invoke=lambda *_: {},
    )
    return report, execution_plan


def _success_code(pid: str, output_value: object) -> str:
    return f"""def run(ctx):
    return {{"{pid}.out": {output_value!r}}}
"""


def _raise_code(exc: str = 'RuntimeError("boom")') -> str:
    return f"""def run(ctx):
    raise {exc}
"""


def test_process_isolated_executor_basic_success(tmp_path: Path, settings) -> None:
    """A plugin runs successfully in an isolated child process."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.a", _success_code("p.a", {"from": "p.a"})),
        ("p.b", _success_code("p.b", {"from": "p.b"})),
    )
    assert _states(report) == {"p.a": S.SUCCESS, "p.b": S.SUCCESS}
    assert report.outputs["p.b.out"] == {"from": "p.b"}
    assert report.status(_plan.required) is RunStatus.COMPLETED


def test_process_isolated_executor_crash_recovery(tmp_path: Path, settings) -> None:
    """A plugin that raises in the child is reported as FAILED, not a host crash."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.crash", _raise_code()),
    )
    assert _states(report) == {"p.crash": S.FAILED}
    assert report.executions["p.crash"].failure_category is FailureCategory.EXCEPTION
    assert report.status(_plan.required) is RunStatus.INCOMPLETE


def test_process_isolated_executor_timeout(tmp_path: Path, settings) -> None:
    """A plugin that exceeds its timeout is terminated and reported as TIMEOUT."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.slow", "import time\ndef run(ctx):\n    time.sleep(10)\n    return {}"),
        ("p.fast", _success_code("p.fast", 1)),
        default_timeout_seconds=0.1,
    )
    assert _states(report) == {"p.slow": S.TIMEOUT, "p.fast": S.ABORTED}
    assert report.aborted is True


def test_process_isolated_executor_required_failure_aborts(tmp_path: Path, settings) -> None:
    """A required plugin failure aborts remaining plugins."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.a", _raise_code()),
        ("p.b", _success_code("p.b", 1)),
        ("p.c", _success_code("p.c", 2)),
        required=("p.a",),
    )
    assert _states(report) == {"p.a": S.FAILED, "p.b": S.ABORTED, "p.c": S.ABORTED}
    assert report.executions["p.b"].failure_category is FailureCategory.ABORTED_BY_POLICY
    assert report.status(_plan.required) is RunStatus.ABORTED


def test_process_isolated_executor_degrade_policy(tmp_path: Path, settings) -> None:
    """With degrade policy, non-required plugins continue after a required failure."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.a", _raise_code()),
        ("p.b", _success_code("p.b", 1)),
        required=("p.a",),
        on_required_failure="degrade",
    )
    assert _states(report) == {"p.a": S.FAILED, "p.b": S.SUCCESS}
    assert report.status(_plan.required) is RunStatus.INCOMPLETE


def test_process_isolated_executor_skipped_dependency(tmp_path: Path, settings) -> None:
    """A plugin whose dependency failed is SKIPPED."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.a", _raise_code()),
        ("p.b", _success_code("p.b", 1), {"requires": ("p.a",)}),
        ("p.c", _success_code("p.c", 2)),
    )
    assert _states(report) == {"p.a": S.FAILED, "p.b": S.SKIPPED, "p.c": S.SUCCESS}


def test_process_isolated_executor_invalid_output(tmp_path: Path, settings) -> None:
    """A plugin returning invalid outputs is reported as INVALID_OUTPUT."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.a", 'def run(ctx):\n    return {"wrong.name": 1}'),
        ("p.b", _success_code("p.b", 1)),
    )
    assert report.executions["p.a"].failure_category is FailureCategory.INVALID_OUTPUT
    assert _states(report) == {"p.a": S.FAILED, "p.b": S.SUCCESS}


def test_process_isolated_executor_graceful_shutdown(tmp_path: Path, settings) -> None:
    """Executor terminates any remaining child processes on completion."""
    import multiprocessing as mp

    report, _plan = _run(
        tmp_path,
        settings,
        ("p.a", _success_code("p.a", 1)),
        ("p.b", _success_code("p.b", 2)),
    )
    assert _states(report) == {"p.a": S.SUCCESS, "p.b": S.SUCCESS}
    assert not any(p.is_alive() for p in mp.active_children())


def test_process_isolated_executor_not_applicable(tmp_path: Path, settings) -> None:
    """NotApplicableError in the child is reported as NOT_APPLICABLE."""
    report, _plan = _run(
        tmp_path,
        settings,
        (
            "p.a",
            (
                "from photoproof.contracts.exceptions import NotApplicableError\n"
                'def run(ctx):\n    raise NotApplicableError("not for this")'
            ),
        ),
        ("p.cmp", _success_code("p.cmp", 1), {"inputs": ("input.reference",)}),
    )
    assert _states(report) == {"p.a": S.NOT_APPLICABLE, "p.cmp": S.NOT_APPLICABLE}
    assert report.status(_plan.required) is RunStatus.COMPLETED


def test_process_isolated_executor_multiple_plugins_sequential(tmp_path: Path, settings) -> None:
    """Multiple plugins run sequentially, each in its own child process."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.a", _success_code("p.a", 1)),
        ("p.b", _success_code("p.b", 2)),
        ("p.c", _success_code("p.c", 3)),
    )
    assert _states(report) == {"p.a": S.SUCCESS, "p.b": S.SUCCESS, "p.c": S.SUCCESS}
    assert report.outputs["p.a.out"] == 1
    assert report.outputs["p.b.out"] == 2
    assert report.outputs["p.c.out"] == 3


def test_process_isolated_executor_timeout_cleanup(tmp_path: Path, settings) -> None:
    """Timeout cleans up all child processes."""
    report, _plan = _run(
        tmp_path,
        settings,
        ("p.slow", "import time\ndef run(ctx):\n    time.sleep(10)\n    return {}"),
        ("p.fast", _success_code("p.fast", 1)),
        default_timeout_seconds=0.1,
    )
    assert _states(report) == {"p.slow": S.TIMEOUT, "p.fast": S.ABORTED}
    assert report.aborted is True
    assert not any(p.is_alive() for p in mp.active_children())
