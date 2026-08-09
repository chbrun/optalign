"""Subprocess wrapper around the ASTAP command-line plate solver.

ASTAP is invoked as ``astap -f <fits> [-ra ...] [-spd ...] [-r ...]`` and,
on completion, writes a ``<fits_basename>.ini`` solution file next to the
input FITS containing ``KEY=VALUE`` pairs (``PLTSOLVD=T`` on success, plus
the WCS keywords ``CRVAL1/2``, ``CRPIX1/2``, ``CD1_1..CD2_2`` or
``CDELT1/2``/``CROTA1/2``). This module runs ASTAP, parses that ``.ini``
file, and turns it into a :class:`~optalign.solving.models.SolveResult`.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales

from optalign.solving.models import SolveResult

logger = logging.getLogger(__name__)

_CD_KEYS = ("CD1_1", "CD1_2", "CD2_1", "CD2_2")


def solve(
    fits_path: str | Path,
    *,
    astap_binary: str | Path = "astap",
    index_path: str | Path | None = None,
    ra_hint: float | None = None,
    dec_hint: float | None = None,
    radius_hint: float | None = None,
    timeout: float = 30,
    retries: int = 0,
    backoff_seconds: float = 1.0,
) -> SolveResult:
    """Plate-solve ``fits_path`` with ASTAP.

    ``index_path`` points ASTAP at a star database directory via its ``-d``
    switch (see ``astap -h``). Leave it unset to let ASTAP fall back to its
    own default search paths (``/opt/astap``, then
    ``/usr/share/astap/data/``).

    ``ra_hint``/``dec_hint`` are in degrees (ICRS), consistent with the rest
    of this codebase; they are converted to the hours/south-pole-distance
    units ASTAP's ``-ra``/``-spd`` switches expect. ``radius_hint`` is the
    search radius in degrees.

    A definitive negative result from ASTAP (ran successfully but found no
    match, i.e. ``PLTSOLVD=F``) is returned immediately without retrying —
    retrying the same image won't change the outcome. ``retries`` only
    covers transient failures: a timeout, or ASTAP not producing a solution
    file at all (crash, misconfiguration).
    """
    fits_path = Path(fits_path)

    if shutil.which(str(astap_binary)) is None:
        return _failure(f"ASTAP binary not found or not executable: {astap_binary}")

    cmd = _build_command(astap_binary, fits_path, index_path, ra_hint, dec_hint, radius_hint)
    ini_path = fits_path.with_suffix(".ini")

    last_error = "unknown error"
    for attempt in range(1, retries + 2):
        ini_path.unlink(missing_ok=True)
        try:
            proc = subprocess.run(
                cmd, timeout=timeout, capture_output=True, text=True, check=False
            )
        except subprocess.TimeoutExpired:
            last_error = f"ASTAP timed out after {timeout}s"
        else:
            if not ini_path.exists():
                stderr = proc.stderr.strip()
                detail = f": {stderr}" if stderr else ""
                last_error = f"ASTAP produced no solution file (exit {proc.returncode}){detail}"
            else:
                values = _parse_ini(ini_path)
                if values.get("PLTSOLVD") == "T":
                    return _success(values)
                return _failure(values.get("ERROR") or "plate solve failed: no match found")

        logger.warning("ASTAP attempt %d/%d failed: %s", attempt, retries + 1, last_error)
        if attempt <= retries:
            time.sleep(backoff_seconds)

    return _failure(last_error)


def _build_command(
    astap_binary: str | Path,
    fits_path: Path,
    index_path: str | Path | None,
    ra_hint: float | None,
    dec_hint: float | None,
    radius_hint: float | None,
) -> list[str]:
    cmd = [str(astap_binary), "-f", str(fits_path)]
    if index_path is not None:
        cmd += ["-d", str(index_path)]
    if ra_hint is not None:
        cmd += ["-ra", f"{ra_hint / 15:.6f}"]
    if dec_hint is not None:
        cmd += ["-spd", f"{dec_hint + 90:.6f}"]
    if radius_hint is not None:
        cmd += ["-r", f"{radius_hint:.4f}"]
    return cmd


def _parse_ini(ini_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in ini_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(("[", ";")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip().upper()] = value.strip()
    return values


def _wcs_from_ini(values: dict[str, str]) -> WCS:
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [float(values["CRPIX1"]), float(values["CRPIX2"])]
    wcs.wcs.crval = [float(values["CRVAL1"]), float(values["CRVAL2"])]
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    if all(key in values for key in _CD_KEYS):
        wcs.wcs.cd = [
            [float(values["CD1_1"]), float(values["CD1_2"])],
            [float(values["CD2_1"]), float(values["CD2_2"])],
        ]
    else:
        wcs.wcs.cdelt = [float(values["CDELT1"]), float(values["CDELT2"])]
        wcs.wcs.crota = [
            float(values.get("CROTA1", 0.0)),
            float(values.get("CROTA2", 0.0)),
        ]
    return wcs


def _success(values: dict[str, str]) -> SolveResult:
    wcs = _wcs_from_ini(values)
    orientation_deg = float(values.get("CROTA2", values.get("CROTA1", 0.0)))
    pixel_scale_arcsec = float(np.mean(proj_plane_pixel_scales(wcs))) * 3600.0
    return SolveResult(
        success=True,
        wcs=wcs,
        ra_deg=float(values["CRVAL1"]),
        dec_deg=float(values["CRVAL2"]),
        orientation_deg=orientation_deg,
        pixel_scale_arcsec=pixel_scale_arcsec,
        error_message=None,
    )


def _failure(error_message: str) -> SolveResult:
    return SolveResult(
        success=False,
        wcs=None,
        ra_deg=None,
        dec_deg=None,
        orientation_deg=None,
        pixel_scale_arcsec=None,
        error_message=error_message,
    )
