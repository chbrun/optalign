"""Hardware-agnostic data structures for the acquisition layer.

Deliberately free of any ``PyIndi`` import so the engine layer (``core/``)
can depend on these types without pulling in ``pyindi-client`` — see
``indi_client.py``, which imports and re-exports them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CaptureSettings:
    """Parameters for a single exposure."""

    exposure_s: float
    gain: float | None = None
    bin_x: int = 1
    bin_y: int = 1


@dataclass(frozen=True)
class CaptureResult:
    """Outcome of a single successful capture."""

    fits_path: Path
    focal_length_mm: float | None
    pixel_size_um: float | None
