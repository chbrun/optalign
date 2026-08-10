"""Tests for the solve-snapshot zip export.

Pure engine/façade-helper code: no streamlit, no PyIndi, no hardware.
"""

from __future__ import annotations

import json
import zipfile
from io import BytesIO

from optalign.core.models import SolveLogEntry, State
from optalign.geometry.alignment import AlignmentResult
from optalign.gui.snapshot import build_snapshot_zip

_ALIGNMENT = AlignmentResult(
    dx_px=1.0,
    dy_px=2.0,
    dx_arcmin=0.1,
    dy_arcmin=0.2,
    distance_arcmin=0.5,
    distance_percent_fov=1.0,
    in_tolerance=True,
    angle_degrees=45.0,
)

_LOG = [
    SolveLogEntry(
        timestamp=1000.0, role="imager", success=True, message=None, duration_s=3.1
    ),
    SolveLogEntry(
        timestamp=1005.0,
        role="guide",
        success=False,
        message="not enough stars",
        duration_s=2.2,
    ),
]


def _read_zip(data: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(BytesIO(data))


def test_snapshot_with_no_files_contains_only_summary(tmp_path):
    data = build_snapshot_zip(
        state=State.IDLE,
        alignment=None,
        error=None,
        solve_log=[],
        imager_fits_path=None,
        guide_fits_path=None,
    )

    with _read_zip(data) as archive:
        assert archive.namelist() == ["summary.json"]
        summary = json.loads(archive.read("summary.json"))

    assert summary["state"] == "idle"
    assert summary["alignment"] is None
    assert summary["error"] is None
    assert summary["solve_log"] == []
    assert summary["included_files"] == []


def test_snapshot_includes_imager_and_guide_fits(tmp_path):
    imager_path = tmp_path / "imager_1.fits"
    guide_path = tmp_path / "guide_1.fits"
    imager_path.write_bytes(b"imager-fits-bytes")
    guide_path.write_bytes(b"guide-fits-bytes")

    data = build_snapshot_zip(
        state=State.ALIGNED,
        alignment=_ALIGNMENT,
        error=None,
        solve_log=_LOG,
        imager_fits_path=imager_path,
        guide_fits_path=guide_path,
    )

    with _read_zip(data) as archive:
        names = archive.namelist()
        assert "summary.json" in names
        assert "imager_imager_1.fits" in names
        assert "guide_guide_1.fits" in names
        assert archive.read("imager_imager_1.fits") == b"imager-fits-bytes"
        assert archive.read("guide_guide_1.fits") == b"guide-fits-bytes"
        summary = json.loads(archive.read("summary.json"))

    assert summary["state"] == "aligned"
    assert summary["alignment"]["distance_arcmin"] == 0.5
    assert summary["alignment"]["in_tolerance"] is True
    assert len(summary["solve_log"]) == 2
    assert summary["solve_log"][1]["message"] == "not enough stars"
    assert set(summary["included_files"]) == {"imager_imager_1.fits", "guide_guide_1.fits"}


def test_snapshot_omits_missing_fits_file(tmp_path):
    missing_path = tmp_path / "does_not_exist.fits"

    data = build_snapshot_zip(
        state=State.ERROR,
        alignment=None,
        error="guide solve failed: not enough stars",
        solve_log=_LOG,
        imager_fits_path=None,
        guide_fits_path=missing_path,
    )

    with _read_zip(data) as archive:
        assert archive.namelist() == ["summary.json"]
        summary = json.loads(archive.read("summary.json"))

    assert summary["error"] == "guide solve failed: not enough stars"
    assert summary["included_files"] == []


def test_snapshot_summary_has_exported_at_timestamp(tmp_path):
    data = build_snapshot_zip(
        state=State.IDLE,
        alignment=None,
        error=None,
        solve_log=[],
        imager_fits_path=None,
        guide_fits_path=None,
    )

    with _read_zip(data) as archive:
        summary = json.loads(archive.read("summary.json"))

    assert "exported_at" in summary
    assert summary["exported_at"]  # non-empty ISO timestamp string
