import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

if os.environ.get("TRANSPORT_OFFLINE_VERIFICATION") != "1":
    raise unittest.SkipTest("Run with verify_offline.py")

from PySide6 import QtCore, QtGui, QtQml, QtWidgets, QtTest
from PySide6.QtQuickControls2 import QQuickStyle
from app.quick.application import ApplicationBackend
from app.quick.plot import register_types
from utils.config import cfg, SetupConfig


class QuickApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        QQuickStyle.setStyle("Fusion")
        register_types()

    def setUp(self):
        self.application = QtWidgets.QApplication.instance()
        setup = (SetupConfig("2100", "2100") if self._testMethodName in {
                 "test_close_preserves_owners_until_manual_operation_drains",
                 "test_optional_commissioning_limits_display_and_invalidate_review",
                 "test_instrument_groups_keep_state_and_stop_controls_visible",
                 "test_magnet_log_scroll_survives_live_updates"} else SetupConfig())
        setup_patch = patch.object(cfg, "setup", setup)
        setup_patch.start()
        self.addCleanup(setup_patch.stop)
        self.backend = ApplicationBackend(offline=True)

    def tearDown(self):
        self.backend.requestClose()
        for _ in range(20):
            self.application.processEvents()
        if not self.backend.closeAccepted:
            for controller in (self.backend._magnet.magnet1000,
                               self.backend._magnet.lakeshore335,
                               self.backend._magnet.magnet2100):
                if controller is not None:
                    controller.shutdown()
        self.backend.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def test_measurement_log_follows_and_preserves_history_position(self):
        engine = QtQml.QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda items: warnings.extend(str(item) for item in items))
        engine.rootContext().setContextProperty("appBackend", self.backend)
        engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/Main.qml")))
        self.assertTrue(engine.rootObjects(), warnings)
        window = engine.rootObjects()[0]
        window.setProperty("showLog", True)
        for i in range(80):
            self.backend._measurement.append_log(f"Log entry {i}")
        QtTest.QTest.qWait(100)
        view = window.findChild(QtCore.QObject, "measurementLogView")
        latest = window.findChild(QtCore.QObject, "latestMeasurementLog")
        end = view.property("contentHeight") - view.property("height")
        self.assertGreater(end, 100)
        self.assertAlmostEqual(view.property("contentY"), end, delta=2)
        point = view.mapToScene(QtCore.QPointF(view.property("width") / 2, view.property("height") / 2))
        wheel = QtGui.QWheelEvent(point, point, QtCore.QPoint(), QtCore.QPoint(0, 120),
                                 QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
                                 QtCore.Qt.ScrollPhase.NoScrollPhase, False)
        self.application.sendEvent(window, wheel)
        QtTest.QTest.qWait(50)
        self.assertFalse(view.property("followLatest"))
        self.assertLess(view.property("contentY"), end)
        view.setProperty("contentY", 50.0)
        self.backend._measurement.append_log("A new entry while reading history")
        QtTest.QTest.qWait(50)
        self.assertAlmostEqual(view.property("contentY"), 50.0, delta=2)
        self.assertTrue(QtCore.QMetaObject.invokeMethod(latest, "clicked"))
        QtTest.QTest.qWait(50)
        self.assertTrue(view.property("followLatest"))
        self.assertAlmostEqual(view.property("contentY"), view.property("contentHeight") - view.property("height"), delta=2)
        self.backend._measurement.append_log("Another new entry")
        QtTest.QTest.qWait(50)
        self.assertAlmostEqual(view.property("contentY"), view.property("contentHeight") - view.property("height"), delta=2)
        self.assertEqual(warnings, [])
        window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_instrument_groups_keep_state_and_stop_controls_visible(self):
        engine = QtQml.QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda items: warnings.extend(str(item) for item in items))
        engine.rootContext().setContextProperty("appBackend", self.backend)
        engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/Main.qml")))
        self.assertTrue(engine.rootObjects(), warnings)
        window = engine.rootObjects()[0]
        window.setProperty("showInstruments", True)
        pane = window.findChild(QtCore.QObject, "instrumentPane")
        pane.setProperty("section", 0)
        QtTest.QTest.qWait(50)
        def visual_find(item, name):
            if item.objectName() == name:
                return item
            for child in item.childItems():
                found = visual_find(child, name)
                if found is not None:
                    return found
            return None
        gate = visual_find(window.contentItem(), "manualGateControls_g1")
        target = visual_find(window.contentItem(), "manualGateTarget_g1")
        self.assertFalse(gate.property("checked"))
        gate.setProperty("checked", True)
        target.setProperty("text", "0.123")
        self.backend._instruments.changed.emit()
        pane.setProperty("section", 2)
        QtTest.QTest.qWait(50)
        field = window.findChild(QtCore.QObject, "magnetFieldSettings")
        temperature = window.findChild(QtCore.QObject, "magnetTemperatureSettings")
        self.assertTrue(field.property("checked"))
        self.assertFalse(temperature.property("checked"))
        field.setProperty("checked", False)
        temperature.setProperty("checked", True)
        self.backend._magnet.changed.emit()
        QtTest.QTest.qWait(30)
        self.assertTrue(window.findChild(QtCore.QObject, "magnetStopField").property("visible"))
        self.assertTrue(window.findChild(QtCore.QObject, "magnetStopTemperature").property("visible"))
        pane.setProperty("section", 1)
        QtTest.QTest.qWait(30)
        connection = visual_find(window.contentItem(), "connectionGateDetails_1")
        self.assertFalse(connection.property("checked"))
        connection.setProperty("checked", True)
        pane.setProperty("section", 0)
        QtTest.QTest.qWait(30)
        self.assertTrue(gate.property("checked"))
        self.assertEqual(target.property("text"), "0.123")
        pane.setProperty("section", 2)
        QtTest.QTest.qWait(30)
        self.assertFalse(field.property("checked"))
        self.assertTrue(temperature.property("checked"))
        pane.setProperty("section", 1)
        self.assertTrue(connection.property("checked"))
        pane.setProperty("section", 6)
        QtTest.QTest.qWait(30)
        signal_group = visual_find(window.contentItem(), "signalGroup_Lock-in calibration")
        self.assertTrue(signal_group.property("checked"))
        signal_group.setProperty("checked", False)
        for page in (3, 4):
            pane.setProperty("section", page)
            QtTest.QTest.qWait(30)
            lockin_page = window.findChild(QtCore.QObject, f"instrumentScroller{page}")
            auto_phase = visual_find(lockin_page, "lockinAutoPhase")
            self.assertTrue(auto_phase.property("visible"))
            self.assertFalse(auto_phase.property("enabled"))  # Offline preview
        drive_page = window.findChild(QtCore.QObject, "instrumentScroller4")
        self.assertTrue(visual_find(drive_page, "lockinGroup_Input").property("checked"))
        self.assertTrue(visual_find(drive_page, "lockinGroup_Reference").property("checked"))
        shortcut = visual_find(drive_page, "openDriveSignalChain")
        QtCore.QMetaObject.invokeMethod(shortcut, "clicked")
        self.assertEqual(pane.property("section"), 6)
        instruments = self.backend._instruments
        previous_mode = instruments.calibration["signal_chain_mode"]
        previous_gain = instruments.calibration["use_sr551"]
        instruments.setValue("signal_chain_mode", "dual")
        QtTest.QTest.qWait(30)
        checkbox = visual_find(window.contentItem(), "field_use_sr551")
        self.assertTrue(checkbox.property("visible"))
        self.assertTrue(checkbox.property("checked"))
        checkbox.setProperty("checked", False)
        QtCore.QMetaObject.invokeMethod(checkbox, "clicked")
        self.assertIn("Direct ×1", self.backend._measurement.signalSummary)
        instruments.setValue("use_sr551", previous_gain)
        instruments.setValue("signal_chain_mode", previous_mode)
        self.backend._instruments.signalFieldsChanged.emit()
        pane.setProperty("section", 7)
        QtTest.QTest.qWait(30)
        appearance = visual_find(window.contentItem(), "runtimeGroup_Appearance")
        self.assertTrue(appearance.property("checked"))
        appearance.setProperty("checked", False)
        pane.setProperty("section", 6)
        self.assertFalse(signal_group.property("checked"))
        pane.setProperty("section", 7)
        self.assertFalse(appearance.property("checked"))
        self.assertEqual(warnings, [])
        window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_magnet_log_scroll_survives_live_updates(self):
        engine = QtQml.QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda items: warnings.extend(str(item) for item in items))
        engine.rootContext().setContextProperty("appBackend", self.backend)
        engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/Main.qml")))
        self.assertTrue(engine.rootObjects(), warnings)
        window = engine.rootObjects()[0]
        window.setProperty("showInstruments", True)
        pane = window.findChild(QtCore.QObject, "instrumentPane")
        pane.setProperty("section", 2)
        QtTest.QTest.qWait(100)
        diagnostics = window.findChild(QtCore.QObject, "magnetDiagnostics")
        self.assertIsNotNone(diagnostics)
        diagnostics.setProperty("checked", True)
        for i in range(500):
            self.backend._magnet._report(f"Instrument entry {i:03d}")
        QtTest.QTest.qWait(100)
        view = window.findChild(QtCore.QObject, "magnetLogView")
        latest = window.findChild(QtCore.QObject, "latestMagnetLog")
        outer = window.findChild(QtCore.QObject, "instrumentScroller2").property("contentItem")
        outer.setProperty("contentY", outer.property("contentHeight") - outer.property("height"))
        QtTest.QTest.qWait(50)
        end = view.property("contentHeight") - view.property("height")
        self.assertGreater(end, 100)
        self.assertAlmostEqual(view.property("contentY"), end, delta=2)
        point = view.mapToScene(QtCore.QPointF(view.property("width") / 2, view.property("height") / 2))
        wheel = QtGui.QWheelEvent(point, point, QtCore.QPoint(), QtCore.QPoint(0, 120),
                                 QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
                                 QtCore.Qt.ScrollPhase.NoScrollPhase, False)
        outer_y = outer.property("contentY")
        self.application.sendEvent(window, wheel)
        QtTest.QTest.qWait(50)
        self.assertFalse(view.property("followLatest"))
        self.assertLess(view.property("contentY"), end)
        self.assertAlmostEqual(outer.property("contentY"), outer_y, delta=2)
        view.setProperty("contentY", 200.0)
        wheel_down = QtGui.QWheelEvent(point, point, QtCore.QPoint(), QtCore.QPoint(0, -120),
                                      QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
                                      QtCore.Qt.ScrollPhase.NoScrollPhase, False)
        self.application.sendEvent(window, wheel_down)
        QtTest.QTest.qWait(20)
        history_y = view.property("contentY")
        self.assertGreater(history_y, 200)
        self.assertAlmostEqual(outer.property("contentY"), outer_y, delta=2)
        for i in range(5):
            self.backend._magnet._report(f"New instrument entry {i}")
            QtTest.QTest.qWait(20)
            self.assertAlmostEqual(view.property("contentY"), history_y, delta=2)
        self.assertTrue(QtCore.QMetaObject.invokeMethod(latest, "clicked"))
        QtTest.QTest.qWait(50)
        self.assertTrue(view.property("followLatest"))
        self.assertAlmostEqual(view.property("contentY"), view.property("contentHeight") - view.property("height"), delta=2)
        self.backend._magnet._report("Latest entry")
        QtTest.QTest.qWait(50)
        self.assertAlmostEqual(view.property("contentY"), view.property("contentHeight") - view.property("height"), delta=2)
        self.assertEqual(warnings, [])
        window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_all_measurement_and_instrument_pages_load_without_widget_views(self):
        prior_widgets = len(QtWidgets.QApplication.allWidgets())
        engine = QtQml.QQmlApplicationEngine()
        warnings, exceptions = [], []
        engine.warnings.connect(lambda items: warnings.extend(str(i) for i in items))
        engine.rootContext().setContextProperty("appBackend", self.backend)
        with patch.object(sys, "excepthook", lambda *args: exceptions.append(str(args[1]))):
            engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/Main.qml")))
            self.assertEqual(len(engine.rootObjects()), 1, warnings)
            window = engine.rootObjects()[0]
            pane = window.findChild(QtCore.QObject, "instrumentPane")
            self.assertIsNotNone(pane)
            for i in range(len(self.backend._measurement.modes)):
                self.backend._measurement.mode = i
                self.application.processEvents()
                estimate = window.findChild(QtCore.QObject, "measurementTimeEstimate")
                self.assertIsNotNone(estimate)
                self.assertEqual(estimate.property("text"), self.backend._measurement.timing.summary)
                self.assertTrue(estimate.property("text"))
            for i in range(8):
                pane.setProperty("section", i)
                self.application.processEvents()
            self.backend._magnet.selectBackend("2100")
            self.assertEqual(self.backend._magnet.selected_backend(), "1000")
            self.application.processEvents()
            self.backend.dark = True
            self.application.processEvents()
            self.assertEqual(len(QtWidgets.QApplication.allWidgets()), prior_widgets)
            self.assertEqual(warnings, [])
            self.assertEqual(exceptions, [])
            window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_shutdown_failure_keeps_window_and_instrument_owners_available(self):
        with patch.object(self.backend._instruments.manager, "shutdown", side_effect=RuntimeError("zero unconfirmed")):
            self.backend.requestClose()
            self.application.processEvents()
        self.assertFalse(self.backend.closeAccepted)
        self.assertFalse(self.backend.closing)
        self.assertTrue(self.backend._magnet.magnet1000._thread.isRunning())
        self.assertIn("zero unconfirmed", self.backend.message)
        self.assertFalse(self.backend._updates._closed)

    def test_magnetic_visibility_cannot_hide_connected_or_busy_controls(self):
        self.backend._magnet._connected["temperature"] = True
        try:
            self.backend.showMagneticControls = False
            self.assertTrue(self.backend.showMagneticControls)
            self.assertIn("Disconnect", self.backend.message)
        finally:
            self.backend._magnet._connected["temperature"] = False
        with patch.object(self.backend, "is_idle", return_value=False):
            self.backend.showMagneticControls = False
            self.assertTrue(self.backend.showMagneticControls)
            self.assertIn("Wait", self.backend.message)

    def test_magnetic_visibility_requires_disabling_temperature_wait(self):
        magnet = self.backend.magnet
        try:
            magnet.setValue("wait_temperature", True)
            self.assertFalse(any(magnet.connections.values()))
            self.assertFalse(magnet.is_ready())
            self.backend.showMagneticControls = False
            self.assertTrue(self.backend.showMagneticControls)
            self.assertIn('Turn off "Wait for stable temperature before measurement"', self.backend.message)
            self.assertFalse(magnet.is_ready())

            magnet.setValue("wait_temperature", False)
            self.backend.showMagneticControls = False
            self.assertFalse(self.backend.showMagneticControls)
            self.assertTrue(magnet.is_ready())
        finally:
            magnet.setValue("wait_temperature", False)
            self.backend.showMagneticControls = True

    def test_startup_mode_respects_hidden_magnetic_controls(self):
        key = "quick/window/previewMode"
        old_mode = self.backend.settings.value(key)
        try:
            self.backend._select_startup_mode(5)
            self.assertEqual(self.backend.measurement.mode, 5)
            self.backend.showMagneticControls = False
            for requested_mode in (4, 5, None):
                with self.subTest(requested_mode=requested_mode):
                    self.backend._select_startup_mode(3)
                    self.assertEqual(self.backend.measurement.mode, 3)
                    self.backend.savePreference("previewMode", 5)
                    self.backend._select_startup_mode(requested_mode)
                    self.assertEqual(self.backend.measurement.mode, 0)
        finally:
            if old_mode is None:
                self.backend.settings.remove(key)
            else:
                self.backend.settings.setValue(key, old_mode)
            self.backend.showMagneticControls = True

    def test_magnetic_visibility_is_restored_without_changing_connections(self):
        self.backend.showMagneticControls = False
        restored = None
        try:
            restored = ApplicationBackend(offline=True)
            self.assertFalse(restored.showMagneticControls)
            self.assertEqual(restored.instruments.connections.mono, self.backend.instruments.connections.mono)
            self.assertEqual(len(restored.measurement.modes), 6)
        finally:
            if restored is not None:
                restored.requestClose()
                for _ in range(20):
                    self.application.processEvents()
                self.assertTrue(restored.closeAccepted)
                restored.deleteLater()
            self.backend.showMagneticControls = True

    def test_install_waits_for_confirmed_hardware_and_analysis_shutdown(self):
        service = self.backend._updates
        service._installer_path = 'unused-test-installer.exe'
        service._download_details = dict(sha256='a' * 64)
        service._download_state = 'ready'
        with patch.object(service, '_eligible', return_value=True), \
                patch('app.update_check.launch_after_exit') as launch, \
                patch.object(self.backend._history, 'prepare_shutdown', return_value=False):
            service.installUpdate()
            self.application.processEvents()
            self.assertTrue(self.backend._hardware_closed)
            self.assertFalse(self.backend.closeAccepted)
            launch.assert_not_called()
        with patch.object(service, '_eligible', return_value=True), \
                patch('app.update_check.launch_after_exit') as launch, \
                patch.object(self.backend._history, 'prepare_shutdown', return_value=True):
            self.backend._retry_close()
            self.assertTrue(self.backend.closeAccepted)
            launch.assert_called_once()

    def test_install_is_cancelled_if_hardware_shutdown_is_rejected(self):
        service = self.backend._updates
        service._installer_path = 'unused-test-installer.exe'
        service._download_details = dict(sha256='a' * 64)
        service._download_state = 'ready'
        with patch.object(service, '_eligible', return_value=True), \
                patch('app.update_check.launch_after_exit') as launch, \
                patch.object(self.backend._instruments.manager, 'shutdown', side_effect=RuntimeError('zero unconfirmed')):
            service.installUpdate()
            self.application.processEvents()
            self.assertFalse(self.backend.closeAccepted)
            self.assertFalse(service.installPending)
            self.assertEqual(service.downloadState, 'ready')
            launch.assert_not_called()

    def test_helper_start_failure_keeps_hardware_locked_and_allows_retry(self):
        service = self.backend._updates
        service._installer_path = 'unused-test-installer.exe'
        service._download_details = dict(sha256='a' * 64)
        service._download_state = 'ready'
        with patch.object(service, '_eligible', return_value=True), \
                patch('app.update_check.launch_after_exit', side_effect=OSError('blocked helper')):
            service.installUpdate()
            self.application.processEvents()
            self.assertTrue(self.backend._hardware_closed)
            self.assertTrue(self.backend.closing)
            self.assertFalse(self.backend.closeAccepted)
            self.assertFalse(service._closed)
            self.assertTrue(service.canInstall)
        with patch.object(service, '_eligible', return_value=True), \
                patch('app.update_check.launch_after_exit') as launch:
            service.installUpdate()
            self.application.processEvents()
            self.assertTrue(self.backend.closeAccepted)
            launch.assert_called_once()

    def test_update_banner_preserves_stop_controls_and_requires_download_click(self):
        service = self.backend._updates
        service._current = 'v2026.10.28'
        engine = QtQml.QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda items: warnings.extend(str(item) for item in items))
        engine.rootContext().setContextProperty("appBackend", self.backend)
        engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/Main.qml")))
        self.assertTrue(engine.rootObjects(), warnings)
        window = engine.rootObjects()[0]
        window.setWidth(800)
        window.setHeight(600)
        banner = window.findChild(QtCore.QObject, "updateBanner")
        self.assertFalse(banner.property('visible'))
        release_url = 'https://github.com/ylylyl98/Transport_Pyside6/releases/tag/v2026.10.29'
        with patch.object(service, '_eligible', return_value=True), patch('app.update_check.QtGui.QDesktopServices.openUrl') as opened:
            service._receive({
                'tag_name': 'v2026.10.29', 'draft': False, 'prerelease': False,
                'html_url': release_url,
                'assets': [{'name': 'Transport-Setup-windows-x64.exe',
                            'browser_download_url': release_url.replace('/tag/', '/download/') + '/Transport-Setup-windows-x64.exe'}],
            }, '')
            QtTest.QTest.qWait(100)
            self.assertTrue(banner.property('visible'))
            opened.assert_not_called()
            for name in ('stopMeasurement', 'stopAll', 'downloadUpdate', 'dismissUpdate'):
                item = window.findChild(QtCore.QObject, name)
                position = item.mapToScene(QtCore.QPointF(0, 0))
                self.assertGreaterEqual(position.x(), 0)
                self.assertGreaterEqual(position.y(), 0)
                self.assertLessEqual(position.x() + item.width(), window.width())
                self.assertLessEqual(position.y() + item.height(), window.height())
            download = window.findChild(QtCore.QObject, 'downloadUpdate')
            QtTest.QTest.mouseClick(window, QtCore.Qt.MouseButton.LeftButton,
                                   pos=download.mapToScene(QtCore.QPointF(download.width()/2, download.height()/2)).toPoint())
            opened.assert_not_called()
            self.assertTrue(service.dialogVisible)
            self.assertTrue(window.findChild(QtCore.QObject, 'updateDialog').property('visible'))
            service.hideDialog()
            QtTest.QTest.qWait(50)
            dismiss = window.findChild(QtCore.QObject, 'dismissUpdate')
            QtTest.QTest.mouseClick(window, QtCore.Qt.MouseButton.LeftButton,
                                   pos=dismiss.mapToScene(QtCore.QPointF(dismiss.width()/2, dismiss.height()/2)).toPoint())
            self.assertFalse(service.available)
            self.application.processEvents()
            self.assertFalse(banner.property('visible'))
        self.assertEqual(warnings, [])
        window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_small_window_drawer_and_long_confirmation_keep_actions_reachable(self):
        engine = QtQml.QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda items: warnings.extend(str(item) for item in items))
        engine.rootContext().setContextProperty("appBackend", self.backend)
        engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/Main.qml")))
        self.assertTrue(engine.rootObjects(), warnings)
        window = engine.rootObjects()[0]
        window.setWidth(800)
        window.setHeight(600)
        window.setProperty("showInstruments", True)
        QtTest.QTest.qWait(100)
        drawer = window.findChild(QtCore.QObject, "instrumentDrawer")
        self.assertFalse(drawer.property("modal"))
        for name in ("startMeasurement", "stopMeasurement", "stopAll"):
            item = window.findChild(QtCore.QObject, name)
            position = item.mapToScene(QtCore.QPointF(0, 0))
            self.assertGreaterEqual(position.x(), 0)
            self.assertGreaterEqual(position.y(), 0)
            self.assertLessEqual(position.x() + item.width(), window.width())
            self.assertLessEqual(position.y() + item.height(), window.height())
        stop = window.findChild(QtCore.QObject, "stopAll")
        QtTest.QTest.mouseClick(window, QtCore.Qt.MouseButton.LeftButton, pos=stop.mapToScene(QtCore.QPointF(stop.width()/2, stop.height()/2)).toPoint())
        self.assertIn("hardware commands are disabled", self.backend.message)
        self.backend.confirmationRequested.emit("layout-test", "Safety confirmation", "Review the target and heater state.\n" * 100)
        QtTest.QTest.qWait(100)
        dialog = window.findChild(QtCore.QObject, "confirmationDialog")
        scroller = window.findChild(QtCore.QObject, "confirmationScroll")
        self.assertLessEqual(dialog.property("height"), window.height() - 48)
        self.assertGreater(scroller.property("contentHeight"), scroller.property("availableHeight"))
        self.assertEqual(warnings, [])
        window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_expand_keeps_dirty_text_and_read_only_dialog_cannot_save(self):
        self.backend._measurement.setValue("base_name", "long measurement name " * 4)
        engine = QtQml.QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda items: warnings.extend(str(item) for item in items))
        engine.rootContext().setContextProperty("appBackend", self.backend)
        engine.loadData(b"""
            import QtQuick
            import QtQuick.Controls
            import QtQuick.Layouts
            ApplicationWindow {
                id: host; width: 800; height: 600; visible: true
                property bool lockEditor: false
                ColumnLayout {
                    width: 500
                    Repeater {
                        model: appBackend.measurement.fields.filter(f => f.key === "base_name")
                        FieldEditor {
                            required property var modelData
                            formField: modelData
                            locked: host.lockEditor
                            onCommitted: value => appBackend.measurement.setValue("base_name", value)
                        }
                    }
                }
            }
        """, QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/FieldEditorHarness.qml")))
        window = engine.rootObjects()[0]
        QtTest.QTest.qWait(50)
        def find_visual(name):
            def descendants(item):
                yield item
                for child in item.childItems():
                    yield from descendants(child)
            return next(item for item in descendants(window.contentItem()) if item.objectName() == name)
        input_field = find_visual("field_base_name")
        draft = "uncommitted expanded measurement name " * 3
        input_field.forceActiveFocus()
        input_field.setProperty("text", draft)
        before_expand = self.backend._measurement._values[0]["base_name"]
        button = find_visual("expandFieldButton")
        QtTest.QTest.mouseClick(window, QtCore.Qt.MouseButton.LeftButton, pos=button.mapToScene(QtCore.QPointF(button.width()/2, button.height()/2)).toPoint())
        QtTest.QTest.qWait(50)
        editor = input_field.parentItem()
        while editor.property("formField") is None:
            editor = editor.parentItem()
        dialog = editor.findChild(QtCore.QObject, "expandedFieldDialog")
        self.assertTrue(dialog.property("visible"))
        self.assertEqual(self.backend._measurement._values[0]["base_name"], before_expand)
        self.assertEqual(find_visual("expandedFieldText").property("text"), draft)
        QtCore.QMetaObject.invokeMethod(dialog, "accept")
        QtTest.QTest.qWait(50)
        self.assertEqual(self.backend._measurement._values[0]["base_name"], draft)
        window.setProperty("lockEditor", True)
        input_field = find_visual("field_base_name")
        input_field.forceActiveFocus()
        QtTest.QTest.keyClick(window, QtCore.Qt.Key.Key_Return, QtCore.Qt.KeyboardModifier.AltModifier)
        QtTest.QTest.qWait(50)
        editor = input_field.parentItem()
        while editor.property("formField") is None:
            editor = editor.parentItem()
        dialog = editor.findChild(QtCore.QObject, "expandedFieldDialog")
        self.assertTrue(dialog.property("visible"))
        self.assertTrue(find_visual("expandedFieldText").property("readOnly"))
        self.assertEqual(warnings, [])
        window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_instrument_section_and_measurement_scroll_positions_are_retained(self):
        self.backend._measurement.mode = 1
        engine = QtQml.QQmlApplicationEngine()
        engine.rootContext().setContextProperty("appBackend", self.backend)
        engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/Main.qml")))
        window = engine.rootObjects()[0]
        window.setWidth(1200)
        window.setHeight(700)
        window.setProperty("showInstruments", True)
        pane = window.findChild(QtCore.QObject, "instrumentPane")
        pane.setProperty("section", 1)
        QtTest.QTest.qWait(100)
        connections = window.findChild(QtCore.QObject, "instrumentScroller1").property("contentItem")
        connections.setProperty("contentY", 150.)
        pane.setProperty("section", 5)
        QtTest.QTest.qWait(60)
        pane.setProperty("section", 1)
        QtTest.QTest.qWait(60)
        self.assertAlmostEqual(connections.property("contentY"), 150., delta=1)
        window.setProperty("showInstruments", False)
        self.backend._measurement.mode = 1
        QtTest.QTest.qWait(100)
        parameters = window.findChild(QtCore.QObject, "parameterScroll").property("contentItem")
        def wait_for_scroll_position(expected):
            # The restoration is queued behind Qt layout/rendering. CPU-heavy
            # renderer checks may delay it beyond a fixed 100 ms sleep.
            deadline = QtCore.QDeadlineTimer(2000)
            while abs(parameters.property("contentY") - expected) > 1 and not deadline.hasExpired():
                QtTest.QTest.qWait(10)
            self.assertAlmostEqual(parameters.property("contentY"), expected, delta=1)

        parameters.setProperty("contentY", 120.)
        self.backend._measurement.mode = 0
        wait_for_scroll_position(0.)
        self.backend._measurement.mode = 1
        wait_for_scroll_position(120.)
        window.hide()
        engine.deleteLater()
        self.application.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def test_optional_commissioning_limits_display_and_invalidate_review(self):
        magnet = self.backend._magnet
        with patch.object(cfg.attodry2100, "minimum_temperature_k", None):
            self.assertIn("not configured", magnet.reviewDetails)
            magnet.acknowledgeReview(True)
            self.assertTrue(magnet.review_valid())
            with patch.object(cfg.attodry2100, "maximum_field_t", cfg.attodry2100.maximum_field_t / 2):
                self.assertFalse(magnet.review_valid())

    def test_preview_stop_cannot_call_hardware(self):
        with patch.object(self.backend._instruments.manager, "emergency_stop") as stop:
            self.backend.emergencyStop()
        stop.assert_not_called()
        self.assertIn("disabled", self.backend.message)

    def test_telemetry_does_not_invalidate_unrelated_application_properties(self):
        notifications = QtTest.QSignalSpy(self.backend.changed)
        for _ in range(30):
            self.backend._instruments.changed.emit()
            self.backend._measurement.changed.emit()
        self.assertEqual(notifications.count(), 0)
        self.backend._instruments.sampleFieldsChanged.emit()
        self.assertEqual(notifications.count(), 1)
        self.backend._measurement.mode = 1
        self.assertGreater(notifications.count(), 1)

    def test_emergency_stop_requests_heater_off_and_all_existing_stop_paths(self):
        self.backend._offline = False
        with patch.object(self.backend._magnet.lakeshore335, "heater_off") as heater, \
             patch.object(self.backend._measurement, "stop") as acquisition, \
             patch.object(self.backend._instruments.manager, "emergency_stop") as voltages, \
             patch.object(self.backend._magnet, "request_stop") as magnet:
            self.backend.emergencyStop()
            for request in (heater, acquisition, voltages, magnet):
                request.assert_called_once_with()
        self.backend._offline = True

    def test_batch_exports_keep_per_run_metadata_after_cleanup(self):
        self.backend._offline = False
        self.backend._auto_png = True
        runs = [dict(csv_paths=["one.csv"], metadata_path="one.json"),
                dict(csv_paths=["two.csv"], metadata_path="two.json")]
        with patch.object(self.backend._exporter, "submit") as submit, \
             patch.object(self.backend._history, "refresh"):
            self.backend._completed(dict(kind="series", runs=runs, csv_paths=["one.csv", "two.csv"]))
            self.assertEqual([call.args[0] for call in submit.call_args_list],
                             [{**run, "kind": "run"} for run in runs])
        self.backend._offline = True

    def test_close_cancels_manual_actions_once_while_acquisition_drains(self):
        with patch.object(self.backend._measurement, "prepare_shutdown", return_value=False), \
             patch.object(self.backend._magnet, "request_stop") as stop:
            self.backend.requestClose()
            self.backend.requestClose()
            self.application.processEvents()
            self.backend._retry_close()
            stop.assert_called_once_with()
            self.assertFalse(self.backend.closeAccepted)
        self.backend._closing = False

    def test_preview_supervisor_rebuild_preserves_isolated_state(self):
        import transport_quick_preview
        commands = []
        def child(command, **kwargs):
            commands.append(list(command))
            return 75 if len(commands) == 1 else 0
        with patch("subprocess.call", side_effect=child):
            self.assertEqual(transport_quick_preview.main(["--mode", "2", "--panel", "4"]), 0)
        self.assertEqual(len(commands), 2)
        self.assertIn("--child", commands[0])
        self.assertNotIn("--mode", commands[1])
        self.assertNotIn("--panel", commands[1])
        self.assertEqual(commands[0][commands[0].index("--state-directory") + 1],
                         commands[1][commands[1].index("--state-directory") + 1])

    def test_close_preserves_owners_until_manual_operation_drains(self):
        magnet = self.backend._magnet
        magnet._pending.add("sample_control")
        with patch.object(magnet.magnet2100, "prepare_shutdown", return_value=True) as prepare, \
             patch.object(self.backend._instruments.manager, "shutdown") as shutdown:
            self.backend.requestClose()
            self.application.processEvents()
            self.backend._retry_close()
            shutdown.assert_not_called()
            prepare.assert_called_once_with()
            self.assertFalse(self.backend.closeAccepted)
            magnet._pending.clear()
            self.backend._retry_close()
            self.assertTrue(self.backend.closeAccepted)
            shutdown.assert_called_once_with()

    def test_unconfirmed_manual_close_cancels_without_destroying_owners(self):
        magnet = self.backend._magnet
        magnet._pending.add("sample_control")
        self.backend.requestClose()
        self.application.processEvents()
        self.backend._manual_wait_started_at -= 1000
        self.backend._retry_close()
        self.assertFalse(self.backend.closing)
        self.assertFalse(self.backend.closeAccepted)
        self.assertTrue(magnet.magnet1000._thread.isRunning())
        self.assertIn("sample_control", self.backend.message)
        magnet._pending.clear()

    def test_mode_switch_retains_each_plot_and_legacy_layout_preference(self):
        first = self.backend.plotModel
        first.setTraces([dict(x=[0., 1.], y=[1., 2.], channel="Ids_DC")])
        first.fourChannels = True
        self.backend._measurement.mode = 1
        second = self.backend.plotModel
        self.assertIsNot(first, second)
        self.assertEqual(second.pointCount, 0)
        self.backend._measurement.mode = 0
        self.assertIs(self.backend.plotModel, first)
        self.assertEqual(first.pointCount, 2)
        self.assertTrue(first.fourChannels)
        key = "quick/plots/gate_scan/ordinary"
        self.backend.settings.remove(key)
        self.backend.settings.setValue("plot_mode/gate_scan/ordinary", "4-Channel Compare")
        self.backend._plot_flavors[1] = "ordinary"
        self.backend._load_plot_preferences(1)
        self.assertTrue(second.fourChannels)
        self.assertNotIn("traces", self.backend.settings.value("quick/plots/vds_sweep/ordinary", ""))

    def test_filename_preview_tracks_sample_signal_chain_and_parameter_changes(self):
        preview_changed = QtTest.QSignalSpy(self.backend.measurement.outputPreviewChanged)
        self.backend._instruments.setValue("device_id", "Preview sample")
        self.assertGreater(preview_changed.count(), 0)
        self.assertIn("Preview_sample", self.backend.measurement.outputPreview["csvNames"][0])
        count = preview_changed.count()
        self.backend._instruments.setValue("ac_contact", "Drain contacts")
        self.assertGreater(preview_changed.count(), count)
        self.assertIn("Drain_contacts", self.backend.measurement.outputPreview["csvNames"][0])
        count = preview_changed.count()
        self.backend.measurement.setValue("base_name", "Updated filename")
        self.assertGreater(preview_changed.count(), count)
        self.assertIn("Updated_filename", self.backend.measurement.outputPreview["csvNames"][0])

    def test_new_run_uses_recipe_channel_and_axis_without_losing_layout_policy(self):
        plot = self.backend.plotModel
        plot.fourChannels = True
        plot.xRangeMode = "Acquired data"
        plot.xAxis = "Vbg"
        self.backend._begin_plot(dict(x_axis="Vtg", plot_choice="Ids_Y", channels=["Ids_DC", "Ids_Y"],
                                     params=dict(plot_x_axis="Follow Sweep", vds_source="None")))
        self.assertTrue(plot.fourChannels)
        self.assertEqual(plot.xRangeMode, "Acquired data")
        self.assertEqual(plot.xAxis, "Follow Sweep")
        self.assertEqual(plot.channel, "Ids_Y")
