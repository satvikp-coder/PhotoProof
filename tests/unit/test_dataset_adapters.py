"""Tests for forensic evaluation dataset adapters (#PP-064, #PP-065).

All tests use synthetic fixture layouts that mimic the expected on-disk
structure of each dataset.  No real dataset images are downloaded or used.
"""

from __future__ import annotations

from pathlib import Path

from tools.datasets import (
    DATASET_ADAPTERS,
    Casia2Adapter,
    ComofodAdapter,
    CoverageAdapter,
    MiccF220Adapter,
)
from tools.datasets.base import SampleCategory


def _write_png(path: Path, pixels: list[list[tuple[int, int, int]]]) -> None:
    """Write a minimal PNG from a list-of-lists RGB image."""
    import zlib

    h = len(pixels)
    w = len(pixels[0]) if h else 0
    raw = bytearray()
    for row in pixels:
        raw.append(0)
        for r, g, b in row:
            raw.extend((r, g, b))
    sig = b"\x89PNG\r\n\x1a\n"

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return len(data).to_bytes(4, "big") + ctype + data + crc.to_bytes(4, "big")

    ihdr = w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    compressed = zlib.compress(bytes(raw))
    chunks = [
        chunk(b"IHDR", ihdr),
        chunk(b"IDAT", compressed),
        chunk(b"IEND", b""),
    ]
    path.write_bytes(sig + b"".join(chunks))


def _make_comofod_fixture(tmp_path: Path) -> Path:
    """Create a synthetic CoMoFoD layout."""
    root = tmp_path / "comofod"
    authentic_dir = root / "images" / "authentic"
    forged_dir = root / "images" / "forged"
    masks = root / "masks"
    authentic_dir.mkdir(parents=True)
    forged_dir.mkdir(parents=True)
    masks.mkdir()

    # Authentic images
    for i in range(2):
        pixels = [[(128, 128, 128)] * 32 for _ in range(32)]
        _write_png(authentic_dir / f"authentic_{i:03d}.png", pixels)

    # Forged images with masks
    for i in range(2):
        _write_png(forged_dir / f"forged_{i:03d}.png", [[(200, 100, 50)] * 32 for _ in range(32)])
        _write_png(masks / f"forged_{i:03d}_mask.png", [[(255, 255, 255)] * 32 for _ in range(32)])

    # metadata.csv
    (root / "metadata.csv").write_text(
        "image_id,transformation,postprocessing,dimensions\n"
        "forged_000,translation,jpeg_q90,512x512\n"
        "forged_001,rotation,noise,3000x2000\n"
    )

    return root


def _make_coverage_fixture(tmp_path: Path) -> Path:
    """Create a synthetic COVERAGE layout."""
    root = tmp_path / "coverage"
    authentic_dir = root / "images" / "authentic"
    forged_dir = root / "images" / "forged"
    masks_dir = root / "masks"
    authentic_dir.mkdir(parents=True)
    forged_dir.mkdir(parents=True)
    masks_dir.mkdir()

    for i in range(2):
        auth_pixels = [[(100, 100, 100)] * 32 for _ in range(32)]
        forge_pixels = [[(150, 150, 150)] * 32 for _ in range(32)]
        mask_pixels = [[(255, 255, 255)] * 32 for _ in range(32)]
        _write_png(authentic_dir / f"orig_{i:03d}.png", auth_pixels)
        _write_png(forged_dir / f"forge_{i:03d}.png", forge_pixels)
        _write_png(masks_dir / f"forge_{i:03d}_mask.png", mask_pixels)

    return root


def _make_casia2_fixture(tmp_path: Path) -> Path:
    """Create a synthetic CASIA v2 layout."""
    root = tmp_path / "casia2"
    au_dir = root / "images" / "Au"
    tp_dir = root / "images" / "Tp"
    masks_dir = root / "masks"
    au_dir.mkdir(parents=True)
    tp_dir.mkdir(parents=True)
    masks_dir.mkdir()

    for i in range(2):
        _write_png(au_dir / f"Au_{i:05d}.jpg", [[(120, 120, 120)] * 32 for _ in range(32)])
        _write_png(tp_dir / f"Tp_{i:05d}.jpg", [[(180, 180, 180)] * 32 for _ in range(32)])
        _write_png(masks_dir / f"Tp_{i:05d}.png", [[(255, 255, 255)] * 32 for _ in range(32)])

    return root


