"""Plugin executors.

``Executor`` is the interface a future process-isolated or parallel executor will
implement. ``SequentialExecutor`` is the only implementation: it runs plugins one at
a time in plan order, enforces dependency semantics and the failure policy, and
publishes an event for every state change, so instrumentation never depends on
plugin authors.
"""

import contextlib
import importlib
import json
import logging
import multiprocessing as mp
import threading
import traceback as tb
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np

from photoproof.contracts.artifacts import ArtifactRef
from photoproof.contracts.enums import ExecutionState as S
from photoproof.contracts.enums import FailureCategory, RunStatus
from photoproof.contracts.events import EventType
from photoproof.contracts.exceptions import (
    ConfigurationError,
    EventDeliveryError,
    NotApplicableError,
    PluginLoadError,
)
from photoproof.contracts.execution import UpstreamOutputStatus, UpstreamStatus
from photoproof.contracts.plugins import PluginContext as _PluginContext
from photoproof.core.cache import PluginCache
from photoproof.core.cache.plugin_cache import CacheKeyComponents
from photoproof.core.config.loader import load_plugin_config
from photoproof.core.events.bus import EventBus
from photoproof.core.pipeline.planner import ExecutionPlan
from photoproof.core.pipeline.registry import RegisteredPlugin
from photoproof.core.pipeline.scheduler import PluginExecution
from photoproof.core.storage.store import canonical_json, sha256_bytes

# (plugin, declared inputs) -> raw outputs. Supplied by the controller, which owns
# configuration, storage and the plugin context.
Invoke = Callable[[RegisteredPlugin, Mapping[str, object]], Mapping[str, object]]


# Outputs are embedded in manifests and cache entries; bulk data belongs in artifacts.
MAX_OUTPUT_BYTES = 1 << 20


class InvalidOutputError(Exception):
    pass


def event_for(state: S, *, started: bool) -> EventType:
    """The event published when a plugin reaches terminal ``state``."""
    if state is S.SUCCESS:
        return EventType.PLUGIN_COMPLETED
    if state in {S.FAILED, S.TIMEOUT} or (state is S.ABORTED and started):
        return EventType.PLUGIN_FAILED
    return EventType.PLUGIN_SKIPPED


class _Timeout(Exception):
    pass


@dataclass
class ExecutionReport:
    executions: dict[str, PluginExecution]
    outputs: dict[str, object] = field(default_factory=dict)
    aborted: bool = False
    preflight_satisfied: set[str] = field(default_factory=set)

    def status(self, required: frozenset[str]) -> RunStatus:
        if self.aborted:
            return RunStatus.ABORTED
        for pid, ex in self.executions.items():
            if ex.state is S.SUCCESS:
                continue
            if ex.state is S.NOT_APPLICABLE and (
                pid not in required or pid in self.preflight_satisfied
            ):
                continue
            return RunStatus.INCOMPLETE
        return RunStatus.COMPLETED


class Executor(Protocol):
    def execute(
        self,
        plan: ExecutionPlan,
        *,
        run_id: str,
        run_inputs: Mapping[str, object],
        invoke: Invoke,
        unavailable: Mapping[str, str] | None = None,
    ) -> ExecutionReport: ...


def _jsonable(value: object) -> object:
    """Replace every ArtifactRef, at any depth, with its JSON form.

    A summary output may embed the reference of the artifact it describes; the
    manifest must stay JSON, so nested references are converted too.
    """
    if isinstance(value, ArtifactRef):
        return {"artifact": value.model_dump(mode="json")}
    if isinstance(value, Mapping):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    return value


def normalize_outputs(plugin: RegisteredPlugin, raw: object) -> dict[str, object]:
    """Enforce the declared output contract; return JSON-compatible values."""
    if not isinstance(raw, Mapping):
        raise InvalidOutputError(f"expected a mapping of outputs, got {type(raw).__name__}")
    declared, produced = set(plugin.metadata.outputs), set(raw)
    if declared != produced:
        raise InvalidOutputError(
            f"outputs {sorted(produced)} do not match declared outputs {sorted(declared)}"
        )
    normalized: dict[str, object] = {}
    for name in sorted(raw):
        try:
            normalized[name] = json.loads(json.dumps(_jsonable(raw[name]), allow_nan=False))
        except (TypeError, ValueError) as error:
            raise InvalidOutputError(
                f"output {name!r} is not JSON-serializable: {error}"
            ) from error
    size = len(json.dumps(normalized))
    if size > MAX_OUTPUT_BYTES:
        raise InvalidOutputError(
            f"outputs are {size} bytes (limit {MAX_OUTPUT_BYTES}); store bulk data with "
            "ctx.write_artifact and return the ArtifactRef"
        )
    return normalized


