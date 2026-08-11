"""Tests for the correction-vector geometry.

All WCS objects here are hand-built with known parameters so the geometry
can be validated independently of actual ASTAP solving. The final test
exercises the same WCS objects Phase 1's ``astap.solve`` would hand back,
as an integration check between the two phases.
"""

from __future__ import annotations

import logging
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from astropy.wcs import WCS

from optalign.geometry import alignment
from optalign.solving import astap

LOGGER_NAME = "optalign.geometry.alignment"


def _make_wcs(
    crval: tuple[float, float],
    crpix: tuple[float, float],
    pixel_scale_deg: float,
    rotation_deg: float = 0.0,
    flip_x: bool = False,
) -> WCS:
    """Build a minimal TAN-projection WCS with a known CD matrix.

    With ``rotation_deg=0`` and ``flip_x=False`` this reproduces the "normal"
    astronomical orientation (RA increasing toward -x, Dec toward +y), i.e.
    a negative CD-matrix determinant.
    """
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


def test_perfectly_centered_gives_zero_vector():
    # crpix (500.5, 400.5), 1-indexed, is exactly the center of a 1000x800 frame.
    wcs = _make_wcs(crval=(10.0, 20.0), crpix=(500.5, 400.5), pixel_scale_deg=1 / 3600)

    result = alignment.compute_alignment_vector(
        imager_wcs=wcs, guide_wcs=wcs, guide_image_shape=(1000, 800), tolerance_arcmin=1.0
    )

    assert result.dx_px == pytest.approx(0.0, abs=1e-9)
    assert result.dy_px == pytest.approx(0.0, abs=1e-9)
    assert result.distance_arcmin == pytest.approx(0.0, abs=1e-9)
    assert result.distance_percent_fov == pytest.approx(0.0, abs=1e-9)
    assert result.in_tolerance is True


def test_known_offset_computes_exact_vector():
    pixel_scale_deg = 2 / 3600  # 2 arcsec/px
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=pixel_scale_deg)
    # Guide crval matches imager crval, so the imager center lands exactly on
    # guide crpix (600.0, 500.0), 1-indexed -> (599.0, 499.0) 0-indexed.
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(600.0, 500.0), pixel_scale_deg=pixel_scale_deg
    )

    result = alignment.compute_alignment_vector(
        imager_wcs=imager_wcs,
        guide_wcs=guide_wcs,
        guide_image_shape=(1000, 800),
        tolerance_arcmin=1.0,
    )

    # Guide center (0-indexed) is (499.5, 399.5); target is (599.0, 499.0).
    assert result.dx_px == pytest.approx(99.5)
    assert result.dy_px == pytest.approx(99.5)
    assert result.dx_arcmin == pytest.approx(99.5 * 2 / 60)
    assert result.dy_arcmin == pytest.approx(99.5 * 2 / 60)
    assert result.distance_arcmin == pytest.approx(math.hypot(99.5 * 2 / 60, 99.5 * 2 / 60))
    assert result.angle_degrees == pytest.approx(45.0)
    assert result.in_tolerance is False  # ~4.69 arcmin > 1.0 arcmin tolerance


def test_distance_percent_fov():
    pixel_scale_deg = 3 / 3600  # 3 arcsec/px
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=pixel_scale_deg)
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(600.0, 500.0), pixel_scale_deg=pixel_scale_deg
    )

    result = alignment.compute_alignment_vector(
        imager_wcs=imager_wcs,
        guide_wcs=guide_wcs,
        guide_image_shape=(1000, 1000),
        tolerance_arcmin=1.0,
    )

    fov_diagonal_arcmin = math.hypot(1000, 1000) * pixel_scale_deg * 60.0
    expected_percent = result.distance_arcmin / fov_diagonal_arcmin * 100.0
    assert result.distance_percent_fov == pytest.approx(expected_percent)


def test_in_tolerance_boundary():
    pixel_scale_deg = 1 / 3600  # 1 arcsec/px
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=pixel_scale_deg)
    # Offset of exactly 60 px along x -> 1.0 arcmin.
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(560.5, 400.5), pixel_scale_deg=pixel_scale_deg
    )

    result = alignment.compute_alignment_vector(
        imager_wcs=imager_wcs,
        guide_wcs=guide_wcs,
        guide_image_shape=(1000, 800),
        tolerance_arcmin=1.0,
    )

    assert result.distance_arcmin == pytest.approx(1.0)
    assert result.in_tolerance is True  # boundary is inclusive


def test_rotation_preserves_distance_but_changes_direction():
    # crpix (500.5, 400.5), 1-indexed, is exactly the center of a 1000x800
    # frame: the rotation-invariance of the distance only holds exactly when
    # measured from that center (a fixed offset from it would not rotate
    # along with the CD matrix).
    imager_wcs = _make_wcs(crval=(10.5, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=2 / 3600)
    guide_no_rotation = _make_wcs(
        crval=(10.0, 20.0), crpix=(500.5, 400.5), pixel_scale_deg=2 / 3600
    )
    guide_rotated = _make_wcs(
        crval=(10.0, 20.0), crpix=(500.5, 400.5), pixel_scale_deg=2 / 3600, rotation_deg=37.0
    )

    result_no_rotation = alignment.compute_alignment_vector(
        imager_wcs, guide_no_rotation, (1000, 800), tolerance_arcmin=100.0
    )
    result_rotated = alignment.compute_alignment_vector(
        imager_wcs, guide_rotated, (1000, 800), tolerance_arcmin=100.0
    )

    # A pure rotation of the guide frame preserves the physical separation...
    assert result_rotated.distance_arcmin == pytest.approx(result_no_rotation.distance_arcmin)
    # ...but not the pixel-space direction of the correction vector.
    assert result_rotated.dx_px != pytest.approx(result_no_rotation.dx_px)


def test_logs_flip_detection(caplog):
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600)
    guide_same_parity = _make_wcs(
        crval=(10.0, 20.0), crpix=(500.0, 400.0), pixel_scale_deg=1 / 3600
    )
    guide_flipped = _make_wcs(
        crval=(10.0, 20.0), crpix=(500.0, 400.0), pixel_scale_deg=1 / 3600, flip_x=True
    )

    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        alignment.compute_alignment_vector(
            imager_wcs, guide_same_parity, (1000, 800), tolerance_arcmin=100.0
        )
    assert "flip detected: False" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        alignment.compute_alignment_vector(
            imager_wcs, guide_flipped, (1000, 800), tolerance_arcmin=100.0
        )
    assert "flip detected: True" in caplog.text