def _make_micc_f220_fixture(tmp_path: Path) -> Path:
    """Create a synthetic MICC-F220 layout."""
    root = tmp_path / "micc_f220"
    authentic_dir = root / "images" / "authentic"
    copy_move_dir = root / "images" / "copy_move"
    splicing_dir = root / "images" / "splicing"
    authentic_dir.mkdir(parents=True)
    copy_move_dir.mkdir(parents=True)
    splicing_dir.mkdir(parents=True)

    for i in range(2):
        _write_png(authentic_dir / f"auth_{i:03d}.png", [[(110, 110, 110)] * 32 for _ in range(32)])
        _write_png(copy_move_dir / f"cm_{i:03d}.png", [[(160, 160, 160)] * 32 for _ in range(32)])
        _write_png(splicing_dir / f"sp_{i:03d}.png", [[(170, 170, 170)] * 32 for _ in range(32)])

    return root


# -----------------------------------------------------------------------
# CoMoFoD tests
# -----------------------------------------------------------------------


def test_comofod_adapter_loads_synthetic_fixture(tmp_path: Path) -> None:
    """CoMoFoD loader enumerates samples from a synthetic fixture."""
    root = _make_comofod_fixture(tmp_path)
    adapter = ComofodAdapter(root)
    manifest = adapter.load_manifest()

    assert manifest.name == "comofod"
    assert manifest.license, "license must be documented"
    assert manifest.source, "source must be documented"

    authentic = adapter.authentic_samples()
    forged = adapter.forged_samples()
    assert len(authentic) >= 2, f"expected >= 2 authentic, got {len(authentic)}"
    assert len(forged) >= 2, f"expected >= 2 forged, got {len(forged)}"

    # All samples should have checksums recorded.
    assert len(manifest.checksums) > 0

    # manifest.json should have been written.
    assert (root / "manifest.json").is_file()


def test_comofod_adapter_sample_image(tmp_path: Path) -> None:
    """CoMoFoD sample_image returns bytes."""
    root = _make_comofod_fixture(tmp_path)
    adapter = ComofodAdapter(root)
    adapter.load_manifest()

    forged = adapter.forged_samples()
    assert len(forged) >= 2
    # At least one forged sample should have a mask.
    found_masked = False
    for sample in forged:
        image_bytes, mask_bytes = adapter.sample_image(sample)
        assert len(image_bytes) > 0
        if mask_bytes is not None:
            assert len(mask_bytes) > 0
            found_masked = True
    assert found_masked, "expected at least one forged sample with a mask"


def test_comofod_adapter_checksum_verification(tmp_path: Path) -> None:
    """Checksums must match and mismatches must be reported."""
    root = _make_comofod_fixture(tmp_path)
    adapter = ComofodAdapter(root)
    adapter.load_manifest()

    problems = adapter.verify_checksums()
    assert problems == [], f"expected no checksum problems, got: {problems}"

    # Corrupt a file and verify mismatch is detected.
    forged = adapter.forged_samples()[0]
    image_path = root / forged.image_path
    image_path.write_bytes(b"corrupted")
    problems = adapter.verify_checksums()
    assert len(problems) == 1
    assert forged.image_path in problems[0]


# -----------------------------------------------------------------------
# COVERAGE tests
# -----------------------------------------------------------------------


def test_coverage_adapter_loads_synthetic_fixture(tmp_path: Path) -> None:
    """COVERAGE loader enumerates samples from a synthetic fixture."""
    root = _make_coverage_fixture(tmp_path)
    adapter = CoverageAdapter(root)
    manifest = adapter.load_manifest()

    assert manifest.name == "coverage"
    assert manifest.license, "license must be documented"

    authentic = adapter.authentic_samples()
    forged = adapter.forged_samples()
    assert len(authentic) >= 2
    assert len(forged) >= 2

    # Forged samples should have ground truth about source objects.
    for s in forged:
        assert "source_object" in s.ground_truth or "similar_object" in s.ground_truth


def test_coverage_adapter_sample_image(tmp_path: Path) -> None:
    """COVERAGE sample_image returns bytes."""
    root = _make_coverage_fixture(tmp_path)
    adapter = CoverageAdapter(root)
    adapter.load_manifest()

    sample = adapter.forged_samples()[0]
    image_bytes, _mask_bytes = adapter.sample_image(sample)
    assert len(image_bytes) > 0


