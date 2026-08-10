"""INDI client wrapping the imager and guide CCD devices.

Built on ``pyindi-client``'s property-oriented callback API (``newDevice``,
``newProperty``, ``updateProperty``, ``serverConnected``/``serverDisconnected``
— the modern dispatch model, not the older per-type ``newNumber``/``newBLOB``
callbacks). All INDI/hardware interaction lives here so that
``core/state_machine.py`` and the GUI never talk to PyIndi directly.

Manual testing against a real INDI/StellarMate server
-------------------------------------------------------
Automated tests never open a real socket (see ``tests/test_indi_client.py``);
they stub the network-facing methods and drive the callbacks by hand. To
validate against real hardware:

1. Start ``indiserver`` (or StellarMate) with two CCD drivers running.
2. Build an :class:`INDIAcquisitionClient` with the real device names and
   host/port from your setup.
3. Call ``client.connect()`` then ``client.capture("imager", CaptureSettings(exposure_s=2.0))``
   and check the resulting FITS file and headers.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path

import PyIndi
from astropy.io import fits

from optalign.acquisition.models import CaptureResult, CaptureSettings, OpticsFallback

__all__ = [
    "CaptureResult",
    "CaptureSettings",
    "INDIAcquisitionClient",
    "INDIConnectionError",
    "OpticsFallback",
]

logger = logging.getLogger(__name__)

DEFAULT_BLOB_TIMEOUT_S = 60.0
DEFAULT_DEVICE_TIMEOUT_S = 10.0


class INDIConnectionError(RuntimeError):
    """Raised when the INDI server or a device can't be reached in time."""


_NO_OPTICS_FALLBACK = OpticsFallback()


