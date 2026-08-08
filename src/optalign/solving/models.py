"""Data structures shared by the plate-solving layer."""

from __future__ import annotations

from dataclasses import dataclass

from astropy.wcs import WCS


@dataclass(frozen=True)
class SolveResult:
    """Outcome of a single ASTAP plate-solve attempt.

    On failure every field except ``success`` and ``error_message`` is
    ``None`` — callers must check ``success`` before touching ``wcs``.
    """

    success: bool
    wcs: WCS | None
    ra_deg: float | None
    dec_deg: float | None
    orientation_deg: float | None
    pixel_scale_arcsec: float | None
    error_message: str | None
