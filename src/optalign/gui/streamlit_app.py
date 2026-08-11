"""Streamlit GUI (MVP): live imager/guide alignment display and controls.

Façade layer: wires the engine (``core.state_machine.StateMachine``) to a
real ``INDIAcquisitionClient`` and to Streamlit widgets. No alignment/solve
logic lives here — this module only reads already-computed state and drives
user actions through the engine's existing public API.
"""

from __future__ import annotations

import dataclasses
import io
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import streamlit as st
from astropy.io import fits

from optalign.acquisition.indi_client import INDIAcquisitionClient, INDIConnectionError
from optalign.acquisition.models import CaptureSettings
from optalign.config.settings import (
    AlignmentConfig,
    AppConfig,
    CaptureConfig,
    ConfigError,
    load_config,
    save_config,
)
from optalign.core.models import SolveLogEntry, State, StateMachineConfig
from optalign.core.notifiers import home_assistant_webhook_notifier
from optalign.core.orientation_check import read_check_history
from optalign.core.state_machine import StateMachine
from optalign.geometry import overlay
from optalign.geometry.alignment import AlignmentResult
from optalign.gui import rendering
from optalign.gui.snapshot import build_snapshot_zip

DEFAULT_CONFIG_PATH = "config/example.yaml"
DEFAULT_CONNECT_TIMEOUT_S = 15.0
DEFAULT_REFRESH_INTERVAL_S = 5.0


def main() -> None:
    """Streamlit entry point — builds the sidebar and the auto-refreshing alignment panel."""
    st.set_page_config(page_title="optalign", layout="wide")
    st.title("optalign — imager/guide alignment")

    st.session_state.setdefault("config_path", DEFAULT_CONFIG_PATH)
    st.session_state.setdefault("app_config", None)
    st.session_state.setdefault("acquisition_client", None)
    st.session_state.setdefault("connected", False)
    st.session_state.setdefault("state_machine", None)
    st.session_state.setdefault("state_machine_config", None)
    st.session_state.setdefault("snapshot_bytes", None)
    st.session_state.setdefault("full_overlay_png", None)

    _render_sidebar()

    machine_config: StateMachineConfig | None = st.session_state.get("state_machine_config")
    interval = machine_config.refresh_interval_s if machine_config else DEFAULT_REFRESH_INTERVAL_S

    @st.fragment(run_every=interval)
    def _alignment_panel() -> None:
        _render_alignment_panel()

    _alignment_panel()


# -- sidebar -------------------------------------------------------------------


def _render_sidebar() -> None:
    with st.sidebar:
        _render_config_section()
        st.divider()
        _render_connection_section()
        st.divider()
        # Actions (the buttons used while actively adjusting alignment) come
        # right after Connection, above the long settings form — so they're
        # reachable without scrolling past capture/exposure knobs that are
        # set once and rarely touched again during a live session.
        _render_actions_section()
        st.divider()
        with st.expander("Capture & alignment settings"):
            _render_settings_form()


def _render_config_section() -> None:
    st.subheader("Configuration")
    st.text_input("Config file", key="config_path")
    if st.button("Load config"):
        try:
            st.session_state["app_config"] = load_config(st.session_state["config_path"])
        except ConfigError as exc:
            st.error(f"Failed to load config: {exc}")
        else:
            st.success("Config loaded.")


def _render_connection_section() -> None:
    st.subheader("Connection")
    app_config: AppConfig | None = st.session_state.get("app_config")
    connected_before_click: bool = st.session_state["connected"]

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Connect", disabled=app_config is None or connected_before_click):
            _handle_connect(app_config)
    with col2:
        if st.button("Disconnect", disabled=not connected_before_click):
            _handle_disconnect()

    # Re-read after the button handlers above, which may have just mutated
    # it — using the value captured before the click would show stale
    # ("Not connected.") status on the very rerun where it actually changed.
    connected = st.session_state["connected"]
    if connected:
        st.caption("Connected.")
    elif app_config is None:
        st.caption("Load a config first.")
    else:
        st.caption("Not connected.")


