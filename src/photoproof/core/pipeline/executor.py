"""Plugin executors.

``Executor`` is the interface a future process-isolated or parallel executor will
implement. ``SequentialExecutor`` is the only implementation: it runs plugins one at
a time in plan order, enforces dependency semantics and the failure policy, and
publishes an event for every state change, so instrumentation never depends on
plugin authors.
"""

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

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
from photoproof.core.cache import PluginCache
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