class INDIAcquisitionClient(PyIndi.BaseClient):
    """Connects to the imager and guide CCDs and captures exposures.

    ``connect()`` blocks (with a timeout) until both devices are connected
    and have defined ``CCD_EXPOSURE``; ``capture()`` blocks until the
    resulting FITS BLOB is received or ``timeout`` elapses. Both raise
    :class:`INDIConnectionError` on timeout or failure.
    """

    def __init__(
        self,
        *,
        server_host: str,
        server_port: int,
        imager_device: str,
        guide_device: str,
        temp_fits_dir: str | Path,
        imager_optics_fallback: OpticsFallback = _NO_OPTICS_FALLBACK,
        guide_optics_fallback: OpticsFallback = _NO_OPTICS_FALLBACK,
        reconnect_backoff_s: float = 2.0,
        max_reconnect_attempts: int = 5,
        mount_device: str | None = None,
    ) -> None:
        super().__init__()
        self._server_host = server_host
        self._server_port = server_port
        self._device_names = {"imager": imager_device, "guide": guide_device}
        self._optics_fallback = {
            "imager": imager_optics_fallback,
            "guide": guide_optics_fallback,
        }
        self._temp_fits_dir = Path(temp_fits_dir)
        self._reconnect_backoff_s = reconnect_backoff_s
        self._max_reconnect_attempts = max_reconnect_attempts
        self._mount_device = mount_device

        self._devices: dict[str, PyIndi.BaseDevice] = {}
        self._device_ready = {role: threading.Event() for role in self._device_names}
        self._connected_event = threading.Event()
        self._blob_events: dict[str, threading.Event] = {}
        self._blob_data: dict[str, bytes] = {}

        self._mount_ready = threading.Event()
        self._mount_lock = threading.Lock()
        self._mount_radec_deg: tuple[float, float] | None = None

    # -- connection lifecycle -------------------------------------------------

    def connect(self, timeout: float = DEFAULT_DEVICE_TIMEOUT_S) -> None:
        """Connect to the INDI server and wait for both CCDs to be ready.

        If ``mount_device`` was configured, also waits (best-effort) for it
        to report ``EQUATORIAL_EOD_COORD`` — a missing or misconfigured
        mount only logs a warning, it never raises, since the RA/Dec hint it
        provides is an optimization, not a requirement.
        """
        self._temp_fits_dir.mkdir(parents=True, exist_ok=True)
        self.cleanup_temp_fits()

        self.setServer(self._server_host, self._server_port)
        if not self.connectServer():
            raise INDIConnectionError(
                f"could not reach INDI server at {self._server_host}:{self._server_port}"
            )
        if not self._connected_event.wait(timeout):
            raise INDIConnectionError("timed out waiting for the INDI server handshake")
        for role, event in self._device_ready.items():
            if not event.wait(timeout):
                raise INDIConnectionError(
                    f"timed out waiting for device '{self._device_names[role]}' ({role})"
                )
        if self._mount_device is not None and not self._mount_ready.wait(timeout):
            logger.warning(
                "mount device '%s' did not report EQUATORIAL_EOD_COORD within %ss; "
                "RA/Dec hints will be unavailable",
                self._mount_device,
                timeout,
            )

    def disconnect(self) -> None:
        self.disconnectServer()

    def is_device_ready(self, role: str) -> bool:
        return self._device_ready[role].is_set()

    def get_mount_radec_deg(self) -> tuple[float, float] | None:
        """Return the last-known mount (RA, Dec) in degrees, or ``None``.

        Non-blocking. Returns ``None`` if no ``mount_device`` was configured,
        or if it hasn't reported ``EQUATORIAL_EOD_COORD`` yet.
        """
        with self._mount_lock:
            return self._mount_radec_deg

    # -- capture ----------------------------------------------------------------

    def capture(
        self, role: str, settings: CaptureSettings, timeout: float = DEFAULT_BLOB_TIMEOUT_S
    ) -> CaptureResult:
        """Trigger an exposure on ``role`` ("imager" or "guide") and save the result."""
        device = self._devices.get(role)
        if device is None:
            raise INDIConnectionError(f"device for role '{role}' is not connected")
        device_name = self._device_names[role]

        self._configure_binning(device, settings.bin_x, settings.bin_y)
        if settings.gain is not None:
            self._configure_gain(device, settings.gain)

        blob_event = threading.Event()
        self._blob_events[role] = blob_event
        self._blob_data.pop(role, None)
        self.setBLOBMode(PyIndi.B_ALSO, device_name, "CCD1")

        exposure = device.getNumber("CCD_EXPOSURE")
        if exposure is None:
            raise INDIConnectionError(f"device '{device_name}' has no CCD_EXPOSURE property")
        exposure[0].value = settings.exposure_s
        self.sendNewProperty(exposure)

        if not blob_event.wait(timeout):
            raise INDIConnectionError(f"timed out waiting for '{role}' exposure ({timeout}s)")

        fits_bytes = self._blob_data.pop(role)
        fits_path = self._temp_fits_dir / f"{role}_{uuid.uuid4().hex}.fits"
        fits_path.write_bytes(fits_bytes)

        focal_length_mm, pixel_size_um = _read_optics_from_header(
            fits_path, self._optics_fallback[role]
        )
        return CaptureResult(
            fits_path=fits_path, focal_length_mm=focal_length_mm, pixel_size_um=pixel_size_um
        )

    def cleanup_temp_fits(self, max_age_s: float = 3600.0) -> None:
        """Delete temporary FITS older than ``max_age_s`` from the capture folder."""
        now = time.time()
        for path in self._temp_fits_dir.glob("*.fits"):
            if now - path.stat().st_mtime > max_age_s:
                path.unlink(missing_ok=True)

    # -- PyIndi.BaseClient callbacks ----------------------------------------------

    def serverConnected(self) -> None:
        """PyIndi.BaseClient callback: fires once the TCP handshake succeeds."""
        self._connected_event.set()

    def serverDisconnected(self, code: int) -> None:
        """PyIndi.BaseClient callback: fires on any server disconnect, intentional or not."""
        # Fired on pyindi-client's own event thread, so blocking here with the
        # backoff sleep doesn't stall the caller of connect()/capture().
        logger.warning("INDI server disconnected (code=%s); attempting reconnection", code)
        self._connected_event.clear()
        for event in self._device_ready.values():
            event.clear()
        self._reconnect()

    def newDevice(self, base_device: PyIndi.BaseDevice) -> None:
        """PyIndi.BaseClient callback: fires once per device the server announces."""
        device_name = base_device.getDeviceName()
        role = self._role_for_device(device_name)
        if role is not None:
            self._devices[role] = base_device
            # Only connectDevice() once the server has actually announced this
            # device — calling it eagerly from serverConnected() races against
            # indiserver streaming device definitions and fails with "Unable
            # to find driver ...".
            self.connectDevice(device_name)
        elif device_name == self._mount_device:
            self.connectDevice(device_name)

    def newProperty(self, prop) -> None:
        """PyIndi.BaseClient callback: fires once per property, with its current value."""
        device_name = prop.getDeviceName()
        role = self._role_for_device(device_name)
        if role is not None and prop.getName() == "CCD_EXPOSURE":
            self._device_ready[role].set()
        elif device_name == self._mount_device and prop.getName() == "EQUATORIAL_EOD_COORD":
            self._mount_ready.set()
            # The server sends the *current* value with this initial "def" event
            # (e.g. the mount already finished slewing before we connected) — if
            # we only captured RA/Dec from updateProperty(), a mount that never
            # moves again after connect would leave get_mount_radec_deg()
            # stuck at None forever.
            if prop.getType() == PyIndi.INDI_NUMBER:
                self._update_mount_radec(prop)

    def updateProperty(self, prop) -> None:
        """PyIndi.BaseClient callback: fires whenever a property's value changes."""
        device_name = prop.getDeviceName()
        if (
            device_name == self._mount_device
            and prop.getName() == "EQUATORIAL_EOD_COORD"
            and prop.getType() == PyIndi.INDI_NUMBER
        ):
            self._update_mount_radec(prop)
            return
        role = self._role_for_device(device_name)
        if role is None or prop.getType() != PyIndi.INDI_BLOB or prop.getName() != "CCD1":
            return
        blob_vector = prop.getBLOB()
        if len(blob_vector) == 0:
            return
        self._blob_data[role] = bytes(blob_vector[0].getblobdata())
        event = self._blob_events.get(role)
        if event is not None:
            event.set()

    def _update_mount_radec(self, prop) -> None:
        number_vector = prop.getNumber()
        if number_vector is None or len(number_vector) < 2:
            return
        ra_hours = number_vector[0].value
        dec_deg = number_vector[1].value
        with self._mount_lock:
            self._mount_radec_deg = (ra_hours * 15.0, dec_deg)

    # -- internals ---------------------------------------------------------------

    def _role_for_device(self, device_name: str) -> str | None:
        for role, name in self._device_names.items():
            if name == device_name:
                return role
        return None

    def _reconnect(self) -> None:
        for attempt in range(1, self._max_reconnect_attempts + 1):
            time.sleep(self._reconnect_backoff_s * attempt)
            logger.info("INDI reconnect attempt %d/%d", attempt, self._max_reconnect_attempts)
            if self.connectServer():
                logger.info("INDI reconnected")
                return
        logger.error("INDI reconnection failed after %d attempts", self._max_reconnect_attempts)

    def _configure_binning(self, device: PyIndi.BaseDevice, bin_x: int, bin_y: int) -> None:
        binning = device.getNumber("CCD_BINNING")
        if binning is None or len(binning) < 2:
            logger.debug("device has no CCD_BINNING property; skipping binning config")
            return
        binning[0].value = bin_x
        binning[1].value = bin_y
        self.sendNewProperty(binning)

    def _configure_gain(self, device: PyIndi.BaseDevice, gain: float) -> None:
        gain_prop = device.getNumber("CCD_GAIN")
        if gain_prop is None or len(gain_prop) < 1:
            logger.debug("device has no CCD_GAIN property; skipping gain config")
            return
        gain_prop[0].value = gain
        self.sendNewProperty(gain_prop)


def _read_optics_from_header(
    fits_path: Path, fallback: OpticsFallback
) -> tuple[float | None, float | None]:
    """Read focal length / pixel size from FITS headers, falling back to config."""
    with fits.open(fits_path) as hdul:
        header = hdul[0].header
    focal_length_mm = header.get("FOCALLEN", fallback.focal_length_mm)
    pixel_size_um = header.get("XPIXSZ", fallback.pixel_size_um)
    return focal_length_mm, pixel_size_um
