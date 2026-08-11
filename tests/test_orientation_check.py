"""Tests for the rotation-drift diagnostic ("check") mode.

Operates purely on hand-built ``OrientationResult`` values — no WCS, no
state machine, no GUI — since ``run_check`` only needs an already-computed
orientation delta (Phase 8.1's job) plus a reference/threshold.
"""

from __future__ import annotations

import json
from dataclasses import asdict

import pytest

from optalign.core.orientation_check import (
    CheckResult,
    append_check_history,
    read_check_history,
    run_check,
)
from optalign.geometry.alignment import OrientationResult


def _orientation(delta_degrees: float, flip_detected: bool = False) -> OrientationResult:
    return OrientationResult(
        imager_position_angle_degrees=180.0,
        guide_position_angle_degrees=180.0 + delta_degrees,
        delta_degrees=delta_degrees,
        flip_detected=flip_detected,
    )


def test_run_check_without_reference_measures_drift_from_zero():
    result = run_check(
        _orientation(3.0), reference_delta_degrees=None, threshold_degrees=2.0, now=lambda: 100.0
    )

    assert result.drift_degrees == pytest.approx(3.0)
    assert result.reference_delta_degrees is None
    assert result.drift_detected is True
    assert result.timestamp == pytest.approx(100.0)


def test_run_check_with_reference_measures_drift_from_reference():
    result = run_check(
        _orientation(32.0), reference_delta_degrees=30.0, threshold_degrees=5.0, now=lambda: 1.0
    )

    assert result.drift_degrees == pytest.approx(2.0)
    assert result.drift_detected is False


def test_run_check_wraps_drift_to_signed_range():
    # delta=170, reference=-170 -> naive difference is 340, must wrap to -20.
    result = run_check(
        _orientation(170.0), reference_delta_degrees=-170.0, threshold_degrees=5.0
    )

    assert result.drift_degrees == pytest.approx(-20.0)


@pytest.mark.parametrize(
    ("drift_degrees", "threshold_degrees", "expected_detected"),
    [
        (2.0, 2.0, False),  # boundary is inclusive (not detected), like AlignmentResult
        (2.01, 2.0, True),
        (-2.01, 2.0, True),
    ],
)
def test_run_check_drift_detected_boundary(drift_degrees, threshold_degrees, expected_detected):
    result = run_check(
        _orientation(drift_degrees),
        reference_delta_degrees=None,
        threshold_degrees=threshold_degrees,
    )

    assert result.drift_detected is expected_detected


def test_run_check_propagates_flip_detected():
    result = run_check(
        _orientation(0.0, flip_detected=True), reference_delta_degrees=None, threshold_degrees=2.0
    )

    assert result.flip_detected is True


def test_run_check_propagates_position_angles_and_threshold():
    orientation = _orientation(5.0)
    result = run_check(orientation, reference_delta_degrees=1.0, threshold_degrees=3.0)

    assert result.imager_position_angle_degrees == pytest.approx(
        orientation.imager_position_angle_degrees
    )
    assert result.guide_position_angle_degrees == pytest.approx(
        orientation.guide_position_angle_degrees
    )
    assert result.delta_degrees == pytest.approx(orientation.delta_degrees)
    assert result.threshold_degrees == pytest.approx(3.0)


def test_read_check_history_missing_file_returns_empty_list(tmp_path):
    assert read_check_history(tmp_path / "does_not_exist.jsonl") == []


def test_append_and_read_check_history_round_trips(tmp_path):
    path = tmp_path / "history.jsonl"
    first = run_check(
        _orientation(1.0), reference_delta_degrees=None, threshold_degrees=2.0, now=lambda: 10.0
    )
    second = run_check(
        _orientation(5.0), reference_delta_degrees=0.0, threshold_degrees=2.0, now=lambda: 20.0
    )

    append_check_history(first, path)
    append_check_history(second, path)

    history = read_check_history(path)

    assert history == [first, second]


def test_append_check_history_writes_one_json_line_per_call(tmp_path):
    path = tmp_path / "history.jsonl"
    result = run_check(_orientation(1.0), reference_delta_degrees=None, threshold_degrees=2.0)

    append_check_history(result, path)
    append_check_history(result, path)

    lines = path.read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["drift_degrees"] == pytest.approx(1.0)


def test_check_result_is_json_serializable():
    result = run_check(_orientation(1.0), reference_delta_degrees=None, threshold_degrees=2.0)

    # Must not raise: every field is a JSON-native type.
    json.dumps(asdict(result))
    assert isinstance(result, CheckResult)
