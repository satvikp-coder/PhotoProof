"""Tests for the synthetic forensic dataset generator (#PP-066, #PP-064)."""

from __future__ import annotations

import json
from pathlib import Path

from tools.datasets.base import SampleCategory
from tools.datasets.synthetic import SyntheticDatasetGenerator


def test_synthetic_dataset_generation(tmp_path: Path) -> None:
    """Generate a synthetic dataset and verify all expected categories exist."""
    root = tmp_path / "synthetic"
    gen = SyntheticDatasetGenerator(root, seed=42)
    manifest = gen.generate(count_per_category=3)

    assert manifest.name == "synthetic-forensic"
    assert manifest.version == "1.0.0"
    assert len(manifest.samples) == 8 * 3  # 8 categories x 3 each

    # Check checksums are present for all files
    for sample in manifest.samples:
        assert sample.image_path in manifest.checksums
        if sample.mask_path:
            assert sample.mask_path in manifest.checksums

    # Verify all files exist on disk
    for sample in manifest.samples:
        assert (root / sample.image_path).is_file()
        if sample.mask_path:
            assert (root / sample.mask_path).is_file()

    # Verify manifest was written
    assert (root / "manifest.json").is_file()
    written = json.loads((root / "manifest.json").read_text())
    assert written["name"] == "synthetic-forensic"
    assert len(written["samples"]) == 24


def test_synthetic_authentic_samples_have_no_mask(tmp_path: Path) -> None:
    """Authentic images should not have mask files."""
    root = tmp_path / "synthetic"
    gen = SyntheticDatasetGenerator(root, seed=42)
    manifest = gen.generate(count_per_category=1)

    for s in manifest.samples:
        if s.category == SampleCategory.AUTHENTIC:
            assert s.mask_path is None


def test_synthetic_forged_samples_have_masks(tmp_path: Path) -> None:
    """Forged images (except recompression) should have mask files."""
    root = tmp_path / "synthetic"
    gen = SyntheticDatasetGenerator(root, seed=42)
    manifest = gen.generate(count_per_category=1)

    for s in manifest.samples:
        if s.category in (
            SampleCategory.COPY_MOVE,
            SampleCategory.SPLICING,
            SampleCategory.NOISE_INCONSISTENCY,
        ):
            assert s.mask_path is not None


def test_synthetic_deterministic(tmp_path: Path) -> None:
    """Same seed produces identical manifests."""
    root1 = tmp_path / "synthetic1"
    root2 = tmp_path / "synthetic2"
    gen1 = SyntheticDatasetGenerator(root1, seed=42)
    gen2 = SyntheticDatasetGenerator(root2, seed=42)
    m1 = gen1.generate(count_per_category=2)
    m2 = gen2.generate(count_per_category=2)

    assert m1.checksums == m2.checksums
    assert len(m1.samples) == len(m2.samples)
    for s1, s2 in zip(m1.samples, m2.samples, strict=False):
        assert s1.image_path == s2.image_path
        assert s1.category == s2.category
        assert s1.ground_truth == s2.ground_truth


def test_synthetic_checksums_match(tmp_path: Path) -> None:
    """Checksums in manifest match actual file contents."""
    root = tmp_path / "synthetic"
    gen = SyntheticDatasetGenerator(root, seed=42)
    manifest = gen.generate(count_per_category=1)

    import hashlib

    for rel, expected in manifest.checksums.items():
        path = root / rel
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual == expected, f"Checksum mismatch for {rel}"


def test_synthetic_all_categories_present(tmp_path: Path) -> None:
    """All 8 categories are generated."""
    root = tmp_path / "synthetic"
    gen = SyntheticDatasetGenerator(root, seed=42)
    manifest = gen.generate(count_per_category=1)

    categories = {s.category for s in manifest.samples}
    expected = {
        SampleCategory.AUTHENTIC,
        SampleCategory.COPY_MOVE,
        SampleCategory.SPLICING,
        SampleCategory.RECOMPRESSION,
        SampleCategory.RESIZING,
        SampleCategory.METADATA_MANIPULATION,
        SampleCategory.NOISE_INCONSISTENCY,
        SampleCategory.REFERENCE_CHANGE,
    }
    assert categories == expected


def test_synthetic_ground_truth_has_regions(tmp_path: Path) -> None:
    """Copy-move and splicing samples have region ground truth."""
    root = tmp_path / "synthetic"
    gen = SyntheticDatasetGenerator(root, seed=42)
    manifest = gen.generate(count_per_category=1)

    for s in manifest.samples:
        if s.category in (
            SampleCategory.COPY_MOVE,
            SampleCategory.SPLICING,
            SampleCategory.NOISE_INCONSISTENCY,
        ):
            assert s.mask_path is not None