def _unsupported_format(plugin: RegisteredPlugin, run_inputs: Mapping[str, object]) -> str | None:
    """Why this plugin cannot run on these inputs' formats, or ``None`` if it can.

    A plugin with no declared formats is format-independent. An input whose format is unknown
    cannot be confirmed as supported, so it does not run the plugin.
    """
    supported = plugin.metadata.supported_formats
    if not supported:
        return None
    declared = [n for n in plugin.metadata.inputs if n in ("input.target", "input.reference")]
    media = set(plugin.metadata.inputs)
    if media & {"input.original_bytes", "image.decoded", "image.working", "image.geometry"}:
        declared.append("input.target")
    if media & {"image.reference_decoded", "image.reference_working", "image.reference_geometry"}:
        declared.append("input.reference")
    for name in declared or ["input.target"]:
        descriptor = run_inputs.get(name)
        found = descriptor.get("media_format") if isinstance(descriptor, Mapping) else None
        if found not in supported:
            return f"{name} has format {found or 'unknown'}; plugin supports {', '.join(supported)}"
    return None


def _call_with_timeout(func: Callable[[], object], timeout: float, name: str) -> object:
    # ponytail: an in-process thread cannot be killed; a timed-out plugin keeps running
    # in the background until the process exits. Process isolation is a backlog item.
    box: dict[str, object] = {}

    def target() -> None:
        try:
            box["result"] = func()
        except BaseException as error:  # noqa: BLE001 - re-raised in the calling thread
            box["error"] = error

    thread = threading.Thread(target=target, name=f"plugin:{name}", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise _Timeout
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box["result"]


class SequentialExecutor:
    def __init__(
        self,
        *,
        bus: EventBus,
        on_required_failure: Literal["abort", "degrade"],
        default_timeout_seconds: float,
        plugin_cache: PluginCache | None = None,
        decoder_versions: Mapping[str, str] | None = None,
        seed: int = 0,
    ) -> None:
        self._bus = bus
        self._on_required_failure = on_required_failure
        self._default_timeout = default_timeout_seconds
        self._plugin_cache = plugin_cache
        self._decoder_versions = dict(decoder_versions or {})
        self._seed = seed

    def execute(
        self,
        plan: ExecutionPlan,
        *,
        run_id: str,
        run_inputs: Mapping[str, object],
        invoke: Invoke,
        unavailable: Mapping[str, str] | None = None,
    ) -> ExecutionReport:
        report = ExecutionReport({pid: PluginExecution(pid) for pid in plan.order})
        reasons = unavailable or {}
        abort_category: FailureCategory | None = None
        for position, pid in enumerate(plan.order):
            ex = report.executions[pid]
            plugin = plan.nodes[pid]
            meta = plugin.metadata
            plugin_run_inputs = run_inputs
            if "pipeline.upstream_status" in (*meta.inputs, *meta.optional_inputs):
                # A fresh snapshot has no exception text, paths or mutable runtime handles.
                # Optional missing output values stay absent; their actual producer state
                # is available separately, never converted into zero-score evidence.
                producer_states: dict[str, UpstreamOutputStatus] = {}
                for other_id, other in plan.nodes.items():
                    if other_id == pid:
                        continue
                    producer_execution = report.executions[other_id]
                    category = producer_execution.failure_category
                    for output in other.metadata.outputs:
                        producer_states[output] = {
                            "plugin_id": other_id,
                            "state": producer_execution.state.value,
                            "failure_category": None if category is None else category.value,
                        }
                snapshot: UpstreamStatus = {
                    "format_version": 1,
                    "outputs": producer_states,
                    "required_prior_outputs": sorted(
                        output
                        for prior in plan.order[:position]
                        if prior in plan.required
                        for output in plan.nodes[prior].metadata.outputs
                    ),
                }
                plugin_run_inputs = {**run_inputs, "pipeline.upstream_status": snapshot}
            ex.dependency_status = {
                dep: report.executions[dep].state.value
                if dep in report.executions
                else "NOT_PLANNED"
                for dep in (*meta.requires, *meta.after)
            }
            if abort_category is not None:
                self._finish(run_id, ex, S.ABORTED, abort_category, "run aborted before start")
                continue
            preflight = run_inputs.get("comparison.preflight")
            if (
                pid.startswith("comparison.")
                and isinstance(preflight, Mapping)
                and preflight.get("status") == "identical_inputs"
                and preflight.get("identical_bytes") is True
            ):
                self._finish(run_id, ex, S.NOT_APPLICABLE, None, "inputs are identical")
                report.preflight_satisfied.add(pid)
                continue
            failed_deps = [d for d in meta.requires if ex.dependency_status[d] != S.SUCCESS.value]
            if failed_deps:
                detail = ", ".join(f"{d}={ex.dependency_status[d]}" for d in failed_deps)
                self._finish(
                    run_id,
                    ex,
                    S.SKIPPED,
                    FailureCategory.DEPENDENCY_UNAVAILABLE,
                    f"required dependencies did not succeed: {detail}",
                )
            elif {
                "input.reference",
                "image.reference_decoded",
                "image.reference_working",
                "image.reference_geometry",
            } & set(meta.inputs) and "input.reference" not in run_inputs:
                self._finish(run_id, ex, S.NOT_APPLICABLE, None, "no reference image supplied")
            elif (unsupported := _unsupported_format(plugin, plugin_run_inputs)) is not None:
                self._finish(run_id, ex, S.NOT_APPLICABLE, None, unsupported)
            elif missing := _missing_inputs(meta.inputs, plugin_run_inputs, report.outputs):
                detail = "; ".join(
                    reasons.get(name, f"input contract {name!r} is unavailable") for name in missing
                )
                self._finish(run_id, ex, S.SKIPPED, FailureCategory.DEPENDENCY_UNAVAILABLE, detail)
            else:
                input_names = list(meta.inputs)
                for name in meta.optional_inputs:
                    if name in plugin_run_inputs or name in report.outputs:
                        input_names.append(name)
                inputs = {
                    name: _lookup(name, plugin_run_inputs, report.outputs) for name in input_names
                }
                ex.transition(S.READY)
                interrupted = self._run_one(run_id, plugin, ex, inputs, invoke, report)
                if interrupted:
                    abort_category = FailureCategory.INTERRUPTED
                    report.aborted = True
                    continue
            required_failed = pid in plan.required and ex.state is not S.SUCCESS
            if required_failed and self._on_required_failure == "abort":
                abort_category = FailureCategory.ABORTED_BY_POLICY
                report.aborted = True
        return report

    def _run_one(
        self,
        run_id: str,
        plugin: RegisteredPlugin,
        ex: PluginExecution,
        inputs: Mapping[str, object],
        invoke: Invoke,
        report: ExecutionReport,
    ) -> bool:
        """Run one plugin; return True if execution was interrupted."""
        ex.transition(S.RUNNING)
        self._bus.emit(
            EventType.PLUGIN_STARTED,
            run_id=run_id,
            plugin_id=ex.plugin_id,
            data={"state": ex.state.value, "started_at": ex.started_at},
        )
        timeout = plugin.metadata.timeout_seconds or self._default_timeout
        try:
            raw = _call_with_timeout(lambda: invoke(plugin, inputs), timeout, ex.plugin_id)
            outputs = normalize_outputs(plugin, raw)
        except NotApplicableError as error:
            self._finish(run_id, ex, S.NOT_APPLICABLE, None, str(error))
        except _Timeout:
            self._finish(run_id, ex, S.TIMEOUT, FailureCategory.TIMEOUT, f"exceeded {timeout}s")
        except InvalidOutputError as error:
            self._finish(run_id, ex, S.FAILED, FailureCategory.INVALID_OUTPUT, str(error), error)
        except PluginLoadError as error:
            self._finish(run_id, ex, S.FAILED, FailureCategory.LOAD_ERROR, str(error), error)
        except ConfigurationError as error:
            self._finish(run_id, ex, S.FAILED, FailureCategory.CONFIG_ERROR, str(error), error)
        except EventDeliveryError:
            raise  # critical persistence failure: never treat as a plugin failure
        except KeyboardInterrupt as error:
            self._finish(run_id, ex, S.ABORTED, FailureCategory.INTERRUPTED, "interrupted", error)
            return True
        except Exception as error:  # noqa: BLE001 - plugin isolation
            self._finish(run_id, ex, S.FAILED, FailureCategory.EXCEPTION, repr(error), error)
        else:
            report.outputs.update(outputs)
            self._finish(run_id, ex, S.SUCCESS, None, None)
        return False

    def _finish(
        self,
        run_id: str,
        ex: PluginExecution,
        state: S,
        category: FailureCategory | None,
        message: str | None,
        error: BaseException | None = None,
    ) -> None:
        ex.transition(state, category=category, message=message, error=error)
        event = event_for(state, started=ex.started_at is not None)
        self._bus.emit(event, run_id=run_id, plugin_id=ex.plugin_id, data=ex.to_dict())


def _lookup(name: str, run_inputs: Mapping[str, object], outputs: Mapping[str, object]) -> object:
    return run_inputs[name] if name in run_inputs else outputs[name]


def input_digest(value: object) -> str:
    """Compute a deterministic digest of a plugin input contract value.

    NumPy arrays are hashed by their raw bytes; other JSON-compatible values
    are canonicalised before hashing. Raises ``TypeError`` for unhashable types.
    """
    if isinstance(value, np.ndarray):
        return sha256_bytes(value.tobytes())
    return sha256_bytes(canonical_json({"format": 1, "value": value}))


def _missing_inputs(
    declared: tuple[str, ...], run_inputs: Mapping[str, object], outputs: Mapping[str, object]
) -> list[str]:
    """Declared inputs that neither the run nor an earlier plugin provided."""
    return [name for name in declared if name not in run_inputs and name not in outputs]


# -------------------------------------------------------------------
# Process-isolated executor (issue #52)
#
# Runs each plugin in a short-lived child process using ``spawn`` so a native
# crash, hang or memory blow-up in one plugin cannot affect the host.  Results and
# artifacts travel back over a bound pipe (no ``multiprocessing.Queue`` feeder
# thread).  Timeouts are enforced by the parent; a child that does not finish in
# time is terminated.
#
# The child process re-imports the plugin, loads its config, builds a
# :class:`PluginContext` and calls the entry point -- mirroring what the
# controller's ``invoke`` closure does in-process.  Caching and artifact
# persistence remain in the parent process so storage access is never done from
# an untrusted child.
#
# The caller provides an ``artifact_writer`` callback that persists staged
# artifacts after a plugin succeeds.  The executor itself never touches storage.
# -------------------------------------------------------------------

_CHILD_RESULT_OK = 0


@dataclass(frozen=True)
class _PluginTask:
    """Everything a child process needs to invoke one plugin."""

    plugin_id: str
    package: str
    entry_point: str  # "module:attribute"
    config_schema_ref: str | None  # "module:Class" or None
    app_root: str
    run_id: str
    seed: int
    inputs: dict[str, object]  # already-resolved plugin inputs, must be pickleable
    declared_outputs: tuple[str, ...]  # for output validation in the child


@dataclass(frozen=True)
class _PluginResult:
    """Result sent back from the child process."""

    ok: bool
    outputs: dict[str, object] | None = None
    artifacts: tuple[tuple[str, bytes, str], ...] | None = None  # (name, data, media_type)
    error_type: str | None = None
    error_message: str | None = None
    traceback: str | None = None


def _plugin_child_process(task: _PluginTask, result_conn: Connection) -> None:
    """Run one plugin in a child process and send the result back through ``result_conn``.

    This is a top-level function so it can be pickled and sent to a ``spawn``
    child.  It imports nothing from the parent's address space beyond what
    ``executor.py`` already imports at module level.
    """
    from photoproof.contracts.exceptions import PluginLoadError, PolicyError  # noqa: PLC0415

    logger = logging.getLogger(f"photoproof.plugins.{task.plugin_id}")
    staged_artifacts: list[tuple[str, bytes, str]] = []

    def write_artifact(name: str, data: bytes, media_type: str) -> ArtifactRef:
        """Stage an artifact in the child; the parent persists it after the plugin ends."""
        if any(ref_name == name for ref_name, _, _ in staged_artifacts):
            raise ValueError(f"{task.plugin_id}: artifact name {name!r} already written")
        staged_artifacts.append((name, data, media_type))
        return ArtifactRef(
            sha256=sha256_bytes(data),
            name=name,
            media_type=media_type,
            size=len(data),
            producer=task.plugin_id,
        )

    def read_artifact(name: str, max_bytes: int, selector: tuple[str | int, ...]) -> bytes:
        """Verified artifact reads are not available from the isolated child."""
        raise PolicyError("verified artifact reads are not available in isolated mode")

    ctx = _PluginContext(
        run_id=task.run_id,
        plugin_id=task.plugin_id,
        inputs=task.inputs,
        config=None,
        seed=task.seed,
        write_artifact=write_artifact,
        logger=logger,
        read_artifact=read_artifact,
    )

    try:
        # Load plugin entry point in the child.
        module_name, attribute = task.entry_point.split(":")
        module = importlib.import_module(f"{task.package}.{module_name}")
        entry = getattr(module, attribute)
        if not callable(entry):
            raise PluginLoadError(
                f"{task.plugin_id}: entry point {task.entry_point!r} is not callable"
            )

        # Load config in the child.
        config = None
        if task.config_schema_ref:
            schema_module, schema_class = task.config_schema_ref.split(":")
            schema_mod = importlib.import_module(f"{task.package}.{schema_module}")
            schema_cls = getattr(schema_mod, schema_class)
            raw = load_plugin_config(Path(task.app_root), task.plugin_id)
            config = schema_cls.model_validate(raw or {})

        ctx = _PluginContext(
            run_id=task.run_id,
            plugin_id=task.plugin_id,
            inputs=task.inputs,
            config=config,
            seed=task.seed,
            write_artifact=write_artifact,
            logger=logger,
            read_artifact=read_artifact,
        )

        raw = entry(ctx)

        # Validate outputs match declared contract.
        if not isinstance(raw, Mapping):
            raise InvalidOutputError(f"expected a mapping of outputs, got {type(raw).__name__}")
        declared = set(task.declared_outputs)
        produced = set(raw)
        if declared != produced:
            raise InvalidOutputError(
                f"outputs {sorted(produced)} do not match declared outputs {sorted(declared)}"
            )

        # Normalize to JSON-compatible values.
        normalized: dict[str, object] = {}
        for name in sorted(raw):
            try:
                normalized[name] = json.loads(json.dumps(_jsonable(raw[name]), allow_nan=False))
            except (TypeError, ValueError) as error:
                raise InvalidOutputError(
                    f"output {name!r} is not JSON-serializable: {error}"
                ) from error

        result_conn.send(
            _PluginResult(
                ok=True,
                outputs=normalized,
                artifacts=tuple(staged_artifacts),
            )
        )
    except BaseException as error:  # noqa: BLE001 - report all child failures
        result_conn.send(
            _PluginResult(
                ok=False,
                error_type=type(error).__qualname__,
                error_message=str(error),
                traceback="".join(tb.format_exception(error))[-4000:],
            )
        )
    finally:
        with contextlib.suppress(OSError):
            result_conn.close()


class ProcessIsolatedExecutor:
    """Execute plugins one at a time in isolated child processes.

    Mirrors :class:`SequentialExecutor` in dependency semantics, failure policy
    and event publishing, but runs each plugin's entry point in a separate
    ``spawn`` child process.  A plugin crash, segfault or hang affects only the
    child; the parent reports a typed error and continues.

    The caller provides an ``artifact_writer`` callback that persists staged
    artifacts after a plugin succeeds.  The executor itself never touches
    storage.

    Not thread-safe: a single executor instance serves one run at a time.
    """

    def __init__(
        self,
        *,
        bus: EventBus,
        on_required_failure: Literal["abort", "degrade"],
        default_timeout_seconds: float,
        app_root: Path,
        plugin_cache: PluginCache | None = None,
        decoder_versions: Mapping[str, str] | None = None,
        seed: int = 0,
        artifact_writer: Callable[[str, str, bytes, str], ArtifactRef] | None = None,
    ) -> None:
        self._bus = bus
        self._on_required_failure = on_required_failure
        self._default_timeout = default_timeout_seconds
        self._app_root = app_root
        self._plugin_cache = plugin_cache
        self._decoder_versions = dict(decoder_versions or {})
        self._seed = seed
        self._artifact_writer = artifact_writer
        self._ctx: mp.context.BaseContext | None = None
        self.staged_artifacts: dict[str, list[ArtifactRef]] = {}

    def _start_context(self) -> None:
        """Lazily create a ``spawn`` multiprocessing context."""
        if self._ctx is None:
            self._ctx = mp.get_context("spawn")

    def execute(
        self,
        plan: ExecutionPlan,
        *,
        run_id: str,
        run_inputs: Mapping[str, object],
        invoke: Invoke,
        unavailable: Mapping[str, str] | None = None,
    ) -> ExecutionReport:
        """Execute ``plan`` with each plugin in its own child process.

        ``invoke`` is accepted for interface compatibility with
        :class:`SequentialExecutor`; the actual plugin invocation is performed
        by the child process re-importing the plugin entry point.
        """
        self._start_context()
        ctx = self._ctx
        if ctx is None:
            raise RuntimeError("multiprocessing context was not initialized")

        report = ExecutionReport({pid: PluginExecution(pid) for pid in plan.order})
        reasons = unavailable or {}
        abort_category: FailureCategory | None = None
        active_processes: list[Any] = []

        for position, pid in enumerate(plan.order):
            ex = report.executions[pid]
            plugin = plan.nodes[pid]
            meta = plugin.metadata
            plugin_run_inputs = run_inputs

            if "pipeline.upstream_status" in (*meta.inputs, *meta.optional_inputs):
                producer_states: dict[str, UpstreamOutputStatus] = {}
                for other_id, other in plan.nodes.items():
                    if other_id == pid:
                        continue
                    producer_execution = report.executions[other_id]
                    category = producer_execution.failure_category
                    for output in other.metadata.outputs:
                        producer_states[output] = {
                            "plugin_id": other_id,
                            "state": producer_execution.state.value,
                            "failure_category": None if category is None else category.value,
                        }
                snapshot: UpstreamStatus = {
                    "format_version": 1,
                    "outputs": producer_states,
                    "required_prior_outputs": sorted(
                        output
                        for prior in plan.order[:position]
                        if prior in plan.required
                        for output in plan.nodes[prior].metadata.outputs
                    ),
                }
                plugin_run_inputs = {**run_inputs, "pipeline.upstream_status": snapshot}

            ex.dependency_status = {
                dep: report.executions[dep].state.value
                if dep in report.executions
                else "NOT_PLANNED"
                for dep in (*meta.requires, *meta.after)
            }

            if abort_category is not None:
                self._finish(run_id, ex, S.ABORTED, abort_category, "run aborted before start")
                continue

            preflight = run_inputs.get("comparison.preflight")
            if (
                pid.startswith("comparison.")
                and isinstance(preflight, Mapping)
                and preflight.get("status") == "identical_inputs"
                and preflight.get("identical_bytes") is True
            ):
                self._finish(run_id, ex, S.NOT_APPLICABLE, None, "inputs are identical")
                report.preflight_satisfied.add(pid)
                continue

            failed_deps = [d for d in meta.requires if ex.dependency_status[d] != S.SUCCESS.value]
            if failed_deps:
                detail = ", ".join(f"{d}={ex.dependency_status[d]}" for d in failed_deps)
                self._finish(
                    run_id,
                    ex,
                    S.SKIPPED,
                    FailureCategory.DEPENDENCY_UNAVAILABLE,
                    f"required dependencies did not succeed: {detail}",
                )
                continue

            elif {
                "input.reference",
                "image.reference_decoded",
                "image.reference_working",
                "image.reference_geometry",
            } & set(meta.inputs) and "input.reference" not in run_inputs:
                self._finish(run_id, ex, S.NOT_APPLICABLE, None, "no reference image supplied")
                continue

            elif (unsupported := _unsupported_format(plugin, plugin_run_inputs)) is not None:
                self._finish(run_id, ex, S.NOT_APPLICABLE, None, unsupported)
                continue

            elif missing := _missing_inputs(meta.inputs, plugin_run_inputs, report.outputs):
                detail = "; ".join(
                    reasons.get(name, f"input contract {name!r} is unavailable") for name in missing
                )
                self._finish(
                    run_id,
                    ex,
                    S.SKIPPED,
                    FailureCategory.DEPENDENCY_UNAVAILABLE,
                    detail,
                )
                continue

            # --- Plugin cache: check before spawning child ---
            if plugin.metadata.deterministic and self._plugin_cache is not None:
                config = plugin.load_config(self._app_root)
                config_digest = sha256_bytes(
                    canonical_json(config.model_dump(mode="json") if config is not None else {})
                )
                input_digests = {
                    name: _input_digest(val) for name, val in plugin_run_inputs.items()
                }
                components = CacheKeyComponents(
                    plugin_id=plugin.id,
                    plugin_version=plugin.metadata.version,
                    implementation_sha256=plugin.implementation_sha256,
                    config_digest=config_digest,
                    input_contract_digests=input_digests,
                    decoder_versions=self._decoder_versions,
                    seed=self._seed,
                )
                cache_key = self._plugin_cache.compute_key(components)
                cached = self._plugin_cache.lookup(cache_key)
                if cached is not None:
                    self._bus.emit(
                        EventType.CACHE_HIT,
                        run_id=run_id,
                        plugin_id=plugin.id,
                        data={"cache_key": cache_key},
                    )
                    ex.transition(S.SUCCESS)
                    self._bus.emit(
                        EventType.PLUGIN_COMPLETED,
                        run_id=run_id,
                        plugin_id=ex.plugin_id,
                        data=ex.to_dict(),
                    )
                    continue

            # Build inputs for the child process.
            input_names = list(meta.inputs)
            for name in meta.optional_inputs:
                if name in plugin_run_inputs or name in report.outputs:
                    input_names.append(name)
            child_inputs = {
                name: _lookup(name, plugin_run_inputs, report.outputs) for name in input_names
            }

            # --- Spawn child process ---
            ex.transition(S.READY)
            ex.transition(S.RUNNING)
            self._bus.emit(
                EventType.PLUGIN_STARTED,
                run_id=run_id,
                plugin_id=ex.plugin_id,
                data={"state": ex.state.value, "started_at": ex.started_at},
            )

            timeout = meta.timeout_seconds or self._default_timeout

            parent_conn, child_conn = ctx.Pipe()
            task = _PluginTask(
                plugin_id=plugin.id,
                package=plugin.package,
                entry_point=meta.entry_point,
                config_schema_ref=meta.config_schema,
                app_root=str(self._app_root),
                run_id=run_id,
                seed=self._seed,
                inputs=child_inputs,
                declared_outputs=tuple(meta.outputs),
            )

            process = ctx.Process(  # type: ignore[attr-defined]
                target=_plugin_child_process,
                args=(task, child_conn),
                daemon=True,
                name=f"plugin:{plugin.id}",
            )
            active_processes.append(process)
            process.start()
            child_conn.close()  # parent only reads from parent_conn

            # Wait with timeout.
            process.join(timeout)
            if process.is_alive():
                process.terminate()
                process.join(5)
                if process.is_alive():
                    process.kill()
                self._finish(
                    run_id,
                    ex,
                    S.TIMEOUT,
                    FailureCategory.TIMEOUT,
                    f"exceeded {timeout}s",
                )
                # Clean up any remaining processes on timeout interrupt.
                for p in active_processes:
                    if p.is_alive():
                        p.terminate()
                active_processes.clear()
                abort_category = FailureCategory.INTERRUPTED
                report.aborted = True
                continue

            exit_code = process.exitcode
            if exit_code is None or exit_code != 0:
                crash_category = FailureCategory.EXCEPTION
                self._finish(
                    run_id,
                    ex,
                    S.FAILED,
                    crash_category,
                    f"child process exited with code {exit_code}",
                )
                required_failed = pid in plan.required and ex.state is not S.SUCCESS
                if required_failed and self._on_required_failure == "abort":
                    abort_category = FailureCategory.ABORTED_BY_POLICY
                    report.aborted = True
                    for p in active_processes:
                        if p.is_alive():
                            p.terminate()
                    active_processes.clear()
                continue

            # --- Collect result from child ---
            if not parent_conn.poll():
                self._finish(
                    run_id,
                    ex,
                    S.FAILED,
                    FailureCategory.EXCEPTION,
                    "child process closed without sending a result",
                )
                required_failed = pid in plan.required and ex.state is not S.SUCCESS
                if required_failed and self._on_required_failure == "abort":
                    abort_category = FailureCategory.ABORTED_BY_POLICY
                    report.aborted = True
                    for p in active_processes:
                        if p.is_alive():
                            p.terminate()
                    active_processes.clear()
                continue

            result: _PluginResult = parent_conn.recv()
            parent_conn.close()

            if not result.ok:
                # Map known exception types from the child to proper states/categories.
                error_type = result.error_type or ""
                if error_type == "NotApplicableError":
                    self._finish(run_id, ex, S.NOT_APPLICABLE, None, result.error_message or "")
                elif error_type == "InvalidOutputError":
                    self._finish(
                        run_id,
                        ex,
                        S.FAILED,
                        FailureCategory.INVALID_OUTPUT,
                        result.error_message or "",
                    )
                else:
                    self._finish(
                        run_id,
                        ex,
                        S.FAILED,
                        FailureCategory.EXCEPTION,
                        f"{error_type}: {result.error_message}",
                        error=Exception(f"{error_type}: {result.error_message}")
                        if result.traceback
                        else None,
                    )
                # Attach traceback to the execution for diagnostics.
                if result.traceback:
                    report.executions[pid].traceback = result.traceback
                required_failed = pid in plan.required and ex.state is not S.SUCCESS
                if required_failed and self._on_required_failure == "abort":
                    abort_category = FailureCategory.ABORTED_BY_POLICY
                    report.aborted = True
                    for p in active_processes:
                        if p.is_alive():
                            p.terminate()
                    active_processes.clear()
                continue

            # --- Success: persist artifacts and cache ---
            outputs = result.outputs or {}
            report.outputs.update(outputs)

            # Persist artifacts staged by the child via the caller-provided writer.
            if result.artifacts and self._artifact_writer is not None:
                refs: list[ArtifactRef] = []
                for name, data, media_type in result.artifacts:
                    ref = self._artifact_writer(pid, name, data, media_type)
                    refs.append(ref)
                self.staged_artifacts[pid] = refs

            # --- Plugin cache: store after successful invoke ---
            if plugin.metadata.deterministic and self._plugin_cache is not None:
                config = plugin.load_config(self._app_root)
                config_digest = sha256_bytes(
                    canonical_json(config.model_dump(mode="json") if config is not None else {})
                )
                input_digests = {name: _input_digest(val) for name, val in child_inputs.items()}
                components = CacheKeyComponents(
                    plugin_id=plugin.id,
                    plugin_version=plugin.metadata.version,
                    implementation_sha256=plugin.implementation_sha256,
                    config_digest=config_digest,
                    input_contract_digests=input_digests,
                    decoder_versions=self._decoder_versions,
                    seed=self._seed,
                )
                cache_key = self._plugin_cache.compute_key(components)
                self._plugin_cache.store(
                    cache_key,
                    plugin_id=plugin.id,
                    status="COMPLETED",
                    source_run_id=run_id,
                    outputs=outputs,
                    artifacts=[],
                )

            self._finish(run_id, ex, S.SUCCESS, None, None)

            required_failed = pid in plan.required and ex.state is not S.SUCCESS
            if required_failed and self._on_required_failure == "abort":
                abort_category = FailureCategory.ABORTED_BY_POLICY
                report.aborted = True

        # Graceful shutdown: terminate any remaining processes.
        for p in active_processes:
            if p.is_alive():
                p.terminate()
        active_processes.clear()

        return report

    def _finish(
        self,
        run_id: str,
        ex: PluginExecution,
        state: S,
        category: FailureCategory | None,
        message: str | None,
        error: BaseException | None = None,
    ) -> None:
        ex.transition(state, category=category, message=message, error=error)
        event = event_for(state, started=ex.started_at is not None)
        self._bus.emit(event, run_id=run_id, plugin_id=ex.plugin_id, data=ex.to_dict())


def _input_digest(value: object) -> str:
    """Compute a deterministic digest of a plugin input contract value."""
    if isinstance(value, np.ndarray):
        return sha256_bytes(value.tobytes())
    return sha256_bytes(canonical_json({"format": 1, "value": value}))
