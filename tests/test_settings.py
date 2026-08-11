"""Tests for YAML config loading.

Pure engine-layer code: no PyIndi, no Streamlit, no network/hardware. Only
touches ``tmp_path`` for the YAML fixture files themselves.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from optalign.acquisition.models import CaptureSettings, OpticsFallback
from optalign.config.settings import ConfigError, load_config, save_config
from optalign.core.models import StateMachineConfig

FULL_YAML = """
astap:
  binary_path: /opt/astap-cli/astap-cli
  index_path: /opt/astap
  timeout: 30
  retries: 2
  backoff_s: 1.5

indi:
  server_host: localhost
  server_port: 7624
  imager_device: "CCD Imager"
  guide_device: "CCD Guide"
  mount_device: "Telescope Mount"

capture:
  imager:
    exposure_s: 3.0
    gain: 100
    bin_x: 2
    bin_y: 2
  guide:
    exposure_s: 2.0
    gain: 50
    bin_x: 1
    bin_y: 1

optics:
  imager:
    focal_length_mm: 750
    pixel_size_um: 3.76
  guide:
    focal_length_mm: 175
    pixel_size_um: 2.9

alignment:
  tolerance_arcmin: 5.0
  refresh_interval_s: 3
  guide_solve_radius_hint_deg: 2.0
  drift_threshold_degrees: 1.5
  reference_delta_degrees: 42.0
  orientation_history_path: /tmp/optalign/orientation_history.jsonl
  home_assistant_webhook_url: http://homeassistant.local:8123/api/webhook/optalign

storage:
  temp_fits_dir: /tmp/optalign
"""

MINIMAL_YAML = """
astap:
  binary_path: astap
  timeout: 30
  retries: 0

indi:
  server_host: localhost
  server_port: 7624
  imager_device: "CCD Imager"
  guide_device: "CCD Guide"

capture:
  imager:
    exposure_s: 3.0
  guide:
    exposure_s: 2.0

optics:
  imager: {}
  guide: {}

alignment:
  tolerance_arcmin: 5.0
  refresh_interval_s: 3

storage:
  temp_fits_dir: /tmp/optalign
