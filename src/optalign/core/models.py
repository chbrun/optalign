"""Data structures and ports for the alignment loop state machine.

Engine layer: no ``PyIndi``, no GUI toolkit import. ``AcquisitionPort`` is a
structural interface — any object exposing ``capture()`` and
``get_mount_radec_deg()`` satisfies it, so ``INDIAcquisitionClient`` works
here via duck typing without inheriting from anything defined in this
module.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from optalign.acquisition.models import CaptureResult, CaptureSettings
from optalign.solving.models import SolveResult


class State(enum.Enum):
    """Alignment loop state, as observed by a polling façade (e.g. the GUI)."""

    IDLE = "idle"
    SOLVING_IMAGER = "solving_imager"
    SOLVING_GUIDE_LOOP = "solving_guide_loop"
    ALIGNED = "aligned"
    MISALIGNED = "misaligned"
    ERROR = "error"


class AcquisitionPort(Protocol):
    """Structural interface the state machine needs from an acquisition client."""

    def capture(
        self, role: str, settings: CaptureSettings, timeout: float
    ) -> CaptureResult: ...

    def get_mount_radec_deg(self) -> tuple[float, float] | None: ...


# Same keyword arguments as ``optalign.solving.astap.solve``.
SolveFn = Callable[..., SolveResult]


@dataclass(frozen=True)
class StateMachineConfig:
    """Parameters for a :class:`~optalign.core.state_machine.StateMachine`.

    Carries no defaults sourced from hardcoded constants elsewhere — every
    value here is expected to originate from the caller's YAML config.
    """

    imager_capture: CaptureSettings
    guide_capture: CaptureSettings
    capture_timeout_s: float = 60.0
    astap_binary: str | Path = "astap"
    astap_index_path: str | Path | None = None
    astap_timeout_s: float = 30.0
    astap_retries: int = 0
    astap_backoff_s: float = 1.0
    tolerance_arcmin: float = 5.0
    refresh_interval_s: float = 3.0
    guide_solve_radius_hint_deg: float | None = None
    drift_threshold_degrees: float = 2.0
    reference_delta_degrees: float | None = None
    orientation_history_path: str | Path | None = None
    home_assistant_webhook_url: str | None = None


@dataclass(frozen=True)
class SolveLogEntry:
    """One completed solve attempt, for GUI diagnostics/history display."""

    timestamp: float  # time.time() — human-meaningful wall-clock time
    role: str  # "imager" | "guide"
    success: bool
    message: str | None
    duration_s: float
