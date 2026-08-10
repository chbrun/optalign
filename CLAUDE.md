# Project: optalign

Python tool for StellarMate/INDI that automatically aligns two optical trains
(main imaging camera + guide camera) via plate solving, displaying a
correction vector and an alignment index in near real-time.

## Context / problem solved

There is currently no FOSS Linux tool that automates the alignment of two
optical trains via cross plate solving. Ekos/StellarSolver plate-solve each
train separately (GOTO, polar alignment) but nothing automatically links the
two fields of view. The method currently recommended on INDI forums is
repeated manual alignment via solve & slew on a bright star.

**Principle**: the imaging train stays fixed. We plate-solve its center once
(RA/Dec + full WCS). We plate-solve the guide train in a loop. We convert the
imager's center RA/Dec into pixel coordinates in the guide frame via
`astropy.wcs.world_to_pixel()`. The vector between this target pixel and the
guide sensor's center directly gives the correction arrow (the WCS transform
natively encodes rotation and flips between the two trains, no need to handle
position angles by hand).

## Technical stack

- **Language**: Python 3.11+
- **Solver**: ASTAP (CLI, local, fast, already present in the Ekos/StellarMate
  stack)
- **Acquisition**: `pyindi-client` (INDI)
- **Astro computation**: `astropy` (wcs, coordinates, io.fits)
- **GUI (MVP)**: Streamlit
- **GUI (long-term target, optional)**: PyQt/PySide with QGraphicsView if
  truly smooth real-time is needed