def _handle_connect(app_config: AppConfig) -> None:
    with st.spinner("Connecting to INDI server..."):
        client = INDIAcquisitionClient(
            server_host=app_config.indi.server_host,
            server_port=app_config.indi.server_port,
            imager_device=app_config.indi.imager_device,
            guide_device=app_config.indi.guide_device,
            temp_fits_dir=app_config.temp_fits_dir,
            imager_optics_fallback=app_config.optics_fallback("imager"),
            guide_optics_fallback=app_config.optics_fallback("guide"),
            mount_device=app_config.indi.mount_device,
        )
        try:
            client.connect(timeout=DEFAULT_CONNECT_TIMEOUT_S)
        except INDIConnectionError as exc:
            st.error(f"Connection failed: {exc}")
            return

        machine_config = st.session_state.get("state_machine_config") or (
            app_config.to_state_machine_config()
        )
        st.session_state["acquisition_client"] = client
        st.session_state["state_machine"] = StateMachine(
            acquisition=client, config=machine_config
        )
        st.session_state["state_machine_config"] = machine_config
        st.session_state["connected"] = True
    st.success("Connected.")


def _handle_disconnect() -> None:
    machine: StateMachine | None = st.session_state.get("state_machine")
    client: INDIAcquisitionClient | None = st.session_state.get("acquisition_client")
    with st.spinner("Disconnecting..."):
        if machine is not None and machine.is_guide_loop_running():
            machine.stop_guide_loop(join_timeout=5.0)
        if client is not None:
            client.disconnect()
    st.session_state["acquisition_client"] = None
    st.session_state["state_machine"] = None
    st.session_state["connected"] = False


