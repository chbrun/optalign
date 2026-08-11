"""Tests for the pure Streamlit-rendering helpers.

No ``streamlit`` and no ``PyIndi`` import anywhere in this chain —
``optalign.gui.rendering`` is deliberately dependency-free of both.
"""

from __future__ import annotations

import numpy as np
import pytest
from matplotlib.figure import Figure

from optalign.geometry.alignment import AlignmentResult
from optalign.gui.rendering import (
    build_compass_figure,
    build_guide_figure,
    build_imager_overlay_figure,
    build_overlay_composite_figure,
    tolerance_tier,
)


def _alignment(distance_arcmin: float) -> AlignmentResult:
    return AlignmentResult(
        dx_px=distance_arcmin,
        dy_px=0.0,
        dx_arcmin=distance_arcmin,
        dy_arcmin=0.0,
        distance_arcmin=distance_arcmin,
        distance_percent_fov=1.0,
        in_tolerance=distance_arcmin <= 5.0,
        angle_degrees=0.0,
    )


@pytest.mark.parametrize(
    ("distance_arcmin", "tolerance_arcmin", "expected"),
    [
        (5.0, 5.0, "green"),  # exactly at tolerance
        (4.9, 5.0, "green"),
        (5.1, 5.0, "orange"),  # just beyond tolerance
        (10.0, 5.0, "orange"),  # exactly at 2x tolerance
        (10.1, 5.0, "red"),  # just beyond 2x tolerance
        (50.0, 5.0, "red"),
    ],
)
def test_tolerance_tier_boundaries(distance_arcmin, tolerance_arcmin, expected):
    assert tolerance_tier(distance_arcmin, tolerance_arcmin) == expected


def test_tolerance_tier_custom_warn_multiplier():
    assert tolerance_tier(14.0, 5.0, warn_multiplier=3.0) == "orange"
    assert tolerance_tier(15.1, 5.0, warn_multiplier=3.0) == "red"


def test_build_guide_figure_without_alignment_has_no_arrow():
    image = np.random.default_rng(0).integers(0, 1000, size=(80, 100)).astype(np.uint16)

    fig = build_guide_figure(image, None)

    assert isinstance(fig, Figure)
    assert len(fig.axes) == 1
    ax = fig.axes[0]
    assert len(ax.images) == 1
    assert len(ax.texts) == 0


def test_build_guide_figure_with_alignment_draws_arrow():
    image = np.random.default_rng(0).integers(0, 1000, size=(80, 100)).astype(np.uint16)

    fig = build_guide_figure(image, _alignment(distance_arcmin=3.0))

    ax = fig.axes[0]
    assert len(ax.images) == 1
    assert len(ax.texts) == 1


def test_build_compass_figure_without_drift_has_no_needle():
    fig = build_compass_figure(None, drift_threshold_degrees=2.0)

    ax = fig.axes[0]
    assert len(ax.texts) == 0
    assert ax.get_title() == "—"


def test_build_compass_figure_zero_drift_points_up():
    fig = build_compass_figure(0.0, drift_threshold_degrees=2.0)

    ax = fig.axes[0]
    assert len(ax.texts) == 1
    tip_x, tip_y = ax.texts[0].xy
    assert tip_x == pytest.approx(0.0, abs=1e-9)
    assert tip_y == pytest.approx(1.0, abs=1e-9)


def test_build_compass_figure_needle_rotates_clockwise_on_screen():
    # 90 degrees of drift should point the needle from 12 o'clock to 3
    # o'clock (screen-right), matching the documented clockwise convention.
    fig = build_compass_figure(90.0, drift_threshold_degrees=2.0)

    tip_x, tip_y = fig.axes[0].texts[0].xy
    assert tip_x == pytest.approx(1.0, abs=1e-9)
    assert tip_y == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize(
    ("drift_degrees", "threshold", "expected_color"),
    [
        (1.0, 2.0, "green"),
        (3.0, 2.0, "orange"),
        (5.0, 2.0, "red"),
    ],
)
def test_build_compass_figure_color_matches_tolerance_tier(
    drift_degrees, threshold, expected_color
):
    fig = build_compass_figure(drift_degrees, drift_threshold_degrees=threshold)

    assert fig.axes[0].title.get_color() == expected_color


def test_build_imager_overlay_figure_without_footprint_has_no_polygon():
    image = np.random.default_rng(0).integers(0, 1000, size=(80, 100)).astype(np.uint16)

    fig = build_imager_overlay_figure(image, None)

    ax = fig.axes[0]
    assert len(ax.images) == 1
    assert len(ax.lines) == 0


def test_build_imager_overlay_figure_with_footprint_draws_closed_polygon():
    image = np.random.default_rng(0).integers(0, 1000, size=(80, 100)).astype(np.uint16)
    footprint = np.array([[10, 10], [90, 10], [90, 70], [10, 70]])

    fig = build_imager_overlay_figure(image, footprint)

    ax = fig.axes[0]
    assert len(ax.lines) == 1
    line = ax.lines[0]
    xdata, ydata = line.get_xdata(), line.get_ydata()
    # 4 corners + repeated first point closes the polygon.
    assert len(xdata) == 5
    assert (xdata[0], ydata[0]) == (xdata[-1], ydata[-1])


def test_build_overlay_composite_figure_shape_and_range():
    imager_image = np.random.default_rng(0).uniform(0, 1000, size=(80, 100))
    reprojected_guide = np.random.default_rng(1).uniform(0, 1000, size=(80, 100))
    reprojected_guide[0, 0] = np.nan  # outside-footprint pixel

    fig = build_overlay_composite_figure(imager_image, reprojected_guide)

    ax = fig.axes[0]
    rgb = ax.images[0].get_array()
    assert rgb.shape == (80, 100, 3)
    assert np.all(rgb >= 0.0) and np.all(rgb <= 1.0)
    assert np.all(rgb[:, :, 2] == 0.0)  # blue channel unused


def test_build_overlay_composite_figure_all_nan_guide_does_not_crash():
    imager_image = np.random.default_rng(0).uniform(0, 1000, size=(20, 20))
    reprojected_guide = np.full((20, 20), np.nan)

    fig = build_overlay_composite_figure(imager_image, reprojected_guide)

    rgb = fig.axes[0].images[0].get_array()
    assert np.all(rgb[:, :, 1] == 0.0)  # no green contribution anywhere
