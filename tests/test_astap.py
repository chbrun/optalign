"""Tests for the ASTAP CLI wrapper.

Most tests mock ``subprocess.run`` to stay fast and hardware-independent.
``test_solve_real_astap_integration`` is a genuine integration test: it is
skipped unless both the ``astap`` binary is on PATH and a real reference
FITS file has been dropped in ``tests/fixtures/``. To run it manually:

1. Install ASTAP and a star index (see README.md).
2. Copy a real sub-frame from your imager or guide camera to
   ``tests/fixtures/sample_solvable.fits``.
3. Run ``pytest tests/test_astap.py -k integration``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from optalign.solving import astap

SUCCESS_INI = """\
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
CMDLINE='astap -f sample.fits'
"""

FAILURE_INI = """\
PLTSOLVD=F
ERROR='no solution found'
CMDLINE='astap -f sample.fits'
"""


def _fake_run(ini_content: str | None, returncode: int = 0, stderr: str = ""):
    """Build a fake ``subprocess.run`` that writes ``ini_content`` next to the target FITS."""

    def run(cmd: list[str], **kwargs):
        fits_path = Path(cmd[cmd.index("-f") + 1])
        if ini_content is not None:
            fits_path.with_suffix(".ini").write_text(ini_content)
        return subprocess.CompletedProcess(cmd, returncode, stdout="", stderr=stderr)

    return run


@pytest.fixture(autouse=True)
def _astap_on_path(monkeypatch):
    # Pretend "astap" is a valid executable so solve() doesn't short-circuit.
    monkeypatch.setattr(shutil, "which", lambda _binary: "/usr/bin/astap")


def test_solve_success_parses_wcs_and_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(astap.subprocess, "run", _fake_run(SUCCESS_INI))

    result = astap.solve(tmp_path / "guide.fits")

    assert result.success is True
    assert result.error_message is None
    assert result.ra_deg == pytest.approx(83.633083)
    assert result.dec_deg == pytest.approx(22.0145)
    assert result.pixel_scale_arcsec == pytest.approx(1.0833333e-4 * 3600, rel=1e-3)
    assert result.wcs is not None
    assert result.wcs.wcs.ctype[0] == "RA---TAN"


def test_solve_passes_index_path_via_d_switch(tmp_path, monkeypatch):
    calls = []

    def recording_run(cmd, **kwargs):
        calls.append(cmd)
        return _fake_run(SUCCESS_INI)(cmd, **kwargs)

    monkeypatch.setattr(astap.subprocess, "run", recording_run)

    astap.solve(tmp_path / "guide.fits", index_path="/opt/astap-cli/data")

    cmd = calls[0]
    assert cmd[cmd.index("-d") + 1] == "/opt/astap-cli/data"


def test_solve_omits_d_switch_when_index_path_not_given(tmp_path, monkeypatch):
    calls = []

    def recording_run(cmd, **kwargs):
        calls.append(cmd)
        return _fake_run(SUCCESS_INI)(cmd, **kwargs)

    monkeypatch.setattr(astap.subprocess, "run", recording_run)

    astap.solve(tmp_path / "guide.fits")

    assert "-d" not in calls[0]


def test_solve_no_match_returns_failure_without_retry(tmp_path, monkeypatch):
    calls = []

    def counting_run(cmd, **kwargs):
        calls.append(cmd)
        return _fake_run(FAILURE_INI)(cmd, **kwargs)

    monkeypatch.setattr(astap.subprocess, "run", counting_run)

    result = astap.solve(tmp_path / "guide.fits", retries=3)

    assert result.success is False
    assert result.wcs is None
    assert "no solution" in result.error_message
    assert len(calls) == 1  # a definitive "no match" must not be retried


def test_solve_missing_binary_returns_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _binary: None)

    result = astap.solve(tmp_path / "guide.fits")

    assert result.success is False
    assert "not found" in result.error_message


def test_solve_timeout_retries_then_fails(tmp_path, monkeypatch):
    calls = []

    def timing_out_run(cmd, timeout, **kwargs):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

    monkeypatch.setattr(astap.subprocess, "run", timing_out_run)
    monkeypatch.setattr(astap.time, "sleep", lambda _seconds: None)

    result = astap.solve(tmp_path / "guide.fits", timeout=1, retries=2)

    assert result.success is False
    assert "timed out" in result.error_message
    assert len(calls) == 3  # initial attempt + 2 retries


def test_solve_missing_solution_file_retries_then_fails(tmp_path, monkeypatch):
    calls = []

    def no_output_run(cmd, **kwargs):
        calls.append(cmd)
        return _fake_run(None, returncode=1, stderr="boom")(cmd, **kwargs)

    monkeypatch.setattr(astap.subprocess, "run", no_output_run)
    monkeypatch.setattr(astap.time, "sleep", lambda _seconds: None)

    result = astap.solve(tmp_path / "guide.fits", retries=1)

    assert result.success is False
    assert "no solution file" in result.error_message
    assert len(calls) == 2


@pytest.mark.skipif(
    shutil.which("astap") is None,
    reason="astap CLI not installed",
)
def test_solve_real_astap_integration():
    fixture = Path(__file__).parent / "fixtures" / "sample_solvable.fits"
    if not fixture.exists():
        pytest.skip("no reference FITS in tests/fixtures/ (see module docstring)")

    result = astap.solve(fixture, timeout=60)

    assert result.success is True
    assert result.wcs is not None