def _render_settings_form() -> None:
    app_config: AppConfig | None = st.session_state.get("app_config")
    if app_config is None:
        st.caption("Load a config to edit settings.")
        return

    defaults: StateMachineConfig = (
        st.session_state.get("state_machine_config") or app_config.to_state_machine_config()
    )

    with st.form("settings_form"):
        st.markdown("**Imager capture**")
        imager_exposure = st.number_input(
            "Imager exposure (s)", min_value=0.1, value=float(defaults.imager_capture.exposure_s)
        )
        imager_gain = st.number_input(
            "Imager gain (0 = unset)",
            min_value=0.0,
            value=float(defaults.imager_capture.gain or 0.0),
        )
        imager_bin = st.number_input(
            "Imager binning", min_value=1, value=int(defaults.imager_capture.bin_x), step=1
        )

        st.markdown("**Guide capture**")
        guide_exposure = st.number_input(
            "Guide exposure (s)", min_value=0.1, value=float(defaults.guide_capture.exposure_s)
        )
        guide_gain = st.number_input(
            "Guide gain (0 = unset)",
            min_value=0.0,
            value=float(defaults.guide_capture.gain or 0.0),
        )
        guide_bin = st.number_input(
            "Guide binning", min_value=1, value=int(defaults.guide_capture.bin_x), step=1
        )

        st.markdown("**Alignment**")
        tolerance_arcmin = st.number_input(
            "Tolerance (arcmin)", min_value=0.1, value=float(defaults.tolerance_arcmin)
        )
        refresh_interval_s = st.number_input(
            "Refresh interval (s)",
            min_value=0.5,
            value=float(defaults.refresh_interval_s),
            help=(
                "Keep this meaningfully larger than the expected guide "
                "capture+solve time, or the 'solving' state will dominate "
                "and ALIGNED/MISALIGNED will rarely be visible."
            ),
        )
        drift_threshold_degrees = st.number_input(
            "Rotation drift threshold (deg)",
            min_value=0.1,
            value=float(defaults.drift_threshold_degrees),
            help=(
                "Informational only (Phase 8) — has no effect on guiding "
                "accuracy. Controls when the rotation compass turns orange/red."
            ),
        )
        orientation_history_path = st.text_input(
            "Rotation check history file (blank = disabled)",
            value=str(defaults.orientation_history_path or ""),
            help=(
                "JSONL log appended to by 'Run orientation check now' "
                "(Phase 8, informational only)."
            ),
        )
        home_assistant_webhook_url = st.text_input(
            "Home Assistant webhook URL (blank = disabled)",
            value=str(defaults.home_assistant_webhook_url or ""),
            help=(
                "Notified with the check result (JSON POST) on each 'Run "
                "orientation check now' (Phase 8, informational only)."
            ),
        )

        if st.form_submit_button("Apply settings"):
            new_config = StateMachineConfig(
                imager_capture=CaptureSettings(
                    exposure_s=imager_exposure,
                    gain=imager_gain or None,
                    bin_x=int(imager_bin),
                    bin_y=int(imager_bin),
                ),
                guide_capture=CaptureSettings(
                    exposure_s=guide_exposure,
                    gain=guide_gain or None,
                    bin_x=int(guide_bin),
                    bin_y=int(guide_bin),
                ),
                capture_timeout_s=defaults.capture_timeout_s,
                astap_binary=defaults.astap_binary,
                astap_index_path=defaults.astap_index_path,
                astap_timeout_s=defaults.astap_timeout_s,
                astap_retries=defaults.astap_retries,
                astap_backoff_s=defaults.astap_backoff_s,
                tolerance_arcmin=tolerance_arcmin,
                refresh_interval_s=refresh_interval_s,
                guide_solve_radius_hint_deg=defaults.guide_solve_radius_hint_deg,
                drift_threshold_degrees=drift_threshold_degrees,
                # Not a form field: only the "Set orientation reference"
                # action (in the actions section) updates this value.
                reference_delta_degrees=defaults.reference_delta_degrees,
                orientation_history_path=orientation_history_path or None,
                home_assistant_webhook_url=home_assistant_webhook_url or None,
            )
            # Keep app_config in sync with what was just applied, so a
            # subsequent "Save settings" persists these values rather than
            # whatever was originally loaded from disk.
            new_app_config = dataclasses.replace(
                app_config,
                capture={
                    "imager": CaptureConfig(
                        exposure_s=imager_exposure,
                        gain=imager_gain or None,
                        bin_x=int(imager_bin),
                        bin_y=int(imager_bin),
                    ),
                    "guide": CaptureConfig(
                        exposure_s=guide_exposure,
                        gain=guide_gain or None,
                        bin_x=int(guide_bin),
                        bin_y=int(guide_bin),
                    ),
                },
                alignment=AlignmentConfig(
                    tolerance_arcmin=tolerance_arcmin,
                    refresh_interval_s=refresh_interval_s,
                    guide_solve_radius_hint_deg=app_config.alignment.guide_solve_radius_hint_deg,
                    drift_threshold_degrees=drift_threshold_degrees,
                    reference_delta_degrees=app_config.alignment.reference_delta_degrees,
                    orientation_history_path=orientation_history_path or None,
                    home_assistant_webhook_url=home_assistant_webhook_url or None,
                ),
            )
            _apply_settings(new_config, new_app_config)

    if st.button("Save settings to file"):
        try:
            save_config(
                st.session_state.get("app_config") or app_config, st.session_state["config_path"]
            )
        except ConfigError as exc:
            st.error(f"Failed to save config: {exc}")
        else:
            st.success(f"Settings saved to {st.session_state['config_path']}")


def _apply_settings(new_config: StateMachineConfig, new_app_config: AppConfig) -> None:
    client: INDIAcquisitionClient | None = st.session_state.get("acquisition_client")
    st.session_state["state_machine_config"] = new_config
    st.session_state["app_config"] = new_app_config

    if client is None:
        st.info("Settings saved — will be used once connected.")
        return

    old_machine: StateMachine | None = st.session_state.get("state_machine")
    was_running = old_machine is not None and old_machine.is_guide_loop_running()
    if was_running:
        with st.spinner("Stopping current loop before applying new settings..."):
            old_machine.stop_guide_loop(join_timeout=5.0)

    new_machine = StateMachine(acquisition=client, config=new_config)
    st.session_state["state_machine"] = new_machine

    if was_running:
        new_machine.start_guide_loop()

    st.warning(
        "Settings applied — this rebuilds the alignment loop, so the "
        "cached imager solve is gone. Click 're-solve imager' again."
    )