- **Config**: YAML (consistent with the user's IaC philosophy)
- **Tests**: pytest
- **CI/CD**: Forgejo Actions (dev) → mirror push + release to GitHub on `v*`
  tag
- **License**: GPLv3 (consistency with INDI, KStars/Ekos, PHD2, Siril)

## Development conventions

- Code and docstrings in English (consistency with the INDI/astropy
  ecosystem)
- Config/README comments in French are OK if the user wants
- All computation logic (solving, WCS geometry) must be written as **pure
  functions**, independently testable from the GUI and INDI hardware
- No mandatory network dependency for solving (local ASTAP, offline index)
- User config files in YAML, never hardcoded values for ASTAP paths, INDI
  device names, focal lengths, pixel sizes
- Each phase must be delivered with its tests before moving to the next
- Flat repo structure, modules clearly separated by responsibility

## Architecture: engine vs. façade layers

optalign is split into two conceptual layers:

- **Engine (platform-agnostic core)**: `solving/`, `geometry/`, `core/`
  (state machine, and any diagnostic/check services). Holds all computation
  and orchestration logic. Must never import or depend on a specific
  acquisition backend or GUI toolkit — exposed as plain functions,
  dataclasses, or small service classes that any façade can call.
- **Façade (platform-specific integration)**: `acquisition/indi_client.py`
  (the current Ekos/INDI façade) and `gui/streamlit_app.py`. Talks to real
  hardware/software (INDI server, Streamlit) and adapts engine inputs/
  outputs to that platform.

This split is what already motivates the "pure functions, independently
testable from the GUI and INDI hardware" rule above — it is made explicit
here because a **future façade for NINA** (a Windows-native imaging suite)
is plausible, and every engine feature must stay reusable by that façade
without modification.

## Target repo structure

```
optalign/
├── src/optalign/
│   ├── solving/
│   │   ├── astap.py          # ASTAP CLI wrapper
│   │   └── models.py         # dataclasses (SolveResult, WCSInfo...)
│   ├── geometry/
│   │   └── alignment.py      # correction vector computation (pure functions)
│   ├── acquisition/
│   │   └── indi_client.py    # imager + guide INDI capture
│   ├── core/
│   │   └── state_machine.py  # IDLE/SOLVING/ALIGNED loop
│   ├── config/
│   │   └── settings.py       # YAML loading
│   └── gui/
│       └── streamlit_app.py
├── tests/
│   ├── fixtures/              # reference FITS for solving tests
│   ├── test_astap.py
│   ├── test_alignment.py
│   └── test_state_machine.py
├── config/
│   └── example.yaml
├── .forgejo/workflows/
│   ├── ci.yml                 # tests on every push
│   └── release.yml            # GitHub publication on tag
├── pyproject.toml
├── README.md
└── LICENSE
```

## Development phases

Carry out the phases **in order**, each phase must be functional and tested
before moving to the next. Commit at the end of each phase.

### Phase 0 — Scoping and repo bootstrap

- Initialize `pyproject.toml` (modern packaging, dependencies: astropy,
  pyyaml, streamlit, pytest; pyindi-client as an optional dependency to allow
  testing without hardware)
- Create the folder structure above
- `LICENSE` (GPLv3), initial `README.md` with project description
- Standard Python `.gitignore` + temporary FITS
- Define in `config/example.yaml`: ASTAP binary path, ASTAP index path, INDI
  device names (imager/guide), focal lengths, pixel sizes, alignment
  tolerance threshold (arcmin or % of guide FOV), refresh interval

### Phase 1 — Plate solving module (core, no GUI or INDI)

- `solving/astap.py`: subprocess wrapper around ASTAP CLI
  - `solve(fits_path, ra_hint=None, dec_hint=None, radius_hint=None, timeout=30) -> SolveResult` function
  - parsing of the ASTAP output file (`.wcs` / `.ini`) into a structured
    object
  - failure handling: not enough stars, timeout, ASTAP missing/misconfigured
  - configurable retry/backoff on transient failure
- `solving/models.py`: `SolveResult` dataclass (success, wcs, ra, dec,
  orientation, pixel_scale, error_message)
- Unit tests with 2-3 reference FITS provided by the user (one imager field,
  one guide field) — mock the subprocess if needed for fast tests, but keep
  at least one real integration test with ASTAP installed

### Phase 2 — Geometry / alignment vector computation

- `geometry/alignment.py`, pure functions only:
  - `compute_alignment_vector(imager_wcs, guide_wcs) -> AlignmentResult`
    - converts the imager's center RA/Dec into a pixel in the guide frame
      (`astropy.wcs.utils.skycoord_to_pixel` or `wcs.world_to_pixel`)
    - computes the vector (dx_px, dy_px) between this target pixel and the
      guide sensor's center
    - converts to arcmin via the guide's pixel scale
      (`wcs.utils.proj_plane_pixel_scales`)
    - computes the total distance and an `in_tolerance: bool` flag based on
      the configured threshold
  - Explicitly log any rotation/flip detected between the two WCS (useful for
    debugging, must not break the computation — WCS handles it natively)
- `AlignmentResult` dataclass: dx_px, dy_px, dx_arcmin, dy_arcmin,
  distance_arcmin, distance_percent_fov, in_tolerance, angle_degrees (for
  arrow display)
- Unit tests with synthetic WCS (hand-built with known parameters) to
  validate the geometry independently of actual solving, plus an integration
  test with Phase 1 solve results

### Phase 3 — INDI acquisition

- `acquisition/indi_client.py` based on `pyindi-client`
  - connection to both camera devices (imager, guide) via YAML config
  - asynchronous capture function: configurable exposure, gain, binning
  - saving to temporary FITS (configurable folder, automatic cleanup)
  - reading FITS headers for focal length/pixel size when available,
    otherwise fallback to YAML config
  - connection loss handling (automatic reconnection with backoff)
- Tests with a mocked INDI server (no hardware dependency in automated
  tests); document how to test manually with a real INDI/StellarMate server

### Phase 4 — Loop and state machine

- `core/state_machine.py`
  - states: `IDLE`, `SOLVING_IMAGER`, `SOLVING_GUIDE_LOOP`, `ALIGNED`,
    `MISALIGNED`, `ERROR`
  - the imaging train only re-solves on explicit request (target change), not
    on every tick
  - the guide train re-solves in a loop with RA/Dec hint from the mount to
    speed up/improve reliability (if available via INDI)
  - adjustable refresh interval, respecting the actual solve time (don't
    restart a solve while the previous one is still running)
  - cache of the last valid imager WCS
- State machine tests with mocked solvers/acquisitions (validate state
  transitions without hardware dependency or real ASTAP)

### Phase 5 — Streamlit GUI (MVP)

- `gui/streamlit_app.py`
  - display of the guide image in the background with the alignment arrow
    overlaid (matplotlib or plotly overlay)
  - numeric index (distance in arcmin and % of FOV) with green/orange/red
    color coding based on the tolerance threshold
  - controls: start/stop the loop, exposure/gain/interval settings,
    "re-solve imager" button (target change)
  - solve log panel (success/failure, timing, errors) for diagnostics
  - clean refresh handling (Streamlit loop with `st.empty()`/`st.rerun()` at
    a controlled interval, avoid blocking the UI during a solve)

### Phase 6 — Robustness and finishing touches

- Full hardware error handling (disconnected device, ASTAP crash, corrupted
  FITS) without crashing the app
- User config persistence in YAML (devices, focal lengths, thresholds,
  paths), reloadable without restart if possible
- Solve snapshot export option (useful for sharing/debugging on INDI forums)
- Overall code review, cleanup, documentation of public functions
- Complete `README.md`: installation, prerequisites (ASTAP + index,
  pyindi-client), configuration, GUI screenshot, known limitations

### Phase 7 — CI/CD and publication

- `.forgejo/workflows/ci.yml`: lint (ruff) + pytest tests on every push
- `.forgejo/workflows/release.yml`: triggered on `v*` tag only
  - mirror push to GitHub (branch + tags)
  - GitHub release creation with auto changelog
    (`gh release create --generate-notes`)
  - `GH_TOKEN` secret (classic token, `repo` scope) stored in Forgejo secrets
- Verify that daily dev work (branches, WIP commits) stays private on Forgejo
  and that only tags trigger a clean publication

### Phase 8 — Rotation alignment between imager and guide (orientation diagnostics)

*Planned feature, documented ahead of time for a later phase — not yet
scheduled for implementation. Builds on Phase 2 (geometry), Phase 4 (state
machine) and Phase 5 (GUI); should not be started before those are in
place.*

**Context / rationale**

- Not about guiding precision — PHD2 calibrates its own axes independently
  of physical orientation, so this has no effect on guiding accuracy.
- It is a framing-reproducibility, diagnostic, and guide-star-loss
  anticipation convenience: knowing the rotational offset between the two
  trains helps predict how a guide-star loss maps onto the imager's
  framing, and helps physically re-seat the guide scope after handling.
- Priority use case: **remote-setup diagnostics** — check that no mechanical
  drift (guide scope slipping in its rings, etc.) has occurred, without
  physical access to the hardware.

**Angle delta computation** (engine layer, likely `geometry/`)

- From the two WCS already produced by plate-solving (imager + guide),
  extract each frame's position angle (PA) from its CD/PC matrix via
  `astropy.wcs.utils`.
- Compute the delta angle between the two PAs.
- Define and document a sign/rotation-direction convention (clockwise vs.
  counter-clockwise) so the reported delta is directly actionable — the
  user must be able to read "rotate guide scope N° clockwise" off the
  display without doing mental math.

**"Compass" display** (façade layer, GUI)

- A compass widget showing the angle delta continuously, in degrees.
- Driven by periodic re-solve (~2-5 s), not live video — bounded by
  plate-solve time, same constraint as the existing correction-vector loop.
- Must visually converge to zero as the user manually rotates the guide
  scope in its rings — this is the primary interactive use case.

**Visual overlay — two levels**

- a. **Light (interactive/live)**: compute the guide field's 4 corners,
  transform them into the imager's pixel frame via WCS, draw the resulting
  rectangle/parallelogram over the imager image. No resampling — cheap
  enough for the live loop.
- b. **Full (on-demand verification)**: real pixel reprojection of the guide
  image into the imager's frame via the `reproject` package, RGB composite
  (red = imager, green = guide, yellow = overlap). More expensive — reserved
  for occasional fine-grained verification, not the live loop.

**"Check" / remote diagnostic mode**

- Dedicated command/mode: solve both cameras, compute the current delta,
  compare it to a reference value recorded at the last validated alignment.
- If `delta > configurable threshold`: flag a potential drift (mechanical,
  guide-ring slippage, etc.).
- Log the angle delta on every session (timestamped) for historization and
  trend detection over time.
- Leave an integration point for a **future Home Assistant hook** —
  automatic alert if drift exceeds threshold. Not implemented now; the check
  mode's output should be structured (e.g. a dataclass/JSON-serializable
  result) so a future notifier can consume it without touching the engine.

**Architecture constraint**

- Must live in the **engine** layer (`geometry/` and/or `core/`), not in the
  Ekos/INDI façade — see "Architecture: engine vs. façade layers" above.
- Expose the delta computation and the check mode through a simple, reusable
  interface (pure function(s) and/or a small service class/dataclass), so
  any future façade (e.g. NINA) can call it unchanged.

## General acceptance criteria

- Each phase must have its tests passing before committing
- No geometric/solving computation function may depend directly on INDI or
  the GUI (testability in isolation)
- The YAML config must be the single source of truth for
  hardware/threshold parameters (no hardcoded constants in the code)
- The GUI must never block indefinitely on a failing solve (timeout + clear
  error message)

## Instructions for Claude Code

Work phase by phase, in order. At the end of each phase:
1. Run the tests (`pytest`)
2. Verify that the phase meets the acceptance criteria above
3. Make a commit with a clear message referencing the phase (e.g.
   `feat(solving): implement ASTAP wrapper (Phase 1)`)
4. Summarize what was done before moving to the next phase

If a hardware dependency blocks a test (ASTAP not installed, no INDI server
reachable), write the test with an explicit mock and clearly document how to
validate it manually with real hardware.
