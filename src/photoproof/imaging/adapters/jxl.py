"""Decode JPEG XL through an optional libjxl binding.

If no JPEG XL binding is installed, the decoder is unavailable and reported by
the ``imaging.codecs`` health check. This is not a crash.

JPEG XL (ISO/IEC 18181) is a modern image format with good compression and
support for both lossy and lossless coding. A Python binding such as
``pillow-jxl`` exposes it through Pillow's plugin mechanism.
"""

from __future__ import annotations

import importlib.util
import io
from dataclasses import dataclass
from typing import Any

from photoproof.contracts.exceptions import InputRejectedError
from photoproof.imaging.decoder import DecodedImage, DecodeLimits
from photoproof.imaging.formats import detect_format

_JXL_FORMATS = frozenset({"jxl"})

#: JPEG XL binding availability is checked lazily; decoding is unavailable without it.
_JXL_AVAILABLE = (
    importlib.util.find_spec("pillow_jxl") is not None
    or importlib.util.find_spec("jxl") is not None
)


@dataclass(frozen=True)
class _JxlInfo:
    width: int
    height: int
    bit_depth: int
    mode: str


class JxlDecoder:
    """Decode JPEG XL images via an optional binding."""

    formats = _JXL_FORMATS

    def library_versions(self) -> dict[str, str]:
        """Return binding and library versions if available."""
        if not _JXL_AVAILABLE:
            return {}
        mod_name = "pillow_jxl" if importlib.util.find_spec("pillow_jxl") else "jxl"
        mod = importlib.import_module(mod_name)

        versions: dict[str, str] = {}
        for attr in ("__version__", "libjxl_version"):
            value = getattr(mod, attr, None)
            if value:
                versions[attr] = str(value)
        return versions

    def probe(self, data: bytes) -> str | None:
        """Return ``"jxl"`` if ``data`` is a JPEG XL file."""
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
            raise InputRejectedError("not a JPEG XL file")

        if not _JXL_AVAILABLE:
            raise InputRejectedError("jpeg xl decoder unavailable on this platform")

        try:
            image = self._open_and_decode(data, limits)
        except InputRejectedError:
            raise
        except Exception as error:
            raise InputRejectedError(f"malformed jxl: {type(error).__name__}: {error}") from error

        return self._to_decoded(image, source_sha256)

    # ------------------------------------------------------------------ private

    def _open_and_decode(self, data: bytes, limits: DecodeLimits) -> Any:
        """Open the JPEG XL file, checking dimensions before pixel decode."""
        mod_name = "pillow_jxl" if importlib.util.find_spec("pillow_jxl") else "jxl"
        mod = importlib.import_module(mod_name)

        if hasattr(mod, "open_jxl"):
            image = mod.open_jxl(io.BytesIO(data))
        else:
            image = mod.decode(io.BytesIO(data))

        width, height = image.size
        if width <= 0 or height <= 0:
            raise InputRejectedError(f"malformed jxl: dimensions are {width}x{height}")
        if width * height > limits.max_pixels:
            raise InputRejectedError(f"jxl is over the limit of {limits.max_pixels} pixels")
        needed = width * height * 4 * 2  # RGBA at 16-bit worst case
        if needed > limits.max_decoded_bytes:
            raise InputRejectedError(
                f"jxl would need {needed} bytes of memory; the limit is {limits.max_decoded_bytes}"
            )

        return image

    def _to_decoded(self, image: Any, source_sha256: str) -> DecodedImage:
        """Convert a decoded image to a DecodedImage."""
        mode = image.mode.upper()
        bit_depth = 16 if mode.endswith(";16") else 8
        has_alpha = "A" in mode

        if mode in {"RGB", "RGBA"}:
            working, conversion = image, "none"
        elif mode in {"L", "LA"}:
            target = "RGBA" if has_alpha else "RGB"
            conversion = "gray_to_rgb,transparency_to_rgba" if has_alpha else "gray_to_rgb"
            working = image.convert(target)
        elif mode == "P":
            target = "RGBA" if has_alpha else "RGB"
            conversion = f"palette_to_{target.lower()}"
            working = image.convert(target)
        elif mode == "CMYK":
            working, conversion = image.convert("RGB"), "cmyk_to_rgb"
        else:
            working, conversion = image.convert("RGB"), f"{mode}_to_rgb"

        return DecodedImage(
            source_sha256=source_sha256,
            media_format="jxl",
            width=working.width,
            height=working.height,
            channels=len(working.getbands()),
            bit_depth=bit_depth,
            pixels=working.tobytes(),
            icc_profile=image.info.get("icc_profile") or None,
            orientation=1,
            mode=working.mode,
            conversion=conversion,
            transfer="srgb",
            primaries="bt709",
            colour_notes=(),
        )
