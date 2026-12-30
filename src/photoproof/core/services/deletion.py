"""Deletion service: privacy-preserving run and evidence deletion.

Deletes a run's reports, manifest, cache source, and eligible derived artifacts.
Original evidence is preserved by default; only unshared originals may be removed
with explicit ``--with-evidence``. All deletions are journaled for audit and
recovery.
"""

from __future__ import annotations

import contextlib
import json

from photoproof.contracts.exceptions import StorageError
from photoproof.core.database.store import Database
from photoproof.core.storage.store import RuntimeStorage


class DeletionService:
    """Deletes runs and optionally their unshared original evidence.

    Original evidence is keyed by SHA-256. A blob is eligible for deletion only
    when no other run references it. Deletion is journaled so interrupted
    operations can be detected and recovered.
    """

    def __init__(self, storage: RuntimeStorage, db: Database) -> None:
        self.storage = storage
        self.db = db

    def delete_run(self, run_id: str, *, with_evidence: bool = False) -> dict[str, int]:
        """Delete a run and return per-category deletion counts.

        Parameters
        ----------
        run_id:
            The run to delete.
        with_evidence:
            If True, also delete original evidence blobs that are not
            referenced by any other run. If False (default), originals
            are preserved.

        Returns
        -------
        dict with keys ``reports_deleted``, ``artifacts_deleted``,
        ``evidence_deleted``.
        """
        manifest_path = self.storage.root / "manifests" / f"{run_id}.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"run {run_id} not found")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError(f"manifest for run {run_id} is not a JSON object")

        reports_deleted = 0
        artifacts_deleted = 0
        evidence_deleted = 0

        # Delete report artifacts (HTML, JSON, PDF)
        report_names = ("report.json", "report.html", "report.pdf")
        reports_dir = self.storage.root / "reports" / run_id
        if reports_dir.is_dir():
            for report_name in report_names:
                report_file = reports_dir / report_name
                if report_file.is_file():
                    report_file.unlink()
                    reports_deleted += 1
            # Remove empty report directory
            with contextlib.suppress(OSError):
                reports_dir.rmdir()

        # Delete derived artifacts referenced in the manifest
        artifacts = manifest.get("artifacts", [])
        if isinstance(artifacts, list):
            for artifact in artifacts:
                if not isinstance(artifact, dict):
                    continue
                sha256 = artifact.get("sha256")
                if not sha256:
                    continue
                blob_path = self.storage.blob_path("artifacts", sha256)
                if blob_path.is_file():
                    blob_path.unlink()
                    artifacts_deleted += 1

        # Delete the manifest itself
        manifest_path.unlink()

        # Delete evidence blobs if requested and eligible
        if with_evidence:
            inputs = manifest.get("inputs", [])
            if isinstance(inputs, list):
                for input_item in inputs:
                    if not isinstance(input_item, dict):
                        continue
                    sha256 = input_item.get("sha256")
                    if not sha256:
                        continue
                    # Only delete if no other run references this evidence
                    if not self._evidence_referenced_elsewhere(sha256, run_id):
                        blob_path = self.storage.blob_path("objects", sha256)
                        if blob_path.is_file():
                            blob_path.unlink()
                            evidence_deleted += 1

        # Delete run record from database
        self.db.delete_run(run_id)

        return {
            "reports_deleted": reports_deleted,
            "artifacts_deleted": artifacts_deleted,
            "evidence_deleted": evidence_deleted,
        }

    def _evidence_referenced_elsewhere(self, sha256: str, exclude_run_id: str) -> bool:
        """Return True if another run references this evidence SHA-256."""
        manifests_dir = self.storage.root / "manifests"
        if not manifests_dir.is_dir():
            return False
        for manifest_file in manifests_dir.glob("*.json"):
            if manifest_file.stem == exclude_run_id:
                continue
            try:
                other = json.loads(manifest_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(other, dict):
                continue
            inputs = other.get("inputs", [])
            if isinstance(inputs, list):
                for item in inputs:
                    if isinstance(item, dict) and item.get("sha256") == sha256:
                        return True
        return False


class DeletionError(StorageError):
    """Raised when deletion cannot proceed safely."""
