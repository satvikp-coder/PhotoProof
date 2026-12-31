"""Product 2: PhotoProof CLI Scanner
Lightweight command-line forensic scanner for quick image analysis.
Produces JSON and PDF reports without requiring a web server.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor  # noqa: E402
from photoproof.core.bootstrap import bootstrap  # noqa: E402
from photoproof.core.controller import AnalysisController  # noqa: E402
from photoproof.core.reporting import build_report, render_json, render_pdf  # noqa: E402


def analyze_image(app: Any, image_path: Path, media_format: str | None = None) -> tuple[str, Any]:
    """Run forensic analysis on a single image file."""
    raw = image_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()

    if media_format is None:
        media_format = image_path.suffix.lstrip(".").lower()

    request = AnalysisRequest(
        target=InputDescriptor(
            role="target",
            sha256=sha,
            size=len(raw),
            media_format=media_format,
        ),
        profile=None,
        use_cache=False,
    )

    controller = AnalysisController(app)
    result = controller.analyze(request)

    # Read manifest to build report
    manifest = app.storage.read_json("manifests", f"{result.run_id}.json")
    report = build_report(manifest)

    return result.run_id, report


def main() -> None:
    """PhotoProof CLI Scanner - Quick forensic analysis from command line."""
    parser = argparse.ArgumentParser(
        description="PhotoProof CLI Scanner - Forensic image analysis"
    )
    parser.add_argument(
        "image",
        type=Path,
        help="Path to the image file to analyze",
    )
    parser.add_argument(
        "--format",
        choices=["json", "pdf", "both"],
        default="both",
        help="Output format (default: both)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("."),
        help="Output directory for reports (default: current directory)",
    )
    args = parser.parse_args()

    if not args.image.exists():
        print(f"Error: File not found: {args.image}", file=sys.stderr)
        sys.exit(1)

    app_root = Path(__file__).resolve().parent.parent
    app = bootstrap(app_root, plugin_package="photoproof.plugins", environ={})
    app.storage.ensure_layout()
    app.start()

    try:
        run_id, report = analyze_image(app, args.image)
        print(f"Run ID: {run_id}")
        print(f"Assessment: {report.summary.assessment}")
        print(f"Detectors run: {report.summary.detectors_run}")
        print(f"Completed: {report.summary.detectors_completed}")
        print(f"Failed: {report.summary.detectors_failed}")
        print(f"Skipped: {report.summary.detectors_skipped}")
        print(f"Manipulation indicators: {report.summary.findings_suspected}")
        print(f"Measured differences: {report.summary.findings_confirmed}")
        print(f"Evidence unavailable: {report.summary.evidence_unavailable}")

        output_dir = args.output
        output_dir.mkdir(parents=True, exist_ok=True)

        if args.format in ("json", "both"):
            json_path = output_dir / f"report_{run_id}.json"
            json_content = render_json(report)
            json_path.write_text(json_content)
            print(f"JSON report: {json_path}")

        if args.format in ("pdf", "both"):
            pdf_path = output_dir / f"report_{run_id}.pdf"
            pdf_content = render_pdf(report)
            pdf_path.write_bytes(pdf_content)
            print(f"PDF report: {pdf_path}")

    finally:
        app.stop()


if __name__ == "__main__":
    main()
