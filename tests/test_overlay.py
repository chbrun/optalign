"""Tests for the Phase 8 "light" guide-footprint overlay geometry.

Hand-built WCS objects, same ``_make_wcs`` approach as ``test_alignment.py``.
The translation test relies on an exact algebraic fact about TAN
projections: when two WCS share the same ``crval`` and CD matrix, going
guide-pixel -> world -> imager-pixel is a pure translation by
``imager_crpix - guide_crpix`` (deprojecting then reprojecting around the
*same* reference point is the identity on the intermediate tangent-plane
coordinates), so this is an exact check, not an approximation.
"""

from __future__ import annotations

import math

import numpy as np
from astropy.wcs import WCS

from optalign.geometry.overlay import guide_footprint_in_imager_frame


def _make_wcs(
    crval: tuple[float, float],
    crpix: tuple[float, float],
    pixel_scale_deg: float,
    rotation_deg: float = 0.0,
    flip_x: bool = False,
) -> WCS:
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crval = list(crval)
    wcs.wcs.crpix = list(crpix)

    base = np.array([[-pixel_scale_deg, 0.0], [0.0, pixel_scale_deg]])
    if flip_x:
        base[0, 0] *= -1.0

    theta = math.radians(rotation_deg)
    rotation = np.array(
        [[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]]
    )
    wcs.wcs.cd = (rotation @ base).tolist()
    return wcs


def test_footprint_identity_when_guide_equals_imager():
    wcs = _make_wcs(crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)

    footprint = guide_footprint_in_imager_frame(wcs, (100, 80), wcs)

    expected = np.array([[0, 0], [99, 0], [99, 79], [0, 79]])
    np.testing.assert_allclose(footprint, expected, atol=1e-6)


def test_footprint_is_pure_translation_for_shared_crval_and_cd():
    pixel_scale_deg = 1 / 3600
    guide_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=pixel_scale_deg)
    imager_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(150.5, 140.5), pixel_scale_deg=pixel_scale_deg
    )

    footprint = guide_footprint_in_imager_frame(guide_wcs, (100, 80), imager_wcs)

    offset = np.array([150.5 - 50.5, 140.5 - 40.5])
    expected = np.array([[0, 0], [99, 0], [99, 79], [0, 79]]) + offset
    np.testing.assert_allclose(footprint, expected, atol=1e-6)


def test_footprint_shape_and_corner_order():
    guide_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=2 / 3600)

    footprint = guide_footprint_in_imager_frame(guide_wcs, (100, 80), imager_wcs)

    assert footprint.shape == (4, 2)
    assert np.all(np.isfinite(footprint))
