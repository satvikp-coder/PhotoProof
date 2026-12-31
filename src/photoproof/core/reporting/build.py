"""Build a :class:`~photoproof.core.reporting.model.Report` from an execution manifest.

The build is deterministic: the same manifest always produces the same report.
"""

from __future__ import annotations

from typing import Any

from photoproof.core.reporting.model import (
    Report,
    ReportComparison,
    ReportFinding,
    ReportInput,
    ReportMethodology,
    ReportPluginExecution,
    ReportReproducibility,
    ReportSummary,
    ReportUnavailableEvidence,
)


def _status_to_assessment(status: str, executions: dict[str, dict[str, Any]]) -> str:
    """Map a run status and execution states to a conservative assessment category.

    Never returns "authentic".  A clean result with sufficient coverage is
    ``no_indicators_found_with_sufficient_coverage``.  Failed or skipped
    detectors mean unavailable evidence, not manipulation.
    """
    if status == "BLOCKED":
        return "blocked"
    if status == "NO_DETECTORS":
        return "no_detectors"
    if status == "ABORTED":
        return "inconclusive"
    if status == "INCOMPLETE":
        return "inconclusive"
    if status == "COMPLETED":
        states = {ex.get("state") for ex in executions.values()}
        # Any failed or skipped detector means evidence is unavailable;
        # we cannot conclude the image is clean.
        if "failed" in states or "skipped" in states:
            return "inconclusive"
        # All detectors completed.  Look at findings to refine.
        if _has_manipulation_findings(executions):
            return "manipulation_indicated"
        if _has_difference_findings(executions):
            return "differences_found"
        if _has_sufficient_coverage(executions):
            return "no_indicators_found_with_sufficient_coverage"
        return "inconclusive"
    return "inconclusive"


def _has_manipulation_findings(executions: dict[str, dict[str, Any]]) -> bool:
    """Return True if any completed execution produced a manipulation-indicating summary."""
    for ex in executions.values():
        summary = ex.get("summary") or {}
        if summary.get("manipulation_indicated") is True:
            return True
    return False


def _has_difference_findings(executions: dict[str, dict[str, Any]]) -> bool:
    """Return True if any completed execution produced measured-difference findings."""
    for ex in executions.values():
        summary = ex.get("summary") or {}
        if summary.get("differences_found") is True:
            return True
    return False


def _has_sufficient_coverage(executions: dict[str, dict[str, Any]]) -> bool:
    """Return True if at least one detector completed successfully."""
    return any(ex.get("state") == "completed" for ex in executions.values())


def _build_summary(
    status: str,
    executions: dict[str, dict[str, Any]],
    findings: list[ReportFinding],
    unavailable: list[ReportUnavailableEvidence],
) -> ReportSummary:
    """Build the top-line assessment summary."""
    states = [ex.get("state") for ex in executions.values()]
    assessment = _status_to_assessment(status, executions)
    return ReportSummary(
        assessment=assessment,
        reasons=_reasons_for(status, assessment, executions, findings, unavailable),
        detectors_run=len(executions),
        detectors_completed=states.count("completed"),
        detectors_failed=states.count("failed"),
        detectors_skipped=states.count("skipped"),
        findings_suspected=sum(1 for f in findings if f.category == "manipulation_indicated"),
        findings_confirmed=sum(1 for f in findings if f.category == "differences_found"),
        evidence_unavailable=len(unavailable),
    )


def _reasons_for(
    status: str,
    assessment: str,
    executions: dict[str, dict[str, Any]],
    findings: list[ReportFinding],
    unavailable: list[ReportUnavailableEvidence],
) -> list[str]:
    """Human-readable reasons for the assessment."""
    reasons: list[str] = []
    if status == "NO_DETECTORS":
        reasons.append("No forensic detectors are installed and enabled.")
        reasons.append("This is not evidence of authenticity.")
    elif status == "BLOCKED":
        reasons.append("The run was blocked before analysis could complete.")
    elif status == "ABORTED":
        reasons.append("The run was aborted due to an unrecoverable error.")
    elif status == "INCOMPLETE":
        reasons.append("The run did not complete; some plugins were skipped or failed.")
    elif status == "COMPLETED":
        failed = [pid for pid, ex in executions.items() if ex.get("state") == "failed"]
        skipped = [pid for pid, ex in executions.items() if ex.get("state") == "skipped"]
        if failed:
            reasons.append(f"{len(failed)} detector(s) failed: {', '.join(failed)}")
        if skipped:
            reasons.append(f"{len(skipped)} detector(s) skipped: {', '.join(skipped)}")
        indicated = sum(1 for f in findings if f.category == "manipulation_indicated")
        differences = sum(1 for f in findings if f.category == "differences_found")
        if differences:
            reasons.append(f"{differences} measured difference(s) detected.")
        elif indicated:
            reasons.append(f"{indicated} manipulation-indicating finding(s) detected.")
        else:
            reasons.append("No manipulation indicators detected.")
    return reasons


