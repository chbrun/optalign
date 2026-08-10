"""Pure rendering helpers for the Streamlit GUI.

No ``streamlit``, no ``indi_client``, no ``PyIndi`` import — stays testable
without hardware or the optional ``indi`` extra installed, same spirit as
``geometry/alignment.py``.
"""

from __future__ import annotations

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