"""


def _write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(content)
    return path


def test_load_config_valid_full_yaml(tmp_path):
    cfg = load_config(_write(tmp_path, FULL_YAML))

    assert cfg.astap.binary_path == "/opt/astap-cli/astap-cli"
    assert cfg.astap.index_path == "/opt/astap"
    assert cfg.astap.timeout == pytest.approx(30.0)
    assert cfg.astap.retries == 2
    assert cfg.astap.backoff_s == pytest.approx(1.5)

    assert cfg.indi.server_host == "localhost"
    assert cfg.indi.server_port == 7624
    assert cfg.indi.imager_device == "CCD Imager"
    assert cfg.indi.guide_device == "CCD Guide"
    assert cfg.indi.mount_device == "Telescope Mount"

    assert cfg.optics_fallback("imager") == OpticsFallback(
        focal_length_mm=750.0, pixel_size_um=3.76
    )
    assert cfg.optics_fallback("guide") == OpticsFallback(
        focal_length_mm=175.0, pixel_size_um=2.9
    )

    assert cfg.capture["imager"].to_capture_settings() == CaptureSettings(
        exposure_s=3.0, gain=100.0, bin_x=2, bin_y=2
    )
    assert cfg.capture["guide"].to_capture_settings() == CaptureSettings(
        exposure_s=2.0, gain=50.0, bin_x=1, bin_y=1
    )

    assert cfg.alignment.tolerance_arcmin == pytest.approx(5.0)
    assert cfg.alignment.refresh_interval_s == pytest.approx(3.0)
    assert cfg.alignment.guide_solve_radius_hint_deg == pytest.approx(2.0)
    assert cfg.alignment.drift_threshold_degrees == pytest.approx(1.5)
    assert cfg.alignment.reference_delta_degrees == pytest.approx(42.0)
    assert cfg.alignment.orientation_history_path == "/tmp/optalign/orientation_history.jsonl"
    assert (
        cfg.alignment.home_assistant_webhook_url
        == "http://homeassistant.local:8123/api/webhook/optalign"
    )

    assert cfg.temp_fits_dir == Path("/tmp/optalign")

    assert cfg.to_state_machine_config() == StateMachineConfig(
        imager_capture=CaptureSettings(exposure_s=3.0, gain=100.0, bin_x=2, bin_y=2),
        guide_capture=CaptureSettings(exposure_s=2.0, gain=50.0, bin_x=1, bin_y=1),
        astap_binary="/opt/astap-cli/astap-cli",
        astap_index_path="/opt/astap",
        astap_timeout_s=30.0,
        astap_retries=2,
        astap_backoff_s=1.5,
        tolerance_arcmin=5.0,
        refresh_interval_s=3.0,
        guide_solve_radius_hint_deg=2.0,
        drift_threshold_degrees=1.5,
        reference_delta_degrees=42.0,
        orientation_history_path="/tmp/optalign/orientation_history.jsonl",
        home_assistant_webhook_url="http://homeassistant.local:8123/api/webhook/optalign",
    )


def test_load_config_missing_optional_fields_use_defaults(tmp_path):
    cfg = load_config(_write(tmp_path, MINIMAL_YAML))

    assert cfg.astap.index_path is None
    assert cfg.astap.backoff_s == pytest.approx(1.0)
    assert cfg.indi.mount_device is None
    assert cfg.capture["imager"].gain is None
    assert cfg.capture["imager"].bin_x == 1
    assert cfg.capture["imager"].bin_y == 1
    assert cfg.optics_fallback("imager") == OpticsFallback()
    assert cfg.alignment.guide_solve_radius_hint_deg is None
    assert cfg.alignment.drift_threshold_degrees == pytest.approx(2.0)
    assert cfg.alignment.reference_delta_degrees is None
    assert cfg.alignment.orientation_history_path is None
    assert cfg.alignment.home_assistant_webhook_url is None


@pytest.mark.parametrize(
    "missing_line",
    [
        "  binary_path: astap\n",
        "  server_host: localhost\n",
    ],
)
def test_load_config_missing_required_key_raises_config_error(tmp_path, missing_line):
    broken = MINIMAL_YAML.replace(missing_line, "")
    with pytest.raises(ConfigError, match="missing required config key"):
        load_config(_write(tmp_path, broken))


def test_load_config_malformed_yaml_raises_config_error(tmp_path):
    path = _write(tmp_path, "astap: [unterminated\n  - broken")
    with pytest.raises(ConfigError, match="malformed YAML"):
        load_config(path)


def test_load_config_top_level_not_a_mapping_raises_config_error(tmp_path):
    path = _write(tmp_path, "- just\n- a\n- list\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_config(path)


def test_load_config_missing_file_raises_config_error(tmp_path):
    with pytest.raises(ConfigError, match="could not read"):
        load_config(tmp_path / "does_not_exist.yaml")


def test_load_config_section_not_a_mapping_raises_config_error(tmp_path):
    broken = MINIMAL_YAML.replace(
        "astap:\n  binary_path: astap\n  timeout: 30\n  retries: 0\n",
        "astap: not_a_mapping\n",
    )
    with pytest.raises(ConfigError, match="must be a YAML mapping"):
        load_config(_write(tmp_path, broken))


def test_save_config_round_trips_full_config(tmp_path):
    original = load_config(_write(tmp_path, FULL_YAML))

    saved_path = tmp_path / "saved.yaml"
    save_config(original, saved_path)
    reloaded = load_config(saved_path)

    assert reloaded == original


def test_save_config_round_trips_minimal_config_defaults(tmp_path):
    original = load_config(_write(tmp_path, MINIMAL_YAML))

    saved_path = tmp_path / "saved.yaml"
    save_config(original, saved_path)
    reloaded = load_config(saved_path)

    assert reloaded == original


def test_save_config_produces_hand_editable_yaml(tmp_path):
    original = load_config(_write(tmp_path, FULL_YAML))
    saved_path = tmp_path / "saved.yaml"

    save_config(original, saved_path)

    text = saved_path.read_text()
    assert "binary_path: /opt/astap-cli/astap-cli" in text
    assert "tolerance_arcmin: 5.0" in text


def test_save_config_missing_directory_raises_config_error(tmp_path):
    original = load_config(_write(tmp_path, MINIMAL_YAML))

    with pytest.raises(ConfigError, match="could not write"):
        save_config(original, tmp_path / "no_such_dir" / "saved.yaml")
