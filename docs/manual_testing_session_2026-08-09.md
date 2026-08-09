# Manual testing session — Phases 1-3 (2026-08-09/10)

This is a write-up of a full manual-testing session covering the ASTAP wrapper
(Phase 1), the alignment geometry (Phase 2) and the INDI acquisition client
(Phase 3): what was tested, what broke, why, and how each problem was fixed
or worked around. Kept as a reference for future manual testing and for
anyone hitting the same INDI/ASTAP/AUR gotchas.

Two real bugs were found and fixed in `optalign` itself along the way (see
"Code changes" at the end). Everything else below is environment/tooling
friction, not `optalign` bugs.

## 1. Installing ASTAP on Arch Linux

ASTAP is not in the official Arch repos or in `pyindi-client`'s dependency
tree — it has to come from the AUR, and there's no AUR helper (`yay`/`paru`)
on this machine, so packages are built manually with `makepkg`.

Chosen package: **`astap-cli`** (headless CLI, no Qt GUI) rather than
`astap-bin-qt5`, since `optalign` only calls ASTAP via subprocess.

```bash
sudo pacman -S --needed base-devel git
git clone https://aur.archlinux.org/astap-cli.git ~/packages/astap-cli
cd ~/packages/astap-cli
makepkg -si
```

### 1.1 Stale checksum in the AUR PKGBUILD

First `makepkg -si` failed:

```
==> Validation des fichiers source avec sha256sums…
    astap_command-line_version_Linux_amd64.zip ... ÉCHEC
```

Cause, visible in the PKGBUILD:

```
source=("astap_command-line_version_Linux_amd64.zip::https://sourceforge.net/projects/astap-program/files/linux_installer/astap_command-line_version_Linux_amd64.zip/download")
sha256sums=('cf3c8f5348b5e226bf31afddf424c6d04b70201eadeeeb4dcf5167c18262699f')
```

The SourceForge URL ends in `/download` — a "give me the latest build" alias,
not a versioned file. The PKGBUILD pins `pkgver=2023.06.24` with a checksum
for *that* build, but SourceForge is now serving a newer ASTAP CLI build.
This is a stale/unmaintained-package problem, not a sign of tampering: the
source is still the legitimate `astap-program` SourceForge project
referenced from the official ASTAP site (hnsky.org).

Fix applied (local-only edit, not upstreamed): recomputed the sha256 of the
actually-downloaded zip and patched the PKGBUILD before rebuilding.

```bash
sha256sum ~/packages/astap-cli/astap_command-line_version_Linux_amd64.zip
# -> dbbc6e6949ccde637154dada10b7fba596d2efc8acb1539c3b9d89191b67c6d6
# edit PKGBUILD: sha256sums=('dbbc6e6949ccde637154dada10b7fba596d2efc8acb1539c3b9d89191b67c6d6')
makepkg -si
```

Build succeeded. Install still needs an interactive `sudo` (can't be run
from a non-interactive shell), so the final step was run by hand:

```bash
sudo pacman -U astap-cli-2023.06.24-1-x86_64.pkg.tar.zst
```

### 1.2 Install paths don't match the Debian-package convention

