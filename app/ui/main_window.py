from __future__ import annotations

import sys
import os
import math
import time

from PySide6 import QtWidgets
from PySide6.QtCore import Qt, QSignalBlocker, QTimer

from app.app_identity import APP_NAME, configure_qapp, set_windows_app_id
from app.update_check import UpdateService
from app.device_manager import DeviceManager
from app.engine.gate_scan_field_batch import GateScanFieldBatch
from app.engine.bfield_transport_router import BFieldTransportRouter
from app.settings import get_app_settings, magnetic_controls_visible, MAGNETIC_CONTROLS_KEY
from controllers.attodry2100_controller import AttoDRY2100Controller
from controllers.magnet_controller import MagnetController
from controllers.lakeshore335_controller import LakeShore335Controller
from app.thermal_safety import ThermalSafetyEvaluator
from app.signal_chain import SignalChainSnapshot
from app.ui.dock import ConnDock
from app.ui.instrument_workspace import InstrumentWorkspace
from app.ui.measurement_workflow import MeasurementWorkflow
from app.ui.lockin_panel import LockinPanel
from app.ui.magnet_panel import MagnetPanel
from app.ui.unavailable_controller import UnavailableController
from app.ui.style_manager import apply_app_style, install_style_reload
from app.ui.workspace_state import save_workspace, restore_workspace, reset_workspace
from utils.config import cfg
from app.ui.tabs.cosweep_tab import CoSweepTab
from app.ui.tabs.dual_gate_tab import DualGateTab
from app.ui.tabs.gate_scan_tab import GateScanTab
from app.ui.tabs.bfield_gate_scan_tab import BFieldGateScanTab
from app.ui.tabs.bfield_transport_tab import BFieldTransportTab
from app.ui.tabs.photocurrent_tab import PhotocurrentTab
from app.ui.sample_temperature_bar import SampleTemperatureBar
from app.curve_history import device_history_folder
from app.ui.history_viewer_launcher import HistoryViewerLauncher
from app.ui.png_export_process import PngExportProcess
from app.ui.measurement_png_coordinator import MeasurementPngCoordinator


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            apply_app_style(app, font_size_pt=cfg.font_size_pt)

        self.setWindowTitle(APP_NAME)
        app = QtWidgets.QApplication.instance()
        if app is not None and not app.windowIcon().isNull():
            self.setWindowIcon(app.windowIcon())
        self.resize(1400, 860)
        self.workspace_menu = QtWidgets.QMenuBar()
        self.view_menu = self.workspace_menu.addMenu("View")
        self.reload_style_action = install_style_reload(
            self, self.view_menu, font_size_provider=lambda: cfg.font_size_pt)
        self.view_menu.addAction("Reset window layout", lambda: reset_workspace(self))
        self.magnetic_controls_action = self.view_menu.addAction("Show magnetic controls")
        self.magnetic_controls_action.setCheckable(True)
        self.magnetic_controls_action.setChecked(magnetic_controls_visible())
        self.magnetic_controls_action.toggled.connect(self._set_magnetic_controls_visible)
        self.tools_menu = self.workspace_menu.addMenu("Tools")
        self.runtime_settings_action = self.tools_menu.addAction("Runtime settings…", self._show_runtime_settings)
        self.preview_action = self.tools_menu.addAction("Offline UI preview…", self._open_ui_preview)
        frozen = bool(getattr(sys, "frozen", False))
        self.preview_action.setEnabled(not frozen and os.environ.get("TRANSPORT_UI_PREVIEW") != "1")
        if frozen:
            self.preview_action.setText("Offline UI preview (source checkout only)")
            self.preview_action.setToolTip("Run the Python source checkout to use the development preview.")
        self._setup_updates()
        self._runtime_settings_dialog = None
        self._last_measurement_page = "Vds Sweep"

        cfg.setup.validate()
        self.setup_backend = cfg.setup.magnet_backend
        self.magnet1000 = (MagnetController(parent=self) if self.setup_backend == "1000"
                           else UnavailableController(self))
        self.magnet2100 = (AttoDRY2100Controller(config=cfg.attodry2100, parent=self)
                           if self.setup_backend == "2100" else UnavailableController(self))
        self._experiment_2100_field = None
        self._experiment_2100_temperature = None
        self.magnet2100.snapshot_updated.connect(lambda value: setattr(self, "_experiment_2100_field", value))
        self.magnet2100.temperature_updated.connect(lambda value: setattr(self, "_experiment_2100_temperature", value))
        self.magnet2100.disconnected.connect(lambda: setattr(self, "_experiment_2100_temperature", None))
        self.lakeshore335 = (LakeShore335Controller(parent=self, interlock=self.magnet1000.heating_interlock)
                             if self.setup_backend == "1000" else UnavailableController(self))
        self.thermal_safety = ThermalSafetyEvaluator(cfg.lakeshore335)
        if self.setup_backend == "1000":
            self.magnet1000._worker.thermal_source = self.thermal_safety
            self.magnet1000._worker.thermal_field_updated.connect(self.thermal_safety.note_magnet_snapshot)
            self.magnet1000.snapshot_updated.connect(self.thermal_safety.note_magnet_snapshot)
            self.magnet1000.disconnected.connect(lambda: self.thermal_safety.note_magnet_snapshot(None))
        self.sample_temperature_bar = SampleTemperatureBar(
            self.lakeshore335, cfg.lakeshore335, self, save_config=cfg.save, compact=True)
        self.magnet_panel = MagnetPanel(
            self.magnet1000, self.magnet2100, self, self.lakeshore335, self.thermal_safety,
            sample_temperature_control=self.sample_temperature_bar, configured_backend=self.setup_backend)
        if self.setup_backend == "none":
            self.magnet_panel._backend = "none"
            self.magnet_panel._connected["none"] = False
        self.conn_dock = ConnDock()
        self.conn_dock.load_settings()
        self.conn_dock.stop_requested.connect(self.on_emergency_stop)

        self.save_root = self.conn_dock.save_root
        self.connections = self.conn_dock.conns
        self.device_manager = DeviceManager(self.connections)
        self.conn_dock.set_device_manager(self.device_manager)
        self.refresh_models_from_ui()

        self.lockin_panel = LockinPanel(self.device_manager)
        self.drive_lockin_panel = LockinPanel(self.device_manager, session_name="lockin_drive")
        self.drive_lockin_panel.stop_sweep_requested.connect(self._stop_active_sweep_for_lockin_settings)
        self.conn_dock.bind_lockin_panels(self.lockin_panel, self.drive_lockin_panel)
        self.lockin_panel.stop_sweep_requested.connect(self._stop_active_sweep_for_lockin_settings)
        self.instrument_workspace = InstrumentWorkspace(
            self.conn_dock, self.magnet_panel, self.lockin_panel, self.device_manager, self, drive_lockin=self.drive_lockin_panel
        )
        self.instrument_dock = QtWidgets.QDockWidget("Instruments", self)
        self.instrument_dock.setObjectName("instrumentWorkspace")
        self.instrument_dock.setWidget(self.instrument_workspace)
        self.instrument_dock.setMinimumWidth(370)
        self.instrument_dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea)
        self.instrument_dock.setFeatures(QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.instrument_dock)
        self.view_menu.addAction(self.instrument_dock.toggleViewAction())
        self.command_bar = QtWidgets.QToolBar("Workspace", self)
        self.command_bar.setObjectName("workspaceCommands")
        self.command_bar.setMovable(False)
        self.command_bar.addAction(self.instrument_dock.toggleViewAction())
        self.command_bar.addAction("Devices...", self.instrument_workspace.show_devices)
        self.command_bar.addAction("Sample / Files...", self.instrument_workspace.show_experiment)
        self.command_bar.addAction("Signal chain...", self.instrument_workspace.show_signal_chain)
        self.active_run_button = QtWidgets.QPushButton("No active measurement")
        self.active_run_button.setMaximumWidth(270)
        self.active_run_button.setEnabled(False)
        self.active_run_button.clicked.connect(self._show_active_measurement)
        self.command_bar.addWidget(self.active_run_button)
        spacer = QtWidgets.QWidget()
        spacer.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Preferred)
        self.command_bar.addWidget(spacer)
        # Move the existing button: its original stop_requested routing stays intact.
        self.conn_dock.layout().removeWidget(self.conn_dock.btn_stop)
        self.conn_dock.btn_stop.setText("STOP ALL / ZERO VOLTAGES")
        self.conn_dock.btn_stop.setToolTip("Stop measurements, request safe voltage ramps to 0 V, and pause magnets. This does not mean zero magnetic field.")
        # A permanent header keeps Stop outside toolbar overflow and away from
        # the native caption buttons and resizing edges. Hideable tools follow it.
        self.workspace_header = QtWidgets.QWidget(self)
        header_layout = QtWidgets.QVBoxLayout(self.workspace_header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(0)
        header_layout.addWidget(self.workspace_menu)
        self.stop_strip = QtWidgets.QWidget()
        stop_layout = QtWidgets.QHBoxLayout(self.stop_strip)
        stop_layout.setContentsMargins(24, 12, 24, 12)
        stop_layout.setSpacing(0)
        stop_layout.addWidget(self.conn_dock.btn_stop)
        stop_layout.addSpacing(32)
        stop_layout.addWidget(self.command_bar, 1)
        header_layout.addWidget(self.stop_strip)
        self.setMenuWidget(self.workspace_header)
        self.conn_dock.btn_stop.setAutoDefault(False)
        self.conn_dock.btn_stop.setAccessibleName("Stop all measurements and ramp voltages to zero")

        self.tabs = QtWidgets.QTabWidget()
        self.temperature_summary = QtWidgets.QWidget()
        temperature_layout = QtWidgets.QHBoxLayout(self.temperature_summary)
        temperature_layout.setContentsMargins(8, 4, 8, 4)
        self.temperature_summary_label = QtWidgets.QLabel()
        self.temperature_summary_label.setWordWrap(True)
        self.temperature_summary_label.setTextFormat(Qt.TextFormat.PlainText)
        self.temperature_summary_label.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.temperature_controls_button = QtWidgets.QPushButton("Temperature controls…")
        self.temperature_controls_button.clicked.connect(self._show_temperature_controls)
        temperature_layout.addWidget(self.temperature_summary_label, 1)
        temperature_layout.addWidget(self.temperature_controls_button)
        central = QtWidgets.QWidget()
        central_layout = QtWidgets.QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self.temperature_summary)
        central_layout.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self.tab_dual = DualGateTab(self.save_root, self.connections, self.device_manager, get_global_rates_callable=self.conn_dock.get_rates, get_signal_chain_callable=self.signal_chain_snapshot)
        self.tab_cosweep = CoSweepTab(self.save_root, self.connections, self.device_manager, get_global_rates_callable=self.conn_dock.get_rates, get_ao_items_callable=self.tab_dual.get_ao_items_if_available, get_signal_chain_callable=self.signal_chain_snapshot)
        self.tab_gate_scan = GateScanTab(self.save_root, self.connections, self.device_manager, get_global_rates_callable=self.conn_dock.get_rates, get_ao_items_callable=self.tab_dual.get_ao_items_if_available, get_signal_chain_callable=self.signal_chain_snapshot)
        self.tab_bfield_gate_scan = BFieldGateScanTab(self.save_root, self.connections, self.device_manager, get_global_rates_callable=self.conn_dock.get_rates, get_ao_items_callable=self.tab_dual.get_ao_items_if_available, get_signal_chain_callable=self.signal_chain_snapshot)
        self.tab_bfield_transport = BFieldTransportTab(self.save_root, self.connections, self.device_manager, get_global_rates_callable=self.conn_dock.get_rates, get_signal_chain_callable=self.signal_chain_snapshot)
        self.bfield_transport_controller = BFieldTransportRouter(
            self.magnet1000 if self.setup_backend == "1000" else None,
            self.magnet2100 if self.setup_backend == "2100" else None,
            self.tab_bfield_transport, self.device_manager,
            thermal_safety=self.thermal_safety, parent=self,
            selected_backend_callable=lambda: self.magnet_panel._backend,
            review_valid_callable=self.magnet_panel._review_valid,
        )
        self.tab_bfield_transport.set_execution_controller(self.bfield_transport_controller)
        self.magnet_panel.backend_changed.connect(self.tab_bfield_transport.set_magnet_backend)
        self.tab_bfield_transport.set_magnet_backend(self.magnet_panel._backend)
        self.magnet2100.state_changed.connect(self.tab_bfield_transport.refresh_hardware_readiness)
        self.magnet2100.operation_finished.connect(self.tab_bfield_transport.refresh_hardware_readiness)
        if hasattr(self.magnet2100, "exclusive_changed"):
            self.magnet2100.exclusive_changed.connect(self.tab_bfield_transport.refresh_hardware_readiness)
        self.bfield_transport_controller.lakeshore_controller = self.lakeshore335
        # If closing the window has to wait for an APS100 Persistent
        # acknowledgement after a successful Driven transport, retry the
        # close event automatically once that safety transition completes.
        self.bfield_transport_controller.shutdown_ready.connect(self.close)
        self.tab_photocurrent = PhotocurrentTab(self.save_root, self.connections, self.device_manager, get_global_rates_callable=self.conn_dock.get_rates, get_ao_items_callable=self.tab_dual.get_ao_items_if_available, get_signal_chain_callable=self.signal_chain_snapshot)
        self.gate_scan_field_batch = GateScanFieldBatch(
            self.magnet1000,
            self.tab_bfield_gate_scan,
            self,
            selected_backend_callable=lambda: self.magnet_panel._backend,
            thermal_safety=self.thermal_safety,
            lakeshore_controller=self.lakeshore335,
        )
        self.gate_scan_field_batch.measurement_temperature_provider = self.sample_temperature_bar.measurement_settings
        self.lakeshore335.snapshot_updated.connect(self.gate_scan_field_batch.on_lakeshore_snapshot)
        self.lakeshore335.snapshot_updated.connect(self.bfield_transport_controller.on_lakeshore_snapshot)
        self.lakeshore335.snapshot_updated.connect(self.tab_bfield_transport.refresh_hardware_readiness)
        self.lakeshore335.disconnected.connect(self._clear_lakeshore_thermal)
        self.lakeshore335.disconnected.connect(self.gate_scan_field_batch.on_lakeshore_disconnected)
        self.lakeshore335.disconnected.connect(self.bfield_transport_controller.on_lakeshore_disconnected)
        self.lakeshore335.disconnected.connect(self.tab_bfield_transport.refresh_hardware_readiness)
        self.lakeshore335.snapshot_updated.connect(self.magnet_panel._on_lakeshore_snapshot)
        self.lakeshore335.snapshot_updated.connect(self.tab_bfield_gate_scan.set_temperature_safety)
        self.lakeshore335.fault.connect(lambda message: self.tab_bfield_gate_scan.set_temperature_safety(None, message))
        self.lakeshore335.fault.connect(self.bfield_transport_controller._on_fault)
        self.tab_bfield_gate_scan.set_field_batch_orchestrator(self.gate_scan_field_batch)
        self.magnet_panel.backend_changed.connect(
            self.tab_bfield_gate_scan.set_batch_magnet_context
        )
        self.magnet_panel.backend_changed.connect(self._update_temperature_summary)
        self.sample_temperature_bar.readiness_changed.connect(self._sync_temperature_start_gate)
        self._sync_temperature_start_gate(self.sample_temperature_bar.is_ready())
        pending_signal = getattr(self.lakeshore335, "input_configuration_pending_changed", None)
        if pending_signal is not None:
            pending_signal.connect(self._on_ls_input_pending)
        self.lakeshore335.control_result.connect(lambda *_: self._update_ls_input_summary())
        self.lakeshore335.disconnected.connect(self._update_ls_input_summary)
        self._update_ls_input_summary()
        self.tab_bfield_gate_scan.set_batch_magnet_context(self.magnet_panel._backend)
        self.tabs.addTab(self.tab_dual, "Vds Sweep")
        self.tabs.addTab(self.tab_gate_scan, "Gate Scan")
        if self.setup_backend == "1000":
            self.tabs.addTab(self.tab_bfield_gate_scan, "B-field Gate Scan")
        if self.setup_backend != "none":
            self.tabs.addTab(self.tab_bfield_transport, "B-field Sweep")
        else:
            self.temperature_summary.hide()
            self.instrument_workspace.pages.setTabVisible(1, False)
            for tab in (self.tab_gate_scan, self.tab_bfield_gate_scan):
                if tab.exp_bfield_batch is not None:
                    tab.exp_bfield_batch.hide()
            for tab in (self.tab_bfield_gate_scan, self.tab_bfield_transport):
                tab.run_panel.set_start_blocked("setup", True)
        self.tabs.addTab(self.tab_cosweep, "2D Map")
        self.tabs.addTab(self.tab_photocurrent, "Photocurrent")
        self.tab_curve_compare = HistoryViewerLauncher(
            lambda: device_history_folder(self.conn_dock.to_models()[1]), self
        )
        self._png_close_pending = False
        self.tab_curve_compare.shutdown_ready.connect(self.close)
        self.tabs.addTab(self.tab_curve_compare, "Curve Compare")
        self.tabs.currentChanged.connect(self._on_workspace_page_changed)
        self._bind_save_preview_updates()
        self.conn_dock.signal_chain_changed.connect(self._on_signal_chain_changed)
        self.lockin_panel.settings_changed.connect(self._on_signal_chain_changed)
        self._bind_plot_mode_settings()
        self._load_plot_mode_settings()
        self.png_exporter = PngExportProcess(self)
        self.png_exporter.completed.connect(self._png_export_completed)
        self.tab_curve_compare.bind_exporter(self.png_exporter)
        self.png_coordinator = MeasurementPngCoordinator(
            self._measurement_tabs(), self.png_exporter, self.tab_curve_compare.auto_png_check.isChecked, self
        )
        for tab in self._measurement_tabs():
            tab.refine_parameter_presentation()
            tab.workflow = MeasurementWorkflow(tab)
            tab.run_panel.running_changed.connect(self._update_active_measurement)
            tab.run_panel.status_changed.connect(self._update_active_measurement)
            tab.run_panel.running_changed.connect(self._refresh_history_after_run)
            tab.run_panel.status_changed.connect(self._refresh_history_after_run)
        self.gate_scan_field_batch.state_changed.connect(self._update_active_measurement)
        self.gate_scan_field_batch.finished.connect(self._update_active_measurement)
        self.gate_scan_field_batch.stopped.connect(self._update_active_measurement)
        self.gate_scan_field_batch.error.connect(self._update_active_measurement)
        self.resizeDocks([self.instrument_dock], [370], Qt.Orientation.Horizontal)
        self.magnet_panel.auto_selection_allowed = lambda: not self._active_measurement_tabs()
        self._update_active_measurement()
        self._temperature_summary_timer = QTimer(self)
        self._temperature_summary_timer.setInterval(500)
        self._temperature_summary_timer.timeout.connect(self._update_temperature_summary)
        self._temperature_summary_timer.start()
        self._update_temperature_summary()
        self._temperature_summary_timer.timeout.connect(self._update_ls_input_summary)
        restore_workspace(self)
        self._apply_magnetic_controls_visible(self.magnetic_controls_action.isChecked())
        self.update_service.start()

    def _setup_updates(self):
        self.update_service = UpdateService(self)
        self._update_dialog = None
        self.update_service.setInstallGuard(lambda: getattr(self, "_png_close_pending", False) or self._runtime_settings_idle())
        self.update_service.installRequested.connect(self.close)
        self._update_notice_requested = False
        self._dismissed_update_version = ""
        self.tools_menu.addSeparator()
        self.check_updates_action = self.tools_menu.addAction("Check for updates...", self._check_updates)
        self.auto_updates_action = self.tools_menu.addAction("Automatically check for updates")
        self.auto_updates_action.setCheckable(True)
        self.auto_updates_action.setChecked(self.update_service.autoCheck)
        self.auto_updates_action.toggled.connect(self.update_service.setAutoCheck)
        self.update_notice = QtWidgets.QWidget(self)
        notice_layout = QtWidgets.QHBoxLayout(self.update_notice)
        notice_layout.setContentsMargins(6, 0, 0, 0)
        self.update_notice_label = QtWidgets.QLabel()
        self.update_notice_label.setWordWrap(True)
        self.update_notice_label.setMaximumWidth(480)
        notice_layout.addWidget(self.update_notice_label)
        self.update_download_button = QtWidgets.QPushButton("Download update")
        self.update_download_button.setToolTip(
            "Open the update dialog to download the installer.")
        self.update_download_button.clicked.connect(self.update_service.openDialog)
        notice_layout.addWidget(self.update_download_button)
        self.update_dismiss_button = QtWidgets.QPushButton("Dismiss")
        self.update_dismiss_button.clicked.connect(self._dismiss_update_notice)
        notice_layout.addWidget(self.update_dismiss_button)
        self.statusBar().addPermanentWidget(self.update_notice)
        self.update_service.changed.connect(self._update_release_status)
        self._update_release_status()

    def _check_updates(self):
        self._update_notice_requested = True
        self._dismissed_update_version = ""
        self.update_service.checkNow()
        self._update_release_status()

    def _dismiss_update_notice(self):
        self._update_notice_requested = False
        if self.update_service.available:
            self._dismissed_update_version = self.update_service.latestVersion
        self.update_notice.hide()

    def _update_release_status(self):
        service = self.update_service
        if service.dialogVisible and self._update_dialog is None:
            from app.ui.update_dialog import UpdateDialog
            self._update_dialog = UpdateDialog(service, self)
        self.check_updates_action.setEnabled(not service.checking)
        self.auto_updates_action.blockSignals(True)
        self.auto_updates_action.setChecked(service.autoCheck)
        self.auto_updates_action.blockSignals(False)
        text = (f"Transport {service.latestVersion} is available (installed: {service.currentVersion})."
                if service.available else service.message)
        self.update_notice_label.setText(text)
        self.update_notice_label.setToolTip(text)
        self.update_download_button.setVisible(service.available)
        new_release = (service.available
                       and service.latestVersion != self._dismissed_update_version)
        self.update_notice.setVisible(bool(text) and (new_release or self._update_notice_requested))

    def _save_workspace_state(self):
        save_workspace(self)

    def _runtime_settings_idle(self):
        return not (
            self._png_close_pending or self._active_measurement_tabs()
            or self.bfield_transport_controller.active or self.gate_scan_field_batch.active
            or self.device_manager.is_busy() or self.device_manager.current_in_use()
            or self.magnet1000.exclusive_owner or self.magnet2100.has_pending_work
            or self.magnet_panel._busy_1000 or self.magnet_panel._busy_2100
            or self.magnet_panel._aps_connect_pending or self.magnet_panel._detect_pending
            or self.magnet_panel._temp_request_pending
            or self.sample_temperature_bar._pending_operation
            or self.lockin_panel._worker is not None or self.drive_lockin_panel._worker is not None
        )

    def _set_magnetic_controls_visible(self, visible):
        rejection = ""
        if not visible and (not self._runtime_settings_idle()
                            or any(self.magnet_panel._connected.values())
                            or self.magnet1000.is_connected
                            or self.lakeshore335.is_connected
                            or self.magnet2100.exclusive_owner
                            or self.magnet_panel._sdk_connect_pending
                            or self.magnet_panel._refresh_pending_backend is not None
                            or self.lakeshore335.input_configuration_pending):
            rejection = ("Finish measurements and instrument operations, then disconnect magnet "
                         "and temperature devices before hiding their controls.")
        elif (not visible and self.setup_backend == "1000"
              and self.sample_temperature_bar.wait_check.isChecked()):
            rejection = 'Turn off "Wait until stable" before hiding magnetic controls.'
        if rejection:
            with QSignalBlocker(self.magnetic_controls_action):
                self.magnetic_controls_action.setChecked(True)
            self.statusBar().showMessage(rejection, 12000)
            return
        settings = get_app_settings()
        settings.setValue(MAGNETIC_CONTROLS_KEY, visible)
        settings.sync()
        self._apply_magnetic_controls_visible(visible)

    def _apply_magnetic_controls_visible(self, visible):
        visible = visible and self.setup_backend != "none"
        if not visible and self.tabs.currentWidget() in (self.tab_bfield_gate_scan, self.tab_bfield_transport):
            self.tabs.setCurrentWidget(self.tab_dual)
        self.conn_dock.btn_stop.setToolTip(
            "Stop measurements, request safe voltage ramps to 0 V, and pause magnets. This does not mean zero magnetic field."
            if visible else "Stop measurements and request safe voltage ramps to 0 V.")
        for tab in (self.tab_bfield_gate_scan, self.tab_bfield_transport):
            index = self.tabs.indexOf(tab)
            if index >= 0:
                self.tabs.setTabVisible(index, visible)
        self.instrument_workspace.set_magnetic_controls_visible(visible)
        self.temperature_summary.setVisible(visible)
        if self._runtime_settings_dialog is not None:
            self._runtime_settings_dialog.set_magnetic_controls_visible(visible)

    def _show_runtime_settings(self):
        from app.ui.runtime_settings_dialog import RuntimeSettingsDialog
        if self._runtime_settings_dialog is None:
            self._runtime_settings_dialog = RuntimeSettingsDialog(self, cfg, self._runtime_settings_idle)
            self._runtime_settings_dialog.set_magnetic_controls_visible(self.magnetic_controls_action.isChecked())
        self._runtime_settings_dialog.show()
        self._runtime_settings_dialog.raise_()
        self._runtime_settings_dialog.activateWindow()

    def _open_ui_preview(self):
        if getattr(sys, "frozen", False):
            self.statusBar().showMessage("Offline UI preview is available in the Python source checkout.", 8000)
            return
        from pathlib import Path
        from PySide6.QtCore import QProcess
        root = Path(__file__).resolve().parents[2]
        started, _pid = QProcess.startDetached(sys.executable, [str(root / "transport_ui_preview.py")], str(root))
        self.statusBar().showMessage("Opened an isolated UI preview." if started else
                                     "Could not start the UI preview. Check the project environment.", 8000)

    def _show_temperature_controls(self):
        self.instrument_dock.show()
        self.instrument_workspace.pages.setCurrentIndex(1)
        group = (self.magnet_panel.temp1000_group if self.magnet_panel._backend == "1000"
                 else self.magnet_panel.temp_group)
        # Wait for the dock/tab layout before scrolling to the selected controls.
        QTimer.singleShot(0, lambda: self.instrument_workspace.pages.widget(1).ensureWidgetVisible(group))

    @staticmethod
    def _temperature_value(value):
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return "Unavailable"
        return f"{numeric:.3f} K" if math.isfinite(numeric) and numeric > 0 else "Unavailable"

    def _update_temperature_summary(self, *_):
        """Display only the selected system; refreshing this label performs no I/O."""
        if self.magnet_panel._backend == "1000":
            text = "attoDRY1000 / LS335 — " + self.sample_temperature_bar.summary_text()
            details = "\n".join((self.sample_temperature_bar.control_status.text(),
                                 self.sample_temperature_bar.message.text()))
        else:
            text = "attoDRY2100 / SDK — "
            snapshot = self._experiment_2100_temperature
            if not self.magnet_panel._connected["2100"]:
                text += "Disconnected"
            elif snapshot is None:
                text += "Temperature readback unavailable"
            else:
                try:
                    age = time.monotonic() - float(snapshot.monotonic_s)
                    fresh = math.isfinite(age) and 0 <= age <= 10.0
                except (AttributeError, TypeError, ValueError):
                    fresh = False
                if not fresh:
                    text += "Temperature readback stale"
                else:
                    sample = self._temperature_value(getattr(snapshot, "sample_temperature_k", None))
                    target = self._temperature_value(getattr(snapshot, "sample_setpoint_k", None))
                    vti = self._temperature_value(getattr(snapshot, "vti_temperature_k", None))
                    active = getattr(snapshot, "sample_control_active", None)
                    state = "Control ON" if active is True else "Control OFF" if active is False else "Control state unknown"
                    text += f"Sample: {sample} · target: {target} · VTI: {vti} · {state}"
            if self.magnet_panel._temp_request_pending:
                text += " · Applying settings"
            details = "2100 sample/VTI readback comes from its SDK; targets shown here are instrument readbacks."
        self.temperature_summary_label.setText(text)
        self.temperature_summary_label.setToolTip(details)

    def _active_measurement_tabs(self):
        return [tab for tab in self._measurement_tabs()
                if tab.run_panel.operation_active()
                or (tab is self.tab_bfield_gate_scan and self.gate_scan_field_batch.active)]

    def _on_workspace_page_changed(self, _index):
        if self.tabs.currentWidget() is self.tab_curve_compare:
            self.tab_curve_compare.open_viewer()
        elif self.tabs.currentWidget() in self._measurement_tabs():
            self._last_measurement_page = self.tabs.tabText(self.tabs.currentIndex())

    def _refresh_history_after_run(self, *_):
        if not any(tab.run_panel.operation_active() for tab in self._measurement_tabs()):
            self.tab_curve_compare.refresh()

    def _png_export_completed(self, result):
        if result.get("error"):
            message = "PNG export failed: " + result["error"]
        elif result.get("warnings"):
            message = f"Saved {len(result.get('outputs', []))} PNGs. " + " · ".join(result["warnings"])
        elif result.get("outputs"):
            message = f"Saved {len(result['outputs'])} PNGs in plots."
        else:
            message = ""
        self.tab_curve_compare.png_status_label.setText(message)

    def _update_active_measurement(self, *_args):
        active = self._active_measurement_tabs()
        names = [self.tabs.tabText(self.tabs.indexOf(tab)) + " — " + tab.run_panel.lbl_phase.text() for tab in active]
        self.active_run_button.setText("Running: " + ", ".join(names) if names else "No active measurement")
        self.active_run_button.setToolTip(self.active_run_button.text())
        self.active_run_button.setEnabled(bool(active))
        self.magnet_panel._update_buttons()

    def _show_active_measurement(self):
        active = self._active_measurement_tabs()
        if active:
            self.tabs.setCurrentWidget(active[0])

    def _sync_temperature_start_gate(self, ready):
        """Gate every measurement start only for an opted-in 1000 run."""
        blocked = bool(
            self.magnet_panel._backend == "1000"
            and self.sample_temperature_bar.wait_check.isChecked()
            and not ready
        )
        pending = bool(getattr(self.lakeshore335, "input_configuration_pending", False))
        for tab in self._measurement_tabs():
            run_panel = getattr(tab, "run_panel", None)
            if run_panel is not None:
                run_panel.set_start_blocked("sample_temperature", blocked)
                run_panel.set_start_blocked("ls335_input_configuration", pending)

    def _on_ls_input_pending(self, pending):
        if pending:
            self.thermal_safety.latest_snapshot = None
            self.thermal_safety._stable_since = None
            self.thermal_safety._measurement_stable_since = None
            self.thermal_safety.evaluate(None)
        self._sync_temperature_start_gate(self.sample_temperature_bar.is_ready())
        self._update_ls_input_summary()

    def _update_ls_input_summary(self, *_):
        from app.lakeshore_input_state import current_reversal_summary
        controller = self.lakeshore335
        self.magnet_panel._update_ls_inputs()
        self.tab_bfield_transport.set_ls_current_reversal_summary(current_reversal_summary(
            getattr(controller, "input_configurations", None),
            getattr(controller, "input_configurations_monotonic_s", None),
            bool(getattr(controller, "is_connected", False))))

    def refresh_models_from_ui(self):
        c, s, _ = self.conn_dock.to_models()
        self.save_root.user = s.user
        self.save_root.device_id = s.device_id
        self.save_root.base = s.base
        self.connections.gate1 = c.gate1
        self.connections.gate2 = c.gate2
        self.connections.gate3 = c.gate3
        self.connections.gate4 = c.gate4
        self.connections.gate1_mode = c.gate1_mode
        self.connections.gate2_mode = c.gate2_mode
        self.connections.gate3_mode = c.gate3_mode
        self.connections.gate4_mode = c.gate4_mode
        self.connections.gate1_max_voltage_v = c.gate1_max_voltage_v
        self.connections.gate2_max_voltage_v = c.gate2_max_voltage_v
        self.connections.gate3_max_voltage_v = c.gate3_max_voltage_v
        self.connections.gate4_max_voltage_v = c.gate4_max_voltage_v
        self.connections.gate1_current_compliance_a = c.gate1_current_compliance_a
        self.connections.gate2_current_compliance_a = c.gate2_current_compliance_a
        self.connections.gate3_current_compliance_a = c.gate3_current_compliance_a
        self.connections.gate4_current_compliance_a = c.gate4_current_compliance_a
        self.connections.daq_dev = c.daq_dev
        self.connections.mono = c.mono
        self.connections.lockin = c.lockin
        self.connections.drive_lockin = c.drive_lockin
        self.connections.drag_drive_enabled = c.drag_drive_enabled
        config = self.conn_dock.drag_drive_settings.configuration()
        self.connections.signal_chain_mode = config["mode"]
        self.connections.dc_enabled = config["dc_enabled"]
        self.device_manager.sync_addresses()
        if getattr(self, "tab_cosweep", None) is not None:
            self.tab_cosweep._update_sweep_summary()

    def _clear_lakeshore_thermal(self):
        self.thermal_safety.latest_snapshot = None
        self.thermal_safety.evaluate(None)

    def _bind_save_preview_updates(self):
        for widget in (self.conn_dock.ed_user, self.conn_dock.ed_device_id, self.conn_dock.ed_base):
            widget.textChanged.connect(self._on_save_settings_edited)
        tab = getattr(self, "tab_cosweep", None)
        if tab is not None:
            # Read draft settings for the estimate only. sync_addresses can close
            # live sessions, so hardware text edits must not invoke it here.
            tab.get_timing_context = lambda: self.conn_dock.to_models()[:2]
            for widget in (self.conn_dock.cbo_g1, self.conn_dock.cbo_g2,
                           self.conn_dock.cbo_g3, self.conn_dock.cbo_daq,
                           self.conn_dock.cbo_lockin, self.conn_dock.cbo_g1_mode,
                           self.conn_dock.cbo_g2_mode, self.conn_dock.cbo_g3_mode):
                widget.currentTextChanged.connect(tab._update_sweep_summary)

    def _on_save_settings_edited(self):
        self.refresh_models_from_ui()
        if getattr(self, "tab_curve_compare", None) is not None:
            self.tab_curve_compare.folder_changed()
        for tab in self._measurement_tabs():
            if hasattr(tab, "refresh_output_preview"):
                tab.refresh_output_preview()
            if hasattr(tab, "workflow"):
                tab.workflow.refresh()

    def signal_chain_snapshot(self) -> SignalChainSnapshot:
        values = self.conn_dock.signal_chain_values()
        self.conn_dock.update_ac_voltage_estimate(self.lockin_panel.sp_sine_out.value())
        lockin_connected = self.device_manager.is_connected("lockin")
        return SignalChainSnapshot(
            drag_drive=values.get("drag_drive"),
            excitation_source=(values.get("drag_drive") or {}).get("excitation_source", "primary"),
            ac_contact=str(values.get("ac_contact", "")),
            ac_voltage_ratio=values.get("ac_voltage_ratio"),
            lockin_settings=self.lockin_panel.settings_snapshot(),
            frequency_hz=float(self.lockin_panel.sp_frequency.value()),
            lockin_sensitivity_v=float(values["lockin_sensitivity_v"]),
            preamp_sensitivity_a=float(values["preamp_sensitivity_a"]),
            frequency_source="connected lock-in" if lockin_connected else "saved/manual",
            lockin_sensitivity_source=str(values["lockin_sensitivity_source"]),
            preamp_sensitivity_source=str(values["preamp_sensitivity_source"]),
        )

    def experiment_context_snapshot(self):
        """Only copy existing telemetry; never poll hardware to build metadata."""
        from dataclasses import asdict, is_dataclass
        from copy import deepcopy
        import time
        from app.experiment_metadata import timestamp

        context = {"captured_at": timestamp(), "source": "cached application telemetry",
                   "scope": "run-start conditions; not per-point telemetry",
                   "magnet_backend": self.setup_backend,
                   "temperature_source": cfg.setup.temperature_source,
                   "device_states": dict(self.device_manager.states),
                   "ls335_input_configurations": deepcopy(getattr(self.lakeshore335, "input_configurations", None)),
                   "ls335_input_configurations_monotonic_s": getattr(self.lakeshore335, "input_configurations_monotonic_s", None)}
        snapshots = {
            "magnet1000": getattr(self.magnet1000, "latest_snapshot", None),
            "magnet2100": self._experiment_2100_field,
            "temperature2100": self._experiment_2100_temperature,
            "temperature": getattr(self.thermal_safety, "latest_snapshot", None),
        }
        for key, snapshot in snapshots.items():
            if snapshot is None:
                context[key] = {"available": False}
                continue
            values = asdict(snapshot) if is_dataclass(snapshot) else deepcopy(snapshot) if isinstance(snapshot, dict) else None
            sample_time = getattr(snapshot, "monotonic_s", None)
            context[key] = {"available": values is not None, "values": values,
                            "age_s": max(0.0, time.monotonic() - sample_time) if sample_time is not None else None}
        return context

    def _on_signal_chain_changed(self):
        mode_changed = False
        controls = getattr(getattr(self, 'conn_dock', None), 'drag_drive_settings', None)
        if controls is not None:
            config = controls.configuration()
            enabled = config['enabled']
            mode_changed = getattr(self.connections, 'signal_chain_mode', 'dual' if self.connections.drag_drive_enabled else 'ordinary') != config['mode']
            self.connections.signal_chain_mode = config['mode']
            self.connections.dc_enabled = config['dc_enabled']
            if mode_changed:
                self._save_plot_mode_settings()
            self.connections.drag_drive_enabled = enabled
            self.conn_dock._update_reconnect_indicators()
        workspace = getattr(self, 'instrument_workspace', None)
        if workspace is not None:
            workspace.refresh_summary()
        for tab in tuple(
            tab for tab in (
                getattr(self, "tab_dual", None), getattr(self, "tab_gate_scan", None),
                getattr(self, "tab_bfield_gate_scan", None), getattr(self, "tab_cosweep", None),
                getattr(self, "tab_bfield_transport", None),
                getattr(self, "tab_photocurrent", None),
            ) if tab is not None
        ):
            if mode_changed and hasattr(tab, "_update_plot_axis_choices"):
                tab._update_plot_axis_choices()
            tab.refresh_output_preview()
        if mode_changed:
            self._load_plot_mode_settings()

    def _stop_active_sweep_for_lockin_settings(self):
        for tab in tuple(
            tab for tab in (
                getattr(self, "tab_dual", None), getattr(self, "tab_gate_scan", None),
                getattr(self, "tab_bfield_gate_scan", None), getattr(self, "tab_cosweep", None),
                getattr(self, "tab_bfield_transport", None),
                getattr(self, "tab_photocurrent", None),
            ) if tab is not None
        ):
            if getattr(tab, "worker", None) is not None or getattr(tab, "_locked", False):
                tab.stop_run()
                return

    def closeEvent(self, event):
        def cancel_pending_install():
            service = getattr(self, "update_service", None)
            if service is not None and getattr(service, "installPending", False):
                service.cancelInstall("Installation was cancelled because shutdown was not confirmed.")

        controller = getattr(self, "bfield_transport_controller", None)
        prepare_lockin = getattr(getattr(self, "lockin_panel", None), "prepare_shutdown", None)
        if callable(prepare_lockin) and not prepare_lockin():
            if controller is not None:
                controller.cancel_shutdown_preparation()
            cancel_pending_install()
            event.ignore()
            return
        prepare_drive = getattr(getattr(self, "drive_lockin_panel", None), "prepare_shutdown", None)
        if callable(prepare_drive) and not prepare_drive():
            if controller is not None:
                controller.cancel_shutdown_preparation()
            cancel_pending_install()
            event.ignore()
            return
        if self._png_close_pending:
            if self.tab_curve_compare.prepare_shutdown():
                self._finish_update_shutdown(event)
            else:
                event.ignore()
            return
        self._save_plot_mode_settings()
        self._save_workspace_state()
        for tab in self._measurement_tabs():
            if hasattr(tab, "save_tab_settings"):
                tab.save_tab_settings()
        self.lockin_panel.save_panel_settings()
        self.conn_dock.save_settings()
        # Shutdown is deliberately explicit and ordered.  The 2100 controller
        # reports whether its owner confirmed Stop/close; never claim a safe
        # shutdown when that acknowledgement is unavailable.
        self.gate_scan_field_batch.stop()
        if controller is not None:
            if not controller.prepare_shutdown():
                # Keep the window and APS/device ownership in place until the
                # asynchronous pause, persistent-mode, and RATE/limit restore
                # acknowledgements have completed.  This also covers a
                # completed Driven run whose heater is still intentionally ON.
                cancel_pending_install()
                event.ignore()
                return
        if getattr(self, "tab_bfield_transport", None) is not None:
            self.tab_bfield_transport.stop_run()
        # Stop field control before a Keithley cleanup can fail. This owner
        # acknowledgement does not disconnect the SDK or destroy its thread.
        if self.setup_backend == "2100" and not self.magnet2100.prepare_shutdown():
            if controller is not None:
                controller.cancel_shutdown_preparation()
            QtWidgets.QMessageBox.critical(
                self,
                "Magnet Stop not confirmed",
                "The attoDRY2100 controller could not confirm that field control stopped. "
                "The application and instrument owners remain available. Use STOP / PAUSE or retry shutdown.",
            )
            cancel_pending_install()
            event.ignore()
            return
        # Finish fallible hardware cleanup before permanently stopping the
        # shared controller threads. DeviceManager can reconnect its sessions
        # after a completed shutdown, unlike the magnet/temperature owners.
        # A rejected close must leave those owners available for recovery.
        try:
            self.device_manager.shutdown()
        except Exception as ex:
            if controller is not None:
                controller.cancel_shutdown_preparation()
            QtWidgets.QMessageBox.critical(
                self,
                "Keithley shutdown not confirmed",
                "The application could not confirm that every voltage-source Keithley reached 0 V. "
                "The outputs were left ON and the instrument sessions were preserved.\n\n"
                f"{ex}",
            )
            cancel_pending_install()
            event.ignore()
            return
        safe_2100 = self.magnet2100.shutdown() if self.setup_backend == "2100" else None
        if safe_2100 is False:
            if controller is not None:
                controller.cancel_shutdown_preparation()
            QtWidgets.QMessageBox.critical(
                self,
                "Magnet shutdown not confirmed",
                "The attoDRY2100 controller could not confirm a safe shutdown. "
                "Keep the application open and use STOP / PAUSE or retry shutdown.",
            )
            cancel_pending_install()
            event.ignore()
            return
        if self.setup_backend == "1000":
            self.magnet1000.shutdown()
            self.lakeshore335.shutdown()
        self.png_coordinator.shutdown()
        self.png_exporter.shutdown()
        self._png_close_pending = True
        # All hardware owners are now stopped. Keep the remaining export
        # drain from allowing another measurement or connection request.
        self.setEnabled(False)
        if self.tab_curve_compare.prepare_shutdown():
            self._finish_update_shutdown(event)
        else:
            event.ignore()

    def _finish_update_shutdown(self, event):
        service = getattr(self, "update_service", None)
        if service is not None and not service.finishShutdown():
            self.setEnabled(True)
            if self.centralWidget() is not None:
                self.centralWidget().setEnabled(False)
            for dock in self.findChildren(QtWidgets.QDockWidget):
                dock.setEnabled(False)
            service.openDialog()
            event.ignore()
            return
        if service is not None:
            service.close()
        event.accept()

    def _plot_mode_tabs(self):
        return {
            key: tab for key, tab in (
                ("vds_sweep", getattr(self, "tab_dual", None)),
                ("gate_scan", getattr(self, "tab_gate_scan", None)),
                ("bfield_gate_scan", getattr(self, "tab_bfield_gate_scan", None)),
                ("bfield_transport", getattr(self, "tab_bfield_transport", None)),
                ("map_2d", getattr(self, "tab_cosweep", None)),
                ("photocurrent", getattr(self, "tab_photocurrent", None)),
            ) if tab is not None
        }

    def _measurement_tabs(self):
        """Return available tabs (also keeps lightweight test doubles valid)."""
        return tuple(
            tab for tab in (
                getattr(self, "tab_dual", None),
                getattr(self, "tab_gate_scan", None),
                getattr(self, "tab_bfield_gate_scan", None),
                getattr(self, "tab_bfield_transport", None),
                getattr(self, "tab_cosweep", None),
                getattr(self, "tab_photocurrent", None),
            ) if tab is not None
        )

    def _bind_plot_mode_settings(self):
        for _key, tab in self._plot_mode_tabs().items():
            tab.plot.plot_mode_changed.connect(lambda _mode, current_tab=tab: self._save_single_plot_mode(current_tab))

    def _load_plot_mode_settings(self):
        settings = get_app_settings()
        self._plot_measurement_mode = 'drag_drive' if self.connections.drag_drive_enabled else 'ordinary'
        for key, tab in self._plot_mode_tabs().items():
            # Only ordinary mode inherits the pre-dual-mode preference.
            default = ('4-Channel Compare' if self._plot_measurement_mode == 'drag_drive'
                       else str(settings.value(f'plot_mode/{key}', 'Single Plot')))
            saved_mode = str(settings.value(f'plot_mode/{key}/{self._plot_measurement_mode}', default))
            if saved_mode not in ("Single Plot", "4-Channel Compare"):
                saved_mode = '4-Channel Compare' if self._plot_measurement_mode == 'drag_drive' else 'Single Plot'
            tab.plot.set_selected_plot_mode(saved_mode)
            if hasattr(tab, "_redraw_plot"):
                tab._redraw_plot()

    def _save_plot_mode_settings(self):
        settings = get_app_settings()
        for _key, tab in self._plot_mode_tabs().items():
            self._save_single_plot_mode(tab, settings)
        settings.sync()

    def _save_single_plot_mode(self, tab, settings=None):
        settings = settings or get_app_settings()
        for key, candidate in self._plot_mode_tabs().items():
            if candidate is tab:
                mode = getattr(self, '_plot_measurement_mode', 'ordinary')
                settings.setValue(f'plot_mode/{key}/{mode}', tab.plot.current_plot_mode())
                settings.sync()
                break

    def on_emergency_stop(self):
        # Emergency stop explicitly requests LS335 sample-heater OFF.  The
        # controller reports confirmation only after RANGE readback.
        if self.magnet_panel._backend == "1000":
            self.lakeshore335.heater_off()
        self.gate_scan_field_batch.stop()
        tabs = list(self._measurement_tabs())
        for tab in tabs:
            worker = getattr(tab, "worker", None)
            if worker is not None:
                worker.request_stop()
            elif hasattr(tab, "stop_run"):
                tab.stop_run()
                tab.log.appendPlainText("!!! EMERGENCY STOP REQUESTED !!!")

        for tab in tabs:
            if hasattr(tab, "run_panel"):
                tab.run_panel.set_running(False)

        daq_channels = self.device_manager.daq_output_channels()
        self.device_manager.emergency_stop()
        # Keep this path synchronous only in the sense of issuing requests;
        # both controllers perform hardware work on their dedicated threads.
        if self.setup_backend == "1000":
            self.magnet1000.pause()
        elif self.setup_backend == "2100":
            self.magnet2100.request_stop()

        msg = "Stop signal sent to all workers.\n\n"
        msg += "Safe ramp started:\n"
        msg += "- Keithley outputs G1, G2, and G3 are being ramped toward 0 V where connected.\n"
        if daq_channels:
            msg += "- DAQ AO outputs requested: " + ", ".join(f"ao{channel}" for channel in daq_channels) + "\n"
        else:
            msg += "- No connected DAQ AO outputs were available to request.\n"
        msg += "\nWatch Instruments > Gate / DAQ for safe-ramp completion."
        QtWidgets.QMessageBox.critical(self, "Emergency Stop", msg)


def launch_in_notebook(show: bool = True) -> MainWindow:
    set_windows_app_id()
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(sys.argv)
    configure_qapp(app)
    w = MainWindow()
    if show:
        w.show()
    return w