def _build_inputs(
    manifest_inputs: list[dict[str, Any]],
) -> list[ReportInput]:
    """Build input descriptions from manifest input records."""
    inputs: list[ReportInput] = []
    for item in manifest_inputs:
        inputs.append(
            ReportInput(
                path=item.get("path", ""),
                sha256=item.get("sha256", ""),
                size_bytes=item.get("size_bytes", 0),
                mime_type=item.get("mime_type"),
                role=item.get("role", "target"),
            )
        )
    return inputs


def _build_comparison(
    manifest: dict[str, Any],
) -> ReportComparison | None:
    """Build interpreted comparison evidence from manifest comparison data.

    Returns None when the manifest contains no comparison information
    (single-image analysis).
    """
    comparison = manifest.get("comparison")
    if not isinstance(comparison, dict):
        return None

    change_mask = comparison.get("change_mask") or {}
    change_pixels = int(change_mask.get("change_pixels", 0))
    total_pixels = int(change_mask.get("total_pixels", 0))
    change_fraction = change_pixels / total_pixels if total_pixels > 0 else 0.0

    similarity = comparison.get("similarity")
    similarity_score = None
    if isinstance(similarity, dict):
        similarity_score = similarity.get("ssim")

    registration = comparison.get("registration") or {}
    registration_available = bool(registration.get("registered", False))

    # Interpretation: conservative, never claiming authenticity.
    if change_fraction > 0.10:
        interpretation = (
            f"Significant measured differences: {change_pixels} of {total_pixels} "
            f"pixels ({change_fraction:.1%}) differ between target and reference."
        )
    elif change_fraction > 0.0:
        interpretation = (
            f"Minor measured differences: {change_pixels} of {total_pixels} "
            f"pixels ({change_fraction:.1%}) differ between target and reference."
        )
    else:
        interpretation = "No measured pixel-level differences between target and reference images."

    return ReportComparison(
        change_pixels=change_pixels,
        change_fraction=change_fraction,
        similarity_score=similarity_score,
        registration_available=registration_available,
        interpretation=interpretation,
    )


def _build_methodology(
    executions: dict[str, dict[str, Any]],
    config: dict[str, Any],
    pipeline_fingerprint: str,
) -> ReportMethodology:
    """Build the methodology section from plugin executions."""
    plugins: list[ReportPluginExecution] = []
    for pid, ex in executions.items():
        plugins.append(
            ReportPluginExecution(
                plugin_id=pid,
                state=ex.get("state", "unknown"),
                failure_category=ex.get("failure_category"),
                message=ex.get("message"),
                config=ex.get("config", {}) or {},
                summary=ex.get("summary", {}) or {},
            )
        )
    return ReportMethodology(
        pipeline_fingerprint=pipeline_fingerprint,
        detectors=plugins,
        configuration=config,
    )


def _build_findings(
    manifest: dict[str, Any],
    executions: dict[str, dict[str, Any]],
    artifacts: list[dict[str, Any]],
    blocked_reasons: list[str],
    status: str,
) -> list[ReportFinding]:
    """Build findings from executions, artifacts, and blocked reasons."""
    findings: list[ReportFinding] = []

    # Unavailable evidence from failed or skipped plugins.
    # A failed or skipped detector means evidence is unavailable, never
    # that manipulation is suspected.
    for pid, ex in executions.items():
        state = ex.get("state", "unknown")
        if state == "failed":
            findings.append(
                ReportFinding(
                    category="unavailable_evidence",
                    title=f"Detector {pid} failed",
                    description=ex.get("message") or "Detector raised an error during execution.",
                    severity="medium",
                    manifest_path=["executions", pid],
                    artifact_sha256=[],
                    detector=pid,
                )
            )
        elif state == "skipped":
            findings.append(
                ReportFinding(
                    category="unavailable_evidence",
                    title=f"Detector {pid} skipped",
                    description=(
                        f"Detector {pid} was skipped: "
                        f"{ex.get('message') or 'dependency unavailable'}"
                    ),
                    severity="low",
                    manifest_path=["executions", pid],
                    artifact_sha256=[],
                    detector=pid,
                )
            )

    # Measured differences from artifacts.  A heuristic anomaly score is never
    # a calibrated probability and never proves forgery; these are reported as
    # manipulation indicators only when the upstream plugin explicitly
    # flagged them, never derived from a raw score threshold here.
    for artifact in artifacts:
        if artifact.get("manipulation_indicated") is True:
            findings.append(
                ReportFinding(
                    category="manipulation_indicated",
                    title=f"Manipulation indicated by {artifact.get('plugin_id', 'unknown')}",
                    description=artifact.get(
                        "description", "Manipulation-indicating evidence detected."
                    ),
                    severity="high",
                    manifest_path=["artifacts"],
                    artifact_sha256=[artifact.get("sha256", "")],
                    detector=artifact.get("plugin_id"),
                )
            )
        if artifact.get("differences_found") is True:
            findings.append(
                ReportFinding(
                    category="differences_found",
                    title=f"Measured difference in {artifact.get('plugin_id', 'unknown')}",
                    description=artifact.get("description", "Measured image difference detected."),
                    severity="medium",
                    manifest_path=["artifacts"],
                    artifact_sha256=[artifact.get("sha256", "")],
                    detector=artifact.get("plugin_id"),
                )
            )

    # Comparison evidence from two-image analysis.
    comparison = manifest.get("comparison")
    if isinstance(comparison, dict):
        change_mask = comparison.get("change_mask") or {}
        change_pixels = int(change_mask.get("change_pixels", 0))
        if change_pixels > 0:
            findings.append(
                ReportFinding(
                    category="differences_found",
                    title="Comparison: measured differences between target and reference",
                    description=(
                        f"{change_pixels} pixels differ between target and reference images."
                    ),
                    severity="medium",
                    manifest_path=["comparison"],
                    artifact_sha256=[],
                    detector=None,
                )
            )

    # Unavailable evidence from blocked reasons
    for _i, reason in enumerate(blocked_reasons):
        findings.append(
            ReportFinding(
                category="unavailable_evidence",
                title=f"Blocked: {reason[:60]}",
                description=reason,
                severity="medium",
                manifest_path=["blocked_reasons"],
                artifact_sha256=[],
                detector=None,
            )
        )

    return findings


