"""COVERAGE dataset loader (#PP-065).

Loads the COVERAGE dataset (Wen et al. 2016) from a locally obtained copy.
COVERAGE contains 100 originals and 100 forgeries where the forged region
copies a *similar-looking genuine object* — specifically designed to test
repetitive-structure false positives in copy-move detectors.

Licensing: academic use only; terms must be reviewed before use.
See docs/planning/datasets.md.

Expected local layout (Git-ignored):

    media/datasets/coverage/
        manifest.json
        images/
            authentic/
                .jpg
            forged/
                .jpg
        masks/
             forged_mask.png  (optional, paired by stem)
        metadata.csv           # optional: image_id, category, source_object
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from .base import DatasetAdapter, DatasetManifest, SampleCategory, SampleManifest


class CoverageAdapter(DatasetAdapter):
    """Loader for COVERAGE, reading from a locally obtained copy."""

    DATASET_NAME = "coverage"
    DATASET_VERSION = "1.0"
    DATASET_SOURCE = (
        "https://github.com/wenbiodiversity/COVERAGE  (manual download required; academic use only)"
    )
    DATASET_LICENSE = (
        "COVERAGE terms of use: academic/research use only; redistribution "
        "prohibited; citation of Wen et al. (2016) required."
    )

    def __init__(self, root: Path | str) -> None:
        super().__init__(root)

    def load_manifest(self) -> DatasetManifest:
        root = self.root
        images_dir = root / "images"
        masks_dir = root / "masks"
        metadata_path = root / "metadata.csv"
        manifest_path = root / "manifest.json"

        metadata: dict[str, dict[str, str]] = {}
        if metadata_path.is_file():
            with metadata_path.open(newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    image_id = row.get("image_id") or row.get("image") or ""
                    if image_id:
                        metadata[image_id] = row

        samples: list[SampleManifest] = []
        checksums: dict[str, str] = {}

        if images_dir.is_dir():
            for image_path in sorted(images_dir.rglob("*")):
                if not image_path.is_file():
                    continue
                rel = image_path.relative_to(root).as_posix()
                checksums[rel] = hashlib.sha256(image_path.read_bytes()).hexdigest()

                stem = image_path.stem
                parent = image_path.parent.name.lower()

                category = SampleCategory.AUTHENTIC
                ground_truth: dict[str, Any] = {}
                if "authentic" in parent or "original" in parent:
                    category = SampleCategory.AUTHENTIC
                else:
                    category = SampleCategory.COPY_MOVE
                    meta = metadata.get(stem, {})
                    ground_truth = {
                        "source_object": meta.get("source_object", ""),
                        "similar_object": meta.get("similar_object", ""),
                    }

                mask_rel: str | None = None
                if masks_dir.is_dir():
                    for mask_candidate in (
                        masks_dir / f"{stem}_mask.png",
                        masks_dir / f"{stem}_mask.jpg",
                        masks_dir / f"{stem}.png",
                    ):
                        if mask_candidate.is_file():
                            mask_rel = mask_candidate.relative_to(root).as_posix()
                            checksums[mask_rel] = hashlib.sha256(
                                mask_candidate.read_bytes()
                            ).hexdigest()
                            break

                samples.append(
                    SampleManifest(
                        image_path=rel,
                        mask_path=mask_rel,
                        category=category,
                        ground_truth=ground_truth,
                        metadata={"source": "coverage", "image_id": stem},
                    )
                )

        manifest = DatasetManifest(
            name=self.DATASET_NAME,
            version=self.DATASET_VERSION,
            source=self.DATASET_SOURCE,
            license=self.DATASET_LICENSE,
            samples=samples,
            checksums=checksums,
        )

        manifest_path.write_text(
            json.dumps(
                {
                    "name": manifest.name,
                    "version": manifest.version,
                    "source": manifest.source,
                    "license": manifest.license,
                    "samples": [
                        {
                            "image_path": s.image_path,
                            "mask_path": s.mask_path,
                            "category": s.category.value,
                            "ground_truth": s.ground_truth,
                            "metadata": s.metadata,
                        }
                        for s in manifest.samples
                    ],
                    "checksums": manifest.checksums,
                },
                indent=2,
            )
        )
        self._manifest = manifest
        return manifest

    def sample_image(self, sample: SampleManifest) -> tuple[bytes, bytes | None]:
        image_path = self.root / sample.image_path
        image_bytes = image_path.read_bytes()
        mask_bytes: bytes | None = None
        if sample.mask_path:
            mask_path = self.root / sample.mask_path
            if mask_path.is_file():
                mask_bytes = mask_path.read_bytes()
        return image_bytes, mask_bytes


__all__ = ["CoverageAdapter"]