# -----------------------------------------------------------------------
# CASIA v2 tests
# -----------------------------------------------------------------------


def test_casia2_adapter_loads_synthetic_fixture(tmp_path: Path) -> None:
    """CASIA v2 loader enumerates samples from a synthetic fixture."""
    root = _make_casia2_fixture(tmp_path)
    adapter = Casia2Adapter(root)
    manifest = adapter.load_manifest()

    assert manifest.name == "casia_v2"
    assert manifest.license, "license must be documented"

    authentic = adapter.authentic_samples()
    forged = adapter.forged_samples()
    assert len(authentic) >= 2
    assert len(forged) >= 2

    # CASIA may have masks; check that ground truth records mask provenance.
    for s in forged:
        assert "mask_provenance" in s.ground_truth


def test_casia2_adapter_image_level_only_when_no_mask(tmp_path: Path) -> None:
    """CASIA v2 samples without masks have mask_path=None."""
    root = tmp_path / "casia2_nomask"
    images_dir = root / "images" / "Au"
    images_dir.mkdir(parents=True)
    _write_png(images_dir / "Au_00001.jpg", [[(120, 120, 120)] * 32 for _ in range(32)])

    adapter = Casia2Adapter(root)
    manifest = adapter.load_manifest()

    # No masks directory -> all mask_path should be None.
    for s in manifest.samples:
        assert s.mask_path is None


# -----------------------------------------------------------------------
# MICC-F220 tests
# -----------------------------------------------------------------------


def test_micc_f220_adapter_loads_synthetic_fixture(tmp_path: Path) -> None:
    """MICC-F220 loader enumerates samples from a synthetic fixture."""
    root = _make_micc_f220_fixture(tmp_path)
    adapter = MiccF220Adapter(root)
    manifest = adapter.load_manifest()

    assert manifest.name == "micc_f220"
    assert manifest.license, "license must be documented"

    authentic = adapter.authentic_samples()
    forged = adapter.forged_samples()
    assert len(authentic) >= 2
    assert len(forged) >= 2

    # MICC-F220 has image-level labels only: no masks.
    for s in manifest.samples:
        assert s.mask_path is None


def test_micc_f220_adapter_no_masks(tmp_path: Path) -> None:
    """MICC-F220 sample_image returns None for mask."""
    root = _make_micc_f220_fixture(tmp_path)
    adapter = MiccF220Adapter(root)
    adapter.load_manifest()

    sample = adapter.forged_samples()[0]
    image_bytes, _mask_bytes = adapter.sample_image(sample)
    assert len(image_bytes) > 0
    assert _mask_bytes is None


# -----------------------------------------------------------------------
# Adapter registry tests
# -----------------------------------------------------------------------


def test_dataset_adapters_registry() -> None:
    """All expected dataset adapters are registered."""
    expected = {"comofod", "coverage", "casia_v2", "micc_f220"}
    assert set(DATASET_ADAPTERS.keys()) == expected

    from tools.datasets.base import DatasetAdapter

    for _name, adapter_cls in DATASET_ADAPTERS.items():
        assert issubclass(adapter_cls, DatasetAdapter)


def test_synthetic_dataset_generator_in_registered() -> None:
    """SyntheticDatasetGenerator is importable from the datasets package."""
    from tools.datasets import SyntheticDatasetGenerator

    assert SyntheticDatasetGenerator is not None


# -----------------------------------------------------------------------
# SampleCategory tests
# -----------------------------------------------------------------------


def test_sample_category_values() -> None:
    """SampleCategory enum values match expected forensic categories."""
    assert SampleCategory.AUTHENTIC.value == "authentic"
    assert SampleCategory.COPY_MOVE.value == "copy_move"
    assert SampleCategory.SPLICING.value == "splicing"
    assert SampleCategory.RECOMPRESSION.value == "recompression"
    assert SampleCategory.RESIZING.value == "resizing"
    assert SampleCategory.METADATA_MANIPULATION.value == "metadata_manipulation"
    assert SampleCategory.NOISE_INCONSISTENCY.value == "noise_inconsistency"
    assert SampleCategory.REFERENCE_CHANGE.value == "reference_change"
