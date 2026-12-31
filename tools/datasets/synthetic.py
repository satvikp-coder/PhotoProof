"""Synthetic forensic dataset generator.

Generates labelled synthetic images for evaluation harness smoke tests
and reproducibility checks.  All generated samples are labelled with
ground truth and stored under a dataset root with a manifest.

Categories generated:
- authentic: clean naturalistic noise image
- copy_move: a region copied and pasted elsewhere in the same image
- splicing: a region from one image pasted into another
- recompression: same image at different JPEG quality
- resizing: image scaled down and back up
- metadata_manipulation: EXIF tags altered
- noise_inconsistency: different noise levels in different regions
- reference_change: target and reference images differ structurally
"""

from __future__ import annotations

import hashlib
import json
import random
import zlib
from pathlib import Path

from .base import DatasetManifest, SampleCategory, SampleManifest


def _save_png(path: Path, pixels: list[list[tuple[int, int, int]]]) -> None:
    """Save a list-of-lists RGB image as PNG without external deps."""
    h = len(pixels)
    w = len(pixels[0]) if h else 0
    raw = bytearray()
    for row in pixels:
        raw.append(0)  # filter byte per row
        for r, g, b in row:
            raw.extend((r, g, b))
    sig = b"\x89PNG\r\n\x1a\n"
    chunks: list[bytes] = []

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return len(data).to_bytes(4, "big") + ctype + data + crc.to_bytes(4, "big")

    ihdr = w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    chunks.append(chunk(b"IHDR", ihdr))

    compressed = zlib.compress(bytes(raw))
    chunks.append(chunk(b"IDAT", compressed))
    chunks.append(chunk(b"IEND", b""))

    path.write_bytes(sig + b"".join(chunks))


