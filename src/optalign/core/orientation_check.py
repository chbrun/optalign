"""Rotation-drift diagnostic ("check") mode.

Compares the current imager/guide position-angle delta (Phase 8.1,
``geometry.alignment.compute_orientation_delta``) to a recorded reference
and flags drift beyond a configurable threshold. This is purely
informational — it has no effect on guiding accuracy, see CLAUDE.md's
Phase 8 rationale.

Engine layer: no ``PyIndi``, no GUI toolkit import. ``run_check`` is a pure
function (deterministic given its inputs, no I/O) so it can be driven live
by ``StateMachine`` or invoked standalone for a one-off remote diagnostic,
without re-solving anything itself. ``CheckResult`` is a flat,
JSON-serializable dataclass so a future Home Assistant (or any other)
notifier can consume it without touching this module — see
``StateMachine.run_orientation_check``'s ``on_check`` parameter for where
that hook plugs in.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from optalign.geometry.alignment import OrientationResult, normalize_angle_degrees


@dataclass(frozen=True)
class CheckResult:
    """One rotation-drift check, JSON-serializable for logging/history/HA."""

    timestamp: float  # time.time() — human-meaningful wall-clock time
    imager_position_angle_degrees: float
    guide_position_angle_degrees: float
    delta_degrees: float
    reference_delta_degrees: float | None
    drift_degrees: float
    threshold_degrees: float
    drift_detected: bool
    flip_detected: bool


def run_check(
    orientation: OrientationResult,
    *,
    reference_delta_degrees: float | None,
    threshold_degrees: float,
    now: Callable[[], float] = time.time,
) -> CheckResult:
    """Compare ``orientation`` to ``reference_delta_degrees`` and flag drift.

    ``reference_delta_degrees=None`` means no reference has been recorded
    yet, in which case drift is measured against zero — the same default
    used by ``StateMachine.orientation_drift_degrees`` (Phase 8.2).
    ``drift_detected`` uses a strict ``>`` at the threshold boundary,
    mirroring ``AlignmentResult.in_tolerance``'s inclusive boundary
    (exactly at threshold is still "not detected").
    """
    baseline = reference_delta_degrees if reference_delta_degrees is not None else 0.0
    drift_degrees = normalize_angle_degrees(orientation.delta_degrees - baseline)
    return CheckResult(
        timestamp=now(),
        imager_position_angle_degrees=orientation.imager_position_angle_degrees,
        guide_position_angle_degrees=orientation.guide_position_angle_degrees,
        delta_degrees=orientation.delta_degrees,
        reference_delta_degrees=reference_delta_degrees,
        drift_degrees=drift_degrees,
        threshold_degrees=threshold_degrees,
        drift_detected=abs(drift_degrees) > threshold_degrees,
        flip_detected=orientation.flip_detected,
    )


def append_check_history(result: CheckResult, path: str | Path) -> None:
    """Append ``result`` as one JSON line to the history log at ``path``.

    Creates the file if it doesn't exist yet; does not create parent
    directories (same convention as ``storage.temp_fits_dir`` — the
    caller's YAML config is expected to point at an existing folder).
    """
    with Path(path).open("a") as fh:
        fh.write(json.dumps(asdict(result)) + "\n")


def read_check_history(path: str | Path) -> list[CheckResult]:
    """Read back the JSONL history written by :func:`append_check_history`.

    Returns an empty list if ``path`` doesn't exist yet (no check has been
    run), rather than raising — mirrors ``StateMachine.solve_log`` starting
    out empty.
    """
    file_path = Path(path)
    if not file_path.exists():
        return []
    results = []
    with file_path.open() as fh:
        for line in fh:
            line = line.strip()
            if line:
                results.append(CheckResult(**json.loads(line)))
    return results
