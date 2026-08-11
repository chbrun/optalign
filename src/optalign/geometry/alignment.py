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


@dataclass(frozen=True)
class OrientationResult:
    """Position-angle delta between the imager and guide WCS frames.

    Precursor to the Phase 8 rotation-alignment feature (compass display,
    drift check mode): this is the pure geometry half, independently
    testable from any GUI. See :func:`compute_orientation_delta` for the
    sign convention.
    """

    imager_position_angle_degrees: float
    guide_position_angle_degrees: float
    delta_degrees: float
    flip_detected: bool


def normalize_angle_degrees(angle_degrees: float) -> float:
    """Wrap an angle, in degrees, to the signed range ``(-180, 180]``.

    Shared by :func:`compute_orientation_delta` and, later, drift-vs-reference
    computations (Phase 8 check mode / compass) so every angle difference in
    the codebase wraps the same way.
    """
    return (angle_degrees + 180.0) % 360.0 - 180.0


def position_angle_degrees(wcs: WCS) -> float:
    """Angle of a WCS's pixel +x axis within its own local tangent plane.

    Uses ``wcs.pixel_scale_matrix``, whose first column is the pixel +x axis
    expressed in the WCS's local (world-axis-0, world-axis-1) tangent-plane
    basis. The angle is measured from world-axis-0 with the standard math
    convention (counter-clockwise positive, ``atan2``), in ``(-180, 180]``.

    This is a tangent-plane approximation (no spherical correction), which
    is the right trade-off here: it is cheap, and only the *difference*
    between two angles computed this way (see
    :func:`compute_orientation_delta`) is ever used, so a shared small
    systematic bias cancels out.
    """
    matrix = wcs.pixel_scale_matrix
    return math.degrees(math.atan2(matrix[1, 0], matrix[0, 0]))


def compute_orientation_delta(imager_wcs: WCS, guide_wcs: WCS) -> OrientationResult:
    """Compute the position-angle delta between the imager and guide trains.

    ``delta_degrees = guide PA - imager PA``, normalized to ``(-180, 180]``.
    A positive value means the guide frame's pixel +x axis is rotated
    counter-clockwise relative to the imager's, in the shared world tangent
    plane (see :func:`position_angle_degrees`) — this is a well-defined,
    testable number, but it is **not** by itself a "turn the guide ring
    clockwise by N degrees" instruction: the mapping from this WCS-frame
    angle to an actual hand-turn direction on the guide scope depends on
    each camera's mechanical-to-sensor mounting handedness, which this
    function has no way to know, and that mapping inverts whenever
    ``flip_detected`` is True (an odd number of mirrors/prisms between the
    two trains, e.g. a diagonal in one optical path and not the other).
    The Phase 8 compass GUI is expected to make the delta actionable
    instead by displaying it live while the user turns the ring, so the
    correct direction is read off the sign of convergence, not inferred
    from this docstring.

    ``world_to_pixel`` in :func:`compute_alignment_vector` already accounts
    for any rotation/flip between the two trains natively — this function
    never influences that computation, it only makes the angle explicit for
    diagnostics, drift checks, and the future compass display.
    """
    imager_pa = position_angle_degrees(imager_wcs)
    guide_pa = position_angle_degrees(guide_wcs)
    delta_degrees = normalize_angle_degrees(guide_pa - imager_pa)

    imager_flipped = np.linalg.det(imager_wcs.pixel_scale_matrix) > 0
    guide_flipped = np.linalg.det(guide_wcs.pixel_scale_matrix) > 0
    flip_detected = bool(imager_flipped != guide_flipped)

    return OrientationResult(
        imager_position_angle_degrees=imager_pa,
        guide_position_angle_degrees=guide_pa,
        delta_degrees=delta_degrees,
        flip_detected=flip_detected,
    )


def _log_relative_orientation(imager_wcs: WCS, guide_wcs: WCS) -> None:
    """Log the rotation/flip between the two WCS, for debugging only.

    ``world_to_pixel`` already accounts for both natively, so this never
    influences the computed vector — it only helps diagnose surprising
    correction vectors (e.g. "guide is mirrored relative to imager") when
    reviewing logs.
    """
    orientation = compute_orientation_delta(imager_wcs, guide_wcs)
    logger.debug(
        "Guide vs imager WCS: relative rotation %.2f deg, flip detected: %s",
        orientation.delta_degrees,
        orientation.flip_detected,
    )
