# optalign

Automatic dual optical-train alignment for StellarMate/INDI setups.

optalign continuously aligns a guide camera's field of view with a fixed
imaging camera's field of view via cross plate solving (ASTAP): it
plate-solves the imager once, plate-solves the guide camera in a loop, and
converts the imager's center into guide-frame pixel coordinates to compute a
live correction vector and alignment index — no manual solve & slew
iteration needed.

## Status

Early development (Phase 0 — repo bootstrap). See [`CLAUDE.md`](CLAUDE.md)
for the full technical brief and development-phase plan.

## Requirements

- Python 3.11+
- [ASTAP](https://www.hnsky.org/astap.htm) (CLI) with a local star index
- `pyindi-client` and a reachable INDI server (StellarMate/Ekos), for live
  acquisition — optional for development/testing

## Installation

```bash
pip install -e ".[indi]"
```

Drop the `[indi]` extra to install without `pyindi-client` (e.g. for running
the test suite on a machine with no INDI stack).

## Configuration

Copy [`config/example.yaml`](config/example.yaml) and adjust it to your
setup (ASTAP paths, INDI device names, optics, alignment tolerance).

## License

GPLv3 — see [`LICENSE`](LICENSE).