def _render_actions_section() -> None:
    st.subheader("Actions")
    machine: StateMachine | None = st.session_state.get("state_machine")

    if st.button("Re-solve imager", disabled=machine is None):
        with st.spinner("Solving imager (may wait behind an in-flight guide solve)..."):
            result = machine.request_imager_solve()
        if result.success:
            st.success(f"Imager solved: RA={result.ra_deg:.4f} Dec={result.dec_deg:.4f}")
        else:
            st.error(f"Imager solve failed: {result.error_message}")

    # Start/Stop are rendered in the same pass, so whichever button is drawn
    # first can never reflect a click the *other* one just handled — e.g.
    # clicking "Stop loop" (col2) can't retroactively un-disable "Start
    # loop" (col1), which was already drawn earlier in this same script
    # run. st.rerun() sidesteps this by forcing an immediate fresh render
    # where both buttons' disabled state reflects the true post-click
    # StateMachine state.
    col1, col2 = st.columns(2)
    with col1:
        loop_running = machine is not None and machine.is_guide_loop_running()
        start_disabled = machine is None or loop_running or not machine.has_imager_solve
        if st.button("Start loop", disabled=start_disabled):
            machine.start_guide_loop()
            st.rerun()
    with col2:
        if st.button("Stop loop", disabled=not loop_running):
            with st.spinner("Stopping loop..."):
                machine.stop_guide_loop(join_timeout=5.0)
            st.rerun()

    if machine is not None and not machine.has_imager_solve:
        st.caption("No imager solve yet — click 're-solve imager' before starting the loop.")

    if st.button(
        "Set orientation reference",
        disabled=machine is None or machine.last_orientation is None,
        help=(
            "Record the current guide/imager rotation delta as the compass's "
            "zero point (Phase 8, informational only)."
        ),
    ):
        _handle_set_reference(machine)


def _handle_set_reference(machine: StateMachine) -> None:
    reference = machine.set_orientation_reference()
    if reference is None:
        st.warning("No orientation computed yet — wait for a guide solve first.")
        return

    app_config: AppConfig | None = st.session_state.get("app_config")
    if app_config is not None:
        st.session_state["app_config"] = dataclasses.replace(
            app_config,
            alignment=dataclasses.replace(
                app_config.alignment, reference_delta_degrees=reference
            ),
        )
    machine_config: StateMachineConfig | None = st.session_state.get("state_machine_config")
    if machine_config is not None:
        st.session_state["state_machine_config"] = dataclasses.replace(
            machine_config, reference_delta_degrees=reference
        )
    st.success(f"Orientation reference set to {reference:+.1f}°.")


# -- main panel (auto-refreshing fragment) --------------------------------------


