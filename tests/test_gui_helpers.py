"""Tests for the pure Streamlit-rendering helpers.

No ``streamlit`` and no ``PyIndi`` import anywhere in this chain —
``optalign.gui.rendering`` is deliberately dependency-free of both.
"""

from __future__ import annotations

import numpy as np
import pytest
from matplotlib.figure import Figure

from optalign.geometry.alignment import AlignmentResult
from optalign.gui.rendering import build_guide_figure, tolerance_tier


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
