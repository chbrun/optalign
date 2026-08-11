"""Tests for the optional Home Assistant webhook notifier.

Never makes a real network call — ``urllib.request.urlopen`` is
monkeypatched, same spirit as ``test_astap.py``'s ``subprocess.run``
patching.
"""

from __future__ import annotations

import json
import urllib.error

import pytest

from optalign.core import notifiers
from optalign.core.orientation_check import CheckResult


class _FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _check_result(drift_detected: bool = True) -> CheckResult:
    return CheckResult(
        timestamp=100.0,
        imager_position_angle_degrees=180.0,
        guide_position_angle_degrees=195.0,
        delta_degrees=15.0,
        reference_delta_degrees=None,
        drift_degrees=15.0,
        threshold_degrees=2.0,
        drift_detected=drift_detected,
        flip_detected=False,
    )


def test_notifier_posts_json_payload_to_configured_url(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        return _FakeResponse()

    monkeypatch.setattr(notifiers.urllib.request, "urlopen", fake_urlopen)

    notify = notifiers.home_assistant_webhook_notifier("http://ha.local/api/webhook/abc")
    notify(_check_result())

    assert len(calls) == 1
    request = calls[0]
    assert request.full_url == "http://ha.local/api/webhook/abc"
    assert request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/json"
    payload = json.loads(request.data.decode("utf-8"))
    assert payload["delta_degrees"] == pytest.approx(15.0)
    assert payload["drift_detected"] is True


def test_notifier_uses_configured_timeout(monkeypatch):
    seen_timeouts = []

    def fake_urlopen(request, timeout):
        seen_timeouts.append(timeout)
        return _FakeResponse()

    monkeypatch.setattr(notifiers.urllib.request, "urlopen", fake_urlopen)

    notify = notifiers.home_assistant_webhook_notifier("http://ha.local/webhook", timeout_s=1.5)
    notify(_check_result())

    assert seen_timeouts == [1.5]


def test_notifier_swallows_network_errors(monkeypatch, caplog):
    def fake_urlopen(request, timeout):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(notifiers.urllib.request, "urlopen", fake_urlopen)

    notify = notifiers.home_assistant_webhook_notifier("http://unreachable.invalid/webhook")

    with caplog.at_level("WARNING"):
        notify(_check_result())  # must not raise

    assert "webhook" in caplog.text.lower()


def test_notifier_swallows_os_errors(monkeypatch, caplog):
    def fake_urlopen(request, timeout):
        raise OSError("network unreachable")

    monkeypatch.setattr(notifiers.urllib.request, "urlopen", fake_urlopen)

    notify = notifiers.home_assistant_webhook_notifier("http://unreachable.invalid/webhook")

    with caplog.at_level("WARNING"):
        notify(_check_result())  # must not raise
