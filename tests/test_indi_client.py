"""Tests for the INDI acquisition client.

These never open a real socket: the real ``INDIAcquisitionClient`` (a
``PyIndi.BaseClient`` subclass) is instantiated normally, but its
network-facing methods (``connectServer``, ``connectDevice``,
``sendNewProperty``, ``setBLOBMode``, ``disconnectServer``) are stubbed out.
Callbacks (``newDevice``, ``newProperty``, ``updateProperty``,
``serverConnected``/``serverDisconnected``) are then invoked by hand with
lightweight fake device/property objects, simulating what a real INDI
server would trigger. This exercises the client's real threading and
capture logic without any hardware dependency.

To validate against a real INDI/StellarMate server, see the module
docstring in ``optalign/acquisition/indi_client.py``.
"""

from __future__ import annotations

import io
import threading
import time

import pytest
from astropy.io import fits

PyIndi = pytest.importorskip("PyIndi", reason="pyindi-client (optional 'indi' extra) not installed")

from optalign.acquisition import indi_client
from optalign.acquisition.indi_client import (
    CaptureSettings,
    INDIAcquisitionClient,
    INDIConnectionError,
    OpticsFallback,
)

IMAGER_NAME = "Imager CCD"
GUIDE_NAME = "Guide CCD"


class FakeDevice:
    def __init__(self, name: str, numbers: dict[str, FakeNumberVector] | None = None):
        self._name = name
        self._numbers = numbers or {}

    def getDeviceName(self) -> str:
        return self._name

    def getNumber(self, name: str):
        return self._numbers.get(name)


class FakeNumber:
    def __init__(self, value: float):
        self.value = value


class FakeNumberVector(list):
    def __init__(self, values, name: str = "NUMBERS"):
        super().__init__(FakeNumber(v) for v in values)
        self._name = name

    def getName(self) -> str:
        return self._name


class FakeBlob:
    def __init__(self, data: bytes):
        self._data = data

    def getblobdata(self) -> bytes:
        return self._data


class FakeProperty:
    def __init__(self, device_name: str, name: str, prop_type=None, blob=None, number=None):
        self._device_name = device_name
        self._name = name
        self._type = prop_type
        self._blob = blob
        self._number = number

    def getDeviceName(self) -> str:
        return self._device_name

    def getName(self) -> str:
        return self._name

    def getType(self):
        return self._type

    def getBLOB(self):
        return self._blob

    def getNumber(self):
        return self._number


def _fits_bytes(focal_length_mm: float | None = None, pixel_size_um: float | None = None) -> bytes:
    header = fits.Header()
    if focal_length_mm is not None:
        header["FOCALLEN"] = focal_length_mm
    if pixel_size_um is not None:
        header["XPIXSZ"] = pixel_size_um
    hdu = fits.PrimaryHDU(data=None, header=header)
    buf = io.BytesIO()
    hdu.writeto(buf)
    return buf.getvalue()


@pytest.fixture
def client(tmp_path):
    return INDIAcquisitionClient(
        server_host="localhost",
        server_port=7624,
        imager_device=IMAGER_NAME,
        guide_device=GUIDE_NAME,
        temp_fits_dir=tmp_path,
        imager_optics_fallback=OpticsFallback(focal_length_mm=750.0, pixel_size_um=3.76),
        guide_optics_fallback=OpticsFallback(focal_length_mm=175.0, pixel_size_um=2.9),
        reconnect_backoff_s=0.0,
        max_reconnect_attempts=3,
    )


def _mark_ready(client: INDIAcquisitionClient, role: str, name: str) -> None:
    client.newDevice(FakeDevice(name))
    client.newProperty(FakeProperty(name, "CCD_EXPOSURE"))


def test_connect_success(client, monkeypatch):
    monkeypatch.setattr(client, "connectServer", lambda: True)
    monkeypatch.setattr(client, "connectDevice", lambda _name: None)

    def fire_server_events():
        time.sleep(0.05)
        client.serverConnected()
        _mark_ready(client, "imager", IMAGER_NAME)
        _mark_ready(client, "guide", GUIDE_NAME)

    threading.Thread(target=fire_server_events, daemon=True).start()
    client.connect(timeout=2.0)

    assert client.is_device_ready("imager")
    assert client.is_device_ready("guide")