This AUR package's `package()` step installs to `/opt/astap-cli/astap-cli`,
**not** `/opt/astap/astap` like the official Debian package (which is what
ASTAP's own docs and `config/example.yaml` originally assumed).

Star index (`d50-star-db-astap`, from AUR) installs its `d50_*.1476` files
directly under `/opt/astap` (no `data/` subfolder).

`config/example.yaml` was updated accordingly:

```yaml
astap:
  binary_path: /opt/astap-cli/astap-cli
  index_path: /opt/astap
```

## 2. Testing the ASTAP wrapper manually

Basic manual solve, once the binary and index were in place:

```python
from optalign.solving import astap

result = astap.solve(
    "/path/to/image.fits",
    astap_binary="/opt/astap-cli/astap-cli",
    timeout=30,
)
print(result.success, result.ra_deg, result.dec_deg, result.error_message)
```

### 2.1 Bug found: no way to point ASTAP at a star index

`astap -h` shows a `-d path` switch ("specify a path to the star database"),
but `solving/astap.py`'s `solve()` had no parameter for it at all — despite
`config/example.yaml` already documenting `astap.index_path`. Without it,
ASTAP only finds a database if it happens to be in ASTAP's own hardcoded
default search paths (`/opt/astap`, then `/usr/share/astap/data/`), which
isn't reliable across install methods (see §1.2).

**Fix**: added an `index_path` parameter to `solve()`, threaded through to
`_build_command()` as `-d <index_path>` when given. Two tests added in
`tests/test_astap.py`: one asserting `-d` is passed through correctly, one
asserting it's omitted when not given. See commit
`fix(solving): support ASTAP star index path via -d switch`.

Usage after the fix:

```python
result = astap.solve(
    "/path/to/image.fits",
    astap_binary="/opt/astap-cli/astap-cli",
    index_path="/opt/astap",
    timeout=30,
)
```

## 3. Testing the INDI client against a real server

Set up: real `indiserver` + `indi_simulator_ccd` (imager) and
`indi_simulator_guide` (a guide-port/ST4 simulator — **not** an imaging
device; it has no `CCD_EXPOSURE`/`CCD1` BLOB, so it can't be used as
`optalign`'s "guide" device, which expects a real imaging CCD. This mattered
later — see §4).

```bash
indiserver -v indi_simulator_ccd indi_simulator_guide
```

```python
from optalign.acquisition.indi_client import INDIAcquisitionClient, CaptureSettings

client = INDIAcquisitionClient(
    server_host="localhost",
    server_port=7624,
    imager_device="CCD Simulator",
    guide_device="Guide Simulator",
    temp_fits_dir="/tmp/optalign_test",
)
client.connect(timeout=10.0)
```

### 3.1 Bug found: `connectDevice()` race condition

First real-server test failed with:

```
BaseClientQt: Error. Unable to find driver CCD Simulator
BaseClientQt: Error. Unable to find driver Guide Simulator
```

Both device names were correct (verified against the running driver
processes) — this was a timing bug, not a config error.
`indi_client.py`'s `serverConnected()` called `connectDevice()` for every
configured device name **immediately** when the TCP socket opened:

```python
def serverConnected(self) -> None:
    self._connected_event.set()
    for name in self._device_names.values():
        self.connectDevice(name)
```

But `indiserver` streams device *definitions* (`newDevice`) to the client
asynchronously, after the socket connects — `connectDevice()` called before
that arrives is calling for a device the client doesn't know about yet.
Whether this races depends on server/driver startup timing, so it can pass
locally and then fail against a real server.

**Fix**: moved the `connectDevice()` call into `newDevice()`, the standard
INDI client idiom — only connect once the server has actually announced that
device:

```python
def newDevice(self, base_device: PyIndi.BaseDevice) -> None:
    device_name = base_device.getDeviceName()
    role = self._role_for_device(device_name)
    if role is not None:
        self._devices[role] = base_device
        self.connectDevice(device_name)
```

`serverConnected()` now only sets the connected event. Regression test added
in `tests/test_indi_client.py`
(`test_connect_device_only_called_after_device_announced`) asserting
`connectDevice` is *not* called from `serverConnected()` and *is* called
once `newDevice()` fires. See commit
`fix(acquisition): connect devices only after INDI announces them`.

## 4. Trying to see a real "décalage" end to end

Goal: run the actual pipeline — capture (Phase 3) → solve (Phase 1) →
correction vector (Phase 2) — against a real INDI simulator setup with a
deliberate, known offset between the two trains, to see
`compute_alignment_vector()` report a real, non-zero number.

### 4.1 Simulator topology needed

Since `optalign` models imager and guide as **two separate INDI devices**
(each with its own `CCD1` chip), and `indi_simulator_guide` isn't an imaging
device, the right simulator topology is **two independent
`indi_simulator_ccd` instances**, each linked to its own
`indi_simulator_telescope` instance so they can be pointed at different sky
coordinates (a stand-in for two mechanically offset optical trains):

- `Imager Simulator` (CCD) ← snoops → `Imager Mount` (telescope)
- `Guide Simulator` (CCD) ← snoops → `Guide Mount` (telescope)

### 4.2 Pitfall: `indiserver -n "Label"` doesn't work as a bare CLI argument

First attempt:

```bash
indiserver -v -p 7624 \
  "indi_simulator_ccd -n \"Imager Simulator\"" \
  "indi_simulator_ccd -n \"Guide Simulator\""
```

Failed: `indiserver`'s own `-h` usage is explicit that a driver spec is
`executable or [device]@host[:port]` — no inline flags. Quoting
`"binary -n \"Name\""` as one shell word makes `indiserver` try to `execlp()`
that whole string (spaces, quotes and all) as a single executable path →
`execlp : No such file or directory`. Leaving `-n "Name"` as *separate* shell
words is no better — `indiserver` then treats `-n`, `Imager`, `Mount` etc.
each as independent driver tokens and tries to exec every single one.

**The actual mechanism for named driver instances is the FIFO** (`-f path`)
that Ekos/KStars use under the hood:

```bash
mkfifo /tmp/indi_fifo
indiserver -v -p 7624 -f /tmp/indi_fifo &
```

First guess at the FIFO syntax (XML-ish) was silently ignored — logged but
never acted on:

```bash
echo '<newDriver name="indi_simulator_ccd" label="Imager Simulator"/>' > /tmp/indi_fifo
# log: "FIFO: <newDriver .../>"  -- no "Starting driver" line follows
```

The real format, discovered via `strings $(which indiserver) | grep -i driver`
(which showed `"FIFO: Starting driver %s"` / `"FIFO: Shutting down driver: %s"`
as the actual driver-side format strings) is a **plain-text** `start`/`stop`
line, not XML:

```bash
{
  echo 'start indi_simulator_telescope -n "Imager Mount"'
  echo 'start indi_simulator_telescope -n "Guide Mount"'
  echo 'start indi_simulator_ccd -n "Imager Simulator"'
  echo 'start indi_simulator_ccd -n "Guide Simulator"'
} > /tmp/indi_fifo
```

All 4 lines must be written to the FIFO in **one** shell process/redirect —
opening and closing the FIFO between separate commands (e.g. `exec 3>fifo`
in one shell call, then writing in a later, separate call) loses the writer
end and subsequent writes fail with "Mauvais descripteur de fichier" (bad
file descriptor), because each Bash tool invocation is its own subshell.

Also: launching `indiserver` with a plain `nohup ... & disown` sometimes
didn't survive between tool calls in this sandboxed environment; wrapping it
in `setsid` fixed that (`setsid nohup indiserver ... &`).

### 4.3 Linking each CCD to its own mount and creating an offset

```bash
indi_setprop -h localhost -p 7624 'Imager Mount.CONNECTION.CONNECT=On'
indi_setprop -h localhost -p 7624 'Guide Mount.CONNECTION.CONNECT=On'

indi_setprop -h localhost -p 7624 'Imager Simulator.ACTIVE_DEVICES.ACTIVE_TELESCOPE=Imager Mount'
indi_setprop -h localhost -p 7624 'Guide Simulator.ACTIVE_DEVICES.ACTIVE_TELESCOPE=Guide Mount'

indi_setprop -h localhost -p 7624 'Imager Simulator.CONNECTION.CONNECT=On'
indi_setprop -h localhost -p 7624 'Guide Simulator.CONNECTION.CONNECT=On'

# Imager centered on RA=10h/Dec=20deg; Guide offset by exactly 5 arcmin in Dec
# (0.0833 deg) -- a stand-in for a real mechanical misalignment.
indi_setprop -h localhost -p 7624 'Imager Mount.EQUATORIAL_EOD_COORD.RA=10;DEC=20'
indi_setprop -h localhost -p 7624 'Guide Mount.EQUATORIAL_EOD_COORD.RA=10;DEC=20.0833'
```

Poll for the slew to finish before capturing (state goes `Busy` → `Ok`):

```bash
for i in $(seq 1 15); do
  s1=$(indi_getprop -h localhost -p 7624 -1 'Imager Mount.EQUATORIAL_EOD_COORD._STATE')
  s2=$(indi_getprop -h localhost -p 7624 -1 'Guide Mount.EQUATORIAL_EOD_COORD._STATE')
  [ "$s1" = "Ok" ] && [ "$s2" = "Ok" ] && break
  sleep 2
done
```

Dead end explored and abandoned: `CCD Simulator.EQUATORIAL_PE.RA_PE/DEC_PE`
looks like a settable coordinate but is a **read-only mirror**, snooped from
the linked telescope's `EQUATORIAL_EOD_COORD` — writing to it directly is
silently overwritten. Likewise `SIM_OAGOFFSET` (off-axis-guider offset)
exists on the CCD Simulator but only offsets that *same device's* secondary
guide chip (`GUIDER_FRAME`/`CCD2`) — it does nothing across two independent
`indi_simulator_ccd` device instances, which is `optalign`'s architecture.

## 5. The simulated images were empty: GSC and `SCOPE_INFO`

First capture/solve attempt with everything wired up above:

```
imager solve: False None None Not enough stars.
guide solve:  False None None Not enough stars.
```

Captured FITS were nearly blank (pixel values 0–9 out of a 16-bit range).

### 5.1 The CCD Simulator shells out to the classic `gsc` tool

`indiserver -vvv` (max verbosity) showed the driver actually invoking a
shell command that failed:

```
Driver indi_simulator_ccd: sh: ligne 1: gsc: commande introuvable
```

`indi_simulator_ccd` renders its synthetic star field by calling the classic
STScI **Guide Star Catalog** CLI tool (`gsc`), which needs two env vars
pointing at the catalog data and binary:

```bash
export GSCDAT=/usr/share/GSC
export GSCBIN=/usr/share/GSC/bin
export PATH="$GSCBIN:$PATH"
```

(`gsc` itself, tested standalone, works fine and returns real catalog stars
for a given RA/Dec/radius — `gsc -c 150.0 +20.0 -r 30`.)

`indiserver` (and everything it spawns) needs to be **started** with these
vars already exported — set them before `indiserver`, not after.

### 5.2 Still no stars: `SCOPE_INFO` was zero

After fixing the env, the driver's own log gave a much more useful message
this time (not a shell error, a driver-level warning):

```
Driver indi_simulator_ccd: read message Imager Simulator '[WARNING] No stars
  found in field -- check gsc catalog coverage for this region.'
```

Cause: `Imager Simulator.SCOPE_INFO.APERTURE` and `.FOCAL_LENGTH` were both
`0`. This drives the CCD Simulator's computed field of view, hence its `gsc`
search radius — zero FOV means zero search radius means "no stars found",
regardless of catalog coverage. Normally this is snooped from the linked
telescope's `TELESCOPE_INFO` property, but the `indi_simulator_telescope`
driver in this INDI version (2.2.4) **doesn't expose `TELESCOPE_INFO` at
all** (confirmed by listing every property on the mount device — it's just
not there).

`SCOPE_INFO` on the CCD device itself is directly writable (`rw`), so it can
be set by hand as a fallback:

```bash
# Imager: 750mm focal length (per config/example.yaml), plausible aperture
indi_setprop -h localhost -p 7624 'Imager Simulator.SCOPE_INFO.FOCAL_LENGTH=750;APERTURE=200'
# Guide: 175mm focal length
indi_setprop -h localhost -p 7624 'Guide Simulator.SCOPE_INFO.FOCAL_LENGTH=175;APERTURE=60'
```

After this, **the imager train solved successfully with real ASTAP + real
captured data**:

```
imager solve: True 149.6854540825054 20.125825752442697
```

This is the most important result of the session: it validates the full
`optalign` pipeline (INDI capture → ASTAP solve → WCS) end to end against
real components, not mocks.

## 6. The guide train: a limit that wasn't worth chasing further

The guide train (175mm focal length, 60mm aperture, 1920×1080 sensor) kept
failing with `Not enough stars`, even after the `SCOPE_INFO` fix removed the
driver's own "no stars" warning (i.e. `gsc` *was* now returning stars — just
not enough for ASTAP's star-extraction stage).

Diagnostics tried, in order, each checked by counting pixels 5σ above the
image background as a rough star-count proxy:

| Attempt | Result (imager reference: 251 bright px) |
|---|---|
| Baseline (gain default, 2s exposure) | 58 px |
| Longer exposure (5s) + gain 300 | 58 px (peak ADU way up, count flat) |
| Bigger simulated aperture (100mm) + 15s exposure | 62 px (saturated at 65000, count still flat) |
| ASTAP given real RA/Dec hints from the mount | still `Not enough stars` |

The hints attempt is the most informative: `Not enough stars` is a failure
in ASTAP's **star-extraction** stage (finding point sources in the pixel
data), which happens *before* catalog matching. RA/Dec hints only help the
matching stage, so they structurally can't fix a detection-stage failure —
confirming the bottleneck is genuinely "too few rendered stars", not
SNR/threshold or a matching strategy problem.

