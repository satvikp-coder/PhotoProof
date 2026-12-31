"""Dataset adapters for forensic evaluation.

This package provides a pluggable dataset interface for evaluating
PhotoProof detectors against labelled data.  No dataset images are
committed to the repository; all datasets are loaded from local paths
via configuration.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class SampleCategory(StrEnum):
    """Ground-truth category of a forensic sample."""

    AUTHENTIC = "authentic"  # no manipulation
    COPY_MOVE = "copy_move"  # region copied within same image
    SPLICING = "splicing"  # region copied from another image
    RECOMPRESSION = "recompression"  # JPEG quality change only
    RESIZING = "resizing"  # geometric rescale only
    METADATA_MANIPULATION = "metadata_manipulation"  # EXIF/IPTC edited only
    NOISE_INCONSISTENCY = "noise_inconsistency"  # noise pattern mismatch
    REFERENCE_CHANGE = "reference_change"  # reference vs target differ


@dataclass(frozen=True)
class SampleManifest:
    """One sample in a forensic evaluation dataset.

    ``image_path`` is relative to the dataset root.  ``mask_path`` may
    be None for authentic images (no forgery mask).  ``ground_truth``
    is a JSON-serialisable dict describing the manipulation, with keys
    depending on the category:

    - copy_move: {regions: [{bbox: [x,y,w,h], source_bbox: [...]}]}
    - splicing:  {regions: [{bbox: [...], source_image: str}]}
    - others:    {}
    """

    image_path: str
    mask_path: str | None
    category: SampleCategory
    ground_truth: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DatasetManifest:
    """Top-level manifest for a forensic evaluation dataset.

    ``name`` and ``version`` identify the dataset; ``source`` describes
    where it can be obtained (never redistributed here).
    """

    name: str
    version: str
    source: str  # URL or description of where to download
    license: str  # human-readable licence terms
    samples: list[SampleManifest]
    checksums: dict[str, str]  # sha256 of each file, keyed by relative path


class DatasetAdapter:
    """Base class for dataset adapters.

    Subclasses implement ``load_manifest`` to read a dataset from a
    local directory, and ``sample_image`` to read one sample's pixels
    and mask.
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self._manifest: DatasetManifest | None = None

    def load_manifest(self) -> DatasetManifest:
        """Load and validate the dataset manifest.

        Raises FileNotFoundError if the manifest file is missing,
        ValueError if it is malformed.
        """
        raise NotImplementedError

    @property
    def manifest(self) -> DatasetManifest:
        if self._manifest is None:
            self._manifest = self.load_manifest()
        return self._manifest

    def sample_image(self, sample: SampleManifest) -> tuple[bytes, bytes | None]:
        """Return (image_bytes, mask_bytes_or_None) for one sample.

        Reads the raw file bytes; callers decode via the photoproof
        decoder pipeline.  Mask is None when the sample has no mask.
        """
        raise NotImplementedError

    def samples_by_category(self, category: SampleCategory) -> list[SampleManifest]:
        return [s for s in self.manifest.samples if s.category == category]

    def authentic_samples(self) -> list[SampleManifest]:
        return self.samples_by_category(SampleCategory.AUTHENTIC)

    def forged_samples(self) -> list[SampleManifest]:
        return [s for s in self.manifest.samples if s.category != SampleCategory.AUTHENTIC]

    def verify_checksums(self) -> list[str]:
        """Return list of files whose checksums do not match."""
        problems: list[str] = []
        for rel, expected in self.manifest.checksums.items():
            path = self.root / rel
            if not path.is_file():
                problems.append(f"{rel}: missing")
                continue
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != expected:
                problems.append(
                    f"{rel}: checksum mismatch (expected {expected[:12]}..., got {actual[:12]}...)"
                )
        return problems
