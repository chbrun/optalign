"""Tests for the Phase 8 "full" pixel-accurate reprojection overlay.

Skipped entirely if the optional 'reproject' extra isn't installed — same
pattern as ``test_indi_client.py``'s ``pytest.importorskip("PyIndi", ...)``.
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from astropy.wcs import WCS

pytest.importorskip("reproject", reason="reproject (optional 'reproject' extra) not installed")

from optalign.geometry.reprojection import reproject_guide_onto_imager


def _make_wcs(
    crval: tuple[float, float],
    crpix: tuple[float, float],
    pixel_scale_deg: float,
    rotation_deg: float = 0.0,
) -> WCS:
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crval = list(crval)
    wcs.wcs.crpix = list(crpix)

    base = np.array([[-pixel_scale_deg, 0.0], [0.0, pixel_scale_deg]])
    theta = math.radians(rotation_deg)
    rotation = np.array(
        [[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]]
    )
    wcs.wcs.cd = (rotation @ base).tolist()
    return wcs


def test_reproject_identity_wcs_reproduces_input():
    wcs = _make_wcs(crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)
    rng = np.random.default_rng(0)
    guide_data = rng.uniform(0, 1000, size=(80, 100))

    reprojected = reproject_guide_onto_imager(
        guide_data, wcs, wcs, imager_shape=(80, 100)
    )

    np.testing.assert_allclose(reprojected, guide_data, atol=1e-6)


def test_reproject_returns_imager_shape():
    guide_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(30.5, 25.5), pixel_scale_deg=1 / 3600)
    guide_data = np.ones((80, 100))

    reprojected = reproject_guide_onto_imager(
        guide_data, guide_wcs, imager_wcs, imager_shape=(60, 120)
    )

    assert reprojected.shape == (60, 120)


def test_reproject_disjoint_footprint_is_all_nan():
    guide_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)
    # Pointing far enough away that the two small fields never overlap.
    imager_wcs = _make_wcs(crval=(200.0, -60.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)
    guide_data = np.ones((80, 100))

    reprojected = reproject_guide_onto_imager(
        guide_data, guide_wcs, imager_wcs, imager_shape=(80, 100)
    )

    assert np.all(np.isnan(reprojected))
