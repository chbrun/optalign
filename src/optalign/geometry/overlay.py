"""Guide-frame footprint projected into the imager's pixel frame.

Phase 8 "light" visual overlay: the guide field's 4 corners, transformed
into the imager's pixel frame via WCS, with no resampling — cheap enough
for the live GUI loop. For the pixel-accurate, resampled version (real
reprojection of the guide *image*, not just its outline), see
``geometry.reprojection`` — deliberately a separate module, since that one
requires the optional ``reproject`` extra and this one does not.

Pure function, no I/O, no INDI, no GUI dependency — same spirit as
``geometry/alignment.py``.
"""

from __future__ import annotations

import numpy as np
from astropy.wcs import WCS


def guide_footprint_in_imager_frame(
    guide_wcs: WCS, guide_image_shape: tuple[int, int], imager_wcs: WCS
) -> np.ndarray:
    """Project the guide frame's 4 corners into the imager's pixel frame.

    ``guide_image_shape`` is ``(naxis1, naxis2)`` i.e. ``(width, height)``,
    the same convention as :func:`geometry.alignment.compute_alignment_vector`.
    Returns a ``(4, 2)`` array of 0-indexed ``(x, y)`` imager-pixel
    coordinates, corners in order bottom-left, bottom-right, top-right,
    top-left — plotting them as a closed polygon draws the guide FOV
    outline over the imager image.
    """
    naxis1, naxis2 = guide_image_shape
    guide_corners_x = np.array([0, naxis1 - 1, naxis1 - 1, 0])
    guide_corners_y = np.array([0, 0, naxis2 - 1, naxis2 - 1])

    sky_corners = guide_wcs.pixel_to_world(guide_corners_x, guide_corners_y)
    imager_x, imager_y = imager_wcs.world_to_pixel(sky_corners)
    return np.column_stack([imager_x, imager_y])
