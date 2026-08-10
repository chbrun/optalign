# Manual testing session — Phase 4 (2026-08-10)

Write-up of a manual-testing session covering `core/state_machine.py`
(Phase 4) against real ASTAP + a real INDI simulator setup, reusing the
dual-optical-train environment from
`docs/manual_testing_session_2026-08-09.md` (imager/guide CCD simulators
each linked to their own telescope simulator, offset by a known 5 arcmin in
Dec). indiserver ran on port **7625** this session (not the default 7624),
to avoid clashing with any other local INDI session.

One real bug was found and fixed in `optalign` itself along the way (see
"Code changes" at the end). Two items — a live device-disconnect trigger
and a state-visibility observation — turned out to be environment/config
artifacts rather than `optalign` bugs; both are recorded under "Open items".

## 1. Environment setup

Same recipe as the previous session: FIFO-launched `indiserver`, two
`indi_simulator_ccd` + two `indi_simulator_telescope` instances,
`GSCDAT`/`GSCBIN` exported before `indiserver`, `ACTIVE_DEVICES.ACTIVE_TELESCOPE`
linking, hand-set `SCOPE_INFO` (the simulator telescope doesn't expose
`TELESCOPE_INFO`), and a known 5 arcmin Dec offset between `Imager Mount`
and `Guide Mount`:

```bash
mkfifo /tmp/indi_fifo_phase4
export GSCDAT=/usr/share/GSC GSCBIN=/usr/share/GSC/bin PATH="$GSCBIN:$PATH"
setsid nohup indiserver -v -p 7625 -f /tmp/indi_fifo_phase4 &

{
  echo 'start indi_simulator_telescope -n "Imager Mount"'
  echo 'start indi_simulator_telescope -n "Guide Mount"'
  echo 'start indi_simulator_ccd -n "Imager Simulator"'
  echo 'start indi_simulator_ccd -n "Guide Simulator"'
} > /tmp/indi_fifo_phase4

indi_setprop -h localhost -p 7625 'Imager Mount.CONNECTION.CONNECT=On'
indi_setprop -h localhost -p 7625 'Guide Mount.CONNECTION.CONNECT=On'
indi_setprop -h localhost -p 7625 'Imager Simulator.ACTIVE_DEVICES.ACTIVE_TELESCOPE=Imager Mount'
indi_setprop -h localhost -p 7625 'Guide Simulator.ACTIVE_DEVICES.ACTIVE_TELESCOPE=Guide Mount'
indi_setprop -h localhost -p 7625 'Imager Simulator.CONNECTION.CONNECT=On'
indi_setprop -h localhost -p 7625 'Guide Simulator.CONNECTION.CONNECT=On'
indi_setprop -h localhost -p 7625 'Imager Simulator.SCOPE_INFO.FOCAL_LENGTH=750;APERTURE=200'
indi_setprop -h localhost -p 7625 'Guide Simulator.SCOPE_INFO.FOCAL_LENGTH=175;APERTURE=60'

indi_setprop -h localhost -p 7625 'Imager Mount.EQUATORIAL_EOD_COORD.RA=10;DEC=20'
indi_setprop -h localhost -p 7625 'Guide Mount.EQUATORIAL_EOD_COORD.RA=10;DEC=20.0833'
```

## 2. Bug found: mount RA/Dec hint never captured on a mount that already finished slewing

