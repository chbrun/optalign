"""Correction-vector geometry between the imaging and guide optical trains.

The imaging train is plate-solved once; its center RA/Dec is projected into
the guide train's pixel frame via ``WCS.world_to_pixel``, which natively
encodes any rotation or flip between the two trains — no manual
position-angle handling is needed. The vector between that projected pixel
and the guide sensor's own center pixel is the correction arrow the GUI
displays.

Every function here is pure (no I/O, no INDI, no GUI dependency) so it can be
unit-tested with hand-built WCS objects, independently of actual solving.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import astropy.units as u
import numpy as np
from astropy.coordinates import SkyCoord
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlignmentResult:
    """Correction vector from the guide sensor's center to the imager's center.

    ``dx_px``/``dy_px`` and ``angle_degrees`` use 0-indexed pixel coordinates
    and the standard math angle convention (0 deg = +x, 90 deg = +y),
    matching ``WCS.world_to_pixel`` and ``imshow(..., origin="lower")``.
    """

    dx_px: float
    dy_px: float
    dx_arcmin: float
    dy_arcmin: float
    distance_arcmin: float
    distance_percent_fov: float
    in_tolerance: bool
    angle_degrees: float


def compute_alignment_vector(
    imager_wcs: WCS,
    guide_wcs: WCS,
    guide_image_shape: tuple[int, int],
    *,
    tolerance_arcmin: float,
) -> AlignmentResult:
    """Compute the correction vector between the two optical trains.

    ``guide_image_shape`` is ``(naxis1, naxis2)`` i.e. ``(width, height)`` of
    the guide FITS frame, matching the FITS header convention. It is
    required explicitly rather than inferred from ``guide_wcs.pixel_shape``
    because ASTAP's minimal WCS solution (see ``solving/astap.py``) carries
    no NAXIS keywords, and inferring the sensor center from ``CRPIX``
    instead would silently assume ASTAP always solves full, uncropped
    frames.

    ``tolerance_arcmin`` has no default: it must come from the caller's YAML
    config, not be hardcoded here.
    """
    imager_center = SkyCoord(
        ra=imager_wcs.wcs.crval[0] * u.deg,
        dec=imager_wcs.wcs.crval[1] * u.deg,
        frame="icrs",
    )
    target_x, target_y = guide_wcs.world_to_pixel(imager_center)

    naxis1, naxis2 = guide_image_shape
    guide_center_x = (naxis1 - 1) / 2.0
    guide_center_y = (naxis2 - 1) / 2.0

    dx_px = float(target_x) - guide_center_x
    dy_px = float(target_y) - guide_center_y

    scales_deg = proj_plane_pixel_scales(guide_wcs)  # (deg/px, deg/px)
    dx_arcmin = dx_px * scales_deg[0] * 60.0
    dy_arcmin = dy_px * scales_deg[1] * 60.0
    distance_arcmin = math.hypot(dx_arcmin, dy_arcmin)

    fov_width_arcmin = naxis1 * scales_deg[0] * 60.0
    fov_height_arcmin = naxis2 * scales_deg[1] * 60.0
    fov_diagonal_arcmin = math.hypot(fov_width_arcmin, fov_height_arcmin)
    distance_percent_fov = (
        (distance_arcmin / fov_diagonal_arcmin) * 100.0 if fov_diagonal_arcmin else 0.0
    )

    angle_degrees = math.degrees(math.atan2(dy_px, dx_px))

    _log_relative_orientation(imager_wcs, guide_wcs)

    return AlignmentResult(
        dx_px=dx_px,
        dy_px=dy_px,
        dx_arcmin=dx_arcmin,
        dy_arcmin=dy_arcmin,
        distance_arcmin=distance_arcmin,
        distance_percent_fov=distance_percent_fov,
        in_tolerance=distance_arcmin <= tolerance_arcmin,
        angle_degrees=angle_degrees,
    )


def _log_relative_orientation(imager_wcs: WCS, guide_wcs: WCS) -> None:
    """Log the rotation/flip between the two WCS, for debugging only.

    ``world_to_pixel`` already accounts for both natively, so this never
    influences the computed vector — it only helps diagnose surprising
    correction vectors (e.g. "guide is mirrored relative to imager") when
    reviewing logs.
    """
    imager_matrix = imager_wcs.pixel_scale_matrix
    guide_matrix = guide_wcs.pixel_scale_matrix

    imager_angle = math.degrees(math.atan2(imager_matrix[1, 0], imager_matrix[0, 0]))
    guide_angle = math.degrees(math.atan2(guide_matrix[1, 0], guide_matrix[0, 0]))
    relative_rotation = (guide_angle - imager_angle + 180.0) % 360.0 - 180.0

    imager_flipped = np.linalg.det(imager_matrix) > 0
    guide_flipped = np.linalg.det(guide_matrix) > 0
    flip_detected = imager_flipped != guide_flipped

    logger.debug(
        "Guide vs imager WCS: relative rotation %.2f deg, flip detected: %s",
        relative_rotation,
        flip_detected,
    )
