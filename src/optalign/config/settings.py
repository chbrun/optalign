"""YAML configuration loading.

Engine layer: imports only ``yaml``, ``optalign.acquisition.models`` and
``optalign.core.models`` — never ``indi_client`` (PyIndi) or ``streamlit``.
``AppConfig`` carries plain data only; it never constructs an
``INDIAcquisitionClient`` itself. That combination is the façade's job
(``gui/streamlit_app.py``), which is what keeps this module testable
without hardware or the optional ``indi`` extra installed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from optalign.acquisition.models import CaptureSettings, OpticsFallback
from optalign.core.models import StateMachineConfig

_ROLES = ("imager", "guide")


class ConfigError(Exception):
    """Raised on a missing, malformed, or incomplete YAML config file."""


@dataclass(frozen=True)
class AstapConfig:
    """Mirrors the ``astap:`` section of ``config/example.yaml``."""

    binary_path: str
    index_path: str | None
    timeout: float
    retries: int
    backoff_s: float = 1.0


@dataclass(frozen=True)
class IndiConfig:
    """Mirrors the ``indi:`` section of ``config/example.yaml``."""

    server_host: str
    server_port: int
    imager_device: str
    guide_device: str
    mount_device: str | None = None


@dataclass(frozen=True)
class CaptureConfig:
    """Mirrors one role's block (``capture.imager``/``capture.guide``)."""

    exposure_s: float
    gain: float | None = None
    bin_x: int = 1
    bin_y: int = 1

    def to_capture_settings(self) -> CaptureSettings:
        return CaptureSettings(
            exposure_s=self.exposure_s, gain=self.gain, bin_x=self.bin_x, bin_y=self.bin_y
        )


@dataclass(frozen=True)
class AlignmentConfig:
    """Mirrors the ``alignment:`` section of ``config/example.yaml``."""

    tolerance_arcmin: float
    refresh_interval_s: float
    guide_solve_radius_hint_deg: float | None = None
    # Phase 8 rotation-alignment diagnostics: a diagnostic convenience on top
    # of the core positional alignment above, so both default rather than
    # requiring every existing config to be updated (see CLAUDE.md Phase 8).
    drift_threshold_degrees: float = 2.0
    reference_delta_degrees: float | None = None
    # Path to a JSONL history log of "check" runs (core.orientation_check).
    # None disables history logging.
    orientation_history_path: str | None = None
    # Home Assistant webhook URL notified on each "Run orientation check
    # now" (core.notifiers). None disables the notification.
    home_assistant_webhook_url: str | None = None


@dataclass(frozen=True)
class AppConfig:
    """The fully parsed contents of an ``optalign`` YAML config file."""

    astap: AstapConfig
    indi: IndiConfig
    optics: dict[str, OpticsFallback]
    capture: dict[str, CaptureConfig]
    alignment: AlignmentConfig
    temp_fits_dir: Path

    def optics_fallback(self, role: str) -> OpticsFallback:
        return self.optics[role]

    def to_state_machine_config(self) -> StateMachineConfig:
        return StateMachineConfig(
            imager_capture=self.capture["imager"].to_capture_settings(),
            guide_capture=self.capture["guide"].to_capture_settings(),
            astap_binary=self.astap.binary_path,
            astap_index_path=self.astap.index_path,
            astap_timeout_s=self.astap.timeout,
            astap_retries=self.astap.retries,
            astap_backoff_s=self.astap.backoff_s,
            tolerance_arcmin=self.alignment.tolerance_arcmin,
            refresh_interval_s=self.alignment.refresh_interval_s,
            guide_solve_radius_hint_deg=self.alignment.guide_solve_radius_hint_deg,
            drift_threshold_degrees=self.alignment.drift_threshold_degrees,
            reference_delta_degrees=self.alignment.reference_delta_degrees,
            orientation_history_path=self.alignment.orientation_history_path,
            home_assistant_webhook_url=self.alignment.home_assistant_webhook_url,
        )


def load_config(path: str | Path) -> AppConfig:
    """Load and validate an ``optalign`` YAML config file into an :class:`AppConfig`."""
    try:
        text = Path(path).read_text()
    except OSError as exc:
        raise ConfigError(f"could not read config file '{path}': {exc}") from exc

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"malformed YAML in '{path}': {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"config file '{path}' must contain a YAML mapping at the top level")

    try:
        return _build_app_config(data)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"malformed config in '{path}': {exc}") from exc


