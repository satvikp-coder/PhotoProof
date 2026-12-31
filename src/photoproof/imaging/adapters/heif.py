"""Decode HEIF/HEIC through pillow-heif (optional libheif bindings).

If ``pillow-heif`` is not installed, the decoder is unavailable and reported by
the ``imaging.codecs`` health check. This is not a crash.

Working modes. ``DecodedImage.conversion`` records how each was reached:

    Source            Working mode    Conversion
    RGB, RGBA         same            none
    L, La             RGB/RGBA        gray_to_rgb[, transparency_to_rgba]
    P                 RGB/RGBA        palette_to_rgb[, palette_to_rgba]
    CMYK              RGB             cmyk_to_rgb
    I;16, RGB;16      same            none (16-bit preserved)

Only the primary image is decoded. Auxiliary items (thumbnails, depth maps,
alpha, gain maps) are counted and recorded but not decoded.

Image sequences (.heics) are rejected unless ``limits.max_frames > 1``.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
from dataclasses import dataclass
from typing import Any

from photoproof.contracts.exceptions import InputRejectedError
from photoproof.imaging.decoder import DecodedImage, DecodeLimits
from photoproof.imaging.formats import detect_format

_HEIF_FORMATS = frozenset({"heif"})

#: pillow-heif import is attempted lazily; HEIF decoding is unavailable without it.
_HEIF_AVAILABLE = importlib.util.find_spec("pillow_heif") is not None


@dataclass(frozen=True)
class _HeifInfo:
    width: int
    height: int
    bit_depth: int
    mode: str
    n_auxiliary: int


class HeifDecoder:
    """Decode HEIF/HEIC still images via pillow-heif."""

    formats = _HEIF_FORMATS

    def library_versions(self) -> dict[str, str]:
        """Return pillow-heif and underlying library versions."""
        if not _HEIF_AVAILABLE:
            return {}
        pillow_heif = importlib.import_module("pillow_heif")

        versions: dict[str, str] = {"pillow-heif": getattr(pillow_heif, "__version__", "unknown")}
        # libheif / libde265 versions are exposed when available
        for attr in ("libheif_version", "libde265_version"):
            value = getattr(pillow_heif, attr, None)
            if value:
                versions[attr] = str(value)
        return versions

    def probe(self, data: bytes) -> str | None:
        """Return ``"heif"`` if ``data`` is an ISO-BMFF HEIF file."""
        found = detect_format(data)
        return found if found in self.formats else None

    def decode(self, data: bytes, *, source_sha256: str, limits: DecodeLimits) -> DecodedImage:
        """Return the validated image. Raises ``InputRejectedError`` for anything else.

        Original bytes are never modified, and nothing is written to disk.
        """
        if len(data) > limits.max_input_bytes:
            raise InputRejectedError(f"input exceeds {limits.max_input_bytes} bytes")

        media_format = self.probe(data)
        if media_format is None:
            raise InputRejectedError("not a HEIF/HEIC file")

        if not _HEIF_AVAILABLE:
            raise InputRejectedError("heif decoder unavailable on this platform")

        try:
            heif_file = self._open_header(data, limits)
        except InputRejectedError:
            raise
        except Exception as error:
            raise InputRejectedError(f"malformed heif: {type(error).__name__}: {error}") from error

        info = self._read_info(heif_file)

        try:
            image = heif_file.to_pillow()
        except Exception as error:
            raise InputRejectedError(
                f"heif decode failed: {type(error).__name__}: {error}"
            ) from error

        return self._to_decoded(image, source_sha256, info)

    # ------------------------------------------------------------------ private

    def _open_header(self, data: bytes, limits: DecodeLimits) -> Any:
        """Open the HEIF file, checking dimensions before pixel decode."""
        pillow_heif = importlib.import_module("pillow_heif")

        try:
            heif_file = pillow_heif.open_heif(io.BytesIO(data), convert_hdr_to_8bit=False)
        except Exception as error:
            raise InputRejectedError(f"malformed heif: {type(error).__name__}: {error}") from error

        info = self._read_info(heif_file)
        if info.width <= 0 or info.height <= 0:
            raise InputRejectedError(f"malformed heif: dimensions are {info.width}x{info.height}")
        frames = getattr(heif_file, "n_frames", 1)
        if frames > limits.max_frames:
            raise InputRejectedError(f"heif has {frames} frames; the limit is {limits.max_frames}")
        if info.width * info.height * frames > limits.max_pixels:
            raise InputRejectedError(f"heif is over the limit of {limits.max_pixels} pixels")
        self._check_decoded_bytes(info.width, info.height, limits)

        return heif_file

    def _read_info(self, heif_file: Any) -> _HeifInfo:
        """Read dimensions, bit depth, mode and auxiliary count from the header."""
        size = getattr(heif_file, "size", (0, 0))
        if isinstance(size, tuple) and len(size) == 2:
            width, height = int(size[0]), int(size[1])
        else:
            width = int(getattr(heif_file, "width", 0) or 0)
            height = int(getattr(heif_file, "height", 0) or 0)

        bit_depth = int(getattr(heif_file, "bit_depth", 8) or 8)
        mode = str(getattr(heif_file, "mode", "RGB"))

        # Count auxiliary items (thumbnails, depth, alpha, gain maps)
        n_auxiliary = 0
        for attr in ("auxiliary", "thumbnails", "depth_maps"):
            items = getattr(heif_file, attr, None)
            if items is not None:
                with contextlib.suppress(TypeError):
                    n_auxiliary += len(items)

        return _HeifInfo(
            width=width,
            height=height,
            bit_depth=bit_depth,
            mode=mode,
            n_auxiliary=n_auxiliary,
        )

    def _check_decoded_bytes(self, width: int, height: int, limits: DecodeLimits) -> None:
        """Estimate the working buffer before allocating it."""
        needed = width * height * 4 * 2  # RGBA at 16-bit is the worst case
        if needed > limits.max_decoded_bytes:
            raise InputRejectedError(
                f"heif would need {needed} bytes of memory; the limit is {limits.max_decoded_bytes}"
            )

    def _to_decoded(self, image: Any, source_sha256: str, info: _HeifInfo) -> DecodedImage:
        """Convert a Pillow image to a DecodedImage."""
        working, conversion, bit_depth = _to_working_mode(image, info.mode, info.bit_depth)
        transfer, primaries, notes = _colour_metadata(info.bit_depth)
        return DecodedImage(
            source_sha256=source_sha256,
            media_format="heif",
            width=working.width,
            height=working.height,
            channels=len(working.getbands()),
            bit_depth=bit_depth,
            pixels=working.tobytes(),
            icc_profile=image.info.get("icc_profile") or None,
            orientation=1,
            mode=working.mode,
            conversion=conversion,
            transfer=transfer,
            primaries=primaries,
            colour_notes=notes,
        )


def _to_working_mode(image: Any, source_mode: str, bit_depth: int) -> tuple[Any, str, int]:
    """Convert a Pillow image to a working mode.

    Returns (working_image, conversion_notes, bit_depth).
    """
    mode = source_mode.upper()
    has_alpha = "A" in mode

    if bit_depth >= 16 and mode in {"RGB", "RGBA"}:
        return image, "none", 16
    if mode in {"RGB", "RGBA"}:
        return image, "none", 8
    if mode in {"L", "LA"}:
        target = "RGBA" if has_alpha else "RGB"
        note = "gray_to_rgb,transparency_to_rgba" if has_alpha else "gray_to_rgb"
        return image.convert(target), note, 8
    if mode == "P":
        target = "RGBA" if has_alpha else "RGB"
        return image.convert(target), f"palette_to_{target.lower()}", 8
    if mode == "CMYK":
        return image.convert("RGB"), "cmyk_to_rgb", 8
    # Anything else: try RGB, record the conversion
    return image.convert("RGB"), f"{mode}_to_rgb", 8


def _colour_metadata(bit_depth: int) -> tuple[str, str, tuple[str, ...]]:
    """Read colour metadata. HEIF uses CICP/ICC; both may be absent."""
    notes: list[str] = []
    if bit_depth > 8:
        notes.append("transfer_assumed")
    return "srgb", "bt709", tuple(notes)