def test_position_angle_matches_rotation_deg():
    # With flip_x=False, rotation_deg=0 gives CD = [[-s, 0], [0, s]], whose
    # first column has angle atan2(0, -s) = 180 deg; a further rotation_deg
    # then adds directly to that base angle (mod the final (-180, 180] wrap).
    wcs_no_rotation = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600)
    wcs_90 = _make_wcs(
        crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600, rotation_deg=90.0
    )

    assert alignment.position_angle_degrees(wcs_no_rotation) == pytest.approx(180.0)
    assert alignment.position_angle_degrees(wcs_90) == pytest.approx(-90.0)  # 90+180, wrapped


def test_orientation_delta_zero_for_identical_wcs():
    wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600)

    result = alignment.compute_orientation_delta(wcs, wcs)

    assert result.delta_degrees == pytest.approx(0.0, abs=1e-9)
    assert result.flip_detected is False


def test_orientation_delta_matches_relative_rotation():
    # The base-angle offset from rotation_deg=0 is identical for both WCS,
    # so it cancels in the delta: only the relative rotation should survive.
    imager_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600, rotation_deg=10.0
    )
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600, rotation_deg=100.0
    )

    result = alignment.compute_orientation_delta(imager_wcs, guide_wcs)

    assert result.delta_degrees == pytest.approx(90.0)
    assert result.flip_detected is False


def test_orientation_delta_wraps_to_signed_range():
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600)
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600, rotation_deg=270.0
    )

    result = alignment.compute_orientation_delta(imager_wcs, guide_wcs)

    assert result.delta_degrees == pytest.approx(-90.0)


def test_orientation_delta_detects_flip():
    imager_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600)
    guide_flipped = _make_wcs(
        crval=(10.0, 20.0), crpix=(1.0, 1.0), pixel_scale_deg=1 / 3600, flip_x=True
    )

    result = alignment.compute_orientation_delta(imager_wcs, guide_flipped)

    assert result.flip_detected is True


IMAGER_INI = """\
PLTSOLVD=T
CRPIX1= 1.5310000000000000E+003
CRPIX2= 1.0010000000000000E+003
CRVAL1= 8.3633083000000000E+001
CRVAL2= 2.2014500000000000E+001
CDELT1=-1.0833333000000000E-004
CDELT2= 1.0833333000000000E-004
CROTA1= 0.0000000000000000E+000
CROTA2= 0.0000000000000000E+000
CD1_1=-1.0833333000000000E-004
CD1_2= 0.0000000000000000E+000
CD2_1= 0.0000000000000000E+000
CD2_2= 1.0833333000000000E-004
CMDLINE='astap -f imager.fits'
"""

GUIDE_INI = """\
PLTSOLVD=T
CRPIX1= 3.2000000000000000E+002
CRPIX2= 2.4000000000000000E+002
CRVAL1= 8.3634000000000000E+001
CRVAL2= 2.2015200000000000E+001
CDELT1=-4.5000000000000000E-004
CDELT2= 4.5000000000000000E-004
CROTA1= 0.0000000000000000E+000
CROTA2= 0.0000000000000000E+000
CD1_1=-4.5000000000000000E-004
CD1_2= 0.0000000000000000E+000
CD2_1= 0.0000000000000000E+000
CD2_2= 4.5000000000000000E-004
CMDLINE='astap -f guide.fits'
"""


def test_integration_with_phase1_solve_results(tmp_path, monkeypatch):
    """Feed real Phase 1 SolveResult.wcs objects into compute_alignment_vector."""
    monkeypatch.setattr(shutil, "which", lambda _binary: "/usr/bin/astap")

    def fake_run(cmd: list[str], **kwargs):
        fits_path = Path(cmd[cmd.index("-f") + 1])
        ini_content = IMAGER_INI if "imager" in fits_path.name else GUIDE_INI
        fits_path.with_suffix(".ini").write_text(ini_content)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(astap.subprocess, "run", fake_run)

    imager_result = astap.solve(tmp_path / "imager.fits")
    guide_result = astap.solve(tmp_path / "guide.fits")
    assert imager_result.success and guide_result.success

    result = alignment.compute_alignment_vector(
        imager_wcs=imager_result.wcs,
        guide_wcs=guide_result.wcs,
        guide_image_shape=(640, 480),
        tolerance_arcmin=5.0,
    )

    assert isinstance(result, alignment.AlignmentResult)
    assert math.isfinite(result.distance_arcmin)
    assert result.distance_percent_fov >= 0.0

    orientation = alignment.compute_orientation_delta(imager_result.wcs, guide_result.wcs)
    assert isinstance(orientation, alignment.OrientationResult)
    assert math.isfinite(orientation.delta_degrees)
