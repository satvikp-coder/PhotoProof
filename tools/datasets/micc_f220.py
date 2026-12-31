"""MICC-F220 dataset loader (#PP-065).

Loads the MICC-F220 dataset (Amerini et al. 2011) from a locally obtained copy.
MICC-F220 contains 220 images with image-level labels only (no pixel masks).
Suitable for image-level forgery detection evaluation only.

Licensing: academic use only; terms must be reviewed before use.
See docs/planning/datasets.md.

Expected local layout (Git-ignored):

    media/datasets/micc_f220/
        manifest.json
        images/
            authentic/
                .jpg
            copy_move/
                .jpg
            splicing/
                .jpg
        metadata.csv              # optional: image_id, category, source
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from .base import DatasetAdapter, DatasetManifest, SampleCategory, SampleManifest


class MiccF220Adapter(DatasetAdapter):
    """Loader for MICC-F220, reading from a locally obtained copy."""

    DATASET_NAME = "micc_f220"
    DATASET_VERSION = "1.0"
    DATASET_SOURCE = (
        "http://micc.fi.unifi.it/micc-f220/  (manual download required; academic use only)"
    )
    DATASET_LICENSE = (
        "MICC-F220 terms of use: academic/research use only; redistribution "
        "prohibited; citation of Amerini et al. (2011) required."
    )

    def __init__(self, root: Path | str) -> None:
        super().__init__(root)

    def load_manifest(self) -> DatasetManifest:
        root = self.root
        images_dir = root / "images"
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

                category: SampleCategory
                ground_truth: dict[str, Any] = {}
                if "authentic" in parent or "original" in parent:
                    category = SampleCategory.AUTHENTIC
                elif "copy" in parent or "copymove" in parent:
                    category = SampleCategory.COPY_MOVE
                    ground_truth = {"manipulation_type": "copy_move"}
                elif "splice" in parent:
                    category = SampleCategory.SPLICING
                    ground_truth = {"manipulation_type": "splicing"}
                else:
                    meta = metadata.get(stem, {})
                    cat_str = meta.get("category", "").lower()
                    if "authentic" in cat_str or "original" in cat_str:
                        category = SampleCategory.AUTHENTIC
                    elif "copy" in cat_str:
                        category = SampleCategory.COPY_MOVE
                    elif "splice" in cat_str:
                        category = SampleCategory.SPLICING
                    else:
                        category = SampleCategory.SPLICING  # default for unknown

                # MICC-F220 has image-level labels only: no masks.
                samples.append(
                    SampleManifest(
                        image_path=rel,
                        mask_path=None,
                        category=category,
                        ground_truth=ground_truth,
                        metadata={"source": "micc_f220", "image_id": stem},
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
        # MICC-F220 has no masks.
        return image_bytes, None


__all__ = ["MiccF220Adapter"]
