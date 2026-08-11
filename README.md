# optalign

Automatic dual optical-train alignment for StellarMate/INDI setups.

optalign continuously aligns a guide camera's field of view with a fixed
imaging camera's field of view via cross plate solving (ASTAP): it
plate-solves the imager once, plate-solves the guide camera in a loop, and
converts the imager's center into guide-frame pixel coordinates to compute a
live correction vector and alignment index — no manual solve & slew
iteration needed.

## Status

Phases 0-8 done (solving, geometry, INDI acquisition, the alignment state
machine, the Streamlit GUI, robustness/finishing touches, CI/CD, and the
rotation-alignment diagnostics between the two trains — position-angle
delta, GUI compass, drift check mode with history, and both the light and
full guide-footprint overlays). See [`CLAUDE.md`](CLAUDE.md) for the full
technical brief and development-phase plan, and
`docs/manual_testing_session_*.md` for real hardware/simulator validation
notes from each phase.

## Requirements

- Python 3.11+
- [ASTAP](https://www.hnsky.org/astap.htm) (CLI) with a local star index
- `pyindi-client` and a reachable INDI server (StellarMate/Ekos), for live
  acquisition — optional for development/testing

## Installation

```bash
pip install -e ".[gui,indi,reproject]"
```

- `[gui]` pulls in `streamlit` (and its `pyarrow` dependency), needed to run
  the app itself.
- `[indi]` pulls in `pyindi-client`, needed for live acquisition.
- `[reproject]` pulls in `reproject`, needed only for the GUI's on-demand
  "full overlay" button (pixel-accurate guide-onto-imager reprojection);
  the live loop and everything else works without it.

All three are optional: the engine (solving/geometry/core) and its test
suite need none of them, e.g. for running the test suite on a machine with
no INDI stack, or on a platform with no prebuilt `pyarrow` wheel.

## Configuration

Copy [`config/example.yaml`](config/example.yaml) and adjust it to your
setup: ASTAP binary/index paths, INDI server + device names (imager, guide,
and an optional mount for RA/Dec solve hints), per-train capture settings
(exposure/gain/binning), optics (focal length/pixel size), and the
alignment tolerance/refresh interval.

The GUI can load any config file at runtime ("Load config" in the sidebar)
and persist edits back to it ("Save settings to file"), so a config on disk
never goes stale relative to what you're actually running with.

## Running the GUI

```bash
streamlit run src/optalign/gui/streamlit_app.py
```

Then, in the browser: load a config, connect to the INDI server, click
"re-solve imager" once to set the alignment target, and start the guide
loop. The main panel shows the current state, the correction distance
(color-coded green/orange/red against your tolerance), the guide frame with
the correction arrow overlaid, and a running solve log for diagnostics. A
"prepare/download snapshot" pair of buttons bundles the current state,
alignment result, solve log, and both FITS frames into a zip — useful for
sharing a problem report on the INDI forums.

![optalign GUI](docs/images/gui_screenshot.jpg)

*(Guide train "Not enough stars" in this screenshot is the INDI CCD
simulator's own star-rendering ceiling, not an optalign issue — see
"Known limitations" below.)*

## Known limitations

- **Refresh interval vs. solve time**: if a guide capture+solve routinely
  takes as long as (or longer than) `refresh_interval_s`, the loop runs
  solves back-to-back with no idle gap, so the GUI mostly shows "solving"
  rather than a settled ALIGNED/MISALIGNED state. Keep `refresh_interval_s`
  meaningfully larger than your actual guide exposure+solve time.
- **INDI CCD simulator star-rendering ceiling**: `indi_simulator_ccd`'s
  synthetic star field has an internal cap unrelated to exposure/gain, which
  can make real ASTAP solves against it unreliable for the guide train at
  narrow fields of view. This is simulator-specific — real sky photons don't
  have this limit — and only affects manual testing against the simulator,
  not real hardware.
- **Streamlit's rerun model**: the sidebar only re-renders on a full script
  rerun (a button click), not on the auto-refreshing main-panel fragment —
  a couple of related staleness bugs were found and fixed during manual
  testing (see `docs/manual_testing_session_phase5_2026-08-10.md`); if a
  future change adds more sidebar state that depends on another widget's
  same-pass click, re-check for the same class of issue.
- **No true smooth real-time display by design**: the Streamlit GUI is the
  documented MVP target; a PyQt/PySide frontend with `QGraphicsView` is
  `CLAUDE.md`'s long-term option if truly smooth real-time ever becomes a
  requirement (unlikely, since the display is bounded by plate-solve time
  either way).
- **Single-session assumption**: the GUI is built for one operator driving
  one telescope setup at a time; it doesn't coordinate multiple concurrent
  browser sessions against the same INDI server.

## License

GPLv3 — see [`LICENSE`](LICENSE).
