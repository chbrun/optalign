"""Pixel-accurate guide-onto-imager reprojection (Phase 8 "full" overlay).

On-demand, occasional fine-grained verification — not the live loop (see
``geometry.overlay`` for the cheap, corners-only version used there).

Requires the optional ``reproject`` extra (``pip install optalign[reproject]``).
This module does a hard top-level ``import reproject``, same pattern as
``acquisition/indi_client.py`` does for ``PyIndi``: it is simply not meant
to be imported unless the extra is installed, and callers (the GUI) are
expected to import it lazily — only when the user actually asks for a full
overlay — so the rest of the app works fine without it.
"""

from __future__ import annotations

import numpy as np
from astropy.wcs import WCS
from reproject import reproject_interp


def reproject_guide_onto_imager(
    guide_data: np.ndarray,
    guide_wcs: WCS,
    imager_wcs: WCS,
    imager_shape: tuple[int, int],
) -> np.ndarray:
    """Resample the guide frame's pixel data onto the imager's pixel grid.

    ``imager_shape`` is ``(naxis2, naxis1)`` — ``(height, width)``, the
    numpy/FITS-array convention ``reproject_interp`` expects, unlike the
    ``(naxis1, naxis2)`` convention used for the WCS/shape tuples elsewhere
    in this codebase (e.g. ``geometry.overlay``,
    ``geometry.alignment.compute_alignment_vector``).

    Pixels outside the guide's footprint come back as ``NaN``.
    """
    reprojected, _footprint = reproject_interp(
        (guide_data, guide_wcs), imager_wcs, shape_out=imager_shape
    )
    return reprojected
