# Manual testing session — Phase 5 (2026-08-10)

Write-up of a manual-testing session covering `gui/streamlit_app.py`
(Phase 5) against a real browser, reusing the dual-INDI-simulator + real
ASTAP environment from the two previous sessions
(`docs/manual_testing_session_2026-08-09.md`,
`docs/manual_testing_session_phase4_2026-08-10.md`), indiserver again on
port 7625.

Two real bugs were found and fixed, both in the same family: a sidebar
button's `disabled` state computed from `st.session_state` *before* another
button's click handler in the same script run had a chance to mutate it,
so the UI displayed stale enabled/disabled status for one render. Neither
is an `optalign` engine bug — both are Streamlit-rerun-model mistakes in
`gui/streamlit_app.py` itself, caught only by actually clicking through the
app in a browser (this is exactly why the Phase 5 plan called this out as
something automated tests can't verify).

## 1. Environment setup

Identical recipe to the Phase 4 session (FIFO `indiserver` on port 7625,
two `indi_simulator_ccd` + two `indi_simulator_telescope`, `GSCDAT`/
`GSCBIN`, `ACTIVE_DEVICES` linking, hand-set `SCOPE_INFO`, 5 arcmin Dec
offset between `Imager Mount` and `Guide Mount`). A scratch config
(`/tmp/optalign_phase5_config.yaml`) pointed at it, adding the Phase 5
`capture:`/`indi.mount_device` fields introduced this phase. `matplotlib`
was already installed from the earlier smoke test in this same session.

## 2. Bug found: "Connected."/"Not connected." both shown after clicking Connect

### 2.1 Symptom

Clicking "Connect" showed the green `st.success("Connected.")` box as
expected, but the caption right below it still read "Not connected." — a
visibly contradictory pair of messages on the very screen that just
succeeded.

### 2.2 Root cause

`_render_connection_section()` read
`connected: bool = st.session_state["connected"]` **once**, at the top of
the function, before either button was drawn. `st.button("Connect", ...)`
then ran `_handle_connect()`, which sets
`st.session_state["connected"] = True` — but the caption logic at the
bottom of the same function still used the `connected` local variable
captured *before* that mutation, so it rendered based on stale state for
this one render pass.

### 2.3 Fix

Re-read `st.session_state["connected"]` a second time, right before the
caption, after both button handlers have had a chance to run:

```python
connected = st.session_state["connected"]
if connected:
    st.caption("Connected.")
...
```

The button `disabled=` checks correctly keep using the pre-click value
(captured as `connected_before_click`), since that's the state that should
gate whether *this* click was even allowed to happen.

## 3. Bug found: "Start loop"/"Stop loop" show contradictory disabled state after a click

### 3.1 Symptom

After clicking "Stop loop" (with the guide loop running), the main panel
correctly showed `State: idle` — but "Start loop" stayed visibly greyed
out (disabled) even though the loop had genuinely stopped and an imager
solve was already cached. The only way to un-stick it was to trigger some
unrelated full rerun (e.g. clicking "Load config" again).

### 3.2 Root cause

Same family of bug as §2, but bidirectional and structurally trickier:
`_render_actions_section()` renders "Start loop" (column 1) before
"Stop loop" (column 2). Each button's `disabled=` is computed from
`machine.is_guide_loop_running()` read at the point that column renders.
Within a single script execution:
- Clicking "Start loop" *can* be reflected in "Stop loop"'s disabled state
  (column 2 renders after column 1's click handler ran) — this direction
  was already fixed pre-emptively during implementation (re-reading
  `loop_running` in column 2).
- Clicking "Stop loop" *cannot* be reflected back in "Start loop"'s
  disabled state, because column 1 was already drawn earlier in the same
  top-to-bottom script pass, before column 2's click was ever processed.

This is a fundamental one-way limitation of computing widget `disabled=`
from state that a *later* widget's handler might change — no amount of
re-reading fixes the direction where the state-mutating widget is drawn
*after* the widget whose display needs to reflect it.

### 3.3 Fix

Call `st.rerun()` immediately after both `machine.start_guide_loop()` and
`machine.stop_guide_loop(...)`. This forces an immediate fresh script
execution where both buttons' `disabled=` are computed from the true
post-click state, sidestepping the ordering problem entirely rather than
trying to out-guess it. Consolidated back to a single `loop_running` read
shared by both columns, since after the fix, whichever column's handler
fires reruns before the other one's disabled-state read would matter.

No message is lost by rerunning here since Start/Stop don't currently show
any `st.success`/`st.error` feedback of their own (unlike Connect/Re-solve
imager, which were deliberately left alone — rerunning right after those
would wipe their success/error message before the user ever saw it).

## 4. Confirmed working end to end

With both fixes applied, in order, via a real browser:

- **Load config** → `/tmp/optalign_phase5_config.yaml` loads, sidebar
  settings form pre-fills with the file's real values (exposure 3.00/2.00s,
  tolerance 5.00, refresh interval 5.00s).
- **Connect** → real INDI connection succeeds, "Connected." shown
  consistently (post-fix), settings form and Actions section unlock.
- **Apply settings without a connection** → correctly shows "Settings
  saved — will be used once connected." without attempting to touch a
  nonexistent client (tested before Connect, in an earlier smoke-test pass
  against `config/example.yaml` with no real hardware).
- **Re-solve imager** → real ASTAP solve against the real captured frame
  succeeded: `RA=149.6852 Dec=20.1258` (matches both prior sessions'
  solves of the same field almost exactly). Solve log gained one row:
  `role=imager, ok=yes, duration_s=3.13`. "Start loop" correctly unlocked
  immediately (its `has_imager_solve` check reads the property live, no
  staleness issue there).
- **Start loop** → guide loop runs continuously; `State: solving_guide_loop`
  visible; solve log accumulates one row per iteration, all
  `role=guide, ok=no, message="guide solve failed: Not enough stars."` —
  the same known guide-train star-rendering ceiling documented in both
  prior sessions, not an `optalign` bug. No crash, no stuck UI, log kept
  growing cleanly (10, 16, ... rows observed over the session).
- **Stop loop** → `State: idle`, both buttons immediately correct
  (post-fix).
- **Disconnect** → spinner shown, clean return to "Not connected." /
  "Load a config and connect to see live alignment.", no orphan
  `astap-cli` processes afterward (`pgrep -fa astap-cli`, empty).

## 5. Not verified this session: guide image + arrow rendering

Because real guide-train ASTAP solving is unreliable against this specific
simulator (§4 above, and both prior sessions' findings), `last_guide_fits_path`
never got populated during this live run — it's only cached on a
*successful* guide solve (deliberate design choice, see
`docs/manual_testing_session_phase4_2026-08-10.md`'s equivalent tradeoff
note), so the "guide image + arrow" panel stayed on its "No guide image
yet." placeholder throughout.

This wasn't chased further with a scripted-`solve_fn` workaround (as done
live for the state machine in the Phase 4 session) because the GUI has no
supported way to inject a custom `solve_fn` into the `StateMachine` it
builds — `_handle_connect()` always uses the real `astap.solve` default,
which is the correct behavior for production use. Confidence that the
image+arrow rendering itself is correct instead comes from
`tests/test_gui_helpers.py`'s `build_guide_figure` unit tests, which
directly assert the `origin="lower"` arrow-placement math against known
inputs (that's the one piece of this rendering path that pytest genuinely
can verify without a browser).

## 6. Open items for later

- Same simulator star-rendering ceiling as both prior sessions — real
  hardware won't have this limitation; no `optalign` action needed.
- If it ever becomes worth live-verifying the actual arrow rendering
  end-to-end through the browser, the cleanest path is a small dev-only
  `solve_fn` override hook on `StateMachine` construction in
  `streamlit_app.py`, gated behind an explicit opt-in (e.g. an env var),
  never exposed as a normal user-facing setting.
- The `st.expander`'s open/closed state resets on every fragment tick
  (noticed while trying to keep "Solve log" open across refreshes) — cosmetic
  only, not investigated further; would need an explicit `key` bound to
  `st.session_state` to persist across `run_every` reruns if it's ever
  annoying enough to fix.

## 7. Code changes made this session

1. **`fix(gui): re-read connection/loop state after button handlers, before
   rendering dependent widgets`** — `gui/streamlit_app.py`:
   `_render_connection_section()` re-reads `connected` after both button
   handlers before the caption; `_render_actions_section()` calls
   `st.rerun()` after `start_guide_loop()`/`stop_guide_loop()` so both
   buttons' disabled state is always correct on the very next render
   instead of one script-pass late.

Committed and pushed to `origin/main`.