Goal: validate the new `INDIAcquisitionClient(mount_device=...)` /
`get_mount_radec_deg()` plumbing (added this session to feed the guide
loop's RA/Dec solve hint) in isolation, before wiring the full state
machine.

```python
client = INDIAcquisitionClient(
    server_host="localhost", server_port=7625,
    imager_device="Imager Simulator", guide_device="Guide Simulator",
    temp_fits_dir="/tmp/optalign_phase4_test",
    mount_device="Guide Mount",
)
client.connect(timeout=15.0)
print(client.get_mount_radec_deg())
```

First run, with the mount having already finished slewing to its target
*before* the client connected (exactly the case in this test setup, and the
common case in real usage — Ekos slews the mount once, then `optalign`
connects): `get_mount_radec_deg()` returned `None` forever, even though the
mount had a perfectly valid `EQUATORIAL_EOD_COORD`.

### 2.1 Root cause

`newProperty()` only called `self._mount_ready.set()` for
`EQUATORIAL_EOD_COORD` — it never read the property's *value*.
RA/Dec extraction only happened in `updateProperty()`.

But the INDI protocol delivers a property's **current value** with the
*initial* `def*Vector` message a client receives on connecting (handled by
`newProperty()` in this client's callback model), and only sends further
`set*Vector` messages (`updateProperty()`) on subsequent *changes*. A mount
that isn't moving after the client connects never fires another
`updateProperty()` for `EQUATORIAL_EOD_COORD` — so the value that arrived
with the initial `newProperty()` was silently dropped.

### 2.2 Fix

`newProperty()` now also calls the same `_update_mount_radec()` helper
`updateProperty()` uses, for that specific property:

```python
elif device_name == self._mount_device and prop.getName() == "EQUATORIAL_EOD_COORD":
    self._mount_ready.set()
    if prop.getType() == PyIndi.INDI_NUMBER:
        self._update_mount_radec(prop)
```

Re-running the same script afterward:

```
mount radec deg: (150.0511512570083, 20.0833)
```

Matches RA=10h → 150° and Dec=20.0833° set on `Guide Mount` (the small RA
residual is the simulator's own tracking drift, same as the arcsecond-level
noise seen in the previous session's slew-settling numbers).

## 3. Wiring the real state machine

```python
config = StateMachineConfig(
    imager_capture=CaptureSettings(exposure_s=3.0),
    guide_capture=CaptureSettings(exposure_s=5.0),
    astap_binary="/opt/astap-cli/astap-cli",
    astap_index_path="/opt/astap",
    tolerance_arcmin=5.0,
    refresh_interval_s=5.0,
    guide_solve_radius_hint_deg=2.0,
)
machine = StateMachine(acquisition=client, config=config)  # real astap.solve
```

`request_imager_solve()` solved successfully against the real captured
frame: `ra=149.685 dec=20.126` (matches the previous session's imager solve
of the same field almost exactly), confirming the whole
capture→solve→cache path works end to end with real components.

## 4. Imager-only-resolves-on-request — confirmed

One `request_imager_solve()` call, then `start_guide_loop()` left running
for ~25s: exactly **1** `imager_*.fits` was ever written (checked right
before triggering a second, explicit imager re-solve later in the session),
while `guide_*.fits` accumulated one per loop iteration. `state` never
flipped back to `SOLVING_IMAGER` on its own during the loop.

## 5. Refresh interval / solve-time behavior — confirmed

`guide_*.fits` mtimes across 4 consecutive iterations (`refresh_interval_s=5.0`,
guide exposure 5.0s): gaps of **5.2s, 5.2s, 5.2s** — consistently at or just
above the configured interval, never shorter, never drifting. No
overlapping captures.

## 6. Non-overlap between an explicit imager re-solve and the running guide loop — corroborated

Calling `request_imager_solve()` while the guide loop was actively running:
the call took **4.1s** to return (roughly matching an in-flight guide
capture+solve duration) before proceeding, consistent with it blocking on
the shared `_solve_lock` rather than running concurrently. This is
consistent with, and adds a live data point on top of, the automated
`test_imager_solve_and_guide_loop_never_run_concurrently` test, which
proves the mutual exclusion directly via instrumented start/end markers.

## 7. ALIGNED/MISALIGNED transitions — confirmed via scripted guide solve

As anticipated (the guide-train simulator's known star-rendering ceiling —
see the previous session's §6 — makes real guide-train ASTAP solves
unreliable here), this used the same workaround as that session's §7: a
`solve_fn` that solves the imager for real but returns a hand-built guide
`WCS` offset by a controlled amount from the real imager result.

```
imager solve: success=True ra=149.685... dec=20.126...
=== offset=2.0 arcmin (within 5.0 tolerance) -> expect ALIGNED ===
last_alignment: distance_arcmin=2.0000002256429, in_tolerance=True
=== offset switched to 12.0 arcmin (beyond tolerance) -> expect MISALIGNED ===
last_alignment: distance_arcmin=12.000048739025706, in_tolerance=False
```

Both transitions matched the configured offsets essentially exactly,
confirming `compute_alignment_vector` + the state machine's
`ALIGNED`/`MISALIGNED` assignment work correctly end to end with one real
solve leg and one scripted leg — see also "Open items" below for a related
observation about the transient `state` field's visibility window.

## 8. ERROR handling under repeated guide solve failures — confirmed; live device-disconnect trigger did not work as planned

Across the ~90s main run, the guide train (with real ASTAP, real captures)
failed on essentially every iteration with `Not enough stars` — the same
simulator star-rendering ceiling documented previously. This gave extensive,
if unplanned, coverage of the `ERROR`-path requirement: dozens of
consecutive failed iterations, `last_error_message` updating each time,
`state` reflecting the failure, and — critically — **the loop never died,
never raised past its own boundary, and stopped cleanly afterward**
(`stop_guide_loop()` returned in 0.44s, `state == IDLE`, no orphan `astap`
processes). This matches "ERROR is not sticky, the loop survives" as
designed; §7 above additionally demonstrates the self-heal side (state
correctly reflects success again the moment a solve succeeds).

The originally planned trigger for this check —
`indi_setprop 'Guide Simulator.CONNECTION.CONNECT=Off'` mid-loop, then
reconnecting — **did not actually disconnect the device**: `CONNECTION.CONNECT`
read back `On` immediately after the command, and stayed `On` when tested
in complete isolation (no `optalign` code involved at all). This is an
environment/simulator behavior, not an `optalign` bug — see "Open items".

## 9. Clean shutdown — confirmed

`stop_guide_loop(join_timeout=10.0)` returned in 0.44s with
`is_guide_loop_running() is False` and `state == State.IDLE`. No orphan
`astap-cli` processes after any run in this session
(`pgrep -fa astap-cli`, excluding the grep command itself, came back empty
every time it was checked).

## 10. Open items for later

- **`indi_simulator_ccd`'s `CONNECTION.CONNECT` property could not be
  toggled externally via `indi_setprop` in this environment** (tested in
  total isolation, unrelated to any `optalign` code — the property read
  back `On` immediately regardless). This meant the state machine's
  reconnect-driven self-heal path (Phase 3's `INDIAcquisitionClient`
  reconnect-with-backoff, feeding into Phase 4's non-sticky `ERROR`) could
  not be exercised via a *live device drop* this session, even though the
  broader "loop survives repeated failures and self-heals on success"
  behavior was thoroughly exercised via the (unrelated) guide star-count
  failures in §8. Worth revisiting with a different disconnection method
  (e.g. killing the driver process directly via the FIFO's `stop` command,
  or blocking the TCP port with a firewall rule) if this specific path
  needs a live confirmation later.
- **The transient `SOLVING_GUIDE_LOOP` state can dominate visibility of
  `ALIGNED`/`MISALIGNED` when capture+solve time is close to or exceeds
  `refresh_interval_s`.** Observed while polling `state` at 200ms
  resolution over 12s with `guide_capture.exposure_s=1.0` and
  `refresh_interval_s=1.0`: `state` was `SOLVING_GUIDE_LOOP` on every single
  sample, never `ALIGNED`, even though `last_alignment.in_tolerance` was
  correctly `True` throughout. Root cause: when a guide exposure alone
  consumes the whole `refresh_interval_s` budget, `_guide_loop_worker`'s
  `remaining = max(0.0, refresh_interval_s - elapsed)` is `0.0` every
  iteration, so the next iteration's `SOLVING_GUIDE_LOOP` overwrites the
  settled state almost immediately — there is no idle gap for
  `ALIGNED`/`MISALIGNED` to be visible in. This is the state machine
  behaving exactly as designed (no negative sleep, no artificial idle delay,
  solves run back-to-back when they're slow relative to the interval), not
  a defect — but it's a real UX consideration for Phase 5: **pick
  `refresh_interval_s` meaningfully larger than expected guide capture+solve
  time** if the GUI should visibly show a settled `ALIGNED`/`MISALIGNED`
  state rather than mostly showing "solving". Worth a note in the Phase 5
  GUI work and/or `config/example.yaml`'s `refresh_interval_s` comment.

## 11. Code changes made this session

1. **`refactor(acquisition): split PyIndi-free dataclasses into models.py,
   add mount RA/Dec hint`** — `acquisition/models.py` (new),
   `acquisition/indi_client.py`: `CaptureSettings`/`CaptureResult` moved out
   so the engine layer can depend on them without the `indi` extra; added
   `mount_device` kwarg + `get_mount_radec_deg()`.
2. **`feat(core): implement alignment state machine (Phase 4)`** —
   `core/models.py`, `core/state_machine.py`, `tests/test_state_machine.py`
   (20 automated tests, no hardware dependency).
3. **`fix(acquisition): capture mount RA/Dec from the initial property event`**
   (found during §2, committed separately since it was found *after* commit
   2 above was already pushed): `newProperty()` now captures the mount's
   RA/Dec from the initial `def` event, not just from later
   `updateProperty()` events — otherwise a mount that finishes slewing
   before the client connects never provides a hint.

All commits pushed to `origin/main`.
