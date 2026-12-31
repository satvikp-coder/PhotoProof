"""Reproducible forensic evaluation harness (#PP-066).

Runs PhotoProof analysis over a labelled dataset, computes per-sample
and aggregate metrics (IoU, F1, MCC, TPR, FPR, precision, recall), and
writes JSONL per-sample results plus a Markdown/JSON summary with
bootstrap confidence intervals.

Designed to run in-process against the photoproof controller, using
synthetic or locally-downloaded datasets.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import time
import zlib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import resource  # Unix-only; used for peak memory measurement
except ImportError:  # pragma: no cover - Windows doesn't have resource
    resource = None  # type: ignore[assignment]

from PIL import Image

# Ensure tools/ is on the path for metrics import
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import photoproof
from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor
from photoproof.core.controller import AnalysisController
from tools.datasets.base import DatasetAdapter, SampleCategory, SampleManifest
from tools.datasets.synthetic import SyntheticDatasetGenerator
from tools.metrics import bootstrap_ci, f1, iou, mcc


@dataclass(frozen=True)
class PluginMetric:
    """Per-plugin metric result."""

    plugin_id: str
    state: str
    failure_category: str | None
    message: str | None


@dataclass(frozen=True)
class SampleResult:
    """Per-sample evaluation result."""

    sample_id: str
    category: str
    run_id: str
    pipeline_fingerprint: str | None
    status: str
    cache_hit: bool
    runtime_seconds: float
    peak_memory_mb: float
    image_gt_forged: bool
    image_pred_forged: bool
    image_tp: bool
    image_fp: bool
    image_fn: bool
    image_tn: bool
    pixel_iou: float
    pixel_f1: float
    pixel_mcc: float
    pixel_tp: int
    pixel_fp: int
    pixel_fn: int
    pixel_tn: int
    plugins: list[PluginMetric] = field(default_factory=list)


@dataclass(frozen=True)
class EvaluationReport:
    """Aggregate evaluation report."""

    dataset_name: str
    dataset_version: str
    dataset_source: str
    dataset_license: str
    app_version: str
    plugin_api_version: str
    profile: str
    config_hash: str | None
    total_samples: int
    authentic_samples: int
    forged_samples: int
    runtime_start: str
    runtime_end: str
    elapsed_seconds: float
    image_tpr: float
    image_fpr: float
    image_precision: float
    image_recall: float
    image_f1: float
    pixel_iou_mean: float
    pixel_f1_mean: float
    pixel_mcc_mean: float
    pixel_iou_ci: tuple[float, float]
    pixel_f1_ci: tuple[float, float]
    pixel_mcc_ci: tuple[float, float]
    by_category: dict[str, dict[str, float]] = field(default_factory=dict)
    samples: list[SampleResult] = field(default_factory=list)
    seed: int = 42
    python_version: str = ""
    photoproof_version: str = ""


def _get_memory_mb() -> float:
    """Get current process peak memory in MB, cross-platform."""
    if resource is not None:
        val = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform == "darwin":
            return val / (1024.0 * 1024.0)
        return val / 1024.0
    return 0.0


def _load_image_pixels(path: Path) -> list[list[tuple[int, int, int]]] | None:
    """Load an image file as RGB pixel list."""
    try:
        with Image.open(path) as img:
            img_rgb = img.convert("RGB")
            w, h = img_rgb.size
            flat = list(img_rgb.getdata())
        return [flat[i * w : (i + 1) * w] for i in range(h)]
    except Exception:  # noqa: BLE001 - image loading failures are non-fatal
        return None


def _flat_to_2d(
    flat: list[tuple[int, int, int]], w: int, h: int
) -> list[list[tuple[int, int, int]]]:
    return [flat[i * w : (i + 1) * w] for i in range(h)]


def _mask_from_plugin_outputs(outputs: Mapping[str, object], w: int, h: int) -> list[list[bool]]:
    """Build a binary mask from plugin outputs.

    Looks for anomaly/heatmap outputs that encode suspicious regions.
    Falls back to empty mask (all False) if none found.
    """
    mask = [[False] * w for _ in range(h)]

    for key in (
        "compression.ela_anomaly",
        "compression.dq_map",
        "noise.residual_anomaly",
        "noise.variance_anomaly",
        "fusion.regions_mask",
        "fusion.heatmap_anomaly",
        "metadata.findings_anomaly",
    ):
        val = outputs.get(key)
        if isinstance(val, dict):
            anomaly = val.get("anomaly") or val.get("values") or val.get("map")
            if isinstance(anomaly, list):
                _fill_mask_from_2d(mask, anomaly, threshold=2.0)
                return mask
            if isinstance(anomaly, (int, float)) and anomaly > 3.0:
                for y in range(h):
                    for x in range(w):
                        mask[y][x] = True
                return mask

    for key in ("compression.ela_map", "compression.ela_summary", "metadata.summary"):
        val = outputs.get(key)
        if isinstance(val, dict):
            regions = val.get("regions") or val.get("findings") or []
            if isinstance(regions, list):
                for r in regions:
                    if isinstance(r, dict):
                        bbox = r.get("bbox") or r.get("box")
                        if bbox and len(bbox) == 4:
                            x, y, bw, bh = bbox
                            for yy in range(max(0, y), min(h, y + bh)):
                                for xx in range(max(0, x), min(w, x + bw)):
                                    mask[yy][xx] = True

    return mask


def _fill_mask_from_2d(
    mask: list[list[bool]], data: list[list[float]], threshold: float = 2.0
) -> None:
    """Fill mask from a 2D anomaly map (resize to fit mask dimensions)."""
    if not data or not data[0]:
        return
    sh = len(data)
    sw = len(data[0])
    mh = len(mask)
    mw = len(mask[0])
    for y in range(mh):
        sy = y * sh // mh
        for x in range(mw):
            sx = x * sw // mw
            try:
                if data[sy][sx] > threshold:
                    mask[y][x] = True
            except (IndexError, TypeError):
                pass


class EvaluationRunner:
    """Run the forensic pipeline over a dataset and compute metrics."""

    def __init__(
        self,
        app: Any,
        dataset: DatasetAdapter | SyntheticDatasetGenerator,
        profile: str | None = None,
        seed: int = 42,
    ) -> None:
        self.app = app
        self.dataset = dataset
        self.profile = profile
        self.seed = seed
        self.samples: list[SampleResult] = []

    def _run_single(self, sample: SampleManifest) -> SampleResult:
        """Run analysis on one sample and compute metrics."""

        img_path = self.dataset.root / sample.image_path
        pixels = _load_image_pixels(img_path)
        if pixels is None:
            return SampleResult(
                sample_id=sample.image_path,
                category=sample.category.value,
                run_id="",
                pipeline_fingerprint=None,
                status="INPUT_ERROR",
                cache_hit=False,
                runtime_seconds=0.0,
                peak_memory_mb=0.0,
                image_gt_forged=sample.category != SampleCategory.AUTHENTIC,
                image_pred_forged=False,
                image_tp=False,
                image_fp=False,
                image_fn=False,
                image_tn=False,
                pixel_iou=0.0,
                pixel_f1=0.0,
                pixel_mcc=0.0,
                pixel_tp=0,
                pixel_fp=0,
                pixel_fn=0,
                pixel_tn=0,
            )

        h = len(pixels)
        w = len(pixels[0]) if h else 0

        raw = bytearray()
        for row in pixels:
            raw.append(0)
            for r, g, b in row:
                raw.extend((r, g, b))
        compressed = zlib.compress(bytes(raw))
        sig = b"\x89PNG\r\n\x1a\n"
        ihdr = w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])

        def chunk(ctype: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
            return len(data).to_bytes(4, "big") + ctype + data + crc.to_bytes(4, "big")

        chunks = [chunk(b"IHDR", ihdr), chunk(b"IDAT", compressed), chunk(b"IEND", b"")]
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp:
            tmp.write(sig + b"".join(chunks))
            tmp_path = Path(tmp.name)

        try:
            start = time.perf_counter()
            mem_before = _get_memory_mb()

            request = AnalysisRequest(
                target=InputDescriptor(
                    role="target",
                    sha256=_sha256(tmp_path.read_bytes()),
                    size=tmp_path.stat().st_size,
                    media_format="png",
                ),
                profile=self.profile,
                use_cache=False,
            )
            controller = AnalysisController(self.app)
            result = controller.analyze(request)

            runtime = time.perf_counter() - start
            peak_mb = _get_memory_mb() - mem_before
            if peak_mb < 0:
                peak_mb = 0.0

            plugins = []
            for p in result.plugins:
                plugins.append(
                    PluginMetric(
                        plugin_id=p.plugin_id,
                        state=p.state,
                        failure_category=p.failure_category,
                        message=p.message,
                    )
                )

            pred_mask = _mask_from_plugin_outputs(result.outputs, w, h)

            gt_mask: list[list[bool]] = [[False] * w for _ in range(h)]
            if sample.mask_path:
                mask_path = self.dataset.root / sample.mask_path
                if mask_path.is_file():
                    mask_pixels = _load_image_pixels(mask_path)
                    if mask_pixels:
                        for y in range(h):
                            for x in range(w):
                                r_val, _g_val, _b_val = mask_pixels[y][x]
                                gt_mask[y][x] = r_val > 127

            pixel_tp = pixel_fp = pixel_fn = pixel_tn = 0
            for y in range(h):
                for x in range(w):
                    gt = gt_mask[y][x]
                    pr = pred_mask[y][x]
                    if gt and pr:
                        pixel_tp += 1
                    elif pr and not gt:
                        pixel_fp += 1
                    elif gt and not pr:
                        pixel_fn += 1
                    else:
                        pixel_tn += 1

            pixel_iou_val = iou(gt_mask, pred_mask)
            pixel_f1_val = f1(gt_mask, pred_mask)
            pixel_mcc_val = mcc(gt_mask, pred_mask)

            gt_forged = sample.category != SampleCategory.AUTHENTIC
            pred_forged = any(any(row) for row in pred_mask)
            image_tp = gt_forged and pred_forged
            image_fp = (not gt_forged) and pred_forged
            image_fn = gt_forged and (not pred_forged)
            image_tn = (not gt_forged) and (not pred_forged)

            return SampleResult(
                sample_id=sample.image_path,
                category=sample.category.value,
                run_id=result.run_id,
                pipeline_fingerprint=None,
                status=result.status.value,
                cache_hit=result.cache_hit,
                runtime_seconds=runtime,
                peak_memory_mb=peak_mb,
                image_gt_forged=gt_forged,
                image_pred_forged=pred_forged,
                image_tp=image_tp,
                image_fp=image_fp,
                image_fn=image_fn,
                image_tn=image_tn,
                pixel_iou=pixel_iou_val,
                pixel_f1=pixel_f1_val,
                pixel_mcc=pixel_mcc_val,
                pixel_tp=pixel_tp,
                pixel_fp=pixel_fp,
                pixel_fn=pixel_fn,
                pixel_tn=pixel_tn,
                plugins=plugins,
            )
        finally:
            tmp_path.unlink(missing_ok=True)

    def run_all(self) -> list[SampleResult]:
        """Run all samples in the dataset."""
        self.samples = []
        manifest = self.dataset.manifest
        if manifest is None:
            raise ValueError("Dataset manifest is None; run generate() first")
        for sample in manifest.samples:
            result = self._run_single(sample)
            self.samples.append(result)
        return self.samples

    def aggregate(self) -> EvaluationReport:
        """Aggregate all sample results into an EvaluationReport."""
        samples = self.samples
        if not samples:
            raise ValueError("No samples to aggregate; run run_all() first")

        manifest = self.dataset.manifest
        if manifest is None:
            raise ValueError("Dataset manifest is None; cannot aggregate without manifest")

        total = len(samples)
        authentic = sum(1 for s in samples if not s.image_gt_forged)
        forged = total - authentic

        image_tp = sum(1 for s in samples if s.image_tp)
        image_fp = sum(1 for s in samples if s.image_fp)
        image_fn = sum(1 for s in samples if s.image_fn)
        image_tn = sum(1 for s in samples if s.image_tn)

        image_tpr = image_tp / (image_tp + image_fn) if (image_tp + image_fn) > 0 else 0.0
        image_fpr = image_fp / (image_fp + image_tn) if (image_fp + image_tn) > 0 else 0.0
        image_precision = image_tp / (image_tp + image_fp) if (image_tp + image_fp) > 0 else 0.0
        image_recall = image_tpr
        image_f1 = (
            2 * image_precision * image_recall / (image_precision + image_recall)
            if (image_precision + image_recall) > 0
            else 0.0
        )

        ious = [s.pixel_iou for s in samples]
        f1s = [s.pixel_f1 for s in samples]
        mccs = [s.pixel_mcc for s in samples]

        pixel_iou_mean = sum(ious) / len(ious) if ious else 0.0
        pixel_f1_mean = sum(f1s) / len(f1s) if f1s else 0.0
        pixel_mcc_mean = sum(mccs) / len(mccs) if mccs else 0.0

        pixel_iou_ci = bootstrap_ci(ious, seed=self.seed)
        pixel_f1_ci = bootstrap_ci(f1s, seed=self.seed)
        pixel_mcc_ci = bootstrap_ci(mccs, seed=self.seed)

        by_category: dict[str, dict[str, float]] = {}
        for cat in SampleCategory:
            cat_samples = [s for s in samples if s.category == cat.value]
            if not cat_samples:
                continue
            cat_tp = sum(1 for s in cat_samples if s.image_tp)
            cat_fp = sum(1 for s in cat_samples if s.image_fp)
            cat_fn = sum(1 for s in cat_samples if s.image_fn)
            cat_tn = sum(1 for s in cat_samples if s.image_tn)
            cat_tpr = cat_tp / (cat_tp + cat_fn) if (cat_tp + cat_fn) > 0 else 0.0
            cat_fpr = cat_fp / (cat_fp + cat_tn) if (cat_fp + cat_tn) > 0 else 0.0
            cat_prec = cat_tp / (cat_tp + cat_fp) if (cat_tp + cat_fp) > 0 else 0.0
            cat_ious = [s.pixel_iou for s in cat_samples]
            cat_mean_iou = sum(cat_ious) / len(cat_ious) if cat_ious else 0.0
            by_category[cat.value] = {
                "n": len(cat_samples),
                "tpr": cat_tpr,
                "fpr": cat_fpr,
                "precision": cat_prec,
                "mean_iou": cat_mean_iou,
            }

        return EvaluationReport(
            dataset_name=manifest.name,
            dataset_version=manifest.version,
            dataset_source=manifest.source,
            dataset_license=manifest.license,
            app_version=getattr(photoproof, "__version__", "0.8.0"),
            plugin_api_version=getattr(
                getattr(photoproof, "__version_info__", None),
                "plugin_api_version",
                "1.12.0",
            ),
            profile=self.profile or "default",
            config_hash=None,
            total_samples=total,
            authentic_samples=authentic,
            forged_samples=forged,
            runtime_start=datetime.now(UTC).isoformat(),
            runtime_end=datetime.now(UTC).isoformat(),
            elapsed_seconds=sum(s.runtime_seconds for s in samples),
            image_tpr=image_tpr,
            image_fpr=image_fpr,
            image_precision=image_precision,
            image_recall=image_recall,
            image_f1=image_f1,
            pixel_iou_mean=pixel_iou_mean,
            pixel_f1_mean=pixel_f1_mean,
            pixel_mcc_mean=pixel_mcc_mean,
            pixel_iou_ci=pixel_iou_ci,
            pixel_f1_ci=pixel_f1_ci,
            pixel_mcc_ci=pixel_mcc_ci,
            by_category=by_category,
            samples=samples,
            seed=self.seed,
            python_version=".".join(map(str, sys.version_info[:3])),
        )

    def write_report(self, report: EvaluationReport, out_dir: Path) -> None:
        """Write JSONL per-sample results plus JSON summary and Markdown report."""
        out_dir.mkdir(parents=True, exist_ok=True)

        samples_path = out_dir / "samples.jsonl"
        with samples_path.open("w", encoding="utf-8") as f:
            for s in self.samples:
                f.write(json.dumps(asdict(s)) + "\n")

        summary = {
            "dataset_name": report.dataset_name,
            "dataset_version": report.dataset_version,
            "dataset_source": report.dataset_source,
            "dataset_license": report.dataset_license,
            "app_version": report.app_version,
            "plugin_api_version": report.plugin_api_version,
            "profile": report.profile,
            "total_samples": report.total_samples,
            "authentic_samples": report.authentic_samples,
            "forged_samples": report.forged_samples,
            "elapsed_seconds": report.elapsed_seconds,
            "image_tpr": report.image_tpr,
            "image_fpr": report.image_fpr,
            "image_precision": report.image_precision,
            "image_recall": report.image_recall,
            "image_f1": report.image_f1,
            "pixel_iou_mean": report.pixel_iou_mean,
            "pixel_f1_mean": report.pixel_f1_mean,
            "pixel_mcc_mean": report.pixel_mcc_mean,
            "pixel_iou_ci": report.pixel_iou_ci,
            "pixel_f1_ci": report.pixel_f1_ci,
            "pixel_mcc_ci": report.pixel_mcc_ci,
            "by_category": report.by_category,
            "seed": report.seed,
            "python_version": report.python_version,
        }
        summary_path = out_dir / "summary.json"
        summary_path.write_text(json.dumps(summary, indent=2))

        lines: list[str] = []
        lines.append(f"# Evaluation Report: {report.dataset_name}")
        lines.append("")
        lines.append(f"- **Version:** {report.dataset_version}")
        lines.append(f"- **Source:** {report.dataset_source}")
        lines.append(f"- **License:** {report.dataset_license}")
        lines.append(f"- **App version:** {report.app_version}")
        lines.append(f"- **Plugin API version:** {report.plugin_api_version}")
        lines.append(f"- **Profile:** {report.profile}")
        lines.append(f"- **Seed:** {report.seed}")
        lines.append(f"- **Python:** {report.python_version}")
        lines.append(f"- **Total samples:** {report.total_samples}")
        lines.append(f"- **Authentic:** {report.authentic_samples}")
        lines.append(f"- **Forged:** {report.forged_samples}")
        lines.append(f"- **Elapsed:** {report.elapsed_seconds:.2f}s")
        lines.append("")
        lines.append("## Image-level metrics")
        lines.append(f"- **TPR:** {report.image_tpr:.4f}")
        lines.append(f"- **FPR:** {report.image_fpr:.4f}")
        lines.append(f"- **Precision:** {report.image_precision:.4f}")
        lines.append(f"- **Recall:** {report.image_recall:.4f}")
        lines.append(f"- **F1:** {report.image_f1:.4f}")
        lines.append("")
        lines.append("## Pixel-level metrics")
        lines.append(
            f"- **Mean IoU:** {report.pixel_iou_mean:.4f} "
            f"(95% CI: {report.pixel_iou_ci[0]:.4f}-{report.pixel_iou_ci[1]:.4f})"
        )
        lines.append(
            f"- **Mean F1:** {report.pixel_f1_mean:.4f} "
            f"(95% CI: {report.pixel_f1_ci[0]:.4f}-{report.pixel_f1_ci[1]:.4f})"
        )
        lines.append(
            f"- **Mean MCC:** {report.pixel_mcc_mean:.4f} "
            f"(95% CI: {report.pixel_mcc_ci[0]:.4f}-{report.pixel_mcc_ci[1]:.4f})"
        )
        lines.append("")
        lines.append("## Per-category breakdown")
        lines.append("| Category | N | TPR | FPR | Precision | Mean IoU |")
        lines.append("|----------|---|-----|-----|-----------|----------|")
        for cat, stats in report.by_category.items():
            lines.append(
                f"| {cat} | {stats['n']} | {stats['tpr']:.4f} | "
                f"{stats['fpr']:.4f} | {stats['precision']:.4f} | "
                f"{stats['mean_iou']:.4f} |"
            )
        lines.append("")
        lines.append("## Samples")
        lines.append("| Sample | Category | Status | IoU | F1 | MCC | Runtime (s) |")
        lines.append("|--------|----------|--------|-----|----|-----|-------------|")
        for s in self.samples:
            lines.append(
                f"| {s.sample_id} | {s.category} | {s.status} | {s.pixel_iou:.4f} | "
                f"{s.pixel_f1:.4f} | {s.pixel_mcc:.4f} | {s.runtime_seconds:.3f} |"
            )
        md_path = out_dir / "report.md"
        md_path.write_text("\n".join(lines) + "\n")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
