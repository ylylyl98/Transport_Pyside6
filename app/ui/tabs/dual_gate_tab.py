from __future__ import annotations

import time
from typing import List

from PySide6 import QtCore, QtWidgets

from app.constants import GATE_BIAS_RAMP_STEP_T, GATE_BIAS_RAMP_STEP_V
from app.measurement_output import dual_gate_filename_parts
from app.device_manager import DeviceManager
from app.models import Connections, DualGateParams, SaveRoot
from app.plot_ranges import stepped_sweep_bounds
from app.result_channels import compare_channel_options, plot_channel_options, plot_channel_value
from app.run_output import build_planned_output, planned_output_warning
from app.signal_chain import SignalChainSnapshot, signal_chain_metadata
from app.ui.helpers import apply_tooltip, configure_volt_spinbox, set_standard_input_height, style_form_layout
from app.ui.tabs.base_tab import BaseMeasurementTab, run_filename_snapshot
from app.ui.widgets.collapsible_section import CollapsibleSection
from app.ui.widgets.expandable_line_edit import ExpandableLineEdit
from app.ui.widgets.plot_widget import preserve_plot_view
from app.ui.widgets.safe_combo import SafeComboBox
from app.vds_source import combo_value, populate_vds_source_combo, select_combo_value
from app.ui.widgets.safe_spinbox import SafeDoubleSpinBox, SafeSpinBox
from app.ui.widgets.status_panel import SectionHeader, StatusPanel
from app.utils import _safe
from app.workers.dual_gate import DualGateWorker

SET_BUTTON_WIDTH = 48


