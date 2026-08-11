"""Tests for the alignment loop state machine.

Never touches PyIndi, ASTAP, or a real filesystem beyond ``tmp_path`` — a
``FakeAcquisition`` (implementing the structural ``AcquisitionPort``:
``capture()``/``get_mount_radec_deg()``) and a ``FakeSolver`` (matching
``solving.astap.solve``'s call signature) stand in for the façade layer,
following the same hand-written-fake spirit as ``tests/test_indi_client.py``.
WCS objects reuse ``tests/test_alignment.py``'s ``_make_wcs`` approach.
"""

from __future__ import annotations

import itertools
import math
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS

from optalign.acquisition.models import CaptureResult, CaptureSettings
from optalign.core import state_machine
from optalign.core.models import StateMachineConfig
from optalign.core.orientation_check import CheckResult, read_check_history
from optalign.core.state_machine import State, StateMachine
from optalign.solving.models import SolveResult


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


def _write_fits(path: Path, naxis1: int = 100, naxis2: int = 80) -> None:
    data = np.zeros((naxis2, naxis1), dtype=np.uint16)
    fits.PrimaryHDU(data=data).writeto(path)


def _success(wcs: WCS, ra_deg: float, dec_deg: float) -> SolveResult:
    return SolveResult(
        success=True,
        wcs=wcs,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
        orientation_deg=0.0,
        pixel_scale_arcsec=1.0,
        error_message=None,
    )


def _failure(message: str) -> SolveResult:
    return SolveResult(
        success=False,
        wcs=None,
        ra_deg=None,
        dec_deg=None,
        orientation_deg=None,
        pixel_scale_arcsec=None,
        error_message=message,
    )


class FakeAcquisition:
    """Fake ``AcquisitionPort``: queued/fallback captures, no real hardware."""

    def __init__(self, tmp_path: Path):
        self._tmp_path = tmp_path
        self._responses: dict[str, list[tuple[str, object]]] = {"imager": [], "guide": []}
        self._fallback: dict[str, tuple[int, int]] = {}
        self._mount_radec: tuple[float, float] | None = None
        self._counter = 0
        self.calls: list[str] = []

    def queue_capture(self, role: str, naxis: tuple[int, int] = (100, 80)) -> None:
        self._responses[role].append(("ok", naxis))

    def queue_capture_error(self, role: str, message: str) -> None:
        self._responses[role].append(("error", message))

    def queue_capture_corrupted(self, role: str) -> None:
        self._responses[role].append(("corrupted", None))

    def set_capture_fallback(self, role: str, naxis: tuple[int, int] = (100, 80)) -> None:
        self._fallback[role] = naxis

    def set_mount_radec(self, ra_deg: float, dec_deg: float) -> None:
        self._mount_radec = (ra_deg, dec_deg)

    def capture(self, role: str, settings: CaptureSettings, timeout: float) -> CaptureResult:
        self.calls.append(role)
        if self._responses[role]:
            kind, payload = self._responses[role].pop(0)
        elif role in self._fallback:
            kind, payload = "ok", self._fallback[role]
        else:
            raise AssertionError(f"no queued/fallback capture response for role '{role}'")

        if kind == "error":
            raise RuntimeError(payload)

        self._counter += 1
        path = self._tmp_path / f"{role}_{self._counter}.fits"
        if kind == "corrupted":
            path.write_bytes(b"not a real FITS file")
        else:
            naxis1, naxis2 = payload
            _write_fits(path, naxis1, naxis2)
        return CaptureResult(fits_path=path, focal_length_mm=None, pixel_size_um=None)

    def get_mount_radec_deg(self) -> tuple[float, float] | None:
        return self._mount_radec


class FakeSolver:
    """Fake ``solve_fn``: queued/fallback results per role, records every call."""

    def __init__(self):
        self._responses: dict[str, list[SolveResult]] = {"imager": [], "guide": []}
        self._fallback: dict[str, SolveResult] = {}
        self.calls: list[dict] = []
        self.call_counts: dict[str, int] = {"imager": 0, "guide": 0}
        self.on_call = None

    def queue(self, role: str, result: SolveResult) -> None:
        self._responses[role].append(result)

    def set_fallback(self, role: str, result: SolveResult) -> None:
        self._fallback[role] = result

    def __call__(self, fits_path, **kwargs) -> SolveResult:
        role = Path(fits_path).name.split("_")[0]
        self.calls.append({"role": role, **kwargs})
        self.call_counts[role] += 1
        if self.on_call is not None:
            self.on_call(role, self.call_counts[role])

        if self._responses[role]:
            return self._responses[role].pop(0)
        if role in self._fallback:
            return self._fallback[role]
        raise AssertionError(f"no queued/fallback solve result for role '{role}'")


