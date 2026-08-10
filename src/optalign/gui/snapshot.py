"""Solve-snapshot export: a shareable zip bundle for forum diagnostics.

Pure — no ``streamlit``, no ``indi_client``, no ``PyIndi`` import, same
testability spirit as ``gui/rendering.py``. Takes plain, already-fetched
values rather than a ``StateMachine`` instance, so it stays decoupled from
the engine's threading/locking and is trivial to unit test with synthetic
inputs.
"""

from __future__ import annotations

import dataclasses
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from optalign.core.models import SolveLogEntry, State
from optalign.geometry.alignment import AlignmentResult


def build_snapshot_zip(
    *,
    state: State,
    alignment: AlignmentResult | None,
    error: str | None,
    solve_log: list[SolveLogEntry],
    imager_fits_path: Path | None,
    guide_fits_path: Path | None,
) -> bytes:
    """Package the current alignment state + FITS frames into an in-memory zip.

    Includes a ``summary.json`` (state, alignment, error, solve log,
    export timestamp) plus the imager/guide FITS files when they exist on
    disk. FITS files are copied as raw bytes, not parsed — nothing here can
    be corrupted by unreadable pixel data, only by a missing/unreadable
    *file*, which is handled by simply omitting it (see ``included_files``
    in the summary).
    """
    summary: dict = {
        "exported_at": datetime.now(UTC).isoformat(),
        "state": state.value,
        "error": error,
        "alignment": dataclasses.asdict(alignment) if alignment is not None else None,
        "solve_log": [dataclasses.asdict(entry) for entry in solve_log],
        "included_files": [],
    }

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for role, fits_path in (("imager", imager_fits_path), ("guide", guide_fits_path)):
            if fits_path is None:
                continue
            try:
                data = fits_path.read_bytes()
            except OSError:
                continue
            arcname = f"{role}_{fits_path.name}"
            archive.writestr(arcname, data)
            summary["included_files"].append(arcname)

        archive.writestr("summary.json", json.dumps(summary, indent=2))

    return buffer.getvalue()
