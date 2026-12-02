"""Dedicated, multi-condition persistent B-field Gate Scan tab."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from PySide6 import QtCore, QtWidgets

from utils.config import cfg
from app.engine.gate_scan_field_batch import GateScanFieldBatch
from app.gate_scan_summary import format_gate_scan_condition
from app.models import GateScanCondition
from app.models import BFIELD_RATE_DISPLAY_SCALE
from app.settings import get_app_settings
from app.vds_source import is_value_combo, select_combo_value
from app.engine.bfield_transport_sweep import rate_a_per_s_to_t_per_min
from app.ui.tabs.gate_scan_tab import GateScanTab
from app.ui.widgets.collapsible_section import CollapsibleSection
from app.ui.widgets.expandable_line_edit import ExpandableLineEdit
from app.ui.widgets.status_panel import SectionHeader
from app.ui.widgets.safe_combo import SafeComboBox
from app.ui.widgets.safe_spinbox import SafeDoubleSpinBox


class BFieldGateScanTab(GateScanTab):
    """Gate Scan editor plus an ordered B-field/condition series.

    The inherited editor is the single source of truth for all Gate Scan
    coordinate choices (raw Vtg/Vbg/Vds and derived Doping/E-field).  A
    condition is a frozen snapshot of that editor, so each row can be edited
    independently without duplicating trajectory validation or worker logic.
    """

    SETTINGS_PREFIX = "tabs/bfield_gate_scan"

    def __init__(self, save, conns, device_manager, get_global_rates_callable=None,
                 get_ao_items_callable=None, get_signal_chain_callable=None):
        self._conditions: list[GateScanCondition] = []
        self._selected_condition = -1
        self._bfield_orchestrator: GateScanFieldBatch | None = None
        self._bfield_backend = "1000"
        self._loading_condition = False
        self._series_error_dialog = None
        self._saved_condition_index = None
        self._blocked_by_unsaved_edits = False
        super().__init__(
            save, conns, device_manager,
            get_global_rates_callable=get_global_rates_callable,
            get_ao_items_callable=get_ao_items_callable,
            get_signal_chain_callable=get_signal_chain_callable,
            include_field_batch=False,
            start_text="START B-FIELD GATE SCAN",
        )
        self._build_condition_header()
        # Capture the settings loaded by GateScanTab as the first editable row.
        self.collect_params()
        self._conditions = [GateScanCondition("Condition 1", deepcopy(self.p))]
        self._selected_condition = 0
        self._refresh_condition_table()
        self._update_series_buttons()
        # Keep the long-running series history useful without allowing an
        # accidental multi-hour scan to grow the UI document without bound.
        self.log.setMaximumBlockCount(5000)
        self.run_panel.lbl_status.setWordWrap(True)
        self.run_panel.lbl_status.setTextFormat(QtCore.Qt.TextFormat.PlainText)

    def get_field_control_settings(self):
        rate = self.bfield_rate.value() / BFIELD_RATE_DISPLAY_SCALE
        approach = self.bfield_approach.currentData()
        settings = get_app_settings()
        settings.beginGroup(self.SETTINGS_PREFIX)
        settings.setValue("field_rate_t_per_min", rate)
        settings.setValue("field_approach", approach)
        settings.setValue("field_settle_s", self.bfield_extra_settle.value())
        settings.endGroup()
        return {"field_approach": approach, "rate_t_per_min": rate, "field_settle_s": self.bfield_extra_settle.value()}

    def set_batch_locked(self, locked):
        super().set_batch_locked(locked)
        self.bfield_rate.setEnabled(not locked)
        self.bfield_approach.setEnabled(not locked)
        self.bfield_extra_settle.setEnabled(not locked)

    def _build_condition_header(self):
        """Pin selection and save feedback above the scrolling editor."""
        self.condition_header = QtWidgets.QFrame()
        self.condition_header.setObjectName("conditionEditorHeader")
        self.condition_header.setStyleSheet(
            "QFrame#conditionEditorHeader { background: #eff6ff; border: 1px solid #93c5fd; border-radius: 6px; }"
        )
        header_layout = QtWidgets.QVBoxLayout(self.condition_header)
        header_layout.setContentsMargins(10, 8, 10, 8)
        self.condition_heading = QtWidgets.QLabel()
        self.condition_heading.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.condition_heading.setWordWrap(True)
        self.condition_heading.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.condition_heading.setStyleSheet("font-weight: bold; color: #1e3a8a;")
        header_layout.addWidget(self.condition_heading)
        row = QtWidgets.QHBoxLayout()
        self.condition_edit_status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        row.addWidget(self.condition_edit_status, 1)
        row.addWidget(self.condition_update)
        header_layout.addLayout(row)
        self.condition_update.setProperty("role", "primary")
        self.condition_update.setMinimumHeight(32)
        sizes = self.main_splitter.sizes()
        self.condition_editor_panel = QtWidgets.QWidget()
        self.condition_editor_panel.setMinimumWidth(self.PANEL_MIN_WIDTH)
        self.condition_editor_panel.setMaximumWidth(self.PANEL_MAX_WIDTH)
        panel_layout = QtWidgets.QVBoxLayout(self.condition_editor_panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(6)
        self.main_splitter.replaceWidget(0, self.condition_editor_panel)
        panel_layout.addWidget(self.condition_header)
        panel_layout.addWidget(self.control_scroll, 1)
        self.main_splitter.setSizes(sizes)

    def set_temperature_safety(self, snapshot=None, error_message=""):
        """Render a compact external LS335 safety banner.

        This label is informational; the batch evaluator remains authoritative.
        """
        if not hasattr(self, "bfield_temperature_banner"):
            return
        if error_message:
            self.bfield_temperature_banner.setText(f"Lake Shore 335: MONITOR_FAULT — {error_message}")
            return
        if snapshot is None:
            self.bfield_temperature_banner.setText("Lake Shore 335: unavailable")
            return
        sample = getattr(snapshot, "sample_temperature_k", None)
        reservoir = getattr(snapshot, "reservoir_temperature_k", None)
        state = "DISARMED"
        permission = "NO"
        reason = ""
        orchestrator = getattr(self, "_bfield_orchestrator", None)
        evaluator = getattr(orchestrator, "thermal_safety", None)
        scope = "New magnet cycle"
        if evaluator is not None:
            phase = getattr(getattr(orchestrator, "_state", None), "phase", None)
            if phase in {"moving", "measuring"}:
                scope = "Operating limits"
                decision = evaluator.evaluate_continuation(snapshot)
            elif getattr(orchestrator, "_thermal_wait_context", None) == "post_move":
                scope = "Measurement readiness"
                evaluator.latest_snapshot = snapshot
                decision = orchestrator._evaluate_thermal(measurement=True)
            else:
                decision = evaluator.evaluate(snapshot)
            state, permission = decision.state.value, ("YES" if decision.magnet_permission else "NO")
            reason = decision.reason
        self.bfield_temperature_banner.setText(
            f"Lake Shore 335: sample {sample if sample is not None else '—'} K, "
            f"reservoir {reservoir if reservoir is not None else '—'} K | {state} | {scope}: {permission}"
            + (f"\n{reason}" if reason else "")
        )

    def _build_control_panel(self, ctl_layout):
        super()._build_control_panel(ctl_layout)
        content = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(5)

        intro = QtWidgets.QLabel(
            "Save one or more Gate Scan conditions, then run each condition "
            "at the B fields below in the listed order. For each field: move → stability → extra settle → gate scan."
        )
        intro.setWordWrap(True)
        intro.setProperty("role", "hint")
        layout.addWidget(intro)

        field_row = QtWidgets.QHBoxLayout()
        field_row.addWidget(QtWidgets.QLabel("B fields (T):"))
        self.bfield_fields = ExpandableLineEdit(title="Edit B fields (T)", allow_newlines=True)
        self.bfield_fields.setPlaceholderText("List: -2, 0, 2 | Points: (-2, 2, 9) | Step: -2:2:0.5")
        self.bfield_fields.setToolTip(
            "Enter comma/newline-separated fields, (start, stop, count), "
            "linspace(start, stop, count), or start:stop:step. "
            "Ranges include both endpoints; the final step may be shorter."
        )
        field_row.addStretch(1)
        self.btn_series_more = QtWidgets.QToolButton()
        self.btn_series_more.setText("More")
        self.btn_series_more.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QtWidgets.QMenu(self.btn_series_more)
        self.resume_series_action = menu.addAction("Restore from checkpoint...")
        self.resume_series_action.triggered.connect(self.resume_series)
        self.btn_series_more.setMenu(menu)
        field_row.addWidget(self.btn_series_more)
        layout.addLayout(field_row)
        layout.addWidget(self.bfield_fields.field_widget())

        self.bfield_control_row = QtWidgets.QWidget()
        self.bfield_control_row.setVisible(cfg.setup.magnet_backend == "1000")
        control_row = QtWidgets.QHBoxLayout(self.bfield_control_row)
        control_row.setContentsMargins(0, 0, 0, 0)
        control_row.addWidget(QtWidgets.QLabel("Rate (Oe/s):"))
        self.bfield_rate = SafeDoubleSpinBox()
        self.bfield_rate.setDecimals(6)
        self.bfield_rate.setRange(0.000001, rate_a_per_s_to_t_per_min(cfg.magnet.gate_scan_rate_a_per_s) * BFIELD_RATE_DISPLAY_SCALE)
        control_row.addWidget(self.bfield_rate)
        control_row.addWidget(QtWidgets.QLabel("Approach:"))
        self.bfield_approach = SafeComboBox()
        for value, title in (("linear", "Linear"), ("no_overshoot", "No Overshoot"), ("oscillate", "Oscillate")):
            self.bfield_approach.addItem(title, value)
        self.bfield_approach.setToolTip("No Overshoot slows near target; Oscillate crosses the target before settling.")
        control_row.addWidget(self.bfield_approach)
        layout.addWidget(self.bfield_control_row)
        settle_row = QtWidgets.QHBoxLayout()
        settle_row.addWidget(QtWidgets.QLabel("Extra settle delay (s):"))
        self.bfield_extra_settle = SafeDoubleSpinBox()
        self.bfield_extra_settle.setRange(0, 86400)
        self.bfield_extra_settle.setDecimals(2)
        self.bfield_extra_settle.setToolTip("Additional wait after field stability and thermal qualification, before the gate scan.")
        settle_row.addWidget(self.bfield_extra_settle)
        layout.addLayout(settle_row)
        settings = get_app_settings()
        settings.beginGroup(self.SETTINGS_PREFIX)
        self.bfield_rate.setValue(float(settings.value("field_rate_t_per_min", rate_a_per_s_to_t_per_min(cfg.magnet.gate_scan_rate_a_per_s))) * BFIELD_RATE_DISPLAY_SCALE)
        self.bfield_approach.setCurrentIndex(max(0, self.bfield_approach.findData(str(settings.value("field_approach", "linear")))))
        self.bfield_extra_settle.setValue(float(settings.value("field_settle_s", 0)))
        settings.endGroup()

        self.bfield_help = QtWidgets.QLabel(
            "Points: (-2, 2, 9). Step: -2:2:0.5. Both endpoints are included; "
            "the final step may be shorter. Values may be mixed."
        )
        self.bfield_help.setWordWrap(True)
        self.bfield_help.setProperty("role", "hint")
        layout.addWidget(self.bfield_help)
        self.bfield_temperature_banner = QtWidgets.QLabel("Lake Shore 335: unavailable")
        self.bfield_temperature_banner.setWordWrap(True)
        self.bfield_temperature_banner.setProperty("role", "hint")
        layout.addWidget(self.bfield_temperature_banner)
        self.bfield_envelope_banner = QtWidgets.QLabel(
            "Live protection: attoDRY1000 Table 3; manual temperature continuation. "
            "First-stage temperature is not monitored.")
        self.bfield_envelope_banner.setWordWrap(True)
        self.bfield_envelope_banner.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self.bfield_envelope_banner)
        self.bfield_preview = QtWidgets.QLabel()
        self.lbl_bfield_preview = self.bfield_preview
        self.bfield_preview.setWordWrap(False)
        self.bfield_preview.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.bfield_preview.setToolTip(
            "The expanded ordered fields will appear here after you enter them."
        )
        self.bfield_preview.setProperty("role", "hint")
        self.bfield_preview.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        layout.addWidget(self.bfield_preview)

        self.condition_name = ExpandableLineEdit("Condition 1", title="Edit condition name")
        self.condition_name.setPlaceholderText("Condition name")
        self.condition_table = QtWidgets.QTableWidget(0, 3)
        self.condition_table.setHorizontalHeaderLabels(["#", "Condition", "Saved trajectory"])
        self.condition_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.condition_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.condition_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.condition_table.setMinimumHeight(120)
        self.condition_table.setMaximumHeight(280)
        self.condition_table.setWordWrap(True)
        self.condition_table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.condition_table.setTextElideMode(QtCore.Qt.TextElideMode.ElideNone)
        self.condition_table.horizontalHeader().setStretchLastSection(True)
        self.condition_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.condition_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.condition_table.verticalHeader().setVisible(False)
        self.condition_table.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.condition_table)

        details_group = QtWidgets.QGroupBox("Selected condition details")
        details_layout = QtWidgets.QVBoxLayout(details_group)
        details_layout.setContentsMargins(8, 6, 8, 6)
        self.condition_details = QtWidgets.QLabel("Select a saved condition to inspect its complete recipe.")
        self.condition_details.setWordWrap(True)
        self.condition_details.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.condition_details.setProperty("role", "hint")
        self.condition_details.setMinimumWidth(0)
        self.condition_details.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        # Alias kept explicit for callers that prefer the label naming style.
        self.lbl_condition_details = self.condition_details
        details_layout.addWidget(self.condition_details)
        self.condition_details_section = CollapsibleSection("Selected condition details", details_group, expanded=False)
        layout.addWidget(self.condition_details_section)

        layout.addWidget(QtWidgets.QLabel("Selected name:"))
        layout.addWidget(self.condition_name.field_widget())

        buttons = QtWidgets.QHBoxLayout()
        self.condition_add = QtWidgets.QPushButton("Add current")
        self.condition_update = QtWidgets.QPushButton("Update selected")
        self.condition_duplicate = QtWidgets.QPushButton("Duplicate")
        self.condition_remove = QtWidgets.QPushButton("Remove")
        for button in (self.condition_add, self.condition_update, self.condition_duplicate, self.condition_remove):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        self.bfield_status = QtWidgets.QLabel("Add at least one condition and enter ordered B fields.")
        self.bfield_status.setWordWrap(True)
        self.bfield_status.setProperty("role", "hint")
        layout.addWidget(self.bfield_status)
        self.condition_edit_status = QtWidgets.QLabel()
        self.condition_edit_status.setWordWrap(True)
        self.condition_edit_status.setProperty("role", "hint")
        self.condition_edit_status.setMinimumWidth(0)
        self.lbl_condition_edit_status = self.condition_edit_status
        layout.addWidget(self.condition_edit_status)
        self.bfield_section = CollapsibleSection("1. B-field series and saved conditions", content, expanded=True)
        for index in range(ctl_layout.count()):
            header = ctl_layout.itemAt(index).widget()
            if isinstance(header, SectionHeader):
                if header.text() == "1. SWEEP MODE":
                    header.setText("2. EDIT SCAN CONDITION")
                elif header.text() == "2. SWEEP RANGE AND HELD BIASES":
                    header.setText("SWEEP RANGE AND HELD BIASES")
        ctl_layout.insertWidget(0, self.bfield_section)
        self.condition_table.itemSelectionChanged.connect(self._condition_selected)
        self.condition_add.clicked.connect(self._add_condition)
        self.condition_update.clicked.connect(self._update_condition)
        self.condition_duplicate.clicked.connect(self._duplicate_condition)
        self.condition_remove.clicked.connect(self._remove_condition)

    def _wire(self):
        super()._wire()
        self.bfield_fields.textChanged.connect(self._update_bfield_preview)
        self._update_bfield_preview()
        self.btn_start.clicked.disconnect(self.start_run)
        self.btn_stop.clicked.disconnect(self.stop_run)
        self.btn_start.clicked.connect(self.start_series)
        self.btn_stop.clicked.connect(self.stop_series)
        # A frozen condition remains authoritative until Update selected is
        # pressed, but the UI should immediately reveal editor divergence.
        editor_widgets = (
            self.ed_base, self.cbo_source, self.cbo_x, self.cbo_y,
            self.condition_name,
            self.rad_mode_raw, self.rad_mode_derived, self.chk_sweep_bidirectional,
            self.chk_raw_vtg_active, self.chk_raw_vbg_active, self.chk_raw_vds_active,
            self.sp_raw_vtg_start, self.sp_raw_vtg_stop, self.sp_raw_vbg_start, self.sp_raw_vbg_stop,
            self.sp_raw_vds_start, self.sp_raw_vds_stop, self.sp_ratio, self.cbo_ratio_target,
            self.rad_sweep_doping, self.rad_sweep_efield, self.sp_derived_start, self.sp_derived_stop,
            self.sp_derived_fixed, self.btn_derived_vbias_fixed, self.btn_derived_vbias_swept,
            self.sp_derived_vds_fixed, self.sp_derived_vds_start, self.sp_derived_vds_stop,
            self.sp_n_points, self.sp_delay, self.sp_nsamp,
        )
        for widget in editor_widgets:
            if isinstance(widget, QtWidgets.QComboBox):
                signal = widget.currentTextChanged
            elif isinstance(widget, QtWidgets.QLineEdit):
                signal = widget.textChanged
            elif isinstance(widget, QtWidgets.QAbstractButton):
                signal = widget.toggled
            else:
                signal = getattr(widget, "valueChanged", None)
            if signal is not None:
                signal.connect(self._update_condition_edit_state)

    def set_field_thermal_comparison(self, report):
        self.bfield_envelope_banner.setText(
            "Live: Table 3 field-dependent protection; no automatic thermal resume.\n"
            + report.display())
        self.bfield_envelope_banner.setToolTip(
            "Last comparison observation. This does not pause, resume, or change live protection. "
            "Live protection uses a separate 0.1 K stop margin. First-stage temperature is not monitored.")

    def _load_tab_settings(self):
        """Load inherited and B-field settings, then refresh the preview.

        BaseMeasurementTab deliberately blocks widget signals while applying
        settings.  That prevents the line edit's ``textChanged`` signal from
        updating the preview during restore, so refresh explicitly after the
        load completes rather than relying on signal timing.
        """
        super()._load_tab_settings()
        self._update_bfield_preview()

    def _settings_widgets(self):
        widgets = super()._settings_widgets()
        # The B-field series is a tab-level input, so persist it alongside the
        # inherited Gate Scan editor settings when the tab is reopened.
        if hasattr(self, "bfield_fields"):
            widgets.append(("bfield_fields", self.bfield_fields))
        return widgets

    @staticmethod
    def _format_bfield_value(value: float) -> str:
        return format(float(value), ".12g")

    def _update_bfield_preview(self, *_args):
        """Render the same parsed ordered fields that execution will use."""
        if not hasattr(self, "bfield_preview"):
            return
        try:
            fields = GateScanFieldBatch.parse_fields(self.bfield_fields.text())
        except ValueError as exc:
            self.bfield_preview.setText(f"Invalid B-field series: {exc}")
            self.bfield_preview.setToolTip(str(exc))
            self.bfield_preview.setProperty("role", "warning-hint")
            return

        formatted = [self._format_bfield_value(value) for value in fields]
        if len(formatted) <= 12:
            compact = ", ".join(formatted)
        else:
            compact = ", ".join(formatted[:5] + ["…"] + formatted[-3:])
        self.bfield_preview.setText(
            f"Preview ({len(fields)} field{'s' if len(fields) != 1 else ''}): {compact}"
        )
        full = ", ".join(formatted)
        self.bfield_preview.setToolTip(
            f"Expanded ordered B fields ({len(fields)}): {full}"
        )
        self.bfield_preview.setProperty("role", "hint")

    def _condition_summary(self, params):
        return format_gate_scan_condition(params)

    def _condition_details(self, params):
        return format_gate_scan_condition(params, details=True)

    @staticmethod
    def _condition_fingerprint(params):
        """Compare only recipe values, excluding generated output paths."""
        from dataclasses import fields
        return tuple((field.name, getattr(params, field.name)) for field in fields(params)
                     if field.name not in {"output_csv_path", "output_metadata_path", "output_log_path"})

    def _editor_is_modified(self) -> bool:
        if not (0 <= self._selected_condition < len(self._conditions)) or self._loading_condition:
            return False
        self.collect_params()
        return (
            self.condition_name.text().strip() != self._conditions[self._selected_condition].name
            or self._condition_fingerprint(self.p) != self._condition_fingerprint(self._conditions[self._selected_condition].params)
        )

    def _update_condition_edit_state(self, *_args):
        if self._loading_condition or not hasattr(self, "condition_edit_status"):
            return
        modified = self._editor_is_modified()
        if modified:
            self._saved_condition_index = None
        name = self._conditions[self._selected_condition].name if 0 <= self._selected_condition < len(self._conditions) else ""
        number = self._selected_condition + 1
        saved = self._saved_condition_index == self._selected_condition and number > 0
        if hasattr(self, "condition_heading"):
            self.condition_heading.setText(f"Editing #{number} · {name}" if number > 0 else "No condition selected")
        self.condition_update.setText(f"Save #{number}" if number > 0 else "Save")
        self.condition_update.setToolTip(f"Save the editor values to condition #{number}: {name}")
        self.condition_edit_status.setText(
            "Unsaved changes" if modified else (f"✓ #{number} saved" if saved else "No unsaved changes")
        )
        self.condition_edit_status.setStyleSheet(
            "font-weight: bold; color: #92400e;" if modified else "font-weight: bold; color: #166534;"
        )
        if not modified and self._blocked_by_unsaved_edits:
            self._blocked_by_unsaved_edits = False
            message = f"#{number} has no unsaved changes."
            self.bfield_status.setText(message)
            self.set_status(message, "idle")
            if self._series_error_dialog is not None:
                self._series_error_dialog.close()
        if 0 <= self._selected_condition < self.condition_table.rowCount():
            item = self.condition_table.item(self._selected_condition, 1)
            if item is not None:
                base_name = self._conditions[self._selected_condition].name
                item.setText(base_name + (" (Modified)" if modified else " · ✓ Saved" if saved else ""))

    def _refresh_condition_table(self):
        self.condition_table.setRowCount(len(self._conditions))
        for row, condition in enumerate(self._conditions):
            params = condition.params
            values = (str(row + 1), condition.name, self._condition_summary(params))
            for col, value in enumerate(values):
                self.condition_table.setItem(row, col, QtWidgets.QTableWidgetItem(value))
            self.condition_table.item(row, 2).setToolTip(self._condition_details(params))
        if self._conditions and 0 <= self._selected_condition < len(self._conditions):
            self.condition_table.selectRow(self._selected_condition)
        self._update_series_buttons()
        if self._conditions and 0 <= self._selected_condition < len(self._conditions):
            self.condition_details.setText(self._condition_details(self._conditions[self._selected_condition].params))
            self._update_condition_edit_state()

    def _update_series_buttons(self):
        has = bool(self._conditions)
        selected = has and 0 <= self._selected_condition < len(self._conditions)
        self.condition_update.setEnabled(selected and not self._batch_locked)
        self.condition_duplicate.setEnabled(selected)
        self.condition_remove.setEnabled(len(self._conditions) > 1 and selected)

    def _condition_selected(self):
        rows = self.condition_table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if not 0 <= row < len(self._conditions):
            return
        previous = self._selected_condition
        if previous != row:
            self._saved_condition_index = None
        if previous != row and 0 <= previous < self.condition_table.rowCount():
            # Switching conditions intentionally discards unsaved editor
            # values; remove the stale marker from the row being left.
            previous_item = self.condition_table.item(previous, 1)
            if previous_item is not None:
                previous_item.setText(self._conditions[previous].name)
        self._selected_condition = row
        condition = self._conditions[row]
        self._loading_condition = True
        try:
            self.condition_name.setText(condition.name)
            self._set_ui_from_params(condition.params)
        finally:
            self._loading_condition = False
        self.condition_details.setText(self._condition_details(condition.params))
        self._update_condition_edit_state()
        self._update_series_buttons()

    def _add_condition(self):
        self._saved_condition_index = None
        self.collect_params()
        name = self.condition_name.text().strip() or f"Condition {len(self._conditions) + 1}"
        self._conditions.append(GateScanCondition(name, deepcopy(self.p)))
        self._selected_condition = len(self._conditions) - 1
        self._refresh_condition_table()

    def _update_condition(self):
        if self._batch_locked or not 0 <= self._selected_condition < len(self._conditions):
            return
        self.collect_params()
        name = self.condition_name.text().strip() or f"Condition {self._selected_condition + 1}"
        self._conditions[self._selected_condition] = GateScanCondition(name, deepcopy(self.p))
        self._refresh_condition_table()
        self._saved_condition_index = self._selected_condition
        self._update_condition_edit_state()

    def _duplicate_condition(self):
        if not 0 <= self._selected_condition < len(self._conditions):
            return
        source = self._conditions[self._selected_condition]
        self._saved_condition_index = None
        self._conditions.insert(self._selected_condition + 1, GateScanCondition(
            source.name + " copy", deepcopy(source.params), source.enabled,
        ))
        self._selected_condition += 1
        self._refresh_condition_table()

    def _remove_condition(self):
        if len(self._conditions) <= 1 or not 0 <= self._selected_condition < len(self._conditions):
            return
        self._conditions.pop(self._selected_condition)
        self._saved_condition_index = None
        self._selected_condition = min(self._selected_condition, len(self._conditions) - 1)
        self._refresh_condition_table()

    def _set_ui_from_params(self, params):
        self.bias2_editor.set_values(params)
        """Load a condition snapshot into the inherited Gate Scan editor."""
        controls = (
            (self.ed_base, params.base_name), (self.cbo_source, "Keithley 2400" if params.vds_source == "Keithley 2400" else f"NI DAQ ao{params.ao_channel}"),
            (self.cbo_x, params.plot_x_axis), (self.cbo_y, params.plot_choice),
            (self.rad_mode_raw, params.mode == "Raw"), (self.rad_mode_derived, params.mode != "Raw"),
            (self.chk_sweep_bidirectional, params.sweep_both_ways),
            (self.chk_raw_vtg_active, params.raw_vtg_active), (self.sp_raw_vtg_start, params.raw_vtg_start), (self.sp_raw_vtg_stop, params.raw_vtg_stop),
            (self.chk_raw_vbg_active, params.raw_vbg_active), (self.sp_raw_vbg_start, params.raw_vbg_start), (self.sp_raw_vbg_stop, params.raw_vbg_stop),
            (self.chk_raw_vds_active, params.raw_vds_active), (self.sp_raw_vds_start, params.raw_vds_start), (self.sp_raw_vds_stop, params.raw_vds_stop),
            (self.sp_ratio, params.derived_ratio), (self.sp_derived_start, params.derived_start), (self.sp_derived_stop, params.derived_stop), (self.sp_derived_fixed, params.derived_fixed),
            (self.sp_derived_vds_fixed, params.derived_vds_fixed), (self.sp_derived_vds_start, params.derived_vds_start), (self.sp_derived_vds_stop, params.derived_vds_stop),
            (self.sp_n_points, params.n_points), (self.sp_delay, params.delay), (self.sp_nsamp, params.n_sample),
        )
        for widget, value in controls:
            if isinstance(widget, QtWidgets.QAbstractButton):
                widget.setChecked(bool(value))
            elif isinstance(widget, QtWidgets.QComboBox):
                if is_value_combo(widget):
                    select_combo_value(widget, value)
                else:
                    widget.setCurrentText(str(value))
            elif isinstance(widget, QtWidgets.QLineEdit):
                widget.setText(str(value))
            else:
                widget.setValue(value)
        # Vds source determines the available plot channels; restore the
        # stored y channel only after rebuilding that option list.
        self._update_plot_axis_choices()
        self.cbo_x.setCurrentText(str(params.plot_x_axis))
        self.cbo_y.setCurrentText(str(params.plot_choice))
        self.cbo_ratio_target.setCurrentIndex(0 if params.derived_ratio_target == "Vbg" else 1)
        self.rad_sweep_doping.setChecked(params.derived_axis == "Doping")
        self.rad_sweep_efield.setChecked(params.derived_axis != "Doping")
        self.btn_derived_vbias_fixed.setChecked(params.derived_vds_mode == "Fixed")
        self.btn_derived_vbias_swept.setChecked(params.derived_vds_mode != "Fixed")
        self.p = deepcopy(params)
        self._update_mode_ui()
        self.refresh_output_preview()

    def capture_field_batch_requests(self):
        if self._editor_is_modified():
            self.bfield_status.setText(
                "Unsaved editor changes are not part of this series. "
                f"Press Save #{self._selected_condition + 1} to save them before starting."
            )
        calibration = self.verified_run_calibration(capture_settings=False)
        if calibration is None:
            raise ValueError("Signal-chain verification failed")
        if not self._conditions:
            raise ValueError("Add at least one scan condition")
        requests = []
        for condition in self._conditions:
            if not condition.enabled:
                continue
            params = deepcopy(condition.params)
            required = ["daq", "g1", "g2"]
            if params.vds_source == "Keithley 2400":
                required.append("g3")
            if params.bias2_mode != "Disabled":
                required.append("g4")
            requests.append((params, tuple(required), calibration, condition.name))
        required_all = tuple(dict.fromkeys(name for _params, required, _cal, _name in requests for name in required))
        missing = [name for name in required_all if not self.device_manager.is_connected(name)]
        if missing:
            raise ValueError("Connect required devices before starting: " + ", ".join(missing).upper())
        return requests

    def set_field_batch_condition(self, params):
        # Keep the inherited validation and worker setup pointed at the same
        # frozen condition that the orchestrator selected.  This is important
        # when consecutive rows switch between Raw and Doping/E-field modes.
        self._set_ui_from_params(params)
        self.p = deepcopy(params)
        self._batch_params = deepcopy(params)

    def validate_field_batch_request(self, params):
        """Validate a frozen condition without depending on current widgets."""
        if params.mode == "Raw":
            if not any((params.raw_vtg_active, params.raw_vbg_active, params.raw_vds_active)):
                raise ValueError("Raw trajectory needs at least one active variable")
        elif abs(float(params.derived_ratio)) < 1e-12:
            raise ValueError("Derived trajectory requires a non-zero ratio")
        from app.workers.line_sweep import LineSweepWorker
        limited = deepcopy(params)
        limited.n_points = 2
        connections = deepcopy(self.conns)
        for name, setting in (("g1", "gate1_max_voltage_v"), ("g2", "gate2_max_voltage_v"),
                              ("g3", "gate3_max_voltage_v")):
            applied = self.device_manager.applied_gate_voltage_limit(name)
            if applied > 0:
                setattr(connections, setting, min(applied, getattr(connections, setting)))
        worker = LineSweepWorker(limited, self.save, connections)
        worker._validate_trajectory_limits(worker._build_trajectory())

    def begin_field_batch(self, params, required_devices, calibration=None):
        if not super().begin_field_batch(params, required_devices, calibration):
            return False
        try:
            from app.constants import GATE_BIAS_RAMP_STEP_V, SAFE_RAMP_STEP_V
            from app.voltage_resolution import validate_source_targets
            from app.bias_control import bias2_target, validate_bias2
            from app.workers.line_sweep import LineSweepWorker
            plans = []
            for condition in self._conditions:
                if condition.enabled:
                    p = condition.params
                    worker = LineSweepWorker(p, self.save, self.conns)
                    plans.append((p, worker._build_trajectory()))
            for name, key, label in (("g1", "vtg", "G1 / Vtg"), ("g2", "vbg", "G2 / Vbg")):
                validate_source_targets(self.device_manager.get_session(name),
                    [point[key] for p, points in plans for point in points], label,
                    ramp_step=min([GATE_BIAS_RAMP_STEP_V] + [p.vg_ramp for p, _ in plans]), refresh=True)
            vds_plans = [(p, points) for p, points in plans if p.vds_source == "Keithley 2400"]
            if vds_plans:
                validate_source_targets(self.device_manager.get_session("g3"),
                    [point["vds"] for p, points in vds_plans for point in points], "G3 / Vds",
                    ramp_step=min([SAFE_RAMP_STEP_V] + [p.vds_ramp for p, _ in vds_plans]), refresh=True)
            bias2_plans = [(p, points) for p, points in plans if p.bias2_mode != "Disabled"]
            if bias2_plans:
                validate_source_targets(self.device_manager.get_session("g4"),
                    [bias2_target(p, point["vds"]) for p, points in bias2_plans for point in points],
                    "G4 / Bias2", ramp_step=min(p.bias2_ramp for p, _ in bias2_plans), refresh=True)
                for p, points in bias2_plans:
                    validate_bias2(p, points, self.device_manager, p.vds_source != "None")
            return True
        except Exception as exc:
            self.finish_field_batch()
            self._show_series_error(f"B-field Gate Scan preflight: {exc}")
            return False

    def _apply_batch_lock(self):
        """Lock every editor while the reserved series owns the instruments."""
        if not hasattr(self, "control_widget"):
            return
        self.condition_update.setEnabled(not self._batch_locked and self._selected_condition >= 0)
        for widget in self.control_widget.findChildren(QtWidgets.QWidget):
            if widget is self.btn_stop:
                continue
            if isinstance(widget, (QtWidgets.QAbstractButton, QtWidgets.QComboBox,
                                   QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox,
                                   QtWidgets.QTableWidget)):
                widget.setEnabled(not self._batch_locked)
        self.run_panel.set_start_available(
            not self._batch_locked and self.worker_thread is None
        )
        self.btn_stop.setEnabled(self._batch_locked or self.worker is not None)

    def _required_devices(self):
        if self._batch_devices_claimed and self._batch_params is not None:
            required = ["daq", "g1", "g2"]
            if self._batch_params.vds_source == "Keithley 2400":
                required.append("g3")
            if self._batch_params.bias2_mode != "Disabled":
                required.append("g4")
            return required
        return super()._required_devices()

    def set_field_batch_orchestrator(self, orchestrator):
        self._bfield_orchestrator = orchestrator
        orchestrator.set_review_validator(self._batch_review_valid)
        orchestrator.state_changed.connect(self._on_batch_state_changed)
        if hasattr(orchestrator, "continuation_changed"):
            orchestrator.continuation_changed.connect(self.run_panel.set_continuation)
        orchestrator.progress_changed.connect(self._on_batch_progress_changed)
        orchestrator.error.connect(self._on_batch_error)
        orchestrator.finished.connect(self._on_batch_finished)
        orchestrator.stopped.connect(self._on_batch_stopped)
        if hasattr(orchestrator, "activity"):
            orchestrator.activity.connect(self._on_batch_activity)

    def _batch_context_text(self) -> str:
        orchestrator = self._bfield_orchestrator
        context = getattr(orchestrator, "event_context", {}) if orchestrator else {}
        parts = []
        condition_index = context.get("condition_index")
        if condition_index is not None:
            condition = f"condition {condition_index}"
            if context.get("condition_name"):
                condition += f" ({context['condition_name']})"
            parts.append(condition)
        target = context.get("target_t")
        if target is not None:
            parts.append(f"target {float(target):+.6f} T")
        if context.get("job_count"):
            parts.append(f"job {context.get('job_index')}/{context['job_count']}")
        return f" [{', '.join(parts)}]" if parts else ""

    def _append_series_display(self, message: str, category: str = "INFO"):
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        self.log.appendPlainText(f"{stamp} [{category}] {str(message)}{self._batch_context_text()}")
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _on_batch_state_changed(self, phase: str, detail: str):
        self.resume_series_action.setEnabled(not bool(self._bfield_orchestrator and self._bfield_orchestrator.active))
        status_detail = detail
        if phase == "thermal_wait":
            status_detail = (detail + "\nNormal waits continue automatically. "
                             "Protection pauses require confirmation.").strip()
        self.set_status(detail or phase, phase, status_detail)
        self.bfield_status.setText(f"{phase}: {detail}")
        self._append_series_display(f"{phase}: {detail}", "PHASE")

    def _on_batch_progress_changed(self, index: int, count: int, detail: str):
        self.run_panel.progress.setFormat(f"Series step {min(index + 1, count)}/{count} · %p%")
        self.bfield_status.setText(f"{detail} — step {min(index + 1, count)}/{count}")
        self._append_series_display(
            f"{detail} — step {min(index + 1, count)}/{count}", "PROGRESS"
        )

    def _on_batch_error(self, message: str):
        self._blocked_by_unsaved_edits = False
        self._show_series_error(message)

    def _show_series_error(self, message: str):
        """Keep errors beside Start and surface them without blocking cleanup."""
        self.bfield_status.setText(f"Error: {message}")
        self.set_status(f"B-field Gate Scan: {message}", "error", message)
        self._append_series_display(str(message), "ERROR")
        if self._series_error_dialog is None:
            dialog = QtWidgets.QMessageBox(self)
            dialog.setWindowTitle("B-field Gate Scan — action required")
            dialog.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            dialog.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Ok)
            self._series_error_dialog = dialog
        self._series_error_dialog.setText(str(message))
        # open() returns immediately: magnet/error cleanup must keep running.
        self._series_error_dialog.open()

    def _on_batch_finished(self):
        self.set_status("B-field series complete", "finished")
        self.run_panel.progress.setFormat("%p%")
        self.bfield_status.setText("B-field series complete")
        self._append_series_display("B-field series complete", "COMPLETE")

    def _on_batch_stopped(self, message: str):
        self.set_status(message, "stopped", message)
        self.run_panel.progress.setFormat("%p%")
        self.bfield_status.setText(f"Stopped: {message}")
        self._append_series_display(str(message), "STOP")

    def _on_batch_activity(self, event):
        """Render magnet and structured batch events without overwriting history."""
        if not isinstance(event, dict):
            self._append_series_display(str(event), "INFO")
            return
        if event.get("ui_duplicate"):
            return
        timestamp = str(
            event.get("timestamp")
            or datetime.now().astimezone().isoformat(timespec="seconds")
        )
        category = str(event.get("category") or "INFO")
        message = str(event.get("message") or "")
        context = event.get("context") or {}
        parts = []
        if context.get("condition_index") is not None:
            condition = f"condition {context['condition_index']}"
            if context.get("condition_name"):
                condition += f" ({context['condition_name']})"
            parts.append(condition)
        if context.get("target_t") is not None:
            parts.append(f"target {float(context['target_t']):+.6f} T")
        if context.get("job_count"):
            parts.append(f"job {context.get('job_index')}/{context['job_count']}")
        suffix = f" [{', '.join(parts)}]" if parts else ""
        if category in {"WAIT", "COOLDOWN", "FAULT"} or (category == "MAGNET" and any(word in message.lower() for word in ("match", "settling", "waiting", "default"))):
            prefix = "Instrument fault" if category == "FAULT" else "Waiting / verifying"
            self.bfield_status.setText(f"{prefix}: {message}")
            self.set_status(f"{prefix}: {message}", "error" if category == "FAULT" else "running")
        self.log.appendPlainText(f"{timestamp} [{category}] {message}{suffix}")
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def set_batch_magnet_context(self, backend_name):
        self._bfield_backend = str(backend_name or "1000")
        self.bfield_control_row.setVisible(self._bfield_backend == "1000")
        self._update_connection_hint()

    def start_series(self):
        if cfg.setup.magnet_backend != "1000":
            self._show_series_error("B-field batch requires the configured attoDRY1000")
            return
        if self._bfield_orchestrator is not None and self._bfield_orchestrator.active:
            self._bfield_orchestrator.continue_after_temperature_check()
            return
        # A B-field series must be reproducible: never run an older frozen
        # recipe while the selected editor visibly contains a newer one.
        if self._editor_is_modified():
            self._blocked_by_unsaved_edits = True
            self._show_series_error(
                f"Cannot start: condition #{self._selected_condition + 1} has unsaved changes. "
                f"Press Save #{self._selected_condition + 1} (or switch to a saved condition) before starting."
            )
            return
        if self._bfield_orchestrator is None:
            self._show_series_error("B-field controller is unavailable")
            return
        if self._bfield_backend != "1000":
            self._show_series_error("Select attoDRY1000 (APS100) in Magnet Control")
            return
        self.bfield_status.setText("Starting B-field series…")
        self.set_status("Starting B-field series…", "running")
        self._bfield_orchestrator.start(self.bfield_fields.text())

    def resume_series(self):
        if cfg.setup.magnet_backend != "1000" or self._bfield_backend != "1000":
            self._show_series_error("B-field batch requires the configured attoDRY1000")
            return
        if self._bfield_orchestrator is None or self._bfield_orchestrator.active:
            return
        if self._editor_is_modified():
            self._show_series_error("Save the selected condition before verifying a resume checkpoint")
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Resume B-field Gate Scan", self._planned_output.output_dir,
            "Gate Scan checkpoints (*_bfield_batch_checkpoint.json)",
        )
        if not path:
            return
        self.set_status("Verifying checkpoint, recipes and completed files...", "running")
        if self._bfield_orchestrator.resume(path):
            self.bfield_fields.setText(", ".join(str(v) for v in self._bfield_orchestrator._state.request.fields_t))

    def stop_series(self):
        if self._bfield_orchestrator is not None and self._bfield_orchestrator.active:
            self._bfield_orchestrator.stop()
        elif self.worker is not None:
            self.stop_run()
