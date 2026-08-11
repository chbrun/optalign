"""Pure rendering helpers for the Streamlit GUI.

No ``streamlit``, no ``indi_client``, no ``PyIndi`` import — stays testable
without hardware or the optional ``indi`` extra installed, same spirit as
``geometry/alignment.py``.
"""

from __future__ import annotations

import math

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.figure import Figure

from optalign.geometry.alignment import AlignmentResult


def tolerance_tier(
    distance_arcmin: float, tolerance_arcmin: float, warn_multiplier: float = 2.0
) -> str:
    """Classify a correction distance into a 3-tier color for display.

    Returns ``"green"``/``"orange"``/``"red"``, matching Streamlit's
    ``:color[...]`` markdown syntax directly. ``AlignmentResult.in_tolerance``
    is only boolean, so this adds the "how far off" middle tier the GUI
    spec asks for: within tolerance is green, within ``warn_multiplier``×
    tolerance is orange, beyond that is red.
    """
    if distance_arcmin <= tolerance_arcmin:
        return "green"
    if distance_arcmin <= tolerance_arcmin * warn_multiplier:
        return "orange"
    return "red"


def build_guide_figure(image: np.ndarray, alignment: AlignmentResult | None) -> Figure:
    """Render the guide frame with the correction arrow overlaid.

    ``image`` is a 2D array as read from the guide FITS (shape
    ``(naxis2, naxis1)`` = ``(height, width)``). Uses ``origin="lower"`` to
    match ``AlignmentResult``'s documented 0-indexed pixel convention
    (``geometry/alignment.py``) — using the default ``origin="upper"``
    would flip the arrow vertically relative to what's displayed.
    """
    fig, ax = plt.subplots()
    vmin, vmax = np.percentile(image, [1.0, 99.5])
    ax.imshow(image, origin="lower", cmap="gray", vmin=vmin, vmax=vmax)

    height, width = image.shape
    center_x, center_y = (width - 1) / 2.0, (height - 1) / 2.0
    ax.plot(center_x, center_y, marker="+", color="cyan", markersize=12, markeredgewidth=2)

    if alignment is not None:
        ax.annotate(
            "",
            xy=(center_x + alignment.dx_px, center_y + alignment.dy_px),
            xytext=(center_x, center_y),
            arrowprops={"arrowstyle": "->", "color": "red", "linewidth": 2},
        )

    ax.set_xticks([])
    ax.set_yticks([])
    fig.tight_layout()
    return fig


def build_compass_figure(drift_degrees: float | None, drift_threshold_degrees: float) -> Figure:
    """Render a small compass dial for the guide/imager rotation drift.

    Purely a display convention (needle at 12 o'clock = zero drift, rotating
    clockwise on screen as ``drift_degrees`` increases) — it does not claim
    that turning the physical guide ring clockwise reduces the drift; see
    ``geometry.alignment.compute_orientation_delta`` for why that mapping
    isn't guaranteed. The primary interactive use is watching the needle
    converge to 12 o'clock while turning the ring by hand.

    ``drift_degrees`` is ``None`` before the first orientation is computed
    (no imager+guide WCS pair yet), in which case the dial is drawn empty.
    """
    fig, ax = plt.subplots(figsize=(2.2, 2.2), subplot_kw={"aspect": "equal"})
    ax.add_patch(plt.Circle((0, 0), 1.0, fill=False, color="gray", linewidth=1.5))
    ax.plot(0, 1, marker="^", color="gray", markersize=6)  # zero-drift reference mark

    if drift_degrees is not None:
        tier = tolerance_tier(abs(drift_degrees), drift_threshold_degrees)
        math_angle = math.radians(90.0 - drift_degrees)
        tip = (math.cos(math_angle), math.sin(math_angle))
        ax.annotate(
            "",
            xy=tip,
            xytext=(0, 0),
            arrowprops={"arrowstyle": "->", "color": tier, "linewidth": 2.5},
        )
        ax.set_title(f"{drift_degrees:+.1f}°", color=tier, fontsize=13)
    else:
        ax.set_title("—", fontsize=13)

    ax.set_xlim(-1.3, 1.3)
    ax.set_ylim(-1.3, 1.3)
    ax.axis("off")
    fig.tight_layout()
    return fig


def build_imager_overlay_figure(image: np.ndarray, footprint: np.ndarray | None) -> Figure:
    """Render the imager frame with the guide FOV footprint outlined.

    Phase 8 "light" overlay. ``image`` is a 2D array as read from the
    imager FITS (``(naxis2, naxis1)``, same convention as
    :func:`build_guide_figure`). ``footprint`` is the ``(4, 2)`` array from
    ``geometry.overlay.guide_footprint_in_imager_frame`` — drawn as a
    closed polygon (no fill) in the imager's pixel frame, ``origin="lower"``
    to match its 0-indexed convention.
    """
    fig, ax = plt.subplots()
    vmin, vmax = np.percentile(image, [1.0, 99.5])
    ax.imshow(image, origin="lower", cmap="gray", vmin=vmin, vmax=vmax)

    if footprint is not None:
        closed = np.vstack([footprint, footprint[0]])
        ax.plot(closed[:, 0], closed[:, 1], color="lime", linewidth=2)
        # Deliberately left auto-scaled (not clipped to the imager frame):
        # the guide FOV is often *larger* than the imager's (shorter focal
        # length — see config/example.yaml), so the footprint legitimately
        # extends past the image, and that relative-size information is
        # exactly what this overlay exists to show.

    ax.set_xticks([])
    ax.set_yticks([])
    fig.tight_layout()
    return fig


def build_overlay_composite_figure(
    imager_image: np.ndarray, reprojected_guide: np.ndarray
) -> Figure:
    """Render the Phase 8 "full" verification overlay: red = imager, green =
    reprojected guide, yellow = overlap.

    Both arrays must already share the imager's pixel grid, i.e.
    ``reprojected_guide`` is the output of
    ``geometry.reprojection.reproject_guide_onto_imager`` called with the
    imager's own WCS/shape — this function does no reprojection itself.
    ``reprojected_guide`` is ``NaN`` outside the guide's footprint; those
    pixels are treated as zero (no green contribution) rather than dropped.
    """

    def _normalize(data: np.ndarray) -> np.ndarray:
        finite = data[np.isfinite(data)]
        if finite.size == 0:
            return np.zeros_like(data, dtype=float)
        vmin, vmax = np.percentile(finite, [1.0, 99.5])
        span = vmax - vmin
        if span <= 0:
            return np.zeros_like(data, dtype=float)
        normalized = (np.nan_to_num(data, nan=vmin) - vmin) / span
        return np.clip(normalized, 0.0, 1.0)

    red = _normalize(imager_image)
    green = _normalize(reprojected_guide)
    rgb = np.dstack([red, green, np.zeros_like(red)])

    fig, ax = plt.subplots()
    ax.imshow(rgb, origin="lower")
    ax.set_xticks([])
    ax.set_yticks([])
    fig.tight_layout()
    return fig