def test_connect_device_only_called_after_device_announced(client, monkeypatch):
    # Regression test: connectDevice() must not be called eagerly from
    # serverConnected(), since indiserver announces devices (newDevice)
    # asynchronously after the socket connects — calling it too early races
    # against that and fails with "Unable to find driver ...".
    monkeypatch.setattr(client, "connectServer", lambda: True)
    calls = []
    monkeypatch.setattr(client, "connectDevice", lambda name: calls.append(name))

    client.serverConnected()
    assert calls == []

    client.newDevice(FakeDevice(IMAGER_NAME))
    assert calls == [IMAGER_NAME]


def test_mount_radec_captured_from_initial_property_event(tmp_path):
    # Regression test: a mount that finished slewing *before* the client
    # connects delivers its current RA/Dec with the initial "def" event
    # (newProperty()), not a later updateProperty() — capturing the value
    # only in updateProperty() left get_mount_radec_deg() stuck at None for
    # a mount that never moves again after connect.
    client = INDIAcquisitionClient(
        server_host="localhost",
        server_port=7624,
        imager_device=IMAGER_NAME,
        guide_device=GUIDE_NAME,
        temp_fits_dir=tmp_path,
        mount_device="Mount",
    )
    assert client.get_mount_radec_deg() is None

    coord = FakeNumberVector([10.0, 20.0], name="EQUATORIAL_EOD_COORD")
    prop = FakeProperty("Mount", "EQUATORIAL_EOD_COORD", PyIndi.INDI_NUMBER, number=coord)

    client.newProperty(prop)

    assert client.get_mount_radec_deg() == pytest.approx((150.0, 20.0))


def test_connect_server_unreachable_raises_immediately(client, monkeypatch):
    monkeypatch.setattr(client, "connectServer", lambda: False)

    with pytest.raises(INDIConnectionError, match="could not reach"):
        client.connect(timeout=1.0)


def test_connect_device_timeout_raises(client, monkeypatch):
    monkeypatch.setattr(client, "connectServer", lambda: True)
    monkeypatch.setattr(client, "connectDevice", lambda _name: None)

    def fire_server_connected_only():
        time.sleep(0.02)
        client.serverConnected()
        # Only the imager becomes ready; the guide never does.
        _mark_ready(client, "imager", IMAGER_NAME)

    threading.Thread(target=fire_server_connected_only, daemon=True).start()

    with pytest.raises(INDIConnectionError, match="Guide CCD"):
        client.connect(timeout=0.3)


def test_capture_writes_fits_and_reads_header(client, monkeypatch):
    client._devices["imager"] = FakeDevice(
        IMAGER_NAME, numbers={"CCD_EXPOSURE": FakeNumberVector([0.0], name="CCD_EXPOSURE")}
    )
    fits_bytes = _fits_bytes(focal_length_mm=750.0, pixel_size_um=3.76)

    monkeypatch.setattr(client, "setBLOBMode", lambda *args, **kwargs: None)

    def fake_send_new_property(prop):
        if prop.getName() != "CCD_EXPOSURE":
            return

        def deliver():
            time.sleep(0.02)
            client.updateProperty(
                FakeProperty(
                    IMAGER_NAME, "CCD1", PyIndi.INDI_BLOB, blob=[FakeBlob(fits_bytes)]
                )
            )

        threading.Thread(target=deliver, daemon=True).start()

    monkeypatch.setattr(client, "sendNewProperty", fake_send_new_property)

    result = client.capture("imager", CaptureSettings(exposure_s=2.0), timeout=1.0)

    assert result.fits_path.exists()
    assert result.fits_path.read_bytes() == fits_bytes
    assert result.focal_length_mm == pytest.approx(750.0)
    assert result.pixel_size_um == pytest.approx(3.76)


def test_capture_falls_back_to_config_when_header_missing(client, monkeypatch):
    client._devices["guide"] = FakeDevice(
        GUIDE_NAME, numbers={"CCD_EXPOSURE": FakeNumberVector([0.0], name="CCD_EXPOSURE")}
    )
    fits_bytes = _fits_bytes()  # no FOCALLEN/XPIXSZ

    monkeypatch.setattr(client, "setBLOBMode", lambda *args, **kwargs: None)

    def fake_send_new_property(prop):
        def deliver():
            client.updateProperty(
                FakeProperty(GUIDE_NAME, "CCD1", PyIndi.INDI_BLOB, blob=[FakeBlob(fits_bytes)])
            )

        threading.Thread(target=deliver, daemon=True).start()

    monkeypatch.setattr(client, "sendNewProperty", fake_send_new_property)

    result = client.capture("guide", CaptureSettings(exposure_s=1.0), timeout=1.0)

    assert result.focal_length_mm == pytest.approx(175.0)
    assert result.pixel_size_um == pytest.approx(2.9)


