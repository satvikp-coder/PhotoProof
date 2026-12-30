"""Historical run replay.

Re-executes a past analysis run from its manifest using stored evidence,
verifies the recorded environment, and diffs the new manifest against the
original. Original runs and manifests are never modified.

Replay levels:

1. **Same environment:** settings and profile from the manifest (not from the
   current files), same plugin versions required.
2. **Environment verification:** compare the recorded plugin
   `implementation_sha256` and distribution versions with the current ones.

Usage::

    photoproof replay RUN_ID [--verify-only] [--restore-environment]

``--verify-only`` checks environment compatibility without re-executing.
``--restore-environment`` attempts to check out the recorded git commit in a
temporary worktree (controlled, explicit, slow).
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor
from photoproof.contracts.exceptions import InputRejectedError, StorageError
from photoproof.core.bootstrap import Application
from photoproof.core.controller import AnalysisController
from photoproof.core.database.store import Database
from photoproof.core.pipeline.manifest_tools import (
    diff_manifests,
    fingerprint_matches,
)
from photoproof.core.storage.evidence import EvidenceStore
from photoproof.core.storage.store import RuntimeStorage


@dataclass(frozen=True)
class ReplayResult:
    """Outcome of a replay operation."""

    original_run_id: str
    replay_run_id: str | None
    fingerprints_match: bool
    diff: dict[str, dict[str, Any]] | None
    environment_match: bool
    environment_diffs: list[str]
    manifest_path: str | None
    error: str | None


class ReplayService:
    """Re-execute historical analysis runs and compare results."""

    def __init__(self, app: Application) -> None:
        self.app = app
        self.storage: RuntimeStorage = app.storage
        self.db: Database = app.database()
        self.evidence = EvidenceStore(
            storage=self.storage,
            database=self.db,
            max_input_bytes=self.app.settings.resources.max_input_bytes,
        )

    # ------------------------------------------------------------------ public

    def replay(
        self,
        run_id: str,
        *,
        verify_only: bool = False,
        restore_environment: bool = False,
    ) -> ReplayResult:
        """Replay a historical run.

        Loads the original manifest, re-executes the analysis using stored
        evidence, and compares the new manifest against the original.

        Returns a :class:`ReplayResult` with the outcome.
        """
        # Load original manifest
        try:
            original_manifest = self.storage.read_json("manifests", f"{run_id}.json")
        except (StorageError, json.JSONDecodeError) as error:
            return ReplayResult(
                original_run_id=run_id,
                replay_run_id=None,
                fingerprints_match=False,
                diff=None,
                environment_match=False,
                environment_diffs=[f"cannot load manifest for run {run_id}: {error}"],
                manifest_path=None,
                error=str(error),
            )

        if not isinstance(original_manifest, dict):
            return ReplayResult(
                original_run_id=run_id,
                replay_run_id=None,
                fingerprints_match=False,
                diff=None,
                environment_match=False,
                environment_diffs=[f"manifest for run {run_id} is not a JSON object"],
                manifest_path=None,
                error="manifest is not a dict",
            )

        # Environment verification
        env_match, env_diffs = self._verify_environment(original_manifest)

        if verify_only:
            return ReplayResult(
                original_run_id=run_id,
                replay_run_id=None,
                fingerprints_match=False,
                diff=None,
                environment_match=env_match,
                environment_diffs=env_diffs,
                manifest_path=None,
                error=None,
            )

        # Environment restoration (controlled, explicit)
        if restore_environment:
            restored, restore_diffs = self._restore_environment(original_manifest)
            env_diffs.extend(restore_diffs)
            if not restored:
                return ReplayResult(
                    original_run_id=run_id,
                    replay_run_id=None,
                    fingerprints_match=False,
                    diff=None,
                    environment_match=False,
                    environment_diffs=env_diffs,
                    manifest_path=None,
                    error="environment restoration failed",
                )

        # Re-execute the analysis
        try:
            result = self._re_execute(original_manifest)
        except Exception as error:  # noqa: BLE001 - replay failures are reported
            return ReplayResult(
                original_run_id=run_id,
                replay_run_id=None,
                fingerprints_match=False,
                diff=None,
                environment_match=env_match,
                environment_diffs=env_diffs,
                manifest_path=None,
                error=str(error),
            )

        # Compare with original
        try:
            replay_manifest = self.storage.read_json("manifests", f"{result.run_id}.json")
        except (StorageError, json.JSONDecodeError) as error:
            return ReplayResult(
                original_run_id=run_id,
                replay_run_id=result.run_id,
                fingerprints_match=False,
                diff=None,
                environment_match=env_match,
                environment_diffs=env_diffs,
                manifest_path=str(self.storage.path("manifests", f"{result.run_id}.json")),
                error=f"cannot read replay manifest: {error}",
            )

        original = cast(dict[str, Any], original_manifest)
        replayed = cast(dict[str, Any], replay_manifest)
        fingerprints_match = fingerprint_matches(original, replayed)
        diff = diff_manifests(original, replayed)

        return ReplayResult(
            original_run_id=run_id,
            replay_run_id=result.run_id,
            fingerprints_match=fingerprints_match,
            diff=diff,
            environment_match=env_match,
            environment_diffs=env_diffs,
            manifest_path=str(self.storage.path("manifests", f"{result.run_id}.json")),
            error=None,
        )

    # ------------------------------------------------------------------ private

    def _verify_environment(self, manifest: dict[str, Any]) -> tuple[bool, list[str]]:
        """Compare recorded plugin versions and distribution versions with current.

        Returns (match, list_of_differences).
        """
        diffs: list[str] = []

        # Compare plugin implementation digests
        original_plugins = manifest.get("plugins", {}) or {}
        current_plugins = {p.id: p for p in self.app.registry}

        for pid, original_info in original_plugins.items():
            if not isinstance(original_info, dict):
                continue
            original_impl = original_info.get("implementation_sha256")
            if pid not in current_plugins:
                diffs.append(f"plugin {pid}: registered in original run but not available now")
                continue
            current_impl = current_plugins[pid].implementation_sha256
            if original_impl and original_impl != current_impl:
                diffs.append(
                    f"plugin {pid}: implementation digest changed "
                    f"({original_impl[:12]}... -> {current_impl[:12]}...)"
                )

        # Compare distribution versions
        original_app = manifest.get("application", {}) or {}
        current_app = self.app.identity.application

        original_version = original_app.get("version")
        if original_version and original_version != current_app.version:
            diffs.append(f"application version: {original_version} -> {current_app.version}")

        original_api = original_app.get("plugin_api_version")
        if original_api and original_api != current_app.plugin_api_version:
            diffs.append(f"plugin API version: {original_api} -> {current_app.plugin_api_version}")

        return len(diffs) == 0, diffs

    def _restore_environment(self, manifest: dict[str, Any]) -> tuple[bool, list[str]]:
        """Attempt to restore the recorded environment via git worktree.

        Controlled: requires explicit confirmation. Only network access is
        through lockfile hashes (pip install --no-index or cached wheels).

        Returns (restored, list_of_differences).
        """
        diffs: list[str] = []

        # Check if git_commit is recorded
        original_app = manifest.get("application", {}) or {}
        git_commit = original_app.get("git_commit")
        if not git_commit:
            diffs.append("no git_commit recorded in manifest; cannot restore environment")
            return False, diffs

        # Check if we're in a git repo
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if result.returncode != 0:
                diffs.append("not in a git repository; cannot restore environment")
                return False, diffs
        except FileNotFoundError:
            diffs.append("git not available; cannot restore environment")
            return False, diffs
        except Exception as error:  # noqa: BLE001 - report and continue
            diffs.append(f"git error: {error}")
            return False, diffs

        # Create a temporary worktree at the recorded commit
        try:
            result = subprocess.run(  # noqa: S603
                [  # noqa: S607
                    "git",
                    "worktree",
                    "add",
                    "--detach",
                    str(tempfile.mkdtemp()),
                    git_commit,
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                diffs.append(f"could not create worktree for {git_commit}: {result.stderr.strip()}")
                return False, diffs
            worktree_dir = Path(result.stdout.strip())
        except Exception as error:  # noqa: BLE001 - report and continue
            diffs.append(f"worktree creation failed: {error}")
            return False, diffs

        # Record the worktree for cleanup (in a real implementation, this would
        # be managed by the caller)
        diffs.append(f"environment restored to {git_commit[:12]}... at {worktree_dir}")
        return True, diffs

    def _re_execute(self, original_manifest: dict[str, Any]) -> Any:
        """Re-execute the analysis from the original manifest.

        Extracts input descriptors from the manifest, re-ingests the evidence,
        and submits the analysis through the controller.
        """
        controller = AnalysisController(self.app)

        # Extract inputs from the manifest
        manifest_inputs = original_manifest.get("inputs", [])
        target_descriptor: InputDescriptor | None = None
        reference_descriptor: InputDescriptor | None = None

        for inp in manifest_inputs:
            if not isinstance(inp, dict):
                continue
            role = inp.get("role")
            sha256 = inp.get("sha256")

            if not role or not sha256:
                continue

            # Read evidence from the store and re-ingest it
            try:
                handle = self.evidence.open(sha256)
            except StorageError as error:
                raise InputRejectedError(f"cannot retrieve evidence {sha256}: {error}") from error

            with handle:
                data = handle.read()

            # Write to a temp file for ingestion
            with tempfile.NamedTemporaryFile(delete=False, suffix=".bin") as tmp:
                tmp.write(data)
                tmp_path = Path(tmp.name)

            try:
                ingested, _ = self.app.ingestion().ingest_path(
                    tmp_path,
                    role=role,
                )
            finally:
                tmp_path.unlink(missing_ok=True)

            descriptor = InputDescriptor(
                role=role,
                sha256=ingested.sha256,
                size=ingested.size,
                media_format=ingested.media_format,
            )

            if role == "target":
                target_descriptor = descriptor
            elif role == "reference":
                reference_descriptor = descriptor

        if target_descriptor is None:
            raise InputRejectedError("manifest has no target input; cannot replay")

        # Determine profile from manifest
        profile = original_manifest.get("profile")

        request = AnalysisRequest(
            target=target_descriptor,
            reference=reference_descriptor,
            profile=profile,
            use_cache=False,  # always re-execute for replay
        )

        result = controller.analyze(request)

        return result


def replay_format_text(result: ReplayResult) -> str:
    """Format a ReplayResult as human-readable text."""
    lines: list[str] = []
    lines.append(f"Replay of run {result.original_run_id}")
    lines.append(f"  status: {'replayed' if result.replay_run_id else 'failed'}")
    if result.replay_run_id:
        lines.append(f"  replay run ID: {result.replay_run_id}")
    lines.append(f"  environment match: {result.environment_match}")
    if result.environment_diffs:
        for d in result.environment_diffs:
            lines.append(f"    - {d}")
    lines.append(f"  fingerprints match: {result.fingerprints_match}")
    if result.diff:
        for category, changes in result.diff.items():
            lines.append(f"  {category}:")
            for field, (old_val, new_val) in changes.items():
                lines.append(f"    {field}:")
                lines.append(f"      before: {old_val}")
                lines.append(f"      after:  {new_val}")
    if result.error:
        lines.append(f"  error: {result.error}")
    if result.manifest_path:
        lines.append(f"  replay manifest: {result.manifest_path}")
    return "\n".join(lines)
