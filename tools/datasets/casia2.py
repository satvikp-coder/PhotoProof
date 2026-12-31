"""CASIA v2 dataset loader (#PP-065).

Loads the CASIA v2 dataset (Dong et al. 2013) from a locally obtained copy.
CASIA v2 contains about 7,500 authentic and 5,000 tampered images.

IMPORTANT: CASIA v2 does not ship official masks. Community-derived masks exist
but have known errors and provenance issues.  This loader marks samples with
``mask_path=None`` when no mask file is present, and evaluation of such
samples is image-level only.

Licensing: CASIA v2 is distributed by the Chinese Academy of Sciences.
Terms must be reviewed before use; see docs/planning/datasets.md.

Expected local layout (Git-ignored):

    media/datasets/casia2/
        manifest.json
        images/
            Au/
                authentic_*.jpg
            Tp/
                tampered_*.jpg
        masks/                      # optional, community-derived
            tampered_*.png
        metadata.csv                # optional: image_id, category, source_group
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from .base import DatasetAdapter, DatasetManifest, SampleCategory, SampleManifest

# CASIA v2 subdirectory -> category mapping.
_SUBDIR_TO_CATEGORY: dict[str, SampleCategory] = {
    "au": SampleCategory.AUTHENTIC,
    "authentic": SampleCategory.AUTHENTIC,
    "tp": SampleCategory.SPLICING,
    "tampered": SampleCategory.SPLICING,
    "copy_move": SampleCategory.COPY_MOVE,
    "splicing": SampleCategory.SPLICING,
}


class Casia2Adapter(DatasetAdapter):
    """Loader for CASIA v2, reading from a locally obtained copy."""

    DATASET_NAME = "casia_v2"
    DATASET_VERSION = "2.0"
    DATASET_SOURCE = (
        "http://forensics.idealtest.org/  (manual download required; CASIA terms of use apply)"
    )
    DATASET_LICENSE = (
        "CASIA v2 terms of use: research use only; redistribution prohibited; "
        "community-derived masks are not official and have known errors."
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

                category = _SUBDIR_TO_CATEGORY.get(parent, SampleCategory.SPLICING)
                meta = metadata.get(stem, {})
                source_group = meta.get("source_group", "")

                ground_truth: dict[str, Any] = {
                    "source_group": source_group,
                    "mask_provenance": "community_derived" if masks_dir.is_dir() else "none",
                }

                mask_rel: str | None = None
                if masks_dir.is_dir():
                    for mask_candidate in (
                        masks_dir / f"{stem}.png",
                        masks_dir / f"{stem}_mask.png",
                        masks_dir / f"{stem}.jpg",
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
                        metadata={"source": "casia_v2", "image_id": stem},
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


__all__ = ["Casia2Adapter"]