def _render_alignment_panel() -> None:
    machine: StateMachine | None = st.session_state.get("state_machine")
    if machine is None:
        st.info("Load a config and connect to see live alignment.")
        return

    state = machine.state
    alignment = machine.last_alignment
    error = machine.last_error_message
    guide_path = machine.last_guide_fits_path
    log = machine.solve_log
    machine_config: StateMachineConfig | None = st.session_state.get("state_machine_config")
    tolerance_arcmin = machine_config.tolerance_arcmin if machine_config else 5.0

    st.caption(f"State: {state.value}")

    if error and state == State.ERROR:
        st.error(error)

    # Side by side rather than stacked: both the correction arrow and the
    # rotation compass are meant to be watched *while* physically nudging
    # hardware (rings/mount), so neither should require scrolling or an
    # extra click to see once the other is visible.
    image_col, compass_col = st.columns([2, 1])

    with image_col:
        if alignment is not None:
            tier = rendering.tolerance_tier(alignment.distance_arcmin, tolerance_arcmin)
            st.markdown(
                f"### :{tier}[{alignment.distance_arcmin:.2f} arcmin "
                f"({alignment.distance_percent_fov:.1f}% FOV)]"
            )
        else:
            st.info("Waiting for the first guide solve...")

        if guide_path is not None and guide_path.exists():
            try:
                image = fits.getdata(guide_path)
                fig = rendering.build_guide_figure(image, alignment)
            except Exception as exc:  # noqa: BLE001 — a corrupted FITS must not break the fragment
                st.error(f"Could not render guide image: {exc}")
            else:
                st.pyplot(fig)
                plt.close(fig)
        else:
            st.info("No guide image yet.")

    with compass_col:
        _render_orientation_compass(machine, machine_config)

    _render_overlay_section(machine)

    with st.expander(f"Solve log ({len(log)})"):
        if log:
            rows = [
                {
                    "role": entry.role,
                    "ok": "yes" if entry.success else "no",
                    "duration_s": round(entry.duration_s, 2),
                    "message": entry.message or "",
                }
                for entry in reversed(log)
            ]
            st.dataframe(rows, hide_index=True)
        else:
            st.caption("No solve attempts yet.")

    _render_snapshot_export(
        state=state,
        alignment=alignment,
        error=error,
        log=log,
        imager_path=machine.last_imager_fits_path,
        guide_path=guide_path,
    )


def _render_orientation_compass(
    machine: StateMachine, machine_config: StateMachineConfig | None
) -> None:
    """Phase 8 rotation-alignment diagnostic — informational only, no effect
    on guiding accuracy or the positional correction shown above.

    Rendered directly (no expander): CLAUDE.md's Phase 8 spec calls this out
    as "the primary interactive use case" for watching it converge to zero
    live while turning the guide ring by hand, which only works if it's
    visible without an extra click.
    """
    orientation = machine.last_orientation
    if orientation is None:
        st.caption("Rotation: waiting for the first guide solve...")
        return

    drift_threshold_degrees = machine_config.drift_threshold_degrees if machine_config else 2.0
    reference = machine.reference_delta_degrees
    reference_caption = f"{reference:+.1f}°" if reference is not None else "0° (none recorded)"
    flip_caption = (
        " — optical flip detected" if orientation.flip_detected else ""
    )

    st.caption(
        f"delta={orientation.delta_degrees:+.1f}°, reference={reference_caption}{flip_caption}"
    )
    compass_fig = rendering.build_compass_figure(
        machine.orientation_drift_degrees, drift_threshold_degrees
    )
    st.pyplot(compass_fig)
    plt.close(compass_fig)

    if st.button(
        "Run orientation check now",
        help=(
            "Records a timestamped drift-vs-reference diagnostic "
            "(Phase 8.3, informational only) — logged to the history "
            "file below if one is configured in settings."
        ),
    ):
        on_check = None
        webhook_url = machine_config.home_assistant_webhook_url if machine_config else None
        if webhook_url:
            on_check = home_assistant_webhook_notifier(webhook_url)
        check_result = machine.run_orientation_check(on_check=on_check)
        if check_result is not None:
            tier = "red" if check_result.drift_detected else "green"
            st.markdown(
                f":{tier}[drift {check_result.drift_degrees:+.1f}° "
                f"(threshold {check_result.threshold_degrees:.1f}°)]"
            )

    history_path = machine_config.orientation_history_path if machine_config else None
    if history_path:
        history = read_check_history(history_path)
        with st.expander(f"Orientation check history ({len(history)})"):
            if history:
                rows = [
                    {
                        "time": time.strftime(
                            "%Y-%m-%d %H:%M:%S", time.localtime(entry.timestamp)
                        ),
                        "drift_deg": round(entry.drift_degrees, 2),
                        "threshold_deg": round(entry.threshold_degrees, 2),
                        "drift_detected": "yes" if entry.drift_detected else "no",
                        "flip_detected": "yes" if entry.flip_detected else "no",
                    }
                    for entry in reversed(history)
                ]
                st.dataframe(rows, hide_index=True)
            else:
                st.caption("No checks run yet.")