class DualGateTab(BaseMeasurementTab):
    SETTINGS_PREFIX = "tabs/vds_sweep"

    def __init__(
        self,
        save: SaveRoot,
        conns: Connections,
        device_manager: DeviceManager,
        get_global_rates_callable=None,
        get_signal_chain_callable=None,
    ):
        self.save = save
        self.conns = conns
        self.device_manager = device_manager
        self.get_global_rates = get_global_rates_callable or (lambda: (1e7, 100.0))
        self.get_signal_chain = get_signal_chain_callable or SignalChainSnapshot
        self.p = DualGateParams()
        self.s_g1 = self.s_g2 = self.s_g3 = self.s_daq = None
        self.worker_thread = None
        self.worker = None
        self._plot_records = []
        self._output_run_id = None
        self._planned_output = None
        super().__init__("START SWEEP", "Vds (V)", "Ids (A)", ["g1", "g2", "g3", "daq"])
        self._wire()
        self.btn_start.setToolTip("Connect instruments first")
        self.device_manager.status_changed.connect(self._on_device_status_changed)
        self.device_manager.operation_changed.connect(self._on_operation_changed)
        self._sync_sessions_from_manager()
        self._load_tab_settings()
        self._bind_tab_settings()
        self._update_manual_buttons()

    def get_ao_items_if_available(self) -> List[str]:
        return self.device_manager.get_ao_items()

    def _make_set_row(self, spinbox: QtWidgets.QDoubleSpinBox, button: QtWidgets.QPushButton) -> QtWidgets.QWidget:
        wrap = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(spinbox, 1)
        row.addWidget(button)
        return wrap

    def _build_control_panel(self, ctl_layout: QtWidgets.QVBoxLayout):
        ctl_layout.addWidget(SectionHeader("1. Sweep range"))
        grp_vds = QtWidgets.QGroupBox("Vds Sweep")
        form_vds = QtWidgets.QFormLayout(grp_vds)
        style_form_layout(form_vds)
        self.sp_vds_start = SafeDoubleSpinBox()
        self.sp_vds_stop = SafeDoubleSpinBox()
        configure_volt_spinbox(self.sp_vds_start, 0.0)
        configure_volt_spinbox(self.sp_vds_stop, 0.5)
        self.sp_vds_step = SafeDoubleSpinBox()
        self.sp_vds_step.setDecimals(3)
        self.sp_vds_step.setRange(1e-3, 5.0)
        self.sp_vds_step.setValue(0.01)
        self.sp_vds_ramp = SafeDoubleSpinBox()
        self.sp_vds_ramp.setDecimals(3)
        self.sp_vds_ramp.setRange(1e-3, 5.0)
        self.sp_vds_ramp.setValue(0.05)
        lbl_vds_start = QtWidgets.QLabel("Start (V):")
        lbl_vds_stop = QtWidgets.QLabel("Stop (V):")
        lbl_vds_step = QtWidgets.QLabel("Sampling step (V):")
        lbl_vds_ramp = QtWidgets.QLabel("Ramp step (V):")
        form_vds.addRow(lbl_vds_start, self.sp_vds_start)
        form_vds.addRow(lbl_vds_stop, self.sp_vds_stop)
        form_vds.addRow(lbl_vds_step, self.sp_vds_step)
        self.chk_sweep_bidirectional = QtWidgets.QCheckBox("Sweep forward and backward")
        self.chk_sweep_bidirectional.setChecked(False)
        set_standard_input_height(self.chk_sweep_bidirectional)
        apply_tooltip(
            "When checked, sweeps from start to stop then back to start. Forward trace shown in blue, backward in red.",
            self.chk_sweep_bidirectional,
        )
        form_vds.addRow("", self.chk_sweep_bidirectional)
        ctl_layout.addWidget(grp_vds)

        ctl_layout.addWidget(SectionHeader("2. Fixed biases"))
        grp_gate = QtWidgets.QGroupBox("Fixed Gate Voltages")
        form_gate = QtWidgets.QFormLayout(grp_gate)
        style_form_layout(form_gate)
        self.sp_vtg = SafeDoubleSpinBox()
        self.sp_vbg = SafeDoubleSpinBox()
        configure_volt_spinbox(self.sp_vtg, 0.0)
        configure_volt_spinbox(self.sp_vbg, 0.0)
        self.btn_set_vtg = QtWidgets.QPushButton("Set")
        self.btn_set_vbg = QtWidgets.QPushButton("Set")
        self.btn_set_vtg.setFixedWidth(SET_BUTTON_WIDTH)
        self.btn_set_vbg.setFixedWidth(SET_BUTTON_WIDTH)
        lbl_vtg = QtWidgets.QLabel("Vtg (V):")
        lbl_vbg = QtWidgets.QLabel("Vbg (V):")
        form_gate.addRow(lbl_vtg, self._make_set_row(self.sp_vtg, self.btn_set_vtg))
        form_gate.addRow(lbl_vbg, self._make_set_row(self.sp_vbg, self.btn_set_vbg))
        self.cbo_source = SafeComboBox()
        populate_vds_source_combo(self.cbo_source, ["Keithley 2400"])
        lbl_source = QtWidgets.QLabel("Vds Source:")
        form_gate.addRow(lbl_source, self.cbo_source)
        ctl_layout.addWidget(grp_gate)

        ctl_layout.addWidget(SectionHeader("3. Acquisition and waiting"))
        grp_time = QtWidgets.QGroupBox("Timing")
        form_time = QtWidgets.QFormLayout(grp_time)
        style_form_layout(form_time)
        self.sp_delay = SafeDoubleSpinBox()
        self.sp_delay.setDecimals(3)
        self.sp_delay.setRange(0.0, 10.0)
        self.sp_delay.setValue(0.5)
        self.sp_nsamp = SafeSpinBox()
        self.sp_nsamp.setRange(1, 1000)
        self.sp_nsamp.setValue(3)
        lbl_delay = QtWidgets.QLabel("Delay (s):")
        lbl_nsamp = QtWidgets.QLabel("Averages:")
        form_time.addRow(lbl_delay, self.sp_delay)
        form_time.addRow(lbl_nsamp, self.sp_nsamp)
        form_time.addRow(lbl_vds_ramp, self.sp_vds_ramp)
        self.exp_timing = CollapsibleSection("Timing", grp_time, expanded=False)
        ctl_layout.addWidget(self.exp_timing)

        ctl_layout.addWidget(SectionHeader("4. Output files"))
        grp_output = QtWidgets.QGroupBox("Output Settings")
        form_output = QtWidgets.QFormLayout(grp_output)
        style_form_layout(form_output)
        self.ed_base = ExpandableLineEdit(self.p.base_name, title="Edit filename stem")
        self.cbo_y = SafeComboBox()
        self.cbo_y.addItems(["Ids_DC", "Ids_X", "Ids_Y"])
        lbl_base = QtWidgets.QLabel("Filename Stem:")
        lbl_y = QtWidgets.QLabel("Plot Axis:")
        form_output.addRow(lbl_base)
        form_output.addRow(self.ed_base.field_widget())
        form_output.addRow(lbl_y, self.cbo_y)
        output_content = QtWidgets.QWidget()
        output_layout = QtWidgets.QVBoxLayout(output_content)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.setSpacing(4)
        output_layout.addWidget(grp_output)
        self._add_output_preview_section(output_layout)
        self.exp_output = CollapsibleSection("Output, Plot, and Files", output_content, expanded=False)
        ctl_layout.addWidget(self.exp_output)

        self.lbl_connection_hint = QtWidgets.QLabel()
        self.lbl_connection_hint.setWordWrap(True)
        self.lbl_connection_hint.setProperty("role", "hint")
        ctl_layout.addWidget(self.lbl_connection_hint)

        grp_dev = QtWidgets.QGroupBox("Developer Tools")
        lay_dev = QtWidgets.QVBoxLayout(grp_dev)
        lay_dev.setContentsMargins(8, 16, 8, 8)
        self.btn_ao_test = QtWidgets.QPushButton("AO Test (+0.1V)")
        self.btn_ao_test.setProperty("role", "dev")
        lay_dev.addWidget(self.btn_ao_test)
        self.exp_dev = CollapsibleSection("Developer Tools", grp_dev, expanded=False)
        ctl_layout.addWidget(self.exp_dev)

        ctl_layout.addWidget(SectionHeader("Status"))
        self.status_panel = StatusPanel(["g1", "g2", "g3", "daq"])
        self.lbl_g1 = self.status_panel.label("g1")
        self.lbl_g2 = self.status_panel.label("g2")
        self.lbl_g3 = self.status_panel.label("g3")
        self.lbl_daq = self.status_panel.label("daq")
        ctl_layout.addWidget(self.status_panel)

        for widget in [
            self.ed_base, self.cbo_source, self.cbo_y,
            self.sp_vds_start, self.sp_vds_stop, self.sp_vds_step, self.sp_vds_ramp,
            self.sp_vtg, self.sp_vbg, self.sp_delay, self.sp_nsamp,
            self.chk_sweep_bidirectional,
        ]:
            set_standard_input_height(widget)

        apply_tooltip("First Vds value sent during the sweep.", lbl_vds_start, self.sp_vds_start)
        apply_tooltip("Last Vds value included in the sweep.", lbl_vds_stop, self.sp_vds_stop)
        apply_tooltip("Spacing between Vds points.", lbl_vds_step, self.sp_vds_step)
        apply_tooltip(
            "Voltage step size for Vds moves between measurement points. Transition ramps to start and to 0 V always use the built-in safe rate.",
            lbl_vds_ramp,
            self.sp_vds_ramp,
        )
        apply_tooltip(
            (
                "Top-gate bias held fixed during the run. "
                f"Set ramps at {GATE_BIAS_RAMP_STEP_V:g} V/step, {GATE_BIAS_RAMP_STEP_T:g} s/step."
            ),
            lbl_vtg,
            self.sp_vtg,
            self.btn_set_vtg,
        )
        apply_tooltip(
            (
                "Back-gate bias held fixed during the run. "
                f"Set ramps at {GATE_BIAS_RAMP_STEP_V:g} V/step, {GATE_BIAS_RAMP_STEP_T:g} s/step."
            ),
            lbl_vbg,
            self.sp_vbg,
            self.btn_set_vbg,
        )
        apply_tooltip("Wait time after each Vds step before acquiring data.", lbl_delay, self.sp_delay)
        apply_tooltip("Number of DAQ reads averaged at each Vds point.", lbl_nsamp, self.sp_nsamp)
        apply_tooltip("Base filename for the CSV saved at the end of the run.", lbl_base, self.ed_base)
        apply_tooltip("Select Keithley G3 or an NI AO channel as the Vds source.", lbl_source, self.cbo_source)
        apply_tooltip("Choose which current channel is shown live in the plot.", lbl_y, self.cbo_y)
        apply_tooltip("Developer utility for briefly pulsing an NI AO output.", self.btn_ao_test)

    def _wire(self):
        self.btn_start.clicked.connect(self.start_run)
        self.btn_stop.clicked.connect(self.stop_run)
        self.btn_ao_test.clicked.connect(self.on_ao_test)
        self.btn_set_vtg.clicked.connect(self.on_set_vtg)
        self.btn_set_vbg.clicked.connect(self.on_set_vbg)
        self.cbo_source.currentIndexChanged.connect(self._update_connection_hint)
        self.cbo_source.currentIndexChanged.connect(self._update_manual_buttons)
        self.cbo_source.currentIndexChanged.connect(self._update_plot_axis_choices)
        self.cbo_y.currentTextChanged.connect(self.set_plot_axis_source)
        self._update_plot_axis_choices()
        self.plot.y_axis_changed.connect(self.set_plot_axis_source)
        self.plot.plot_mode_changed.connect(lambda _mode: self._redraw_plot())
        self.ed_base.textChanged.connect(self.refresh_output_preview)
        self.cbo_source.currentIndexChanged.connect(self.refresh_output_preview)
        for widget in (
            self.sp_vds_start,
            self.sp_vds_stop,
            self.sp_vtg,
            self.sp_vbg,
            self.chk_sweep_bidirectional,
        ):
            if hasattr(widget, "valueChanged"):
                widget.valueChanged.connect(self.refresh_output_preview)
            else:
                widget.toggled.connect(self.refresh_output_preview)
        self.refresh_output_preview()

    def _output_summary_parts(self) -> list[str]:
        params = DualGateParams(
            vds_start=self.sp_vds_start.value(), vds_stop=self.sp_vds_stop.value(),
            vtg_set=self.sp_vtg.value(), vbg_set=self.sp_vbg.value(),
            sweep_both_ways=self.chk_sweep_bidirectional.isChecked(),
        )
        return dual_gate_filename_parts(params, self.filename_signal_chain())

    def refresh_output_preview(self, *_args):
        planned = build_planned_output(
            self.save,
            "vds_sweep",
            self.ed_base.text(),
            self._output_summary_parts(),
            run_id=self._output_run_id,
        )
        self._output_run_id = planned.run_id
        self._planned_output = planned
        self.set_output_preview_text(planned, planned_output_warning(planned, self.save))

    def _settings_widgets(self):
        return [
            ("base_name", self.ed_base),
            ("source", self.cbo_source),
            ("plot_y", self.cbo_y),
            ("vds_start", self.sp_vds_start),
            ("vds_stop", self.sp_vds_stop),
            ("vds_step", self.sp_vds_step),
            ("vds_ramp", self.sp_vds_ramp),
            ("vtg", self.sp_vtg),
            ("vbg", self.sp_vbg),
            ("delay", self.sp_delay),
            ("averages", self.sp_nsamp),
            ("sweep_bidirectional", self.chk_sweep_bidirectional),
        ]

    def _load_tab_settings(self):
        self._load_tab_widget_settings(self.SETTINGS_PREFIX, self._settings_widgets())
        self._update_plot_axis_choices()
        self.set_plot_axis_source(self.cbo_y.currentText())
        self.refresh_output_preview()

    def _bind_tab_settings(self):
        self._bind_tab_widget_settings(self.SETTINGS_PREFIX, self._settings_widgets())

    def save_tab_settings(self):
        self._save_tab_widget_settings(self.SETTINGS_PREFIX, self._settings_widgets())

    def _update_manual_buttons(self):
        self._sync_sessions_from_manager()
        manual_available = not self.device_manager.is_busy() and not self.device_manager.current_in_use()
        self.btn_set_vtg.setEnabled(manual_available and self.s_g1 is not None and self.device_manager.is_voltage_source_mode("g1"))
        self.btn_set_vbg.setEnabled(manual_available and self.s_g2 is not None and self.device_manager.is_voltage_source_mode("g2"))
        source_ready = (
            combo_value(self.cbo_source) != "Keithley 2400"
            or (self.s_g3 is not None and self.device_manager.is_voltage_source_mode("g3"))
        )
        self.run_panel.set_start_available(
            self.s_daq is not None and source_ready and self.worker_thread is None
        )
        self._update_connection_hint()

    def _sync_sessions_from_manager(self):
        self.s_g1 = self.device_manager.get_session("g1")
        self.s_g2 = self.device_manager.get_session("g2")
        self.s_g3 = self.device_manager.get_session("g3")
        self.s_daq = self.device_manager.get_session("daq")
        for name in ("g1", "g2", "g3", "daq"):
            self.set_device_status(name, self.device_manager.state(name), self.device_manager.detail(name) if self.device_manager.state(name) == "err" else None)
        self._update_source_items()

    def _update_source_items(self):
        items = ["Keithley 2400"] + [f"NI DAQ {a}" for a in self.get_ao_items_if_available()]
        cur = combo_value(self.cbo_source)
        self.cbo_source.blockSignals(True)
        populate_vds_source_combo(self.cbo_source, items)
        if cur in items:
            select_combo_value(self.cbo_source, cur)
        self.cbo_source.blockSignals(False)
        self._update_plot_axis_choices()

    def _update_plot_axis_choices(self):
        options = plot_channel_options(combo_value(self.cbo_source), signal_chain_metadata(self.get_signal_chain()), bias2=self.bias2_is_enabled())
        current = self.cbo_y.currentText()
        if current not in options:
            current = options[0] if options else "Ids_DC"
        self.cbo_y.blockSignals(True)
        self.cbo_y.clear()
        self.cbo_y.addItems(options)
        self.cbo_y.setCurrentText(current)
        self.cbo_y.blockSignals(False)
        self.plot.set_y_axis_options(options, current)
        self.plot.set_compare_channels(compare_channel_options(combo_value(self.cbo_source), signal_chain_metadata(self.get_signal_chain()), bias2=self.bias2_is_enabled()), grid=getattr(self.device_manager.connections, "drag_drive_enabled", False))
        self.set_plot_axis_source(current)

    def _on_device_status_changed(self, name: str, _state: str, _detail: str):
        if name in {"g1", "g2", "g3", "daq"}:
            self._sync_sessions_from_manager()
            self._update_manual_buttons()

    def _on_operation_changed(self, busy: bool, message: str):
        if busy:
            self.set_status(message, "idle")
        self._update_manual_buttons()

    def _required_devices(self) -> List[str]:
        required = ["daq"]
        if abs(self.sp_vtg.value()) > 1e-12:
            required.append("g1")
        if abs(self.sp_vbg.value()) > 1e-12:
            required.append("g2")
        if combo_value(self.cbo_source) == "Keithley 2400":
            required.append("g3")
        if self.bias2_is_enabled():
            required.append("g4")
        return list(dict.fromkeys(required))

    def _validate_required_sessions(self) -> bool:
        self._sync_sessions_from_manager()
        missing = [name for name in self._required_devices() if not self.device_manager.is_connected(name)]
        if missing:
            QtWidgets.QMessageBox.warning(self, "Missing Device", f"Connect required devices first: {', '.join(missing).upper()}")
            return False
        if combo_value(self.cbo_source) == "Keithley 2400" and not self.device_manager.is_voltage_source_mode("g3"):
            QtWidgets.QMessageBox.warning(self, "Keithley Mode", "G3 must be in 2-wire voltage source mode for a Keithley-driven Vds sweep.")
            return False
        for gate, label in (("g1", "G1 / Vtg"), ("g2", "G2 / Vbg")):
            if gate in self._required_devices() and not self.device_manager.is_voltage_source_mode(gate):
                QtWidgets.QMessageBox.warning(self, "Gate Mode", f"{label} must be in 2-wire voltage source mode because its fixed bias is nonzero.")
                return False
        return True

    def _update_connection_hint(self):
        required = self._required_devices()
        optional = [name for name in ("g1", "g2") if name not in required]
        missing_required = [name.upper() for name in required if not self.device_manager.is_connected(name)]
        missing_optional = [name.upper() for name in optional if not self.device_manager.is_connected(name)]
        if self.device_manager.is_connected("g1") and not self.device_manager.is_voltage_source_mode("g1"):
            (missing_required if "g1" in required else missing_optional).append("G1 mode")
        if self.device_manager.is_connected("g2") and not self.device_manager.is_voltage_source_mode("g2"):
            (missing_required if "g2" in required else missing_optional).append("G2 mode")
        if combo_value(self.cbo_source) == "Keithley 2400" and self.device_manager.is_connected("g3") and not self.device_manager.is_voltage_source_mode("g3"):
            missing_required.append("G3 mode")
        if self.device_manager.is_busy():
            text = "Hardware is busy with another connection or disconnect operation from Devices."
            self.lbl_connection_hint.setProperty("role", "warning-hint")
            self.btn_start.setToolTip("Wait for the dock connection operation to finish")
        elif missing_required:
            text = f"Required before start: {', '.join(missing_required)}. Connect from Devices."
            if missing_optional:
                text += f" Optional manual controls unavailable: {', '.join(missing_optional)}."
            self.lbl_connection_hint.setProperty("role", "warning-hint")
            self.btn_start.setToolTip(f"Connect required devices from Devices: {', '.join(missing_required)}")
        else:
            text = "Ready to run with dock-managed sessions."
            if missing_optional:
                text += f" Manual gate controls unavailable until {', '.join(missing_optional)} connects."
            self.lbl_connection_hint.setProperty("role", "hint")
            self.btn_start.setToolTip("Start Vds sweep")
        self.lbl_connection_hint.setText(text)
        self.lbl_connection_hint.style().unpolish(self.lbl_connection_hint)
        self.lbl_connection_hint.style().polish(self.lbl_connection_hint)

    def on_set_vtg(self):
        val = self.sp_vtg.value()
        if self.device_manager.ramp_gate("g1", val):
            self.log.appendPlainText(f"[Manual] Ramping G1 / Vtg to {val} V.")

    def on_set_vbg(self):
        val = self.sp_vbg.value()
        if self.device_manager.ramp_gate("g2", val):
            self.log.appendPlainText(f"[Manual] Ramping G2 / Vbg to {val} V.")

    def collect_params(self):
        self.apply_bias2_params(self.p)
        self.refresh_output_preview()
        self.p.base_name = self.ed_base.text()
        self.p.output_csv_path = self._planned_output.csv_path if self._planned_output else ""
        self.p.output_metadata_path = self._planned_output.metadata_path if self._planned_output else ""
        self.p.output_log_path = self._planned_output.log_path if self._planned_output else ""
        src_text = combo_value(self.cbo_source)
        if src_text.startswith("NI DAQ "):
            self.p.vds_source = "NI DAQ AO"
            try:
                self.p.ao_channel = int(src_text.split()[-1].replace("ao", ""))
            except Exception:
                self.p.ao_channel = 0
        else:
            self.p.vds_source = "Keithley 2400"
        self.p.vds_start = float(self.sp_vds_start.value())
        self.p.vds_stop = float(self.sp_vds_stop.value())
        self.p.vds_step = float(self.sp_vds_step.value())
        self.p.vds_ramp = float(self.sp_vds_ramp.value())
        self.p.vtg_set = float(self.sp_vtg.value())
        self.p.vbg_set = float(self.sp_vbg.value())
        self.p.delay = float(self.sp_delay.value())
        self.p.n_sample = int(self.sp_nsamp.value())
        self.p.plot_choice = self.cbo_y.currentText()
        self.p.sweep_both_ways = self.chk_sweep_bidirectional.isChecked()

    @run_filename_snapshot
    def start_run(self):
        if self.worker_thread:
            QtWidgets.QMessageBox.warning(self, "Busy", "Run already in progress")
            return
        mw = self.window()
        if hasattr(mw, "refresh_models_from_ui"):
            mw.refresh_models_from_ui()
        calibration = self.verified_run_calibration()
        if calibration is None:
            return
        amp_rate, lkn_rate, signal_chain = calibration
        self.refresh_output_preview()
        if not self.validate_output_ready(self.save):
            return
        if not self._validate_required_sessions():
            return
        try:
            self.collect_params()
            from app.bias_control import validate_bias2
            from app.utils import _frange_inc
            step = abs(self.p.vds_step) * (1 if self.p.vds_stop >= self.p.vds_start else -1)
            validate_bias2(self.p, _frange_inc(self.p.vds_start, self.p.vds_stop, step), self.device_manager)
        except Exception as ex:
            QtWidgets.QMessageBox.warning(self, "Invalid Parameters", str(ex))
            return
        claimed, blocked = self.claim_run_devices(self._required_devices())
        if not claimed:
            QtWidgets.QMessageBox.warning(self, "Busy", f"Devices already in use: {', '.join(blocked).upper()}")
            return
        self._plot_records = []
        self.plot.clear(reset_plan=True)
        self.plot.ax.set_xlabel("Vds (V)")
        self.set_plot_axis_source(self.p.plot_choice)
        try:
            self.begin_run_logging(self._planned_output, "Vds Sweep")
            self.worker = DualGateWorker(
                self.p,
                self.save,
                self.conns,
                g1=self.s_g1,
                g2=self.s_g2,
                g3=self.s_g3, g4=self.device_manager.get_session("g4"), device_manager=self.device_manager,
                daq=self.s_daq,
                plot_choice=self.p.plot_choice,
                amp_rate=amp_rate,
                lkn_rate=lkn_rate,
                signal_chain=signal_chain_metadata(signal_chain),
            )
            step = self.p.vds_step if self.p.vds_stop >= self.p.vds_start else -abs(self.p.vds_step)
            self.plot.set_planned_ranges({"x": stepped_sweep_bounds(self.p.vds_start, self.p.vds_stop, step)})
            self.worker_thread = QtCore.QThread()
            self.worker.moveToThread(self.worker_thread)
            self.worker_thread.started.connect(self.worker.run)
            self.worker.point_data.connect(self.on_point_data)
            self.worker.progress.connect(self.set_progress)
            self.worker.status.connect(lambda m: self.set_status(m, "running"))
            self.worker.log.connect(self.append_log)
            self.worker.finished.connect(self.on_finished)
            self.worker.stopped.connect(self.on_stopped)
            self.worker.error.connect(self.on_error)
            self.worker.finished.connect(self.worker_thread.quit)
            self.worker.stopped.connect(self.worker_thread.quit)
            self.worker.error.connect(self.worker_thread.quit)
            self.worker_thread.finished.connect(self._cleanup_thread)
            self.run_panel.set_running(True)
            self.set_status("Starting measurement...", "preparing")
            self.progress.setValue(0)
            self.worker_thread.start()
            self.append_log("[start] Worker thread started.")
        except Exception as ex:
            self.append_log(f"[start] ERROR while creating/starting worker: {ex}")
            self.end_run_logging("error", str(ex))
            self.release_run_devices()

    def stop_run(self):
        if self.worker:
            self.set_status("Stopping safely...", "stopping", "Stop requested. Waiting for the worker to reach a safe checkpoint and ramp outputs to 0 V.")
            self.append_log("Stop requested by user.")
            self.worker.request_stop()

    def _cleanup_thread(self):
        if self.worker:
            self.worker.deleteLater()
            self.worker = None
        self.worker_thread = None
        self.release_run_devices()
        self.run_panel.set_running(False)
        self._update_manual_buttons()

    def on_point_data(self, record):
        self._plot_records.append(record)
        self._redraw_plot()

    def set_plot_axis_source(self, source: str):
        if source not in plot_channel_options(combo_value(self.cbo_source), signal_chain_metadata(self.get_signal_chain()), bias2=self.bias2_is_enabled()):
            source = "Ids_DC"
        if self.cbo_y.currentText() != source:
            self.cbo_y.blockSignals(True)
            self.cbo_y.setCurrentText(source)
            self.cbo_y.blockSignals(False)
        self.plot.set_selected_y_axis(source)
        self.p.plot_choice = source
        self._redraw_plot()

    @preserve_plot_view
    def _redraw_plot(self):
        fwd = [r for r in self._plot_records if r.get("direction", "forward") == "forward"]
        bwd = [r for r in self._plot_records if r.get("direction") == "backward"]
        if self.plot.current_plot_mode() == "4-Channel Compare":
            axes = self.plot.get_axes()
            channels = self.plot.compare_channels()
            for axis, channel in zip(axes, channels):
                axis.clear()
                if fwd:
                    axis.plot([r["x"] for r in fwd], [plot_channel_value(r, channel) for r in fwd], "b-o", markersize=3, label="Forward")
                if bwd:
                    axis.plot([r["x"] for r in bwd], [plot_channel_value(r, channel) for r in bwd], "r-o", markersize=3, label="Backward")
                    axis.legend(loc="best", fontsize=7)
                axis.set_ylabel(f"{channel} (A)")
                axis.grid(True)
            for axis in self.plot.bottom_axes():
                axis.set_xlabel("Vds (V)")
            self.plot.format_compare_axes()
        else:
            source = self.cbo_y.currentText()
            ax = self.plot.ax
            ax.clear()
            if fwd:
                ax.plot([r["x"] for r in fwd], [plot_channel_value(r, source) for r in fwd], "b-o", markersize=3, label="Forward")
            if bwd:
                ax.plot([r["x"] for r in bwd], [plot_channel_value(r, source) for r in bwd], "r-o", markersize=3, label="Backward")
                ax.legend(loc="best", fontsize=7)
            ax.set_xlabel("Vds (V)")
            ax.set_ylabel(f"{source} (A)")
            ax.grid(True)
        self.plot.canvas.draw_idle()

    def on_error(self, msg):
        self.set_status("Run error", "error", msg)
        self.append_log("ERROR: " + msg)
        self.end_run_logging("error", msg)
        self._output_run_id = None
        self.refresh_output_preview()

    def on_finished(self, csv_path: str):
        self.set_status("Finished", "done", csv_path)
        self.append_log(f"Saved: {csv_path}")
        self.end_run_logging("finished", csv_path)
        self._output_run_id = None
        self.refresh_output_preview()

    def on_stopped(self, message: str):
        self.set_status("Stopped by user", "done", message)
        self.append_log(message)
        self.end_run_logging("stopped", message)
        self._output_run_id = None
        self.refresh_output_preview()

    def on_ao_test(self):
        mw = self.window()
        if hasattr(mw, "refresh_models_from_ui"):
            mw.refresh_models_from_ui()
        if not self.device_manager.is_connected("daq"):
            QtWidgets.QMessageBox.warning(self, "AO Test", "Connect DAQ first from Devices.")
            return
        try:
            items = self.get_ao_items_if_available()
            idx = int(items[0][2:]) if items else 0
            _safe(self.s_daq, "ramp_voltage", idx, 0.1, 0.01)
            time.sleep(0.1)
            _safe(self.s_daq, "ramp_voltage", idx, 0.0, 0.01)
            QtWidgets.QMessageBox.information(self, "AO Test", f"Pulsed +0.1 V on {items[0] if items else 'ao0'}")
        except Exception as ex:
            QtWidgets.QMessageBox.critical(self, "AO Test", str(ex))