def _config(**overrides) -> StateMachineConfig:
    defaults = {
        "imager_capture": CaptureSettings(exposure_s=1.0),
        "guide_capture": CaptureSettings(exposure_s=1.0),
        "tolerance_arcmin": 5.0,
        "refresh_interval_s": 0.0,
    }
    defaults.update(overrides)
    return StateMachineConfig(**defaults)


def _wcs_a() -> WCS:
    return _make_wcs(crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)


def test_initial_state_is_idle(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path), config=_config(), solve_fn=FakeSolver()
    )
    assert machine.state == State.IDLE
    assert machine.last_alignment is None
    assert machine.has_imager_solve is False


def test_request_imager_solve_success_caches_wcs(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    solver = FakeSolver()
    solver.queue("imager", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    result = machine.request_imager_solve()

    assert result.success is True
    assert machine.has_imager_solve is True
    # No guide result cached yet, so nothing to align against.
    assert machine.state == State.IDLE


def test_request_imager_solve_failure_sets_error_state(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    solver = FakeSolver()
    solver.queue("imager", _failure("no match found"))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    result = machine.request_imager_solve()

    assert result.success is False
    assert machine.state == State.ERROR
    assert "no match found" in machine.last_error_message


def test_failed_imager_resolve_does_not_clear_previous_cache(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    good_wcs = _wcs_a()
    solver.queue("imager", _success(good_wcs, 10.0, 20.0))
    solver.queue("imager", _failure("clouds rolled in"))
    solver.queue("guide", _success(good_wcs, 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()  # succeeds, caches good_wcs
    machine.request_imager_solve()  # fails, must not clear good_wcs
    machine._run_guide_iteration()

    # Guide matches good_wcs exactly -> ALIGNED proves good_wcs is still cached.
    assert machine.state == State.ALIGNED


def test_request_imager_solve_capture_exception_sets_error(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture_error("imager", "camera unplugged")
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=FakeSolver())

    result = machine.request_imager_solve()

    assert result.success is False
    assert machine.state == State.ERROR
    assert "camera unplugged" in machine.last_error_message


def test_guide_iteration_in_tolerance_sets_aligned(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("imager", _success(wcs, 10.0, 20.0))
    solver.queue("guide", _success(wcs, 10.0, 20.0))
    machine = StateMachine(
        acquisition=acquisition, config=_config(tolerance_arcmin=1.0), solve_fn=solver
    )

    machine.request_imager_solve()
    machine._run_guide_iteration()

    assert machine.state == State.ALIGNED
    assert machine.last_alignment.in_tolerance is True


def test_guide_iteration_out_of_tolerance_sets_misaligned(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    imager_wcs = _wcs_a()
    # ~6 arcmin offset in Dec -> beyond a 1 arcmin tolerance.
    guide_wcs = _make_wcs(crval=(10.0, 20.1), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)
    solver.queue("imager", _success(imager_wcs, 10.0, 20.0))
    solver.queue("guide", _success(guide_wcs, 10.0, 20.1))
    machine = StateMachine(
        acquisition=acquisition, config=_config(tolerance_arcmin=1.0), solve_fn=solver
    )

    machine.request_imager_solve()
    machine._run_guide_iteration()

    assert machine.state == State.MISALIGNED
    assert machine.last_alignment.in_tolerance is False


def test_guide_iteration_without_prior_imager_solve_sets_error(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    solver.queue("guide", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine._run_guide_iteration()

    assert machine.state == State.ERROR
    assert "no imager solve" in machine.last_error_message
    assert solver.call_counts["guide"] == 1  # guide capture/solve still ran


def test_guide_solve_failure_sets_error_and_is_not_sticky(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("imager", _success(wcs, 10.0, 20.0))
    solver.queue("guide", _failure("not enough stars"))
    solver.queue("guide", _success(wcs, 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    machine._run_guide_iteration()
    assert machine.state == State.ERROR
    assert "not enough stars" in machine.last_error_message

    machine._run_guide_iteration()
    assert machine.state == State.ALIGNED  # ERROR wasn't sticky


def test_guide_capture_exception_sets_error_without_crash(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture_error("guide", "guide camera timeout")
    solver = FakeSolver()
    solver.queue("imager", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    machine._run_guide_iteration()  # must not raise

    assert machine.state == State.ERROR
    assert "guide camera timeout" in machine.last_error_message


def test_guide_iteration_uses_mount_radec_hint(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.set_mount_radec(150.0, 20.0)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("imager", _success(wcs, 10.0, 20.0))
    solver.queue("guide", _success(wcs, 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    machine._run_guide_iteration()

    guide_call = next(c for c in solver.calls if c["role"] == "guide")
    assert guide_call["ra_hint"] == pytest.approx(150.0)
    assert guide_call["dec_hint"] == pytest.approx(20.0)


def test_guide_iteration_falls_back_to_last_guide_radec_when_no_mount(tmp_path):
    acquisition = FakeAcquisition(tmp_path)  # no mount configured -> None
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("imager", _success(wcs, 10.0, 20.0))
    solver.queue("guide", _success(wcs, 123.0, 45.0))
    solver.queue("guide", _success(wcs, 123.0, 45.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    machine._run_guide_iteration()  # no hint available yet

    guide_calls = [c for c in solver.calls if c["role"] == "guide"]
    assert guide_calls[0]["ra_hint"] is None
    assert guide_calls[0]["dec_hint"] is None

    machine._run_guide_iteration()  # hint = previous guide solve's own RA/Dec

    guide_calls = [c for c in solver.calls if c["role"] == "guide"]
    assert guide_calls[1]["ra_hint"] == pytest.approx(123.0)
    assert guide_calls[1]["dec_hint"] == pytest.approx(45.0)


def test_start_stop_guide_loop_runs_and_stops_cleanly(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.set_capture_fallback("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("imager", _success(wcs, 10.0, 20.0))
    solver.set_fallback("guide", _success(wcs, 10.0, 20.0))

    reached = threading.Event()

    def on_call(role, count):
        if role == "guide" and count >= 3:
            reached.set()

    solver.on_call = on_call
    machine = StateMachine(
        acquisition=acquisition, config=_config(refresh_interval_s=0.0), solve_fn=solver
    )

    machine.request_imager_solve()
    machine.start_guide_loop()
    assert reached.wait(2.0)
    machine.stop_guide_loop()

    assert machine.is_guide_loop_running() is False
    assert machine.state == State.IDLE


def test_start_guide_loop_is_idempotent(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.set_capture_fallback("guide")
    solver = FakeSolver()
    solver.set_fallback("guide", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(
        acquisition=acquisition, config=_config(refresh_interval_s=0.05), solve_fn=solver
    )

    machine.start_guide_loop()
    first_thread = machine._guide_thread
    machine.start_guide_loop()
    second_thread = machine._guide_thread

    assert first_thread is second_thread
    machine.stop_guide_loop()


def test_guide_loop_sleeps_remaining_interval_after_fast_solve(tmp_path, monkeypatch):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.set_capture_fallback("guide")
    solver = FakeSolver()
    solver.set_fallback("guide", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(
        acquisition=acquisition, config=_config(refresh_interval_s=2.0), solve_fn=solver
    )

    # Chained with a repeating tail so extra time.monotonic() calls inside
    # _run_guide_iteration() (its own start/duration timing) don't exhaust
    # the sequence — only the first (outer start) and last-reached (outer
    # elapsed) values matter for what this test asserts.
    times = itertools.chain([100.0, 100.5], itertools.repeat(100.5))
    monkeypatch.setattr(state_machine.time, "monotonic", lambda: next(times))

    waits: list[float] = []

    def fake_wait(timeout=None):
        waits.append(timeout)
        machine._stop_event.set()
        return True

    monkeypatch.setattr(machine._stop_event, "wait", fake_wait)

    machine._guide_loop_worker()

    assert waits == [pytest.approx(1.5)]


def test_guide_loop_does_not_sleep_when_solve_exceeds_interval(tmp_path, monkeypatch):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.set_capture_fallback("guide")
    solver = FakeSolver()
    solver.set_fallback("guide", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(
        acquisition=acquisition, config=_config(refresh_interval_s=2.0), solve_fn=solver
    )

    times = itertools.chain([100.0, 103.0], itertools.repeat(103.0))  # elapsed = 3.0s > refresh_interval_s
    monkeypatch.setattr(state_machine.time, "monotonic", lambda: next(times))

    waits: list[float] = []

    def fake_wait(timeout=None):
        waits.append(timeout)
        machine._stop_event.set()
        return True

    monkeypatch.setattr(machine._stop_event, "wait", fake_wait)

    machine._guide_loop_worker()

    assert waits == [pytest.approx(0.0)]


def test_imager_solve_and_guide_loop_never_run_concurrently(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.set_capture_fallback("guide")

    events: list[tuple[str, str]] = []
    events_lock = threading.Lock()
    guide_started = threading.Event()
    release_guide = threading.Event()
    wcs = _wcs_a()

    def solve_fn(fits_path, **kwargs):
        role = Path(fits_path).name.split("_")[0]
        with events_lock:
            events.append((role, "start"))
        if role == "guide":
            guide_started.set()
            release_guide.wait(2.0)
        with events_lock:
            events.append((role, "end"))
        return _success(wcs, 10.0, 20.0)

    machine = StateMachine(
        acquisition=acquisition, config=_config(refresh_interval_s=0.0), solve_fn=solve_fn
    )

    machine.start_guide_loop()
    assert guide_started.wait(2.0)

    imager_thread = threading.Thread(target=machine.request_imager_solve)
    imager_thread.start()
    time.sleep(0.1)  # imager solve should still be blocked behind the guide solve
    with events_lock:
        assert ("imager", "start") not in events

    release_guide.set()
    imager_thread.join(2.0)
    machine.stop_guide_loop()

    with events_lock:
        guide_end_index = events.index(("guide", "end"))
        imager_start_index = events.index(("imager", "start"))
    assert imager_start_index > guide_end_index


def test_imager_resolve_recomputes_alignment_immediately(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    acquisition.queue_capture("imager")
    solver = FakeSolver()
    wcs_a = _wcs_a()
    wcs_b = _make_wcs(crval=(10.0, 20.2), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600)
    solver.queue("imager", _success(wcs_a, 10.0, 20.0))
    solver.queue("guide", _success(wcs_a, 10.0, 20.0))  # aligned with the first imager target
    solver.queue("imager", _success(wcs_b, 10.0, 20.2))  # new target
    machine = StateMachine(
        acquisition=acquisition, config=_config(tolerance_arcmin=1.0), solve_fn=solver
    )

    machine.request_imager_solve()
    machine._run_guide_iteration()
    assert machine.state == State.ALIGNED

    machine.request_imager_solve()  # target changed; cached guide result is now stale

    assert machine.state == State.MISALIGNED
    assert machine.last_alignment is not None


def test_read_naxis_from_fits_header(tmp_path):
    path = tmp_path / "sample.fits"
    _write_fits(path, naxis1=640, naxis2=480)

    naxis1, naxis2 = state_machine._read_naxis(path)

    assert naxis1 == 640
    assert naxis2 == 480


def test_last_guide_fits_path_none_before_any_guide_solve(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path), config=_config(), solve_fn=FakeSolver()
    )
    assert machine.last_guide_fits_path is None


def test_last_guide_fits_path_set_after_successful_guide_solve(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("guide", _success(wcs, 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine._run_guide_iteration()

    expected_path = tmp_path / "guide_1.fits"
    assert machine.last_guide_fits_path == expected_path
    assert expected_path.exists()


def test_last_guide_fits_path_not_cleared_on_subsequent_guide_failure(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("guide")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("guide", _success(wcs, 10.0, 20.0))
    solver.queue("guide", _failure("not enough stars"))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine._run_guide_iteration()
    first_path = machine.last_guide_fits_path
    machine._run_guide_iteration()

    assert machine.last_guide_fits_path == first_path


def test_last_imager_fits_path_none_before_any_imager_solve(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path), config=_config(), solve_fn=FakeSolver()
    )
    assert machine.last_imager_fits_path is None


def test_last_imager_fits_path_set_after_successful_imager_solve(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    solver = FakeSolver()
    solver.queue("imager", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()

    expected_path = tmp_path / "imager_1.fits"
    assert machine.last_imager_fits_path == expected_path
    assert expected_path.exists()


def test_last_imager_fits_path_not_cleared_on_subsequent_imager_failure(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("imager")
    solver = FakeSolver()
    solver.queue("imager", _success(_wcs_a(), 10.0, 20.0))
    solver.queue("imager", _failure("no match found"))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    first_path = machine.last_imager_fits_path
    machine.request_imager_solve()

    assert machine.last_imager_fits_path == first_path


def test_guide_iteration_corrupted_fits_after_solve_sets_error(tmp_path):
    # Regression test: a solve can succeed (per the fake/real solver) while
    # the underlying FITS is unreadable when we go to pull NAXIS1/NAXIS2 out
    # of it -- must not crash the loop, must be recorded as its own error.
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture_corrupted("guide")
    solver = FakeSolver()
    solver.queue("guide", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine._run_guide_iteration()  # must not raise

    assert machine.state == State.ERROR
    assert "corrupted or unreadable guide FITS" in machine.last_error_message
    log = machine.solve_log
    assert log[-1].role == "guide"
    assert log[-1].success is False
    assert "corrupted or unreadable guide FITS" in log[-1].message


def test_solve_log_records_imager_success_and_failure(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("imager")
    solver = FakeSolver()
    solver.queue("imager", _success(_wcs_a(), 10.0, 20.0))
    solver.queue("imager", _failure("no match found"))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    machine.request_imager_solve()

    log = machine.solve_log
    assert len(log) == 2
    assert log[0].role == "imager"
    assert log[0].success is True
    assert log[0].message is None
    assert log[0].duration_s >= 0.0
    assert log[1].role == "imager"
    assert log[1].success is False
    assert "no match found" in log[1].message


def test_solve_log_records_guide_success_and_failure(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("guide")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    solver.queue("guide", _success(_wcs_a(), 10.0, 20.0))
    solver.queue("guide", _failure("not enough stars"))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine._run_guide_iteration()
    machine._run_guide_iteration()

    log = machine.solve_log
    assert len(log) == 2
    assert log[0].role == "guide"
    assert log[0].success is True
    assert log[1].role == "guide"
    assert log[1].success is False
    assert "not enough stars" in log[1].message


def test_solve_log_is_bounded(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.set_capture_fallback("guide")
    solver = FakeSolver()
    solver.set_fallback("guide", _success(_wcs_a(), 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    for _ in range(250):
        machine._run_guide_iteration()

    assert len(machine.solve_log) == 200


def test_state_readable_from_another_thread_while_loop_runs(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.set_capture_fallback("guide")
    solver = FakeSolver()
    wcs = _wcs_a()
    solver.queue("imager", _success(wcs, 10.0, 20.0))
    solver.set_fallback("guide", _success(wcs, 10.0, 20.0))
    machine = StateMachine(
        acquisition=acquisition, config=_config(refresh_interval_s=0.0), solve_fn=solver
    )
    machine.request_imager_solve()

    errors: list[Exception] = []

    def reader():
        try:
            for _ in range(200):
                _ = machine.state
                _ = machine.last_alignment
        except Exception as exc:  # noqa: BLE001 — surface any thread failure to the test
            errors.append(exc)

    machine.start_guide_loop()
    readers = [threading.Thread(target=reader) for _ in range(4)]
    for t in readers:
        t.start()
    for t in readers:
        t.join(2.0)
    machine.stop_guide_loop()

    assert errors == []


def test_guide_iteration_computes_orientation_delta(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    imager_wcs = _wcs_a()
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600, rotation_deg=30.0
    )
    solver.queue("imager", _success(imager_wcs, 10.0, 20.0))
    solver.queue("guide", _success(guide_wcs, 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    machine._run_guide_iteration()

    assert machine.last_orientation is not None
    assert machine.last_orientation.delta_degrees == pytest.approx(30.0)


def test_last_orientation_none_before_any_guide_solve(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path), config=_config(), solve_fn=FakeSolver()
    )
    assert machine.last_orientation is None
    assert machine.orientation_drift_degrees is None


def test_set_orientation_reference_returns_none_without_orientation(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path), config=_config(), solve_fn=FakeSolver()
    )
    assert machine.set_orientation_reference() is None
    assert machine.reference_delta_degrees is None


def test_set_orientation_reference_zeroes_drift(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    imager_wcs = _wcs_a()
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600, rotation_deg=30.0
    )
    solver.queue("imager", _success(imager_wcs, 10.0, 20.0))
    solver.queue("guide", _success(guide_wcs, 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)
    machine.request_imager_solve()
    machine._run_guide_iteration()

    # No reference recorded yet -> drift is measured against zero.
    assert machine.orientation_drift_degrees == pytest.approx(30.0)

    recorded = machine.set_orientation_reference()

    assert recorded == pytest.approx(30.0)
    assert machine.reference_delta_degrees == pytest.approx(30.0)
    assert machine.orientation_drift_degrees == pytest.approx(0.0, abs=1e-9)


def test_reference_delta_degrees_seeded_from_config(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path),
        config=_config(reference_delta_degrees=12.5),
        solve_fn=FakeSolver(),
    )
    assert machine.reference_delta_degrees == pytest.approx(12.5)


def test_run_orientation_check_returns_none_without_orientation(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path), config=_config(), solve_fn=FakeSolver()
    )
    assert machine.run_orientation_check() is None


def _machine_with_orientation(tmp_path, *, rotation_deg=30.0, **config_overrides):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide")
    solver = FakeSolver()
    imager_wcs = _wcs_a()
    guide_wcs = _make_wcs(
        crval=(10.0, 20.0), crpix=(50.5, 40.5), pixel_scale_deg=1 / 3600, rotation_deg=rotation_deg
    )
    solver.queue("imager", _success(imager_wcs, 10.0, 20.0))
    solver.queue("guide", _success(guide_wcs, 10.0, 20.0))
    machine = StateMachine(
        acquisition=acquisition, config=_config(**config_overrides), solve_fn=solver
    )
    machine.request_imager_solve()
    machine._run_guide_iteration()
    return machine


def test_run_orientation_check_uses_last_orientation_and_reference(tmp_path):
    machine = _machine_with_orientation(tmp_path, rotation_deg=30.0, drift_threshold_degrees=5.0)
    machine.set_orientation_reference()  # reference now 30.0, drift -> 0

    result = machine.run_orientation_check()

    assert isinstance(result, CheckResult)
    assert result.delta_degrees == pytest.approx(30.0)
    assert result.reference_delta_degrees == pytest.approx(30.0)
    assert result.drift_degrees == pytest.approx(0.0, abs=1e-9)
    assert result.threshold_degrees == pytest.approx(5.0)
    assert result.drift_detected is False


def test_run_orientation_check_invokes_on_check_callback(tmp_path):
    machine = _machine_with_orientation(tmp_path)
    received: list[CheckResult] = []

    result = machine.run_orientation_check(on_check=received.append)

    assert received == [result]


def test_run_orientation_check_does_not_write_history_without_configured_path(tmp_path):
    machine = _machine_with_orientation(tmp_path)

    machine.run_orientation_check()

    assert not (tmp_path / "history.jsonl").exists()


def test_run_orientation_check_writes_history_when_path_configured(tmp_path):
    history_path = tmp_path / "history.jsonl"
    machine = _machine_with_orientation(
        tmp_path, orientation_history_path=str(history_path)
    )

    machine.run_orientation_check()
    machine.run_orientation_check()

    history = read_check_history(history_path)
    assert len(history) == 2


def test_wcs_properties_none_before_any_solve(tmp_path):
    machine = StateMachine(
        acquisition=FakeAcquisition(tmp_path), config=_config(), solve_fn=FakeSolver()
    )
    assert machine.imager_wcs is None
    assert machine.last_guide_wcs is None
    assert machine.last_guide_shape is None


def test_wcs_properties_populated_after_solves(tmp_path):
    acquisition = FakeAcquisition(tmp_path)
    acquisition.queue_capture("imager")
    acquisition.queue_capture("guide", naxis=(120, 90))
    solver = FakeSolver()
    imager_wcs = _wcs_a()
    guide_wcs = _make_wcs(crval=(10.0, 20.0), crpix=(60.5, 45.5), pixel_scale_deg=1 / 3600)
    solver.queue("imager", _success(imager_wcs, 10.0, 20.0))
    solver.queue("guide", _success(guide_wcs, 10.0, 20.0))
    machine = StateMachine(acquisition=acquisition, config=_config(), solve_fn=solver)

    machine.request_imager_solve()
    machine._run_guide_iteration()

    assert machine.imager_wcs is imager_wcs
    assert machine.last_guide_wcs is guide_wcs
    assert machine.last_guide_shape == (120, 90)