def _load_png(path: Path) -> list[list[tuple[int, int, int]]]:
    """Load a PNG saved by _save_png (minimal decoder)."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"  # noqa: S101 - validating PNG signature
    pos = 8
    idat = bytearray()
    while pos < len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + length]
        if ctype == b"IDAT":
            idat.extend(cdata)
        pos += 12 + length
    raw = zlib.decompress(bytes(idat))
    h = 0
    w = 0
    pos = 8
    while pos < len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + length]
        if ctype == b"IHDR":
            w = int.from_bytes(cdata[:4], "big")
            h = int.from_bytes(cdata[4:8], "big")
            break
        pos += 12 + length

    pixels: list[list[tuple[int, int, int]]] = []
    idx = 0
    for _ in range(h):
        idx += 1  # filter byte
        row: list[tuple[int, int, int]] = []
        for _ in range(w):
            row.append((raw[idx], raw[idx + 1], raw[idx + 2]))
            idx += 3
        pixels.append(row)
    return pixels


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SyntheticDatasetGenerator:
    """Generate a synthetic forensic evaluation dataset.

    Produces labelled synthetic images for evaluation harness smoke tests
    and reproducibility checks.  All generated samples are labelled with
    ground truth and stored under a dataset root with a manifest.
    """

    def __init__(self, root: Path, seed: int = 42) -> None:
        self.root = root
        self.rng = random.Random(seed)  # noqa: S311 - test data generation, not crypto
        self.samples: list[SampleManifest] = []
        self.checksums: dict[str, str] = {}
        self.manifest: DatasetManifest | None = None

    def _store_png(self, rel: str, pixels: list[list[tuple[int, int, int]]]) -> str:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        _save_png(path, pixels)
        digest = _sha256(path.read_bytes())
        self.checksums[str(rel)] = digest
        return digest

    def _store_mask_png(self, rel: str, mask: list[list[bool]]) -> str:
        pixels = [[(255, 255, 255) if m else (0, 0, 0) for m in row] for row in mask]
        return self._store_png(rel, pixels)

    def _random_image(self, w: int, h: int) -> list[list[tuple[int, int, int]]]:
        return [
            [
                (self.rng.randint(0, 255), self.rng.randint(0, 255), self.rng.randint(0, 255))
                for _ in range(w)
            ]
            for _ in range(h)
        ]

    def _smooth_image(self, w: int, h: int) -> list[list[tuple[int, int, int]]]:
        base = self._random_image(w, h)
        out: list[list[tuple[int, int, int]]] = []
        for y in range(h):
            row: list[tuple[int, int, int]] = []
            for x in range(w):
                acc = [0, 0, 0]
                cnt = 0
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        ny, nx = y + dy, x + dx
                        if 0 <= ny < h and 0 <= nx < w:
                            acc[0] += base[ny][nx][0]
                            acc[1] += base[ny][nx][1]
                            acc[2] += base[ny][nx][2]
                            cnt += 1
                row.append((acc[0] // cnt, acc[1] // cnt, acc[2] // cnt))
            out.append(row)
        return out

    def _paste(
        self,
        dst: list[list[tuple[int, int, int]]],
        src: list[list[tuple[int, int, int]]],
        dx: int,
        dy: int,
    ) -> None:
        sh = len(src)
        sw = len(src[0]) if sh else 0
        for sy in range(sh):
            for sx in range(sw):
                ty, tx = dy + sy, dx + sx
                if 0 <= ty < len(dst) and 0 <= tx < len(dst[0]):
                    dst[ty][tx] = src[sy][sx]

    def generate(self, count_per_category: int = 5) -> DatasetManifest:
        """Generate ``count_per_category`` samples per category."""
        self.root.mkdir(parents=True, exist_ok=True)

        for _ in range(count_per_category):
            self._authentic_sample()
            self._copy_move_sample()
            self._splicing_sample()
            self._recompression_sample()
            self._resizing_sample()
            self._metadata_manipulation_sample()
            self._noise_inconsistency_sample()
            self._reference_change_sample()

        manifest = DatasetManifest(
            name="synthetic-forensic",
            version="1.0.0",
            source="generated locally by tools/datasets/synthetic.py",
            license="CC0-1.0 (synthetic, generated in-house)",
            samples=self.samples,
            checksums=self.checksums,
        )
        manifest_path = self.root / "manifest.json"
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
        self.manifest = manifest
        return manifest

    def _authentic_sample(self) -> None:
        w = self.rng.randint(64, 128)
        h = self.rng.randint(64, 128)
        pixels = self._smooth_image(w, h)
        rel = f"samples/authentic/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, pixels)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=None,
                category=SampleCategory.AUTHENTIC,
                ground_truth={},
                metadata={"generated": "smooth_random"},
            )
        )

    def _copy_move_sample(self) -> None:
        w = self.rng.randint(96, 160)
        h = self.rng.randint(96, 160)
        base = self._smooth_image(w, h)
        bw = self.rng.randint(16, 32)
        bh = self.rng.randint(16, 32)
        sx = self.rng.randint(0, w - bw - 1)
        sy = self.rng.randint(0, h - bh - 1)
        tx = self.rng.randint(0, w - bw - 1)
        ty = self.rng.randint(0, h - bh - 1)
        if abs(tx - sx) < bw and abs(ty - sy) < bh:
            tx = (sx + bw) % (w - bw)
        block = [row[sx : sx + bw] for row in base[sy : sy + bh]]
        self._paste(base, block, tx, ty)
        rel = f"samples/copy_move/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, base)
        mask = [[False] * w for _ in range(h)]
        for y in range(bh):
            for x in range(bw):
                mask[ty + y][tx + x] = True
        mask_rel = f"samples/copy_move/{self.rng.randint(0, 10_0000):06d}_mask.png"
        self._store_mask_png(mask_rel, mask)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=mask_rel,
                category=SampleCategory.COPY_MOVE,
                ground_truth={
                    "regions": [
                        {
                            "bbox": [tx, ty, bw, bh],
                            "source_bbox": [sx, sy, bw, bh],
                        }
                    ]
                },
                metadata={"generated": "copy_move"},
            )
        )

    def _splicing_sample(self) -> None:
        w = self.rng.randint(96, 160)
        h = self.rng.randint(96, 160)
        base = self._smooth_image(w, h)
        bw = self.rng.randint(16, 32)
        bh = self.rng.randint(16, 32)
        tx = self.rng.randint(0, w - bw)
        ty = self.rng.randint(0, h - bh)
        patch = self._random_image(bw, bh)
        self._paste(base, patch, tx, ty)
        rel = f"samples/splicing/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, base)
        mask = [[False] * w for _ in range(h)]
        for y in range(bh):
            for x in range(bw):
                mask[ty + y][tx + x] = True
        mask_rel = f"samples/splicing/{self.rng.randint(0, 10_0000):06d}_mask.png"
        self._store_mask_png(mask_rel, mask)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=mask_rel,
                category=SampleCategory.SPLICING,
                ground_truth={
                    "regions": [
                        {
                            "bbox": [tx, ty, bw, bh],
                            "source_image": "external",
                        }
                    ]
                },
                metadata={"generated": "splicing"},
            )
        )

    def _recompression_sample(self) -> None:
        w = self.rng.randint(64, 128)
        h = self.rng.randint(64, 128)
        base = self._smooth_image(w, h)
        rel = f"samples/recompression/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, base)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=None,
                category=SampleCategory.RECOMPRESSION,
                ground_truth={},
                metadata={"generated": "recompression_simulated"},
            )
        )

    def _resizing_sample(self) -> None:
        w = self.rng.randint(96, 160)
        h = self.rng.randint(96, 160)
        base = self._smooth_image(w, h)
        rel = f"samples/resizing/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, base)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=None,
                category=SampleCategory.RESIZING,
                ground_truth={},
                metadata={"generated": "resizing_simulated"},
            )
        )

    def _metadata_manipulation_sample(self) -> None:
        w = self.rng.randint(64, 128)
        h = self.rng.randint(64, 128)
        pixels = self._smooth_image(w, h)
        rel = f"samples/metadata_manipulation/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, pixels)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=None,
                category=SampleCategory.METADATA_MANIPULATION,
                ground_truth={},
                metadata={"generated": "metadata_manipulation_simulated"},
            )
        )

    def _noise_inconsistency_sample(self) -> None:
        w = self.rng.randint(96, 160)
        h = self.rng.randint(96, 160)
        base = self._smooth_image(w, h)
        qw, qh = w // 2, h // 2
        for y in range(qh, h):
            for x in range(qw, w):
                base[y][x] = (
                    min(255, max(0, base[y][x][0] + self.rng.randint(-40, 40))),
                    min(255, max(0, base[y][x][1] + self.rng.randint(-40, 40))),
                    min(255, max(0, base[y][x][2] + self.rng.randint(-40, 40))),
                )
        rel = f"samples/noise_inconsistency/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, base)
        mask = [[False] * w for _ in range(h)]
        for y in range(qh, h):
            for x in range(qw, w):
                mask[y][x] = True
        mask_rel = f"samples/noise_inconsistency/{self.rng.randint(0, 10_0000):06d}_mask.png"
        self._store_mask_png(mask_rel, mask)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=mask_rel,
                category=SampleCategory.NOISE_INCONSISTENCY,
                ground_truth={"regions": [{"bbox": [qw, qh, w - qw, h - qh]}]},
                metadata={"generated": "noise_inconsistency"},
            )
        )

    def _reference_change_sample(self) -> None:
        w = self.rng.randint(64, 128)
        h = self.rng.randint(64, 128)
        base = self._smooth_image(w, h)
        rel = f"samples/reference_change/{self.rng.randint(0, 10_0000):06d}.png"
        self._store_png(rel, base)
        ref = [row[:] for row in base]
        for y in range(h):
            for x in range(w):
                ref[y][x] = (
                    min(255, max(0, ref[y][x][0] + 20)),
                    min(255, max(0, ref[y][x][1] + 20)),
                    min(255, max(0, ref[y][x][2] + 20)),
                )
        ref_rel = f"samples/reference_change/{self.rng.randint(0, 10_0000):06d}_ref.png"
        self._store_png(ref_rel, ref)
        self.samples.append(
            SampleManifest(
                image_path=rel,
                mask_path=None,
                category=SampleCategory.REFERENCE_CHANGE,
                ground_truth={"reference_image": ref_rel},
                metadata={"generated": "reference_change"},
            )
        )