def _render_overlay_section(machine: StateMachine) -> None:
    """Phase 8 visual overlays — informational only. Collapsed by default
    so they don't clutter the panel; the light overlay redraws every
    refresh tick (cheap, no resampling), the full one only on button click
    (real reprojection, deliberately not run automatically)."""
    imager_wcs = machine.imager_wcs
    guide_wcs = machine.last_guide_wcs
    guide_shape = machine.last_guide_shape
    imager_path = machine.last_imager_fits_path
    guide_path = machine.last_guide_fits_path

    if imager_wcs is None or imager_path is None or not imager_path.exists():
        return

    with st.expander("Imager view (guide footprint)", expanded=False):
        try:
            imager_image = fits.getdata(imager_path)
        except Exception as exc:  # noqa: BLE001 — a corrupted FITS must not break the fragment
            st.error(f"Could not read imager FITS: {exc}")
            return

        footprint = None
        if guide_wcs is not None and guide_shape is not None:
            footprint = overlay.guide_footprint_in_imager_frame(guide_wcs, guide_shape, imager_wcs)
        fig = rendering.build_imager_overlay_figure(imager_image, footprint)
        st.pyplot(fig)
        plt.close(fig)

        st.divider()
        st.caption(
            "Full pixel-accurate overlay (red=imager, green=guide, "
            "yellow=overlap) — expensive, computed on demand only."
        )
        if st.button("Compute full overlay (reproject)", disabled=guide_wcs is None):
            _compute_full_overlay(imager_image, imager_wcs, guide_path, guide_wcs)

        # Rendered unconditionally (not only right after the button click):
        # this panel lives inside the auto-refreshing fragment, so without
        # this the image would vanish on the very next refresh tick even
        # though nothing actually changed — same st.session_state pattern
        # as "Prepare snapshot" below.
        overlay_png: bytes | None = st.session_state.get("full_overlay_png")
        if overlay_png is not None:
            st.caption("Last computed full overlay (click the button again to refresh):")
            st.image(overlay_png)


def _compute_full_overlay(imager_image, imager_wcs, guide_path: Path | None, guide_wcs) -> None:
    if guide_path is None or not guide_path.exists():
        st.warning("No guide image yet.")
        return

    try:
        from optalign.geometry.reprojection import reproject_guide_onto_imager
    except ImportError:
        st.error(
            "The 'reproject' package is not installed — run "
            "`pip install optalign[reproject]` to enable the full overlay."
        )
        return

    with st.spinner("Reprojecting guide frame onto imager frame..."):
        try:
            guide_image = fits.getdata(guide_path)
            reprojected = reproject_guide_onto_imager(
                guide_image, guide_wcs, imager_wcs, imager_image.shape
            )
            fig = rendering.build_overlay_composite_figure(imager_image, reprojected)
        except Exception as exc:  # noqa: BLE001 — must not crash the fragment
            st.error(f"Full overlay failed: {exc}")
            return

        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        plt.close(fig)
        st.session_state["full_overlay_png"] = buf.getvalue()


def _render_snapshot_export(
    *,
    state: State,
    alignment: AlignmentResult | None,
    error: str | None,
    log: list[SolveLogEntry],
    imager_path: Path | None,
    guide_path: Path | None,
) -> None:
    """"Prepare snapshot" builds the zip once (not on every fragment tick);
    the resulting bytes are then offered via a normal download button."""
    if st.button("Prepare snapshot"):
        st.session_state["snapshot_bytes"] = build_snapshot_zip(
            state=state,
            alignment=alignment,
            error=error,
            solve_log=log,
            imager_fits_path=imager_path,
            guide_fits_path=guide_path,
        )

    snapshot_bytes: bytes | None = st.session_state.get("snapshot_bytes")
    if snapshot_bytes is not None:
        file_name = f"optalign_snapshot_{time.strftime('%Y%m%d_%H%M%S')}.zip"
        st.download_button(
            "Download snapshot",
            data=snapshot_bytes,
            file_name=file_name,
            mime="application/zip",
        )


if __name__ == "__main__":
    main()