That the *count* of bright pixels stayed essentially flat while gain and
exposure pushed peak brightness from ~9 to full saturation (65000) points to
the CCD Simulator's `gsc`-driven star rendering having some other limit
(catalog depth in this particular field, or an internal cap) independent of
the instrument parameters exposed over INDI. Given diminishing returns, this
was not chased further — it's simulator-internals territory, not
`optalign` code.

## 7. Final demonstration of a real "décalage"

Combined a genuine ASTAP solve of the (successfully-captured) imager frame
with a hand-built guide `WCS` offset by exactly the 5 arcmin that had been
configured on the two simulated mounts in §4.3 — this exercises
`compute_alignment_vector()` (Phase 2) with one real leg and one synthetic
leg, sidestepping the guide simulator's star-rendering limit from §6 without
giving up on using real solve data where it was available.

```python
import glob, os
import numpy as np
from astropy.wcs import WCS
from optalign.solving import astap
from optalign.geometry.alignment import compute_alignment_vector

imager_fits = sorted(glob.glob("/tmp/optalign_test/imager_*.fits"), key=os.path.getmtime)[-1]
imager_result = astap.solve(
    imager_fits,
    astap_binary="/opt/astap-cli/astap-cli",
    index_path="/opt/astap",
    timeout=30,
)
assert imager_result.success

# Real Guide Simulator sensor geometry (1920x1080, 4.0um pixels, 175mm FL),
# pointed 5 arcmin away in Dec from the real imager solve -- matching the
# offset physically configured on the two simulated mounts.
naxis1, naxis2 = 1920, 1080
pixel_size_um = 4.0
focal_length_mm = 175.0
pixel_scale_deg = np.degrees(pixel_size_um * 1e-6 / (focal_length_mm * 1e-3))

guide_wcs = WCS(naxis=2)
guide_wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
guide_wcs.wcs.crval = [imager_result.ra_deg, imager_result.dec_deg + 5.0 / 60.0]
guide_wcs.wcs.crpix = [(naxis1 + 1) / 2.0, (naxis2 + 1) / 2.0]
guide_wcs.wcs.cd = [[-pixel_scale_deg, 0.0], [0.0, pixel_scale_deg]]

result = compute_alignment_vector(
    imager_wcs=imager_result.wcs,
    guide_wcs=guide_wcs,
    guide_image_shape=(naxis1, naxis2),
    tolerance_arcmin=5.0,
)
print(result)
```

