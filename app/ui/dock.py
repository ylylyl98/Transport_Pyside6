from __future__ import annotations

import math
from typing import Tuple

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt

from app.constants import SETTINGS_APP, SETTINGS_ORG, V_LIMIT
from app.device_manager import DeviceManager
from app.hw_discovery import scan_all
from app.keithley_modes import KEITHLEY_MODE_LABELS, keithley_mode_label, keithley_mode_options
from app.models import Connections, SaveRoot
from app.signal_chain import engineering_value, preamp_gain_v_per_a, sr830_xy_output_gain, sample_ac_voltage_estimate
from app.settings import get_app_settings
from app.ui.drag_drive_settings import DragDriveSettings
from app.ui.helpers import apply_tooltip, configure_volt_spinbox, flash_button_success, set_standard_input_height, style_form_layout
from app.ui.widgets.collapsible_section import CollapsibleSection
from app.ui.widgets.expandable_line_edit import ExpandableLineEdit
from app.ui.widgets.status_panel import StatusPanel
from app.ui.widgets.resource_combo import ResourceComboBox
from app.ui.widgets.safe_combo import SafeComboBox
from app.ui.widgets.safe_spinbox import SafeDoubleSpinBox, ScientificDoubleSpinBox, TrimmedDoubleSpinBox
from instruments.SR830 import SENSITIVITY_LABELS, sensitivity_value
from instruments.visa_resources import resolve_gpib_resource


class ScanWorker(QtCore.QThread):
    results_ready = QtCore.Signal(dict)
    scan_failed = QtCore.Signal(str)

    def run(self):
        try:
            self.results_ready.emit(scan_all())
        except Exception as ex:
            self.scan_failed.emit(str(ex))