def test_capture_missing_device_raises(client):
    with pytest.raises(INDIConnectionError, match="not connected"):
        client.capture("imager", CaptureSettings(exposure_s=1.0))


def test_capture_timeout_raises(client, monkeypatch):
    client._devices["imager"] = FakeDevice(
        IMAGER_NAME, numbers={"CCD_EXPOSURE": FakeNumberVector([0.0], name="CCD_EXPOSURE")}
    )
    monkeypatch.setattr(client, "setBLOBMode", lambda *args, **kwargs: None)
    monkeypatch.setattr(client, "sendNewProperty", lambda prop: None)  # never delivers a BLOB

    with pytest.raises(INDIConnectionError, match="timed out"):
        client.capture("imager", CaptureSettings(exposure_s=1.0), timeout=0.1)


def test_capture_skips_missing_gain_property(client, monkeypatch):
    # CCD_GAIN isn't in the fake device's numbers -> must not crash.
    client._devices["imager"] = FakeDevice(
        IMAGER_NAME, numbers={"CCD_EXPOSURE": FakeNumberVector([0.0], name="CCD_EXPOSURE")}
    )
    fits_bytes = _fits_bytes(focal_length_mm=750.0, pixel_size_um=3.76)
    monkeypatch.setattr(client, "setBLOBMode", lambda *args, **kwargs: None)

    def fake_send_new_property(prop):
        if prop.getName() != "CCD_EXPOSURE":
            return

        def deliver():
            client.updateProperty(
                FakeProperty(
                    IMAGER_NAME, "CCD1", PyIndi.INDI_BLOB, blob=[FakeBlob(fits_bytes)]
                )
            )

        threading.Thread(target=deliver, daemon=True).start()

    monkeypatch.setattr(client, "sendNewProperty", fake_send_new_property)

    result = client.capture("imager", CaptureSettings(exposure_s=1.0, gain=100.0), timeout=1.0)
    assert result.fits_path.exists()


def test_reconnect_retries_then_succeeds(client, monkeypatch):
    attempts = []

    def flaky_connect_server():
        attempts.append(1)
        return len(attempts) >= 3  # succeeds on the 3rd attempt

    monkeypatch.setattr(client, "connectServer", flaky_connect_server)
    monkeypatch.setattr(indi_client.time, "sleep", lambda _seconds: None)

    client._connected_event.set()
    client._device_ready["imager"].set()

    client.serverDisconnected(1)

    assert len(attempts) == 3
    assert not client._connected_event.is_set()  # cleared, not re-set by connectServer stub
    assert not client._device_ready["imager"].is_set()


def test_reconnect_gives_up_after_max_attempts(client, monkeypatch, caplog):
    monkeypatch.setattr(client, "connectServer", lambda: False)
    monkeypatch.setattr(indi_client.time, "sleep", lambda _seconds: None)

    with caplog.at_level("ERROR", logger="optalign.acquisition.indi_client"):
        client.serverDisconnected(1)

    assert "reconnection failed" in caplog.text


def test_cleanup_temp_fits_removes_only_old_files(client, tmp_path):
    old_file = tmp_path / "old.fits"
    new_file = tmp_path / "new.fits"
    old_file.write_bytes(b"old")
    new_file.write_bytes(b"new")

    now = time.time()
    import os

    os.utime(old_file, (now - 7200, now - 7200))
    os.utime(new_file, (now, now))

    client.cleanup_temp_fits(max_age_s=3600.0)

    assert not old_file.exists()
    assert new_file.exists()


def test_read_optics_from_header_uses_fallback_when_missing(tmp_path):
    fits_path = tmp_path / "sample.fits"
    fits_path.write_bytes(_fits_bytes())

    focal_length_mm, pixel_size_um = indi_client._read_optics_from_header(
        fits_path, OpticsFallback(focal_length_mm=500.0, pixel_size_um=4.0)
    )

    assert focal_length_mm == pytest.approx(500.0)
    assert pixel_size_um == pytest.approx(4.0)


def test_read_optics_from_header_prefers_header_values(tmp_path):
    fits_path = tmp_path / "sample.fits"
    fits_path.write_bytes(_fits_bytes(focal_length_mm=900.0, pixel_size_um=2.4))

    focal_length_mm, pixel_size_um = indi_client._read_optics_from_header(
        fits_path, OpticsFallback(focal_length_mm=500.0, pixel_size_um=4.0)
    )

    assert focal_length_mm == pytest.approx(900.0)
    assert pixel_size_um == pytest.approx(2.4)