def _build_unavailable_evidence(
    executions: dict[str, dict[str, Any]],
    blocked_reasons: list[str],
) -> list[ReportUnavailableEvidence]:
    """Build the unavailable evidence list."""
    unavailable: list[ReportUnavailableEvidence] = []

    for pid, ex in executions.items():
        state = ex.get("state", "unknown")
        if state in {"failed", "skipped", "dependency_unavailable"}:
            unavailable.append(
                ReportUnavailableEvidence(
                    reason=f"Detector {pid}: {ex.get('message') or 'dependency unavailable'}",
                    affected=[pid],
                )
            )

    for reason in blocked_reasons:
        unavailable.append(ReportUnavailableEvidence(reason=reason, affected=[]))

    return unavailable


def build_report(manifest: dict[str, Any]) -> Report:
    """Build a :class:`Report` from an execution manifest.

    The build is deterministic: the same manifest always produces the same
    report.  Every finding references manifest paths and/or artifact hashes so
    a reviewer can verify it independently.

    Parameters
    ----------
    manifest:
        The execution manifest dict as written by :class:`AnalysisController`.

    Returns
    -------
    Report
        The structured forensic report.

    Raises
    ------
    ValueError
        If the manifest is missing required fields.
    """
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a dict")
    if "run_id" not in manifest:
        raise ValueError("manifest missing required field: run_id")

    run_id = manifest["run_id"]
    status = manifest.get("status", "UNKNOWN")
    executions = manifest.get("executions", {}) or {}
    artifacts = manifest.get("artifacts", []) or []
    blocked_reasons = manifest.get("blocked_reasons", []) or []
    inputs = manifest.get("inputs", []) or []

    findings = _build_findings(manifest, executions, artifacts, blocked_reasons, status)
    unavailable = _build_unavailable_evidence(executions, blocked_reasons)
    summary = _build_summary(status, executions, findings, unavailable)

    return Report(
        run_id=run_id,
        status=status,
        summary=summary,
        inputs=_build_inputs(inputs),
        comparison=_build_comparison(manifest),
        methodology=_build_methodology(
            executions,
            manifest.get("effective_settings", {}) or {},
            manifest.get("pipeline_fingerprint", ""),
        ),
        findings=findings,
        unavailable_evidence=unavailable,
        limitations=_limitations_for(status, executions),
        reproducibility=ReportReproducibility(
            application_version=manifest.get("application", {}).get("version", ""),
            plugin_api_version=manifest.get("application", {}).get("plugin_api_version", ""),
            pipeline_fingerprint=manifest.get("pipeline_fingerprint", ""),
            random_seed=manifest.get("random_seed"),
            computational_fingerprint=manifest.get("computational_fingerprint"),
        ),
        appendix={
            "manifest_summary": {
                "run_id": run_id,
                "status": status,
                "profile": manifest.get("profile"),
                "created_at": manifest.get("created_at"),
                "finished_at": manifest.get("finished_at"),
                "num_executions": len(executions),
                "num_artifacts": len(artifacts),
                "num_blocked_reasons": len(blocked_reasons),
            }
        },
    )


def _limitations_for(status: str, executions: dict[str, Any]) -> list[str]:
    """List limitations of the analysis."""
    limitations: list[str] = []
    if status == "NO_DETECTORS":
        limitations.append(
            "No forensic detectors are installed; no manipulation signals can be "
            "evaluated. This is not evidence of authenticity."
        )
    failed = [pid for pid, ex in executions.items() if ex.get("state") == "failed"]
    if failed:
        limitations.append(
            f"{len(failed)} detector(s) failed; their results are unavailable: " + ", ".join(failed)
        )
    skipped = [pid for pid, ex in executions.items() if ex.get("state") == "skipped"]
    if skipped:
        limitations.append(
            f"{len(skipped)} detector(s) skipped due to missing dependencies: " + ", ".join(skipped)
        )
    limitations.append(
        "A heuristic score is not a calibrated probability; results are indicative, not conclusive."
    )
    return limitations
