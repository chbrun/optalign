"""Alignment loop: solve the imager on request, the guide train on a loop.

Engine layer: depends only on ``solving`` and ``geometry`` (pure/subprocess)
plus the structural ``AcquisitionPort`` from ``core/models.py`` — never on
``PyIndi`` or a GUI toolkit, so any façade (the current Ekos/INDI one, or a
future NINA one) can drive this class unchanged. See "Architecture: engine
vs. façade layers" in ``CLAUDE.md``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from astropy.io import fits
from astropy.wcs import WCS

from optalign.core.models import (
    AcquisitionPort,
    SolveFn,
    SolveLogEntry,
    State,
    StateMachineConfig,
)
from optalign.core.orientation_check import CheckResult, append_check_history, run_check
from optalign.geometry.alignment import (
    AlignmentResult,
    OrientationResult,
    compute_alignment_vector,
    compute_orientation_delta,
    normalize_angle_degrees,
)
from optalign.solving import astap
from optalign.solving.models import SolveResult

_SOLVE_LOG_MAXLEN = 200

logger = logging.getLogger(__name__)


class StateMachine:
    """Drives the imager/guide alignment loop.

    The imaging train only re-solves on explicit :meth:`request_imager_solve`
    calls; the guide train re-solves continuously once
    :meth:`start_guide_loop` is called, respecting ``refresh_interval_s``
    without ever overlapping with another in-flight solve (imager or guide).

    Connection lifecycle (``acquisition.connect()``/``disconnect()``) is the
    caller's responsibility, not this class's.
    """

    def __init__(
        self,
        *,
        acquisition: AcquisitionPort,
        config: StateMachineConfig,
        solve_fn: SolveFn = astap.solve,
    ) -> None:
        self._acquisition = acquisition
        self._config = config
        self._solve_fn = solve_fn

        self._lock = threading.RLock()
        self._solve_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._guide_thread: threading.Thread | None = None

        self._state = State.IDLE
        self._imager_wcs: WCS | None = None
        self._last_imager_fits_path: Path | None = None
        self._last_guide_wcs: WCS | None = None
        self._last_guide_shape: tuple[int, int] | None = None
        self._last_guide_radec: tuple[float, float] | None = None
        self._last_guide_fits_path: Path | None = None
        self._last_alignment: AlignmentResult | None = None
        self._last_orientation: OrientationResult | None = None
        self._reference_delta_degrees: float | None = config.reference_delta_degrees
        self._last_error: str | None = None
        self._solve_log: deque[SolveLogEntry] = deque(maxlen=_SOLVE_LOG_MAXLEN)

    # -- read-only state ----------------------------------------------------

    @property
    def state(self) -> State:
        with self._lock:
            return self._state

    @property
    def last_alignment(self) -> AlignmentResult | None:
        with self._lock:
            return self._last_alignment

    @property
    def last_orientation(self) -> OrientationResult | None:
        with self._lock:
            return self._last_orientation

    @property
    def reference_delta_degrees(self) -> float | None:
        """Rotation delta recorded as the "aligned" baseline, if any.

        ``None`` means no reference has been recorded yet, in which case
        :attr:`orientation_drift_degrees` treats zero delta as the target —
        matching the compass's "converge to zero" default behavior.
        """
        with self._lock:
            return self._reference_delta_degrees

    @property
    def orientation_drift_degrees(self) -> float | None:
        """Current orientation delta minus the reference, wrapped to (-180, 180].

        ``None`` until the first orientation is computed (i.e. until both an
        imager and a guide solve are cached).
        """
        with self._lock:
            orientation = self._last_orientation
            reference = self._reference_delta_degrees
        if orientation is None:
            return None
        return normalize_angle_degrees(orientation.delta_degrees - (reference or 0.0))

    def set_orientation_reference(self) -> float | None:
        """Record the current orientation delta as the new drift-check baseline.

        Returns the newly recorded reference, or ``None`` if no orientation
        has been computed yet (nothing to record) — the caller can use that
        to tell the user to wait for a guide solve first.
        """
        with self._lock:
            if self._last_orientation is None:
                return None
            self._reference_delta_degrees = self._last_orientation.delta_degrees
            return self._reference_delta_degrees

    def run_orientation_check(
        self, *, on_check: Callable[[CheckResult], None] | None = None
    ) -> CheckResult | None:
        """Run one rotation-drift diagnostic ("check" mode, Phase 8.3).

        Manually triggered (by a façade action, e.g. a GUI button) rather
        than run automatically on every guide-loop tick — this may write to
        disk (:data:`StateMachineConfig.orientation_history_path`), which we
        don't want happening every ``refresh_interval_s`` from the
        background guide thread.

        Returns ``None`` if no orientation has been computed yet (no
        imager+guide WCS pair cached). ``on_check`` is the integration point
        for a future notifier (e.g. Home Assistant) — not implemented here,
        just invoked with the result if provided.
        """
        with self._lock:
            orientation = self._last_orientation
            reference = self._reference_delta_degrees

        if orientation is None:
            return None

        result = run_check(
            orientation,
            reference_delta_degrees=reference,
            threshold_degrees=self._config.drift_threshold_degrees,
        )
        if self._config.orientation_history_path is not None:
            append_check_history(result, self._config.orientation_history_path)
        if on_check is not None:
            on_check(result)
        return result

    @property
    def last_error_message(self) -> str | None:
        with self._lock:
            return self._last_error

    @property
    def has_imager_solve(self) -> bool:
        with self._lock:
            return self._imager_wcs is not None

    @property
    def last_imager_fits_path(self) -> Path | None:
        with self._lock:
            return self._last_imager_fits_path

    @property
    def last_guide_fits_path(self) -> Path | None:
        with self._lock:
            return self._last_guide_fits_path

    @property
    def imager_wcs(self) -> WCS | None:
        """Cached imager WCS, for the Phase 8 overlay features (façade-computed
        on demand — see ``geometry.overlay``/``geometry.reprojection`` — rather
        than cached here, since unlike alignment/orientation it has no
        bearing on ``state``)."""
        with self._lock:
            return self._imager_wcs

    @property
    def last_guide_wcs(self) -> WCS | None:
        with self._lock:
            return self._last_guide_wcs

    @property
    def last_guide_shape(self) -> tuple[int, int] | None:
        with self._lock:
            return self._last_guide_shape

    @property
    def solve_log(self) -> list[SolveLogEntry]:
        """Snapshot of recent solve attempts, oldest first, bounded to the
        most recent :data:`_SOLVE_LOG_MAXLEN` entries."""
        with self._lock:
            return list(self._solve_log)

    def is_guide_loop_running(self) -> bool:
        return self._guide_thread is not None and self._guide_thread.is_alive()

    # -- imager (on request only) --------------------------------------------

    def request_imager_solve(self) -> SolveResult:
        """Capture and solve the imager train once, blind (no RA/Dec hint).

        On success, caches the resulting WCS as the new alignment target and
        immediately recomputes the alignment against the last cached guide
        result, if any. On failure, the previously cached imager WCS (if
        any) is left untouched.
        """
        with self._solve_lock:
            self._set_state(State.SOLVING_IMAGER)
            start = time.monotonic()
            try:
                capture = self._acquisition.capture(
                    "imager", self._config.imager_capture, timeout=self._config.capture_timeout_s
                )
            except Exception as exc:  # noqa: BLE001 — capture boundary must never crash the caller
                message = f"imager capture failed: {exc}"
                self._record_error(message)
                self._append_solve_log("imager", False, message, time.monotonic() - start)
                return _failed_solve(message)

            result = self._solve_fn(
                capture.fits_path,
                astap_binary=self._config.astap_binary,
                index_path=self._config.astap_index_path,
                timeout=self._config.astap_timeout_s,
                retries=self._config.astap_retries,
                backoff_seconds=self._config.astap_backoff_s,
            )
            duration = time.monotonic() - start
            if not result.success:
                message = f"imager solve failed: {result.error_message}"
                self._record_error(message)
                self._append_solve_log("imager", False, message, duration)
                return result

            with self._lock:
                self._imager_wcs = result.wcs
                self._last_imager_fits_path = capture.fits_path
                self._last_error = None
            self._append_solve_log("imager", True, None, duration)
            self._recompute_alignment()
            return result

    # -- guide loop -----------------------------------------------------------

    def start_guide_loop(self) -> None:
        """Start the background guide-solving loop. Idempotent."""
        if self.is_guide_loop_running():
            return
        self._stop_event.clear()
        self._guide_thread = threading.Thread(target=self._guide_loop_worker, daemon=True)
        self._guide_thread.start()

    def stop_guide_loop(self, join_timeout: float = 5.0) -> None:
        """Stop the background guide loop and wait for it to finish."""
        self._stop_event.set()
        if self._guide_thread is not None:
            self._guide_thread.join(join_timeout)
            self._guide_thread = None
        self._set_state(State.IDLE)

    def _guide_loop_worker(self) -> None:
        while not self._stop_event.is_set():
            start = time.monotonic()
            try:
                self._run_guide_iteration()
            except Exception:
                logger.exception("unexpected error in guide loop iteration")
                self._record_error("unexpected internal error (see logs)")
            elapsed = time.monotonic() - start
            remaining = max(0.0, self._config.refresh_interval_s - elapsed)
            self._stop_event.wait(remaining)

    def _run_guide_iteration(self) -> None:
        with self._solve_lock:
            self._set_state(State.SOLVING_GUIDE_LOOP)
            start = time.monotonic()

            mount_radec = self._acquisition.get_mount_radec_deg()
            with self._lock:
                fallback_radec = self._last_guide_radec
            ra_hint, dec_hint = mount_radec or fallback_radec or (None, None)

            try:
                capture = self._acquisition.capture(
                    "guide", self._config.guide_capture, timeout=self._config.capture_timeout_s
                )
            except Exception as exc:  # noqa: BLE001 — capture boundary must never crash the loop
                message = f"guide capture failed: {exc}"
                self._record_error(message)
                self._append_solve_log("guide", False, message, time.monotonic() - start)
                return

            result = self._solve_fn(
                capture.fits_path,
                astap_binary=self._config.astap_binary,
                index_path=self._config.astap_index_path,
                ra_hint=ra_hint,
                dec_hint=dec_hint,
                radius_hint=self._config.guide_solve_radius_hint_deg,
                timeout=self._config.astap_timeout_s,
                retries=self._config.astap_retries,
                backoff_seconds=self._config.astap_backoff_s,
            )
            duration = time.monotonic() - start
            if not result.success:
                message = f"guide solve failed: {result.error_message}"
                self._record_error(message)
                self._append_solve_log("guide", False, message, duration)
                return

            try:
                naxis1, naxis2 = _read_naxis(capture.fits_path)
            except Exception as exc:  # noqa: BLE001 — a corrupted FITS must not crash the loop
                message = f"corrupted or unreadable guide FITS: {exc}"
                self._record_error(message)
                self._append_solve_log("guide", False, message, time.monotonic() - start)
                return

            with self._lock:
                self._last_guide_wcs = result.wcs
                self._last_guide_shape = (naxis1, naxis2)
                self._last_guide_radec = (result.ra_deg, result.dec_deg)
                self._last_guide_fits_path = capture.fits_path

            self._append_solve_log("guide", True, None, duration)
            self._recompute_alignment()

    # -- alignment recomputation ------------------------------------------------

    def _recompute_alignment(self) -> None:
        """Recompute the alignment from the latest cached imager/guide results.

        Called after either a successful imager re-solve or a successful
        guide iteration, so the displayed correction is never stale by more
        than one solve on either side.
        """
        with self._lock:
            imager_wcs = self._imager_wcs
            guide_wcs = self._last_guide_wcs
            guide_shape = self._last_guide_shape

        if imager_wcs is None:
            self._record_error("no imager solve yet; call request_imager_solve() first")
            return
        if guide_wcs is None or guide_shape is None:
            # Imager just solved but the guide train hasn't produced a result
            # yet — not an error, just nothing to compute yet.
            self._set_state(State.IDLE)
            return

        alignment = compute_alignment_vector(
            imager_wcs=imager_wcs,
            guide_wcs=guide_wcs,
            guide_image_shape=guide_shape,
            tolerance_arcmin=self._config.tolerance_arcmin,
        )
        orientation = compute_orientation_delta(imager_wcs, guide_wcs)
        with self._lock:
            self._last_alignment = alignment
            self._last_orientation = orientation
            self._last_error = None
            self._state = State.ALIGNED if alignment.in_tolerance else State.MISALIGNED

    # -- state bookkeeping ------------------------------------------------------

    def _set_state(self, state: State) -> None:
        with self._lock:
            self._state = state

    def _record_error(self, message: str) -> None:
        logger.warning(message)
        with self._lock:
            self._last_error = message
            self._state = State.ERROR

    def _append_solve_log(
        self, role: str, success: bool, message: str | None, duration_s: float
    ) -> None:
        with self._lock:
            self._solve_log.append(SolveLogEntry(time.time(), role, success, message, duration_s))


def _read_naxis(fits_path: Path) -> tuple[int, int]:
    """Read ``(NAXIS1, NAXIS2)`` — width, height — from a FITS primary header."""
    with fits.open(fits_path) as hdul:
        header = hdul[0].header
    return int(header["NAXIS1"]), int(header["NAXIS2"])


def _failed_solve(error_message: str) -> SolveResult:
    return SolveResult(
        success=False,
        wcs=None,
        ra_deg=None,
        dec_deg=None,
        orientation_deg=None,
        pixel_scale_arcsec=None,
        error_message=error_message,
    )