def save_config(app_config: AppConfig, path: str | Path) -> None:
    """Write ``app_config`` back to YAML, in the same shape :func:`load_config` reads.

    Round-trips through the same nested-mapping structure as
    ``config/example.yaml`` so the saved file stays hand-editable.
    """
    data: dict[str, Any] = {
        "astap": {
            "binary_path": app_config.astap.binary_path,
            "index_path": app_config.astap.index_path,
            "timeout": app_config.astap.timeout,
            "retries": app_config.astap.retries,
            "backoff_s": app_config.astap.backoff_s,
        },
        "indi": {
            "server_host": app_config.indi.server_host,
            "server_port": app_config.indi.server_port,
            "imager_device": app_config.indi.imager_device,
            "guide_device": app_config.indi.guide_device,
            "mount_device": app_config.indi.mount_device,
        },
        "capture": {
            role: {
                "exposure_s": app_config.capture[role].exposure_s,
                "gain": app_config.capture[role].gain,
                "bin_x": app_config.capture[role].bin_x,
                "bin_y": app_config.capture[role].bin_y,
            }
            for role in _ROLES
        },
        "optics": {
            role: {
                "focal_length_mm": app_config.optics[role].focal_length_mm,
                "pixel_size_um": app_config.optics[role].pixel_size_um,
            }
            for role in _ROLES
        },
        "alignment": {
            "tolerance_arcmin": app_config.alignment.tolerance_arcmin,
            "refresh_interval_s": app_config.alignment.refresh_interval_s,
            "guide_solve_radius_hint_deg": app_config.alignment.guide_solve_radius_hint_deg,
            "drift_threshold_degrees": app_config.alignment.drift_threshold_degrees,
            "reference_delta_degrees": app_config.alignment.reference_delta_degrees,
            "orientation_history_path": app_config.alignment.orientation_history_path,
            "home_assistant_webhook_url": app_config.alignment.home_assistant_webhook_url,
        },
        "storage": {
            "temp_fits_dir": str(app_config.temp_fits_dir),
        },
    }
    try:
        Path(path).write_text(yaml.safe_dump(data, sort_keys=False))
    except OSError as exc:
        raise ConfigError(f"could not write config file '{path}': {exc}") from exc


def _build_app_config(data: dict[str, Any]) -> AppConfig:
    astap_data = _require(data, "astap", "")
    indi_data = _require(data, "indi", "")
    optics_data = _require(data, "optics", "")
    capture_data = _require(data, "capture", "")
    alignment_data = _require(data, "alignment", "")
    storage_data = _require(data, "storage", "")

    astap = AstapConfig(
        binary_path=_require(astap_data, "binary_path", "astap"),
        index_path=astap_data.get("index_path"),
        timeout=float(_require(astap_data, "timeout", "astap")),
        retries=int(_require(astap_data, "retries", "astap")),
        backoff_s=float(astap_data.get("backoff_s", 1.0)),
    )
    indi = IndiConfig(
        server_host=_require(indi_data, "server_host", "indi"),
        server_port=int(_require(indi_data, "server_port", "indi")),
        imager_device=_require(indi_data, "imager_device", "indi"),
        guide_device=_require(indi_data, "guide_device", "indi"),
        mount_device=indi_data.get("mount_device"),
    )
    optics = {role: _build_optics_fallback(optics_data, role) for role in _ROLES}
    capture = {role: _build_capture_config(capture_data, role) for role in _ROLES}
    alignment = AlignmentConfig(
        tolerance_arcmin=float(_require(alignment_data, "tolerance_arcmin", "alignment")),
        refresh_interval_s=float(_require(alignment_data, "refresh_interval_s", "alignment")),
        guide_solve_radius_hint_deg=_optional_float(
            alignment_data.get("guide_solve_radius_hint_deg")
        ),
        drift_threshold_degrees=float(alignment_data.get("drift_threshold_degrees", 2.0)),
        reference_delta_degrees=_optional_float(alignment_data.get("reference_delta_degrees")),
        orientation_history_path=alignment_data.get("orientation_history_path"),
        home_assistant_webhook_url=alignment_data.get("home_assistant_webhook_url"),
    )
    temp_fits_dir = Path(_require(storage_data, "temp_fits_dir", "storage"))

    return AppConfig(
        astap=astap,
        indi=indi,
        optics=optics,
        capture=capture,
        alignment=alignment,
        temp_fits_dir=temp_fits_dir,
    )


def _build_optics_fallback(optics_data: Any, role: str) -> OpticsFallback:
    role_data = _require(optics_data, role, "optics")
    return OpticsFallback(
        focal_length_mm=_optional_float(role_data.get("focal_length_mm")),
        pixel_size_um=_optional_float(role_data.get("pixel_size_um")),
    )


def _build_capture_config(capture_data: Any, role: str) -> CaptureConfig:
    role_data = _require(capture_data, role, "capture")
    return CaptureConfig(
        exposure_s=float(_require(role_data, "exposure_s", f"capture.{role}")),
        gain=_optional_float(role_data.get("gain")),
        bin_x=int(role_data.get("bin_x", 1)),
        bin_y=int(role_data.get("bin_y", 1)),
    )


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _require(mapping: Any, key: str, section: str) -> Any:
    if not isinstance(mapping, dict):
        raise ConfigError(f"'{section or key}' must be a YAML mapping")
    if key not in mapping or mapping[key] is None:
        qualified = f"{section}.{key}" if section else key
        raise ConfigError(f"missing required config key '{qualified}'")
    return mapping[key]