class ConnDock(QtWidgets.QWidget):
    stop_requested = QtCore.Signal()
    signal_chain_changed = QtCore.Signal()
    lockin_sensitivity_verified = QtCore.Signal(float, str)

    AMP_MIN_A = 1e-12
    LIA_MIN_V = 2e-9
    MAX_GATE_VOLTAGE_V = 200.0

    def __init__(self, device_manager: DeviceManager | None = None):
        super().__init__()
        self.conns = Connections()
        self.save_root = SaveRoot()
        self.device_manager = device_manager
        self._scan_thread = None
        self._lockin_sensitivity_from_sr830 = False
        self._sensitivity_panels_bound = False
        self._build()
        QtCore.QTimer.singleShot(0, self._start_scan)
        self._bind_device_manager()

    def _build(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        grp_hw = QtWidgets.QGroupBox("Hardware Addresses")
        form_hw = QtWidgets.QFormLayout(grp_hw)
        style_form_layout(form_hw)
        self.btn_scan = QtWidgets.QPushButton("Scan Hardware")
        self.btn_scan.clicked.connect(self._start_scan)
        self.lbl_scan_status = QtWidgets.QLabel("Click Scan to detect connected instruments.")
        self.lbl_scan_status.setWordWrap(True)
        scan_row = QtWidgets.QHBoxLayout()
        scan_row.setContentsMargins(0, 0, 0, 0)
        scan_row.addWidget(self.btn_scan)
        scan_wrap = QtWidgets.QWidget()
        scan_wrap.setLayout(scan_row)

        self.cbo_g1 = ResourceComboBox()
        self.cbo_g2 = ResourceComboBox()
        self.cbo_g3 = ResourceComboBox()
        self.cbo_g4 = ResourceComboBox()
        self.cbo_g1_mode = SafeComboBox()
        self.cbo_g2_mode = SafeComboBox()
        self.cbo_g3_mode = SafeComboBox()
        self.cbo_g4_mode = SafeComboBox()
        self.cbo_daq = ResourceComboBox()
        self.cbo_mono = ResourceComboBox()
        self.cbo_lockin = ResourceComboBox()
        self.cbo_drive_lockin = ResourceComboBox()
        self.ed_g1 = self.cbo_g1
        self.ed_g2 = self.cbo_g2
        self.ed_g3 = self.cbo_g3
        self.ed_g4 = self.cbo_g4
        self.ed_daq = self.cbo_daq
        self.ed_mono = self.cbo_mono
        self.ed_lockin = self.cbo_lockin
        self.cbo_g1.setCurrentText(self.conns.gate1)
        self.cbo_g2.setCurrentText(self.conns.gate2)
        self.cbo_g3.setCurrentText(self.conns.gate3)
        self.cbo_g4.setCurrentText(self.conns.gate4)
        for value, label in keithley_mode_options():
            self.cbo_g1_mode.addItem(label, value)
            self.cbo_g2_mode.addItem(label, value)
            self.cbo_g3_mode.addItem(label, value)
            self.cbo_g4_mode.addItem(label, value)
        self._set_combo_data(self.cbo_g1_mode, self.conns.gate1_mode)
        self._set_combo_data(self.cbo_g2_mode, self.conns.gate2_mode)
        self._set_combo_data(self.cbo_g3_mode, self.conns.gate3_mode)
        self._set_combo_data(self.cbo_g4_mode, self.conns.gate4_mode)
        self.cbo_daq.setCurrentText(self.conns.daq_dev)
        self.cbo_mono.setCurrentText(self.conns.mono)
        self.cbo_lockin.setCurrentText(self.conns.lockin)
        self.cbo_drive_lockin.setCurrentText(self.conns.drive_lockin)
        for widget in (self.cbo_g1, self.cbo_g2, self.cbo_g3, self.cbo_g4, self.cbo_daq, self.cbo_mono, self.cbo_lockin, self.cbo_drive_lockin, self.cbo_g1_mode, self.cbo_g2_mode, self.cbo_g3_mode, self.cbo_g4_mode):
            widget.currentTextChanged.connect(self._update_reconnect_indicators)

        lbl_g1 = QtWidgets.QLabel("G1 / Vtg:")
        lbl_g2 = QtWidgets.QLabel("G2 / Vbg:")
        lbl_g3 = QtWidgets.QLabel("G3 / Vds:")
        lbl_daq = QtWidgets.QLabel("DAQ:")
        lbl_mono = QtWidgets.QLabel("Mono:")
        lbl_lockin = QtWidgets.QLabel("Lock-in:")
        form_hw.addRow("", scan_wrap)
        form_hw.addRow(lbl_g1, self._make_address_mode_row(self.cbo_g1, self.cbo_g1_mode))
        form_hw.addRow(lbl_g2, self._make_address_mode_row(self.cbo_g2, self.cbo_g2_mode))
        form_hw.addRow(lbl_g3, self._make_address_mode_row(self.cbo_g3, self.cbo_g3_mode))
        form_hw.addRow("G4 / Bias2:", self._make_address_mode_row(self.cbo_g4, self.cbo_g4_mode))
        form_hw.addRow(lbl_daq, self.cbo_daq)
        form_hw.addRow(lbl_mono, self.cbo_mono)
        lbl_lockin.setText("Drag / primary lock-in:")
        form_hw.addRow(lbl_lockin, self.cbo_lockin)
        form_hw.addRow("Drive lock-in:", self.cbo_drive_lockin)
        self.lbl_reconnect_hint = QtWidgets.QLabel("")
        self.lbl_reconnect_hint.setWordWrap(True)
        self.lbl_reconnect_hint.setProperty("role", "warning-hint")
        form_hw.addRow("", self.lbl_reconnect_hint)
        form_hw.addRow("", self.lbl_scan_status)
        self.exp_hw = CollapsibleSection("Hardware Addresses", grp_hw, expanded=False)
        layout.addWidget(self.exp_hw)

        grp_protection = QtWidgets.QGroupBox("Keithley Protection Limits")
        protection_layout = QtWidgets.QVBoxLayout(grp_protection)
        protection_layout.setContentsMargins(8, 14, 8, 8)
        protection_layout.setSpacing(6)
        self._protection_controls: dict[str, tuple[TrimmedDoubleSpinBox, ScientificDoubleSpinBox]] = {}
        self._protection_status_labels: dict[str, QtWidgets.QLabel] = {}
        self._protection_apply_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._pending_protection_apply_names: list[str] = []
        protection_defaults = {
            "g1": (self.conns.gate1_max_voltage_v, self.conns.gate1_current_compliance_a, "G1 / Vtg"),
            "g2": (self.conns.gate2_max_voltage_v, self.conns.gate2_current_compliance_a, "G2 / Vbg"),
            "g3": (self.conns.gate3_max_voltage_v, self.conns.gate3_current_compliance_a, "G3 / Vds"),
            "g4": (self.conns.gate4_max_voltage_v, self.conns.gate4_current_compliance_a, "G4 / Bias2"),
        }
        for name, (max_voltage, current_compliance, title) in protection_defaults.items():
            box = QtWidgets.QGroupBox(title)
            form = QtWidgets.QFormLayout(box)
            style_form_layout(form)
            voltage = TrimmedDoubleSpinBox()
            voltage.setDecimals(9)
            voltage.setRange(1e-3, self.MAX_GATE_VOLTAGE_V)
            voltage.setSingleStep(1.0)
            voltage.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.UpDownArrows)
            voltage.setSuffix(" V")
            voltage.setValue(max_voltage)
            voltage.setToolTip(
                "Maximum Keithley source-voltage range. Type 0.001 to 200 V (at most 110 V on a Keithley 236) or use the arrow buttons, then click Apply."
            )
            current = ScientificDoubleSpinBox()
            current.setDecimals(12)
            current.setRange(1e-9, 1.0)
            current.setValue(current_compliance)
            apply_button = QtWidgets.QPushButton("Apply")
            status = QtWidgets.QLabel("Saved profile applies on connection")
            status.setWordWrap(True)
            status.setProperty("role", "hint")
            form.addRow("Max |source| (V):", voltage)
            form.addRow("Current compliance (A):", current)
            form.addRow("", apply_button)
            form.addRow("", status)
            protection_layout.addWidget(box)
            self._protection_controls[name] = (voltage, current)
            self._protection_status_labels[name] = status
            self._protection_apply_buttons[name] = apply_button
            voltage.editingFinished.connect(self._save_protection_settings)
            current.editingFinished.connect(self._save_protection_settings)
            voltage.editingFinished.connect(lambda n=name: self._on_protection_edited(n))
            current.editingFinished.connect(lambda n=name: self._on_protection_edited(n))
            apply_button.clicked.connect(lambda _checked=False, n=name: self._on_apply_protection(n))
        self.btn_apply_all_protections = QtWidgets.QPushButton("Apply All Connected Keithleys")
        self.btn_apply_all_protections.clicked.connect(self._on_apply_all_protections)
        protection_layout.addWidget(self.btn_apply_all_protections)
        self.lbl_protection_hint = QtWidgets.QLabel(
            "Keithleys connect safely at 0 V with defaults, then apply and verify each saved profile. Limits remain editable after connection."
        )
        self.lbl_protection_hint.setWordWrap(True)
        self.lbl_protection_hint.setProperty("role", "hint")
        protection_layout.addWidget(self.lbl_protection_hint)
        self.exp_protection = CollapsibleSection("Keithley Protection", grp_protection, expanded=False)
        layout.addWidget(self.exp_protection)

        grp_save = QtWidgets.QGroupBox("Save Settings")
        form_save = QtWidgets.QFormLayout(grp_save)
        style_form_layout(form_save)
        self.ed_user = ExpandableLineEdit(self.save_root.user, title="Edit operator")
        self.ed_device_id = ExpandableLineEdit(self.save_root.device_id, title="Edit device ID")
        self.ed_base = ExpandableLineEdit(self.save_root.base, title="Edit data root", directory=True)
        lbl_user = QtWidgets.QLabel("Operator:")
        lbl_device_id = QtWidgets.QLabel("Device ID:")
        lbl_base = QtWidgets.QLabel("Data Root:")
        form_save.addRow(lbl_user)
        form_save.addRow(self.ed_user.field_widget())
        form_save.addRow(lbl_device_id)
        form_save.addRow(self.ed_device_id.field_widget())
        form_save.addRow(lbl_base)
        form_save.addRow(self.ed_base.field_widget())
        self.exp_save = CollapsibleSection("Save Settings", grp_save, expanded=False)
        layout.addWidget(self.exp_save)

        grp_rate = QtWidgets.QGroupBox("Signal Chain")
        form_rate = QtWidgets.QFormLayout(grp_rate)
        self._signal_chain_form = form_rate
        style_form_layout(form_rate)
        self.sp_amp = ScientificDoubleSpinBox()
        self.sp_amp.setDecimals(12)
        self.sp_amp.setRange(self.AMP_MIN_A, 1.0)
        self.sp_amp.setValue(1e-7)
        self.sp_lkn = SafeDoubleSpinBox()
        self.sp_lkn.setDecimals(9)
        self.sp_lkn.setRange(self.LIA_MIN_V, 10.0)
        self.sp_lkn.setSingleStep(0.001)
        self.sp_lkn.setValue(0.1)
        self.sp_amp.valueChanged.connect(self._on_preamp_sensitivity_changed)
        self.sp_lkn.valueChanged.connect(self._on_manual_lockin_sensitivity_changed)
        lbl_amp = QtWidgets.QLabel("SR570 sensitivity (A/V):")
        self.lbl_amp = lbl_amp
        self.lbl_lkn = lbl_lkn = QtWidgets.QLabel("Lock-in sensitivity (V):")
        self.ed_lkn_readback = QtWidgets.QLineEdit('--')
        self.ed_lkn_readback.setObjectName('lockinSensitivityReadback')
        self.ed_lkn_readback.setAccessibleName('Drag lock-in sensitivity readback')
        self.ed_lkn_readback.setReadOnly(True)
        self.btn_refresh_drag_sensitivity = QtWidgets.QPushButton('Refresh')
        self.btn_refresh_drag_sensitivity.setAccessibleName('Refresh Drag lock-in sensitivity')
        primary_field = QtWidgets.QWidget()
        primary_layout = QtWidgets.QHBoxLayout(primary_field)
        primary_layout.setContentsMargins(0, 0, 0, 0)
        primary_layout.addWidget(self.sp_lkn, 1)
        primary_layout.addWidget(self.ed_lkn_readback, 1)
        primary_layout.addWidget(self.btn_refresh_drag_sensitivity)
        self.lbl_lkn_source = QtWidgets.QLabel("Manual value")
        self.lbl_lkn_source.setWordWrap(True)
        self.lbl_lkn_source.setProperty("role", "hint")
        self.lbl_amp_status = QtWidgets.QLabel()
        self.lbl_amp_status.setWordWrap(True)
        self.lbl_amp_status.setProperty("role", "success-hint")
        form_rate.addRow(lbl_amp, self.sp_amp)
        form_rate.addRow("", self.lbl_amp_status)
        form_rate.addRow(lbl_lkn, primary_field)
        form_rate.addRow("", self.lbl_lkn_source)
        self.drive_sensitivity_row = QtWidgets.QWidget()
        self.ed_drive_lkn_readback = QtWidgets.QLineEdit('--')
        self.ed_drive_lkn_readback.setObjectName('lockin_driveSensitivityReadback')
        self.ed_drive_lkn_readback.setAccessibleName('Drive lock-in sensitivity readback')
        self.ed_drive_lkn_readback.setReadOnly(True)
        self.btn_refresh_drive_sensitivity = QtWidgets.QPushButton('Refresh')
        self.btn_refresh_drive_sensitivity.setAccessibleName('Refresh Drive lock-in sensitivity')
        drive_layout = QtWidgets.QHBoxLayout(self.drive_sensitivity_row)
        drive_layout.setContentsMargins(0, 0, 0, 0)
        drive_layout.addWidget(self.ed_drive_lkn_readback, 1)
        drive_layout.addWidget(self.btn_refresh_drive_sensitivity)
        self.lbl_drive_lkn_source = QtWidgets.QLabel('Not read - refresh Drive panel')
        self.lbl_drive_lkn_source.setWordWrap(True)
        self.lbl_drive_lkn_source.setProperty('role', 'hint')
        form_rate.addRow('Drive sensitivity:', self.drive_sensitivity_row)
        form_rate.addRow('', self.lbl_drive_lkn_source)
        for field in (self.ed_lkn_readback, self.ed_drive_lkn_readback):
            field.setToolTip('Last instrument voltage range readback. Change Sensitivity in the corresponding Lock-in panel; each run reads both ranges again.')
        self.ed_ac_contact = ExpandableLineEdit(title="Edit AC contact label")
        self.ed_ac_contact.setMaxLength(40)
        self.ed_ac_contact.setPlaceholderText("e.g. MoTe2E2 (optional)")
        self.ed_ac_contact.setToolTip("AC excitation contact label. Does not change instrument connections. Output amplitude comes from Lock-in Sine Out.")
        form_rate.addRow(QtWidgets.QLabel("AC contact:"))
        form_rate.addRow(self.ed_ac_contact.field_widget())
        self.ed_ac_contact.textEdited.connect(self._on_ac_contact_edited)
        self.sp_ac_ratio = TrimmedDoubleSpinBox()
        self.sp_ac_ratio.setDecimals(9)
        self.sp_ac_ratio.setRange(0, 1e6)
        self.sp_ac_ratio.setSpecialValueText("Not specified")
        self.sp_ac_ratio.setToolTip("User estimate: sample-side AC voltage / Lock-in output voltage. Use the same amplitude convention on both sides. Set 0 to clear; no default ratio is assumed.")
        self.sp_ac_ratio.valueChanged.connect(self._on_ac_ratio_edited)
        form_rate.addRow("AC voltage ratio (estimate):", self.sp_ac_ratio)
        self.lbl_ac_estimate = QtWidgets.QLabel("Sample AC estimate: ratio not specified")
        self.lbl_ac_estimate.setWordWrap(True)
        self.lbl_ac_estimate.setProperty("role", "hint")
        form_rate.addRow("", self.lbl_ac_estimate)
        self.drag_drive_settings = DragDriveSettings()
        self.drag_drive_settings.changed.connect(self._update_sensitivity_mode)
        self.drag_drive_settings.changed.connect(self.signal_chain_changed.emit)
        form_rate.addRow(self.drag_drive_settings)
        self.exp_signal_chain = CollapsibleSection("Signal Chain", grp_rate, expanded=False)
        layout.addWidget(self.exp_signal_chain)
        self._update_preamp_status(flash=False)
        self._update_sensitivity_mode()

        grp_conn = QtWidgets.QGroupBox("Connections")
        lay_conn = QtWidgets.QVBoxLayout(grp_conn)
        lay_conn.setContentsMargins(10, 18, 10, 10)
        lay_conn.setSpacing(8)
        row_conn = QtWidgets.QVBoxLayout()
        row_conn.setSpacing(6)
        self.btn_connect_all = QtWidgets.QPushButton("Connect All")
        self.btn_disconnect_all = QtWidgets.QPushButton("Disconnect All")
        row_conn.addWidget(self.btn_connect_all)
        row_conn.addWidget(self.btn_disconnect_all)
        lay_conn.addLayout(row_conn)
        status_row = QtWidgets.QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(6)
        self.lbl_connection_status = QtWidgets.QLabel("Ready")
        self.lbl_connection_status.setProperty("role", "hint")
        self.btn_connection_details = QtWidgets.QToolButton()
        self.btn_connection_details.setText("Details")
        self.btn_connection_details.setAutoRaise(True)
        self.btn_connection_details.setProperty("role", "status-detail")
        self.btn_connection_details.clicked.connect(self._show_connection_details)
        self.btn_connection_details.hide()
        status_row.addWidget(self.lbl_connection_status, 1)
        status_row.addWidget(self.btn_connection_details)
        self._connection_detail = "Connect hardware from here. Tabs will reuse the same sessions."
        self.dock_status_panel = StatusPanel(["g1", "g2", "g3", "g4", "daq", "mono", "lockin", "lockin_drive"], columns=1)
        lay_conn.addLayout(status_row)
        lay_conn.addWidget(self.dock_status_panel)
        self.exp_connections = CollapsibleSection("Connections", grp_conn, expanded=True)
        layout.addWidget(self.exp_connections)

        grp_manual = QtWidgets.QGroupBox("Manual Controls")
        form_manual = QtWidgets.QFormLayout(grp_manual)
        style_form_layout(form_manual)
        self.sp_manual_step = SafeDoubleSpinBox()
        self.sp_manual_step.setDecimals(3)
        self.sp_manual_step.setRange(0.001, 1.0)
        self.sp_manual_step.setValue(0.1)
        self.sp_manual_step.setSuffix(" V")
        self.sp_manual_step.setToolTip("Relative change per click; larger changes retain the safe ramp step limits.")
        form_manual.addRow("Step size:", self.sp_manual_step)
        self.sp_manual_g1 = SafeDoubleSpinBox()
        self.sp_manual_g2 = SafeDoubleSpinBox()
        self.sp_manual_g3 = SafeDoubleSpinBox()
        self.sp_manual_g4 = SafeDoubleSpinBox()
        for spinbox in (self.sp_manual_g1, self.sp_manual_g2, self.sp_manual_g3, self.sp_manual_g4):
            configure_volt_spinbox(spinbox, 0.0)
        self.btn_manual_g1_set = QtWidgets.QPushButton("Ramp")
        self.btn_manual_g2_set = QtWidgets.QPushButton("Ramp")
        self.btn_manual_g3_set = QtWidgets.QPushButton("Ramp")
        self.btn_manual_g4_set = QtWidgets.QPushButton("Ramp")
        self.btn_manual_g1_zero = QtWidgets.QPushButton("Zero")
        self.btn_manual_g2_zero = QtWidgets.QPushButton("Zero")
        self.btn_manual_g3_zero = QtWidgets.QPushButton("Zero")
        self.btn_manual_g4_zero = QtWidgets.QPushButton("Zero")
        self._manual_gate_controls = {
            "g1": (self.sp_manual_g1, self.btn_manual_g1_set, self.btn_manual_g1_zero),
            "g2": (self.sp_manual_g2, self.btn_manual_g2_set, self.btn_manual_g2_zero),
            "g3": (self.sp_manual_g3, self.btn_manual_g3_set, self.btn_manual_g3_zero),
            "g4": (self.sp_manual_g4, self.btn_manual_g4_set, self.btn_manual_g4_zero),
        }
        self._manual_gate_dirty = {name: False for name in self._manual_gate_controls}
        for name, (spinbox, set_button, zero_button) in self._manual_gate_controls.items():
            set_button.clicked.connect(lambda _checked=False, sb=spinbox: self._on_manual_gate_ramp(sb))
            zero_button.clicked.connect(lambda _checked=False, sb=spinbox: self._on_manual_gate_zero(sb))
            spinbox.valueChanged.connect(lambda _value, n=name: self._mark_manual_gate_dirty(n))
            spinbox.lineEdit().textEdited.connect(lambda _text, n=name: self._mark_manual_gate_dirty(n))
            spinbox.lineEdit().returnPressed.connect(lambda sb=spinbox: self._on_manual_gate_ramp(sb))

        self.sp_manual_wavelength = SafeDoubleSpinBox()
        self.sp_manual_wavelength.setDecimals(3)
        self.sp_manual_wavelength.setRange(200.0, 2000.0)
        self.sp_manual_wavelength.setValue(633.0)
        self.btn_manual_wavelength = QtWidgets.QPushButton("Go")
        self.btn_manual_wavelength.clicked.connect(self._on_manual_wavelength_move)

        lbl_manual_wavelength = QtWidgets.QLabel("Mono (nm):")
        self._manual_gate_step_buttons: dict[str, tuple[QtWidgets.QPushButton, QtWidgets.QPushButton]] = {}
        self._manual_gate_read_buttons: dict[str, QtWidgets.QPushButton] = {}
        self.gate_readback_labels: dict[str, dict[str, QtWidgets.QLabel]] = {}
        for name, title in (("g1", "G1 / Vtg"), ("g2", "G2 / Vbg"), ("g3", "G3 / Vds"), ("g4", "G4 / Bias2")):
            form_manual.addRow(self._make_gate_control_card(name, title))
        self.sp_manual_step.valueChanged.connect(self._update_manual_step_labels)
        self._update_manual_step_labels()
        self._manual_daq_controls: dict[int, tuple[SafeDoubleSpinBox, QtWidgets.QPushButton, QtWidgets.QPushButton, QtWidgets.QLabel]] = {}
        for ao_index in (0, 1):
            spinbox = SafeDoubleSpinBox()
            spinbox.setDecimals(6)
            spinbox.setRange(-10.0, 10.0)
            spinbox.setSingleStep(0.05)
            ramp_button = QtWidgets.QPushButton("Ramp")
            zero_button = QtWidgets.QPushButton("Zero")
            state_label = QtWidgets.QLabel("Disconnected")
            state_label.setWordWrap(True)
            state_label.setProperty("role", "hint")
            ramp_button.clicked.connect(
                lambda _checked=False, index=ao_index: self._on_manual_daq_ramp(index)
            )
            zero_button.clicked.connect(
                lambda _checked=False, index=ao_index: self._on_manual_daq_zero(index)
            )
            self._manual_daq_controls[ao_index] = (spinbox, ramp_button, zero_button, state_label)
            form_manual.addRow(
                f"DAQ AO{ao_index} (V):",
                self._make_manual_control_row(spinbox, ramp_button, zero_button),
            )
            form_manual.addRow("", state_label)
        self.lbl_daq_manual_hint = QtWidgets.QLabel(
            "Connecting reads and preserves existing AO voltages. Use Ramp or Zero for controlled changes."
        )
        self.lbl_daq_manual_hint.setWordWrap(True)
        self.lbl_daq_manual_hint.setProperty("role", "hint")
        self.lbl_daq_manual_hint.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        form_manual.addRow("DAQ Safety:", self.lbl_daq_manual_hint)
        form_manual.addRow(lbl_manual_wavelength, self._make_manual_control_row(self.sp_manual_wavelength, self.btn_manual_wavelength))
        readback_footer = QtWidgets.QWidget()
        readback_footer_layout = QtWidgets.QHBoxLayout(readback_footer)
        readback_footer_layout.setContentsMargins(0, 0, 0, 0)
        readback_footer_layout.setSpacing(6)
        self.btn_read_gate_currents = QtWidgets.QPushButton("Read All Gates")
        self.btn_read_gate_currents.clicked.connect(self._on_read_gate_currents)
        self.lbl_gate_readback_status = QtWidgets.QLabel("Not read yet")
        self.lbl_gate_readback_status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_gate_readback_status.setProperty("role", "hint")
        self.lbl_gate_readback_status.setWordWrap(True)
        self.lbl_gate_readback_status.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        readback_footer_layout.addWidget(self.btn_read_gate_currents)
        readback_footer_layout.addWidget(self.lbl_gate_readback_status, 1)
        form_manual.addRow(readback_footer)
        self.lbl_manual_hint = QtWidgets.QLabel(
            "Connect a gate in 2-wire voltage-source mode to enable it. Gate moves are ramped; Zero safely ramps the current source setpoint to 0 V."
        )
        self.lbl_manual_hint.setWordWrap(True)
        self.lbl_manual_hint.setProperty("role", "hint")
        self.lbl_manual_hint.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.lbl_manual_hint.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.lbl_manual_hint.setFixedHeight(self.lbl_manual_hint.fontMetrics().lineSpacing() * 4 + 8)
        self.lbl_manual_hint.setToolTip(self.lbl_manual_hint.text())
        form_manual.addRow("", self.lbl_manual_hint)
        self.exp_manual = CollapsibleSection("Manual Controls", grp_manual, expanded=True)
        layout.addWidget(self.exp_manual)

        sep = QtWidgets.QFrame()
        sep.setProperty("role", "separator")
        sep.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        layout.addWidget(sep)

        self.btn_stop = QtWidgets.QPushButton("STOP / ZERO ALL")
        self.btn_stop.setProperty("role", "danger")
        self.btn_stop.setMinimumHeight(44)
        self.btn_stop.clicked.connect(self.stop_requested.emit)
        layout.addWidget(self.btn_stop)
        layout.addStretch()

        for widget in [self.cbo_g1, self.cbo_g2, self.cbo_g3, self.cbo_g4, self.cbo_g1_mode, self.cbo_g2_mode, self.cbo_g3_mode, self.cbo_g4_mode, self.cbo_daq, self.cbo_mono, self.cbo_lockin, self.cbo_drive_lockin, self.ed_user, self.ed_device_id, self.ed_base]:
            set_standard_input_height(widget, 26)
            widget.setMinimumWidth(0)
            widget.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)

        protection_widgets = [widget for controls in self._protection_controls.values() for widget in controls]
        daq_widgets = [controls[0] for controls in self._manual_daq_controls.values()]
        for widget in (self.sp_amp, self.sp_lkn, self.sp_manual_g1, self.sp_manual_g2, self.sp_manual_g3, self.sp_manual_g4, self.sp_manual_wavelength, *protection_widgets, *daq_widgets):
            widget.setMinimumWidth(0)
            widget.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)

        apply_tooltip("Scan VISA, DAQ, and serial resources and refresh the address lists.", self.btn_scan)
        apply_tooltip("Address used for the top-gate instrument session.", lbl_g1, self.cbo_g1)
        apply_tooltip("Address used for the back-gate instrument session.", lbl_g2, self.cbo_g2)
        apply_tooltip("Address used when a tab drives Vds from a Keithley source.", lbl_g3, self.cbo_g3)
        apply_tooltip("Choose whether this Keithley should be configured as a 2-wire voltage source or a 4-wire ohms meter after connection. A Keithley 236 supports only the 2-wire voltage source.", self.cbo_g1_mode, self.cbo_g2_mode, self.cbo_g3_mode)
        for voltage, current in self._protection_controls.values():
            apply_tooltip("Maximum absolute voltage the app may program on this Keithley.", voltage)
            apply_tooltip("Hardware current compliance used while this Keithley sources voltage.", current)
        apply_tooltip("DAQ device used for current acquisition and any NI AO-based Vds output.", lbl_daq, self.cbo_daq)
        apply_tooltip("Monochromator / serial resource used by the Photocurrent tab.", lbl_mono, self.cbo_mono)
        apply_tooltip("GPIB resource for the SR830 or SR850 lock-in amplifier control panel.", lbl_lockin, self.cbo_lockin)
        apply_tooltip("Operator name added to the save path.", lbl_user, self.ed_user)
        apply_tooltip("Device identifier added to the save path.", lbl_device_id, self.ed_device_id)
        apply_tooltip("Root folder where all CSV output is stored.", lbl_base, self.ed_base)
        apply_tooltip("Pre-amp sensitivity shown on the amplifier front panel, entered in amps.", lbl_amp, self.sp_amp)
        apply_tooltip("Lock-in voltage sensitivity used for Ids_X/Ids_Y scaling. When an SR830 or SR850 is connected, this is read-only and updated from SENS?. Change the instrument range in the Lock-in panel.", lbl_lkn, self.sp_lkn, self.lbl_lkn_source)
        apply_tooltip("Open all configured hardware sessions so tabs can reuse them.", self.btn_connect_all)
        apply_tooltip("Close all instrument sessions managed by the dock.", self.btn_disconnect_all)
        for name, (spinbox, ramp_button, _zero_button) in self._manual_gate_controls.items():
            apply_tooltip("Ramp this gate from its current source setpoint to the requested voltage.", spinbox, ramp_button)
            down_button, up_button = self._manual_gate_step_buttons[name]
            apply_tooltip("Decrease the source setpoint by the selected step; continuous clicks are combined.", down_button)
            apply_tooltip("Increase the source setpoint by the selected step; continuous clicks are combined.", up_button)
            apply_tooltip("Read this gate's set voltage, measured voltage, current, and compliance state.", self._manual_gate_read_buttons[name])
        apply_tooltip("Safely ramp this gate from its current source setpoint to 0 V.", self.btn_manual_g1_zero, self.btn_manual_g2_zero, self.btn_manual_g3_zero, self.btn_manual_g4_zero)
        for ao_index, (spinbox, ramp_button, zero_button, state_label) in self._manual_daq_controls.items():
            apply_tooltip(f"Safely ramp only DAQ AO{ao_index}; other AO channels remain unchanged.", spinbox, ramp_button)
            apply_tooltip(f"Safely ramp DAQ AO{ao_index} to 0 V.", zero_button)
            apply_tooltip("Last held command and independently measured AO readback.", state_label)
        apply_tooltip("Move the connected monochromator to this wavelength.", lbl_manual_wavelength, self.sp_manual_wavelength, self.btn_manual_wavelength)
        apply_tooltip("Read all connected gates now.", self.btn_read_gate_currents)
        apply_tooltip("Immediately request stop and ramp outputs back to 0 V where supported.", self.btn_stop)
        for combo in (self.cbo_g1_mode, self.cbo_g2_mode, self.cbo_g3_mode, self.cbo_g4_mode):
            combo.currentIndexChanged.connect(self._update_protection_controls)
        self._update_protection_controls()
        self._update_manual_controls()

    def get_rates(self):
        verified = self.refresh_lockin_sensitivity_from_session()
        if (
            self.device_manager is not None
            and self.device_manager.is_connected("lockin")
            and not verified
        ):
            raise RuntimeError(
                "The connected lock-in sensitivity could not be verified. "
                "The run was not started because using a saved value could produce incorrect current data."
            )
        preamp_sensitivity_a = max(float(self.sp_amp.value()), self.AMP_MIN_A)
        lockin_sensitivity_v = max(float(self.sp_lkn.value()), self.LIA_MIN_V)
        return preamp_gain_v_per_a(preamp_sensitivity_a), sr830_xy_output_gain(lockin_sensitivity_v)

    def signal_chain_values(self) -> dict[str, float | str]:
        return {
            "drag_drive": self.drag_drive_settings.configuration(),
            "ac_contact": self.ed_ac_contact.text().strip(),
            "ac_voltage_ratio": self.sp_ac_ratio.value() or None,
            "lockin_sensitivity_v": max(float(self.sp_lkn.value()), self.LIA_MIN_V),
            "preamp_sensitivity_a": max(float(self.sp_amp.value()), self.AMP_MIN_A),
            "lockin_sensitivity_source": (
                "connected lock-in" if self._lockin_sensitivity_from_sr830 else "saved/manual"
            ),
            "preamp_sensitivity_source": "manual calibration",
        }

    def _on_ac_contact_edited(self, *_args):
        settings = get_app_settings()
        settings.setValue("signal_chain/ac_contact", self.ed_ac_contact.text().strip())
        self.signal_chain_changed.emit()

    def _on_ac_ratio_edited(self, *_args):
        settings = get_app_settings()
        settings.setValue("signal_chain/ac_voltage_ratio", self.sp_ac_ratio.value())
        self.update_ac_voltage_estimate(getattr(self, "_ac_sine_out_v", None))
        self.signal_chain_changed.emit()

    def update_ac_voltage_estimate(self, sine_out_v):
        self._ac_sine_out_v = sine_out_v
        ratio = self.sp_ac_ratio.value() or None
        source = self.drag_drive_settings.configuration()['excitation_source']
        value = sample_ac_voltage_estimate({'excitation_source': source, 'ac_voltage_ratio': ratio,
            'lockin_settings': {'values': {'sine_out_v': sine_out_v}}})
        if ratio is None:
            text = "Sample AC estimate: ratio not specified"
        elif source != "primary":
            text = "Sample AC estimate unavailable for external or unspecified excitation"
        elif value is None:
            text = "Sample AC estimate: Sine Out unavailable"
        else:
            text = f"Sample AC estimate: {engineering_value(value, 'V')} (Sine Out x {ratio:g}; user estimate, not measured)"
        self.lbl_ac_estimate.setText(text)

    def set_lockin_sensitivity_from_sr830(self, sensitivity_v: float, label: str = ""):
        try:
            sensitivity_v = float(sensitivity_v)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(sensitivity_v) or sensitivity_v <= 0.0:
            return False
        previous = self.sp_lkn.blockSignals(True)
        try:
            self.sp_lkn.setValue(max(sensitivity_v, self.LIA_MIN_V))
        finally:
            self.sp_lkn.blockSignals(previous)
        self._lockin_sensitivity_from_sr830 = True
        self.ed_lkn_readback.setText(engineering_value(sensitivity_v, 'V', ' '))
        self._set_sensitivity_source('lockin', 'Instrument readback')
        self.lbl_lkn_source.setToolTip("")
        self._save_signal_chain_settings()
        self.lockin_sensitivity_verified.emit(sensitivity_v, label)
        return True

    def bind_lockin_panels(self, primary, drive):
        """Reuse each panel's asynchronous worker; no VISA reads for rendering."""
        primary.sensitivity_read.connect(self.set_lockin_sensitivity_from_sr830)
        self.lockin_sensitivity_verified.connect(primary.set_verified_sensitivity)
        drive.sensitivity_read.connect(self.set_drive_lockin_sensitivity)
        for name, panel, button in (
            ('lockin', primary, self.btn_refresh_drag_sensitivity),
            ('lockin_drive', drive, self.btn_refresh_drive_sensitivity),
        ):
            panel.sensitivity_invalidated.connect(
                lambda reason, role=name: self.invalidate_lockin_sensitivity(role, reason))
            button.clicked.connect(panel.refresh_panel)
        self._sensitivity_panels_bound = True
        self._update_sensitivity_controls()

    def set_drive_lockin_sensitivity(self, sensitivity_v: float, label: str = ''):
        try:
            value = float(sensitivity_v)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value) or value <= 0:
            return False
        self.ed_drive_lkn_readback.setText(engineering_value(value, 'V', ' '))
        self._set_sensitivity_source('lockin_drive', 'Instrument readback')
        return True

    def invalidate_lockin_sensitivity(self, name, reason):
        field = self.ed_lkn_readback if name == 'lockin' else self.ed_drive_lkn_readback
        field.setText('--')
        self._set_sensitivity_source(name, reason, warning=True)

    def _set_sensitivity_source(self, name, message, warning=False):
        manager = self.device_manager
        connections = manager.connections if manager is not None else self.conns
        address = manager.connected_address(name) if manager is not None else ''
        address = address or getattr(connections, 'lockin' if name == 'lockin' else 'drive_lockin')
        label = self.lbl_lkn_source if name == 'lockin' else self.lbl_drive_lkn_source
        label.setText(f'{address}\n{message}')
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setToolTip(message)
        label.setProperty('role', 'warning-hint' if warning else 'hint')
        label.style().unpolish(label)
        label.style().polish(label)

    def _update_sensitivity_mode(self, *_args):
        config = self.drag_drive_settings.configuration()
        dual = config['enabled']
        self._signal_chain_form.setRowVisible(self.lbl_amp, config['mode'] != 'single_drive')
        self._signal_chain_form.setRowVisible(self.lbl_amp_status, config['mode'] != 'single_drive')
        self.update_ac_voltage_estimate(getattr(self, '_ac_sine_out_v', None))
        self.lbl_lkn.setText('Drag sensitivity:' if dual else 'Lock-in sensitivity (V):')
        self.sp_lkn.setVisible(not dual)
        self.ed_lkn_readback.setVisible(dual)
        self.btn_refresh_drag_sensitivity.setVisible(dual)
        self._signal_chain_form.setRowVisible(self.drive_sensitivity_row, dual)
        self._signal_chain_form.setRowVisible(self.lbl_drive_lkn_source, dual)
        self._update_sensitivity_controls()

    def _update_sensitivity_controls(self, *_args):
        manager = self.device_manager
        for name, button in (('lockin', self.btn_refresh_drag_sensitivity),
                             ('lockin_drive', self.btn_refresh_drive_sensitivity)):
            button.setEnabled(bool(self._sensitivity_panels_bound and manager is not None
                                   and manager.is_connected(name) and not manager.is_busy()
                                   and not manager.is_in_use(name)))

    def refresh_lockin_sensitivity_from_session(self) -> bool:
        if self.device_manager is None or not self.device_manager.is_connected("lockin"):
            if not self._lockin_sensitivity_from_sr830:
                self._set_lockin_sensitivity_source("Manual value")
            return False
        session = self.device_manager.get_session("lockin")
        if session is None:
            return False
        try:
            settings = session.read_sensitivity() if hasattr(session, "read_sensitivity") else session.read_settings()
            index = int(settings.get("sensitivity"))
        except Exception as ex:
            self.invalidate_lockin_sensitivity('lockin', 'Read failed; unverified - refresh Drag panel')
            self.lbl_lkn_source.setToolTip(str(ex))
            return False
        if settings.get('input_config', 0) not in (0, 1):
            self.invalidate_lockin_sensitivity('lockin', 'Voltage input required (A or A-B); sensitivity is not a voltage range')
            return False
        sensitivity_v = settings.get("sensitivity_v")
        if sensitivity_v is None:
            sensitivity_v = sensitivity_value(index, use_current=False)
        if sensitivity_v is None:
            self.invalidate_lockin_sensitivity('lockin', 'Sensitivity unknown; unverified - refresh Drag panel')
            return False
        label = str(settings.get("sensitivity_label") or "")
        if not label:
            label = SENSITIVITY_LABELS[index] if 0 <= index < len(SENSITIVITY_LABELS) else f"Code {index}"
        return self.set_lockin_sensitivity_from_sr830(float(sensitivity_v), label)

    def _on_manual_lockin_sensitivity_changed(self, *_args):
        self._lockin_sensitivity_from_sr830 = False
        self.ed_lkn_readback.setText('--')
        self._set_lockin_sensitivity_source("Manual value")
        self._save_signal_chain_settings()

    def _on_preamp_sensitivity_changed(self, *_args):
        self._save_signal_chain_settings()
        self._update_preamp_status(flash=True)

    def _update_preamp_status(self, *, flash: bool):
        sensitivity = max(float(self.sp_amp.value()), self.AMP_MIN_A)
        gain = 1.0 / sensitivity
        self.lbl_amp_status.setText(
            f"Active: {engineering_value(sensitivity, 'A', ' ')} - saved; "
            f"gain {engineering_value(gain, 'V/A', ' ')}"
        )
        self.lbl_amp_status.setToolTip(
            "This valid manual pre-amplifier calibration is saved and will be used for data scaling, filenames, and metadata."
        )
        if not flash:
            return
        self.sp_amp.setProperty("accepted", True)
        self.sp_amp.style().unpolish(self.sp_amp)
        self.sp_amp.style().polish(self.sp_amp)
        QtCore.QTimer.singleShot(700, self._clear_preamp_acceptance_flash)

    def _clear_preamp_acceptance_flash(self):
        self.sp_amp.setProperty("accepted", None)
        self.sp_amp.style().unpolish(self.sp_amp)
        self.sp_amp.style().polish(self.sp_amp)

    def _set_lockin_sensitivity_source(self, text: str, warning: bool = False):
        if not hasattr(self, "lbl_lkn_source"):
            return
        self.lbl_lkn_source.setText(text)
        self.lbl_lkn_source.setProperty("role", "warning-hint" if warning else "hint")
        self.lbl_lkn_source.style().unpolish(self.lbl_lkn_source)
        self.lbl_lkn_source.style().polish(self.lbl_lkn_source)

    def _make_address_mode_row(self, address_widget: QtWidgets.QWidget, mode_widget: QtWidgets.QWidget) -> QtWidgets.QWidget:
        wrap = QtWidgets.QWidget()
        row = QtWidgets.QVBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(address_widget)
        row.addWidget(mode_widget)
        return wrap

    def _make_gate_control_card(self, name: str, title: str) -> QtWidgets.QGroupBox:
        spinbox, ramp_button, zero_button = self._manual_gate_controls[name]
        zero_button.setText("0 V")
        card = QtWidgets.QGroupBox(title)
        card.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        layout = QtWidgets.QVBoxLayout(card)
        layout.setContentsMargins(8, 14, 8, 8)
        layout.setSpacing(5)

        measured_voltage = QtWidgets.QLabel("Voltage: --")
        current = QtWidgets.QLabel("Current: --")
        measured_voltage.setProperty("role", "hint")
        current.setProperty("role", "hint")
        live_row = QtWidgets.QHBoxLayout()
        live_row.addWidget(measured_voltage)
        live_row.addStretch(1)
        live_row.addWidget(current)
        layout.addLayout(live_row)

        set_voltage = QtWidgets.QLabel("Set: --")
        max_voltage = QtWidgets.QLabel("Max: --")
        compliance = QtWidgets.QLabel("Limit: --")
        mode = QtWidgets.QLabel("--")
        for label in (set_voltage, max_voltage, compliance, mode):
            label.setProperty("role", "hint")
        state_row = QtWidgets.QHBoxLayout()
        state_row.addWidget(set_voltage)
        state_row.addStretch(1)
        state_row.addWidget(max_voltage)
        state_row.addWidget(compliance)
        mode.hide()
        layout.addLayout(state_row)

        target_row = QtWidgets.QHBoxLayout()
        target_row.setSpacing(4)
        target_row.addWidget(QtWidgets.QLabel("Target:"))
        target_row.addWidget(spinbox, 1)
        target_row.addWidget(ramp_button)
        layout.addLayout(target_row)

        down_button = QtWidgets.QPushButton("Ã¢â€“Â¼ -0.1")
        read_button = QtWidgets.QPushButton("Read")
        up_button = QtWidgets.QPushButton("Ã¢â€“Â² +0.1")
        step_row = QtWidgets.QHBoxLayout()
        step_row.setSpacing(4)
        for button in (down_button, read_button, up_button, zero_button):
            button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
            step_row.addWidget(button)
        layout.addLayout(step_row)

        down_button.clicked.connect(lambda _checked=False, n=name: self._on_manual_gate_step(n, -self.sp_manual_step.value()))
        read_button.clicked.connect(lambda _checked=False, n=name: self._on_read_gate(n))
        up_button.clicked.connect(lambda _checked=False, n=name: self._on_manual_gate_step(n, self.sp_manual_step.value()))
        self._manual_gate_step_buttons[name] = (down_button, up_button)
        self._manual_gate_read_buttons[name] = read_button
        self.gate_readback_labels[name] = {
            "set_voltage": set_voltage,
            "max_voltage": max_voltage,
            "measured_voltage": measured_voltage,
            "current": current,
            "compliance": compliance,
            "mode": mode,
        }
        return card

    def _make_manual_control_row(self, spinbox: QtWidgets.QWidget, *buttons: QtWidgets.QPushButton) -> QtWidgets.QWidget:
        wrap = QtWidgets.QWidget()
        if len(buttons) == 1:
            row = QtWidgets.QHBoxLayout(wrap)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            row.addWidget(spinbox, 1)
            row.addWidget(buttons[0])
            return wrap

        column = QtWidgets.QVBoxLayout(wrap)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        column.addWidget(spinbox)
        actions = QtWidgets.QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        for button in buttons:
            button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
            actions.addWidget(button)
        column.addLayout(actions)
        return wrap

    def _set_combo_data(self, combo: QtWidgets.QComboBox, value: str):
        idx = combo.findData(value)
        combo.setCurrentIndex(idx if idx >= 0 else 0)

    def to_models(self) -> Tuple[Connections, SaveRoot, bool]:
        c = Connections(
            gate1=self.cbo_g1.current_address(),
            gate2=self.cbo_g2.current_address(),
            gate3=self.cbo_g3.current_address(),
            gate4=self.cbo_g4.current_address(),
            gate1_mode=self.cbo_g1_mode.currentData(),
            gate2_mode=self.cbo_g2_mode.currentData(),
            gate3_mode=self.cbo_g3_mode.currentData(),
            gate4_mode=self.cbo_g4_mode.currentData(),
            gate1_max_voltage_v=float(self._protection_controls["g1"][0].value()),
            gate2_max_voltage_v=float(self._protection_controls["g2"][0].value()),
            gate3_max_voltage_v=float(self._protection_controls["g3"][0].value()),
            gate4_max_voltage_v=float(self._protection_controls["g4"][0].value()),
            gate1_current_compliance_a=float(self._protection_controls["g1"][1].value()),
            gate2_current_compliance_a=float(self._protection_controls["g2"][1].value()),
            gate3_current_compliance_a=float(self._protection_controls["g3"][1].value()),
            gate4_current_compliance_a=float(self._protection_controls["g4"][1].value()),
            daq_dev=self.cbo_daq.current_address(),
            mono=self.cbo_mono.current_address(),
            lockin=self.cbo_lockin.current_address(),
            drive_lockin=self.cbo_drive_lockin.current_address(),
            drag_drive_enabled=self.drag_drive_settings.configuration()["enabled"],
        )
        s = SaveRoot(user=self.ed_user.text(), device_id=self.ed_device_id.text(), base=self.ed_base.text())
        return c, s, True

    def save_settings(self):
        s = get_app_settings()
        s.setValue("manual/step_v", self.sp_manual_step.value())
        s.setValue("addr/g1", self.cbo_g1.current_address())
        s.setValue("addr/g2", self.cbo_g2.current_address())
        s.setValue("addr/g3", self.cbo_g3.current_address())
        s.setValue("addr/g4", self.cbo_g4.current_address())
        s.setValue("mode/g1", self.cbo_g1_mode.currentData())
        s.setValue("mode/g2", self.cbo_g2_mode.currentData())
        s.setValue("mode/g3", self.cbo_g3_mode.currentData())
        s.setValue("mode/g4", self.cbo_g4_mode.currentData())
        for name, (voltage, current) in self._protection_controls.items():
            s.setValue(f"protection/{name}/max_voltage_v", float(voltage.value()))
            s.setValue(f"protection/{name}/current_compliance_a", float(current.value()))
        s.setValue("addr/daq", self.cbo_daq.current_address())
        s.setValue("addr/mono", self.cbo_mono.current_address())
        s.setValue("addr/lockin", self.cbo_lockin.current_address())
        s.setValue("addr/drive_lockin", self.cbo_drive_lockin.current_address())
        s.setValue("path/user", self.ed_user.text())
        s.setValue("path/device_id", self.ed_device_id.text())
        s.setValue("path/base", self.ed_base.text())
        s.setValue("rates/amp", float(self.sp_amp.value()))
        s.setValue("rates/lkn", float(self.sp_lkn.value()))
        s.setValue("signal_chain/ac_contact", self.ed_ac_contact.text().strip())
        s.setValue("signal_chain/ac_voltage_ratio", self.sp_ac_ratio.value())
        s.sync()

    def _save_protection_settings(self, *_args):
        if not hasattr(self, "_protection_controls"):
            return
        s = get_app_settings()
        for name, (voltage, current) in self._protection_controls.items():
            s.setValue(f"protection/{name}/max_voltage_v", float(voltage.value()))
            s.setValue(f"protection/{name}/current_compliance_a", float(current.value()))
        s.sync()

    def _save_signal_chain_settings(self, *_args):
        """Persist signal-chain values as soon as an operator changes them."""
        s = get_app_settings()
        s.setValue("rates/amp", float(self.sp_amp.value()))
        s.setValue("rates/lkn", float(self.sp_lkn.value()))
        s.sync()
        self.signal_chain_changed.emit()

    def load_settings(self):
        s = get_app_settings()
        self.sp_manual_step.setValue(float(s.value("manual/step_v", 0.1)))
        self.cbo_g1.setCurrentText(str(s.value("addr/g1", self.conns.gate1)))
        self.cbo_g2.setCurrentText(str(s.value("addr/g2", self.conns.gate2)))
        self.cbo_g3.setCurrentText(str(s.value("addr/g3", self.conns.gate3)))
        self.cbo_g4.setCurrentText(str(s.value("addr/g4", self.conns.gate4)))
        self._set_combo_data(self.cbo_g1_mode, str(s.value("mode/g1", self.conns.gate1_mode)))
        self._set_combo_data(self.cbo_g2_mode, str(s.value("mode/g2", self.conns.gate2_mode)))
        self._set_combo_data(self.cbo_g3_mode, str(s.value("mode/g3", self.conns.gate3_mode)))
        self._set_combo_data(self.cbo_g4_mode, str(s.value("mode/g4", self.conns.gate4_mode)))
        for index, name in enumerate(("g1", "g2", "g3", "g4"), start=1):
            voltage, current = self._protection_controls[name]
            voltage.setValue(
                float(s.value(f"protection/{name}/max_voltage_v", getattr(self.conns, f"gate{index}_max_voltage_v")))
            )
            current.setValue(
                float(
                    s.value(
                        f"protection/{name}/current_compliance_a",
                        getattr(self.conns, f"gate{index}_current_compliance_a"),
                    )
                )
            )
        self.cbo_daq.setCurrentText(str(s.value("addr/daq", self.conns.daq_dev)))
        self.cbo_mono.setCurrentText(str(s.value("addr/mono", self.conns.mono)))
        self.cbo_lockin.setCurrentText(str(s.value("addr/lockin", self.conns.lockin)))
        self.cbo_drive_lockin.setCurrentText(str(s.value("addr/drive_lockin", self.conns.drive_lockin)))
        self.ed_user.setText(str(s.value("path/user", self.save_root.user)))
        device_id = str(s.value("path/device_id", s.value("path/sample", "YZ315")))
        self.ed_device_id.setText(device_id)
        self.ed_base.setText(str(s.value("path/base", self.save_root.base)))
        saved_amp = float(s.value("rates/amp", 1e7))
        saved_lkn = float(s.value("rates/lkn", 100.0))
        self.ed_ac_contact.setText(str(s.value("signal_chain/ac_contact", "")))
        with QtCore.QSignalBlocker(self.sp_ac_ratio):
            self.sp_ac_ratio.setValue(float(s.value("signal_chain/ac_voltage_ratio", 0) or 0))
        self.update_ac_voltage_estimate(getattr(self, "_ac_sine_out_v", None))

        # Backward compatibility:
        # Old builds stored pre-amp as V/A and lock-in sensitivity as a millivolt-style scalar.
        display_amp = (1.0 / saved_amp) if saved_amp > 1.0 else saved_amp
        display_lkn = (saved_lkn / 1000.0) if saved_lkn > 10.0 else saved_lkn
        self.sp_amp.setValue(max(display_amp, self.AMP_MIN_A))
        self.sp_lkn.setValue(max(display_lkn, self.LIA_MIN_V))
        self._update_preamp_status(flash=False)
        self._update_protection_controls()

    def set_device_manager(self, device_manager: DeviceManager):
        self.device_manager = device_manager
        self.drag_drive_settings.bind_manager(device_manager)
        self._bind_device_manager()

    def _bind_device_manager(self):
        if self.device_manager is None:
            return
        self.drag_drive_settings.bind_manager(self.device_manager)
        self.btn_connect_all.clicked.connect(self._on_connect_all_clicked)
        self.btn_disconnect_all.clicked.connect(self._on_disconnect_all_clicked)
        self.device_manager.status_changed.connect(self._on_device_status_changed)
        self.device_manager.resources_changed.connect(self._update_sensitivity_controls)
        self.device_manager.operation_changed.connect(self._update_sensitivity_controls)
        self.device_manager.operation_changed.connect(self._on_operation_changed)
        self.device_manager.manual_control_finished.connect(self._on_manual_control_finished)
        self.device_manager.manual_gate_progress.connect(self._on_manual_gate_progress)
        self.device_manager.gate_currents_read.connect(self._on_gate_currents_read)
        self.device_manager.daq_output_finished.connect(self._on_daq_output_finished)
        self.device_manager.protection_changed.connect(self._on_protection_changed)
        for name in ("g1", "g2", "g3", "g4", "daq", "mono", "lockin", "lockin_drive"):
            self._on_device_status_changed(name, self.device_manager.state(name), self.device_manager.detail(name))
        self._update_reconnect_indicators()
        self._update_manual_controls()

    def _on_connect_all_clicked(self):
        if hasattr(self.window(), "refresh_models_from_ui"):
            self.window().refresh_models_from_ui()
        self.device_manager.connect_all()

    def _on_disconnect_all_clicked(self):
        self.device_manager.disconnect_all()

    def _on_protection_edited(self, name: str):
        if not hasattr(self, "_protection_status_labels"):
            return
        self._save_protection_settings()
        label = self._protection_status_labels[name]
        if self.device_manager and self.device_manager.get_session(name) is not None:
            label.setText("Modified - click Apply")
            label.setToolTip("The displayed limits differ from the connected instrument.")
            label.setProperty("role", "warning-hint")
            label.style().unpolish(label)
            label.style().polish(label)
        self._update_protection_controls()

    def _on_apply_protection(self, name: str) -> bool:
        if self.device_manager is None:
            return False
        if hasattr(self.window(), "refresh_models_from_ui"):
            self.window().refresh_models_from_ui()
        voltage, current = self._protection_controls[name]
        label = self._protection_status_labels[name]
        label.setText("Applying...")
        label.setToolTip("Applying and verifying the requested limits.")
        label.setProperty("role", "warning-hint")
        started = self.device_manager.apply_gate_protection(
            name,
            float(voltage.value()),
            float(current.value()),
        )
        if not started:
            label.setText("Apply unavailable")
        return started

    def _on_apply_all_protections(self):
        if self.device_manager is None:
            return
        self._pending_protection_apply_names = [
            name
            for name in ("g1", "g2", "g3", "g4")
            if self.device_manager.is_connected(name)
            and self.device_manager.is_voltage_source_mode(name)
        ]
        self._apply_next_pending_protection()

    def _apply_next_pending_protection(self):
        while self._pending_protection_apply_names:
            name = self._pending_protection_apply_names.pop(0)
            if self._on_apply_protection(name):
                return

    def _on_protection_changed(self, name: str, success: bool, message: str, settings: dict):
        label = self._protection_status_labels.get(name)
        if label is not None:
            label.setText("Applied and verified" if success else "Apply failed")
            label.setToolTip(message)
            label.setProperty("role", "hint" if success else "warning-hint")
            label.style().unpolish(label)
            label.style().polish(label)
        self._update_protection_controls()
        self._update_manual_controls()
        self._apply_next_pending_protection()

    def _on_device_status_changed(self, name: str, state: str, detail: str):
        self.dock_status_panel.set_status(name, state, detail or None)
        if name in getattr(self, "_protection_status_labels", {}):
            self._update_protection_status(name, state, detail)
        if name in getattr(self, "gate_readback_labels", {}) and state != "ok":
            self._set_gate_readback_row(name, {})
        if name in ('lockin', 'lockin_drive'):
            role = 'Drag' if name == 'lockin' else 'Drive'
            self.invalidate_lockin_sensitivity(name, f'Not read - refresh {role} panel' if state == 'ok'
                                               else 'Connection error; unverified' if state == 'err' else 'Disconnected')
            self._update_sensitivity_controls()
        if name == "lockin":
            self.sp_lkn.setReadOnly(state == "ok")
            if state == "ok":
                QtCore.QTimer.singleShot(0, self.refresh_lockin_sensitivity_from_session)
        if name == "daq":
            if state == "ok":
                self._sync_daq_controls_from_session(detail)
            else:
                self._clear_daq_controls(detail or "DAQ disconnected")
        self._update_reconnect_indicators()
        self._update_protection_controls()
        self._update_manual_controls()

    def _on_operation_changed(self, busy: bool, message: str):
        self.btn_connect_all.setEnabled(not busy)
        self.btn_disconnect_all.setEnabled(not busy)
        self._connection_detail = message
        if busy:
            summary = "Working..."
            role = "hint"
        elif "fail" in message.lower() or "cannot" in message.lower():
            summary = "Connection issue"
            role = "warning-hint"
        elif "disconnect" in message.lower():
            summary = "Disconnected"
            role = "hint"
        elif "connect" in message.lower():
            summary = "Connected"
            role = "hint"
        else:
            summary = "Ready"
            role = "hint"
        self.lbl_connection_status.setText(summary)
        self.lbl_connection_status.setProperty("role", role)
        self.lbl_connection_status.style().unpolish(self.lbl_connection_status)
        self.lbl_connection_status.style().polish(self.lbl_connection_status)
        self.lbl_connection_status.setToolTip(message)
        self.btn_connection_details.setVisible(bool(message))
        self._update_reconnect_indicators()
        self._update_protection_controls()
        self._update_manual_controls()

    def _on_manual_gate_ramp(self, spinbox: QtWidgets.QDoubleSpinBox):
        name = next(name for name, (control, _set, _zero) in self._manual_gate_controls.items() if control is spinbox)
        spinbox.interpretText()
        if self.device_manager.ramp_gate(name, spinbox.value()):
            self._manual_gate_dirty[name] = False

    def _on_manual_gate_zero(self, spinbox: QtWidgets.QDoubleSpinBox):
        name = next(name for name, (control, _set, _zero) in self._manual_gate_controls.items() if control is spinbox)
        if self.device_manager.ramp_gate(name, 0.0):
            spinbox.setValue(0.0)
            self._manual_gate_dirty[name] = False

    def _on_manual_gate_step(self, name: str, delta_v: float):
        if self.device_manager.step_gate(name, float(delta_v)):
            self._manual_gate_dirty[name] = False
            self.lbl_manual_hint.setText(f"{name.upper()} step requested: {delta_v:+g} V; reading source level...")

    def _update_manual_step_labels(self, *_args):
        step = self.sp_manual_step.value()
        for down, up in self._manual_gate_step_buttons.values():
            down.setText(f"-{step:g} V")
            up.setText(f"+{step:g} V")

    def _on_manual_gate_progress(self, name, target, written):
        spinbox = self._manual_gate_controls[name][0]
        if not self._manual_gate_dirty[name]:
            previous = spinbox.blockSignals(True)
            spinbox.setValue(target)
            spinbox.blockSignals(previous)
        labels = self.gate_readback_labels[name]
        labels["set_voltage"].setText(f"Sent: {self._format_voltage(written)}")
        self.lbl_manual_hint.setText(f"{name.upper()} target {target:g} V; last command {written:g} V. Awaiting readback.")

    def _on_read_gate(self, name: str):
        if self.device_manager.read_gate_currents(names=(name,)):
            self.lbl_gate_readback_status.setText(f"Reading {name.upper()}...")

    def _on_manual_daq_ramp(self, ao_index: int):
        target = self._manual_daq_controls[ao_index][0].value()
        self.device_manager.ramp_daq_output(ao_index, target)

    def _on_manual_daq_zero(self, ao_index: int):
        self.device_manager.ramp_daq_output(ao_index, 0.0)

    def _on_manual_wavelength_move(self):
        self.device_manager.set_monochromator_wavelength(self.sp_manual_wavelength.value())

    def _on_read_gate_currents(self):
        if self.device_manager.read_gate_currents():
            self.lbl_gate_readback_status.setText("Updating...")

    def _on_manual_control_finished(self, name: str, success: bool, message: str, result: dict):
        self.lbl_manual_hint.setText(message)
        self.lbl_manual_hint.setToolTip(message)
        # A step below the source resolution succeeds without moving the output;
        # show it as a warning and do not flash the button as a completed change.
        no_change = "setpoint unchanged" in message.lower()
        self.lbl_manual_hint.setProperty(
            "role",
            "hint" if success and not no_change and "unavailable" not in message.lower() else "warning-hint",
        )
        self.lbl_manual_hint.style().unpolish(self.lbl_manual_hint)
        self.lbl_manual_hint.style().polish(self.lbl_manual_hint)
        if name in self._manual_gate_controls:
            spinbox, set_button, zero_button = self._manual_gate_controls[name]
            confirmed = result.get("set_voltage")
            if confirmed is not None:
                labels = self.gate_readback_labels.get(name, {})
                if "set_voltage" in labels:
                    labels["set_voltage"].setText(f"Set: {self._format_voltage(confirmed)}")
                matches_confirmation = spinbox.value() == float(confirmed) and not spinbox.lineEdit().isModified()
                if not success or not self._manual_gate_dirty[name] or matches_confirmation:
                    self._manual_gate_dirty[name] = False
                    self._sync_gate_target_from_readback(name, result, force=True)
            if not success or no_change:
                return
            target = float(result.get("target", spinbox.value()))
            if abs(target) < 1e-9:
                flash_button_success(zero_button)
            else:
                flash_button_success(set_button)
        elif name == "mono":
            flash_button_success(self.btn_manual_wavelength)

    def _on_gate_currents_read(self, currents: dict, message: str):
        for name, readback in currents.items():
            self._set_gate_readback_row(name, readback if isinstance(readback, dict) else {})
            if isinstance(readback, dict):
                self._sync_gate_target_from_readback(name, readback)
        updated_at = QtCore.QTime.currentTime().toString("HH:mm:ss")
        readback_warning = "unavailable" in message.lower()
        self.lbl_gate_readback_status.setText(
            f"Read {updated_at}" + (" - warning" if readback_warning else "")
        )
        self.lbl_gate_readback_status.setProperty("role", "warning-hint" if readback_warning else "hint")
        self.lbl_gate_readback_status.style().unpolish(self.lbl_gate_readback_status)
        self.lbl_gate_readback_status.style().polish(self.lbl_gate_readback_status)
        self.lbl_manual_hint.setText(message)
        self.lbl_manual_hint.setToolTip(message)
        self.lbl_manual_hint.setProperty("role", "warning-hint" if readback_warning else "hint")
        self.lbl_manual_hint.style().unpolish(self.lbl_manual_hint)
        self.lbl_manual_hint.style().polish(self.lbl_manual_hint)
        self._update_manual_controls()
        return

    def _on_daq_output_finished(self, ao_index: int, success: bool, message: str, state: dict):
        controls = self._manual_daq_controls.get(int(ao_index))
        if controls is None:
            return
        spinbox, ramp_button, zero_button, _state_label = controls
        self._set_daq_control_state(ao_index, state, message if not success else "")
        self.lbl_daq_manual_hint.setText(message)
        self.lbl_daq_manual_hint.setProperty("role", "hint" if success else "warning-hint")
        self.lbl_daq_manual_hint.style().unpolish(self.lbl_daq_manual_hint)
        self.lbl_daq_manual_hint.style().polish(self.lbl_daq_manual_hint)
        if success:
            commanded = state.get("commanded_v")
            if commanded is not None:
                previous = spinbox.blockSignals(True)
                spinbox.setValue(float(commanded))
                spinbox.blockSignals(previous)
            flash_button_success(zero_button if abs(float(commanded or 0.0)) < 1e-9 else ramp_button)

    def _set_gate_readback_row(self, name: str, readback: dict):
        labels = self.gate_readback_labels.get(name)
        if not labels:
            return
        error = str(readback.get("error") or "") if isinstance(readback, dict) else ""
        connected = bool(readback.get("connected")) if isinstance(readback, dict) else False
        mode = str(readback.get("mode") or "") if isinstance(readback, dict) else ""

        labels["set_voltage"].setText(f"Set: {self._format_voltage(readback.get('set_voltage'))}")
        labels["measured_voltage"].setText(f"Voltage: {self._format_voltage(readback.get('measured_voltage'))}")
        labels["current"].setText(f"Current: {self._format_current(readback.get('current'))}")
        max_source_voltage = readback.get("max_source_voltage_v")
        labels["max_voltage"].setText(
            f"Max: +/-{float(max_source_voltage):g} V"
            if max_source_voltage is not None
            else "Max: --"
        )
        tripped = readback.get("current_compliance_tripped")
        compliance_value = self._format_current(readback.get("current_compliance_a"))
        labels["compliance"].setText(
            f"Limit: CLAMPING ({compliance_value})"
            if tripped is True
            else f"Limit: OK ({compliance_value})"
            if tripped is False
            # Trip state unavailable (e.g. Keithley 236): still show the limit.
            else f"Limit: {compliance_value}"
            if readback.get("current_compliance_a") is not None
            else "Limit: --"
        )
        labels["compliance"].setProperty("role", "warning-hint" if tripped is True else "hint")
        labels["compliance"].style().unpolish(labels["compliance"])
        labels["compliance"].style().polish(labels["compliance"])
        labels["mode"].setText(self._short_gate_mode(mode) if connected else "--")

        tooltip = error or ("Connected" if connected else "Disconnected")
        if connected and readback.get("current_compliance_a") is not None:
            tooltip += f"\nCurrent compliance: {float(readback['current_compliance_a']):.3g} A"
        if connected and readback.get("max_source_voltage_v") is not None:
            tooltip += f"\nMaximum source voltage: Ã‚Â±{float(readback['max_source_voltage_v']):g} V"
        for label in labels.values():
            label.setToolTip(tooltip)

    def _mark_manual_gate_dirty(self, name: str):
        if hasattr(self, "_manual_gate_dirty"):
            self._manual_gate_dirty[name] = True

    def _sync_gate_target_from_readback(self, name: str, readback: dict, *, force: bool = False):
        if name not in self._manual_gate_controls:
            return
        if not force and self._manual_gate_dirty.get(name, False):
            return
        value = readback.get("set_voltage")
        if value is None:
            value = readback.get("measured_voltage")
        if value is None:
            return
        spinbox = self._manual_gate_controls[name][0]
        previous = spinbox.blockSignals(True)
        try:
            spinbox.setValue(float(value))
        except (TypeError, ValueError):
            pass
        finally:
            spinbox.blockSignals(previous)

    @staticmethod
    def _format_voltage(value) -> str:
        try:
            return f"{float(value):+.4f} V"
        except (TypeError, ValueError):
            return "--"

    @staticmethod
    def _format_current(value) -> str:
        try:
            return f"{float(value):.3e} A"
        except (TypeError, ValueError):
            return "--"

    @staticmethod
    def _short_gate_mode(mode: str) -> str:
        if mode == "voltage_2w":
            return "2-wire V"
        if mode == "ohm_4w":
            return "4-wire Ohm"
        return "--"

    def _update_manual_controls(self):
        if self.device_manager is None:
            for name, (spinbox, set_button, zero_button) in self._manual_gate_controls.items():
                spinbox.setEnabled(False)
                set_button.setEnabled(False)
                zero_button.setEnabled(False)
                for step_button in self._manual_gate_step_buttons[name]:
                    step_button.setEnabled(False)
                self._manual_gate_read_buttons[name].setEnabled(False)
            self.sp_manual_wavelength.setEnabled(False)
            self.btn_manual_wavelength.setEnabled(False)
            self.btn_read_gate_currents.setEnabled(False)
            for spinbox, ramp_button, zero_button, _label in self._manual_daq_controls.values():
                spinbox.setEnabled(False)
                ramp_button.setEnabled(False)
                zero_button.setEnabled(False)
            return
        enabled = not self.device_manager.is_busy() and not self.device_manager.current_in_use()
        for name, (spinbox, set_button, zero_button) in self._manual_gate_controls.items():
            gate_connected = self.device_manager.is_connected(name) and self.device_manager.is_voltage_source_mode(name)
            target_available = self.device_manager.can_accept_gate_target(name)
            profile_ready = target_available and self.device_manager.protection_is_applied(name)
            spinbox.setEnabled(profile_ready)
            set_button.setEnabled(profile_ready)
            set_button.setToolTip("Ramp this gate from its verified source setpoint to the requested voltage.")
            for step_button in self._manual_gate_step_buttons[name]:
                step_button.setEnabled(profile_ready)
            self._manual_gate_read_buttons[name].setEnabled(enabled and gate_connected)
            # Zero remains available as a safety action even before a custom
            # profile is applied.
            zero_button.setEnabled(target_available)
        mono_enabled = enabled and self.device_manager.is_connected("mono")
        self.sp_manual_wavelength.setEnabled(mono_enabled)
        self.btn_manual_wavelength.setEnabled(mono_enabled)
        self.btn_read_gate_currents.setEnabled(
            enabled
            and any(
                self.device_manager.is_connected(name)
                for name in ("g1", "g2", "g3", "g4")
            )
        )
        daq = self.device_manager.get_session("daq") if self.device_manager.is_connected("daq") else None
        available_ao = set(getattr(daq, "ao_channel_indexes", [])) if daq is not None else set()
        for ao_index, (spinbox, ramp_button, zero_button, _label) in self._manual_daq_controls.items():
            ao_enabled = enabled and ao_index in available_ao
            spinbox.setEnabled(ao_enabled)
            ramp_button.setEnabled(ao_enabled)
            zero_button.setEnabled(ao_enabled)

    def _sync_daq_controls_from_session(self, detail: str = ""):
        session = self.device_manager.get_session("daq") if self.device_manager is not None else None
        if session is None:
            return
        for ao_index, controls in self._manual_daq_controls.items():
            if ao_index not in getattr(session, "ao_channel_indexes", []):
                self._set_daq_control_state(ao_index, {}, "Channel unavailable")
                continue
            state = session.get_ao_state(ao_index)
            spinbox = controls[0]
            if hasattr(session, "get_max_output"):
                limit = abs(float(session.get_max_output(ao_index)))
                spinbox.setRange(-limit, limit)
            previous = spinbox.blockSignals(True)
            spinbox.setValue(float(state["commanded_v"]))
            spinbox.blockSignals(previous)
            self._set_daq_control_state(ao_index, state)
        nonzero = "Existing DAQ output detected" in detail
        self.lbl_daq_manual_hint.setText(detail or "DAQ outputs connected and preserved.")
        self.lbl_daq_manual_hint.setProperty("role", "warning-hint" if nonzero else "hint")
        self.lbl_daq_manual_hint.style().unpolish(self.lbl_daq_manual_hint)
        self.lbl_daq_manual_hint.style().polish(self.lbl_daq_manual_hint)

    def _clear_daq_controls(self, message: str):
        for ao_index in self._manual_daq_controls:
            self._set_daq_control_state(ao_index, {}, message)
        self.lbl_daq_manual_hint.setText(message)
        self.lbl_daq_manual_hint.setProperty("role", "hint")

    def _set_daq_control_state(self, ao_index: int, state: dict, error: str = ""):
        controls = self._manual_daq_controls.get(int(ao_index))
        if controls is None:
            return
        label = controls[3]
        if error:
            text = error
            warning = True
        elif state:
            commanded = float(state.get("commanded_v", float("nan")))
            measured = float(state.get("measured_v", float("nan")))
            text = f"Held {commanded:+.6f} V | measured {measured:+.6f} V"
            warning = abs(commanded) > 0.005
        else:
            text = "Disconnected"
            warning = False
        label.setText(text)
        label.setProperty("role", "warning-hint" if warning else "hint")
        label.style().unpolish(label)
        label.style().polish(label)

    def _update_protection_status(self, name: str, state: str, detail: str):
        label = self._protection_status_labels[name]
        if state == "ok":
            applied = bool(self.device_manager and self.device_manager.protection_is_applied(name))
            text = "Applied and verified" if applied else "Connected with defaults - click Apply"
            warning = not applied
        elif state == "err":
            text = detail or "Protection could not be applied."
            warning = True
        else:
            text = "Saved profile applies on connection"
            warning = False
        label.setToolTip(detail or text)
        label.setText(text)
        label.setProperty("role", "warning-hint" if warning else "hint")
        label.style().unpolish(label)
        label.style().polish(label)

    def _update_protection_controls(self):
        if not hasattr(self, "_protection_controls"):
            return
        modes = {
            "g1": self.cbo_g1_mode.currentData(),
            "g2": self.cbo_g2_mode.currentData(),
            "g3": self.cbo_g3_mode.currentData(),
            "g4": self.cbo_g4_mode.currentData(),
        }
        busy = bool(self.device_manager and self.device_manager.is_busy())
        any_applicable = False
        for name, controls in self._protection_controls.items():
            voltage_mode = modes[name] == "voltage_2w"
            connected = bool(self.device_manager and self.device_manager.get_session(name) is not None)
            active_mode = self.device_manager.connected_mode(name) if connected else modes[name]
            editable = voltage_mode and not busy
            for widget in controls:
                widget.setEnabled(editable)
            applicable = connected and active_mode == "voltage_2w" and not busy
            self._protection_apply_buttons[name].setEnabled(applicable)
            any_applicable = any_applicable or applicable
            if name in getattr(self, "_manual_gate_controls", {}):
                manual_limit = min(float(controls[0].value()), float(V_LIMIT))
                self._manual_gate_controls[name][0].setRange(-manual_limit, manual_limit)
            if active_mode != "voltage_2w":
                label = self._protection_status_labels[name]
                label.setText("Inactive in 4-wire Ohms mode")
                label.setProperty("role", "hint")
        self.btn_apply_all_protections.setEnabled(any_applicable)

    def _show_connection_details(self):
        if not self._connection_detail:
            return
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle("Connection Status Details")
        dialog.setIcon(QtWidgets.QMessageBox.Icon.Information)
        dialog.setText(self.lbl_connection_status.text())
        dialog.setDetailedText(self._connection_detail)
        dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Ok)
        dialog.exec()

    def _set_reconnect_state(self, widget: QtWidgets.QWidget, needs_reconnect: bool, tooltip: str = ""):
        widget.setProperty("reconnect", "true" if needs_reconnect else "false")
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.setToolTip(tooltip)

    def _update_reconnect_indicators(self):
        if self.device_manager is None:
            return
        mapping = {
            "g1": self.cbo_g1,
            "g2": self.cbo_g2,
            "g3": self.cbo_g3,
            "g4": self.cbo_g4,
            "daq": self.cbo_daq,
            "mono": self.cbo_mono,
            "lockin": self.cbo_lockin,
            "lockin_drive": self.cbo_drive_lockin,
        }
        mode_widgets = {
            "g1": self.cbo_g1_mode,
            "g2": self.cbo_g2_mode,
            "g3": self.cbo_g3_mode,
            "g4": self.cbo_g4_mode,
        }
        changed = []
        for name, widget in mapping.items():
            needs = self.device_manager.needs_reconnect(name)
            tooltip = ""
            if needs:
                changed.append(name.upper())
                tooltip = (
                    f"Live session still uses {self.device_manager.connected_address(name)}"
                    f" in {keithley_mode_label(self.device_manager.connected_mode(name)) if name in {'g1','g2','g3','g4'} else 'its current mode'}. "
                    "Reconnect from Devices to apply the edited address or mode."
                )
            self._set_reconnect_state(widget, needs, tooltip)
            if name in mode_widgets:
                self._set_reconnect_state(mode_widgets[name], needs, tooltip)
        self.lbl_reconnect_hint.setText(
            f"Reconnect required to apply edited address or mode for: {', '.join(changed)}" if changed else ""
        )

    def _start_scan(self):
        if self._scan_thread is not None and self._scan_thread.isRunning():
            return
        self.btn_scan.setEnabled(False)
        self.lbl_scan_status.setText("Scanning...")
        self.lbl_scan_status.setStyleSheet("color: #757575;")
        self._scan_thread = ScanWorker(self)
        self._scan_thread.results_ready.connect(self._on_scan_results)
        self._scan_thread.scan_failed.connect(self._on_scan_failed)
        self._scan_thread.finished.connect(self._on_scan_finished)
        self._scan_thread.start()

    def _on_scan_results(self, results: dict):
        gpib = results.get("gpib", [])
        daq = results.get("daq", [])
        asrl = results.get("asrl", [])
        remapped = []
        for label, combo in (
            ("G1", self.cbo_g1),
            ("G2", self.cbo_g2),
            ("G3", self.cbo_g3),
            ("G4", self.cbo_g4),
            ("lock-in", self.cbo_lockin),
            ("Drive lock-in", self.cbo_drive_lockin),
        ):
            configured = combo.current_address()
            resolved = resolve_gpib_resource(configured, gpib)
            if resolved.casefold() != configured.casefold():
                remapped.append(f"{label}: {configured} -> {resolved}")
            combo.populate(gpib, resolved)
        self.cbo_daq.populate(daq, self.cbo_daq.current_address())
        self.cbo_mono.populate(asrl, self.cbo_mono.current_address())

        total = len(gpib) + len(daq) + len(asrl)
        if total == 0:
            self.lbl_scan_status.setText("No devices found - check cable connections.")
            self.lbl_scan_status.setStyleSheet("color: #E65100;")
        else:
            status = f"Found: {len(gpib)} GPIB, {len(daq)} DAQ, {len(asrl)} ASRL"
            if remapped:
                status += f". Resolved interface: {'; '.join(remapped)}"
            self.lbl_scan_status.setText(status)
            self.lbl_scan_status.setStyleSheet("color: #2E7D32;")

    def _on_scan_failed(self, message: str):
        self.lbl_scan_status.setText(f"Scan failed - {message or 'check VISA installation.'}")
        self.lbl_scan_status.setStyleSheet("color: #E65100;")

    def _on_scan_finished(self):
        self.btn_scan.setEnabled(True)
        if self._scan_thread is not None:
            self._scan_thread.deleteLater()
            self._scan_thread = None