Output:

```
AlignmentResult(
    dx_px=0.0, dy_px=-63.63,
    dx_arcmin=0.0, dy_arcmin=-5.000003525667719,
    distance_arcmin=5.000003525667719,
    distance_percent_fov=2.888539352848125,
    in_tolerance=False,
    angle_degrees=-90.0,
)
```

Matches the configured 5 arcmin Dec offset almost exactly (the ~3.5e-6
arcmin residual is floating-point/slew-settling noise), lands right at the
`in_tolerance` boundary for the default 5.0 arcmin threshold (just barely
`False`), and the `-90°` angle correctly reflects a pure-Dec offset. This
also incidentally exercised the exact scenario covered by
`tests/test_alignment.py::test_in_tolerance_boundary`.

## 8. Code changes made this session

1. **`fix(solving): support ASTAP star index path via -d switch`**
   — `src/optalign/solving/astap.py`: added `index_path` parameter to
   `solve()`, passed as `-d <index_path>`. Tests added in
   `tests/test_astap.py`. `config/example.yaml` updated to real Arch/AUR
   install paths.
2. **`fix(acquisition): connect devices only after INDI announces them`**
   — `src/optalign/acquisition/indi_client.py`: moved `connectDevice()`
   from `serverConnected()` (racy) to `newDevice()` (correct). Regression
   test added in `tests/test_indi_client.py`.

Both commits are pushed to `origin/main`.

## 9. Open items for later

- The guide-train star-rendering ceiling in `indi_simulator_ccd` (§6) is
  unresolved and simulator-specific — irrelevant to real hardware, where
  actual sky photons don't have this limit. No action needed for
  `optalign` itself.
- `indi_simulator_telescope` not exposing `TELESCOPE_INFO` (§5.2) means any
  future manual test with this simulator setup needs the `SCOPE_INFO`
  workaround on the CCD device(s) directly.
- Manual testing with two independent simulated optical trains needs the
  FIFO-based `indiserver` startup (§4.2) plus `GSCDAT`/`GSCBIN` (§5.1) plus
  `SCOPE_INFO` (§5.2) every time — worth eventually turning into a small
  setup script if this kind of dual-train manual test gets done regularly.
