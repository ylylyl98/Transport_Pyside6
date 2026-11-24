"""Offline QML regression checks for instrument drafts and lazy panel creation."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if os.environ.get("TRANSPORT_OFFLINE_VERIFICATION") != "1":
    raise unittest.SkipTest("Run with verify_offline.py")

from PySide6 import QtCore, QtQml, QtTest, QtWidgets
from PySide6.QtQuickControls2 import QQuickStyle
from app.quick.application import ApplicationBackend


class QuickInstrumentResponsivenessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        QQuickStyle.setStyle("Fusion")

    def setUp(self):
        self.app = QtWidgets.QApplication.instance()
        self.backend = ApplicationBackend(offline=True)
        self.engine = QtQml.QQmlApplicationEngine()
        self.warnings = []
        self.engine.warnings.connect(lambda items: self.warnings.extend(str(i) for i in items))
        self.engine.rootContext().setContextProperty("backendForTest", self.backend)
        self.engine.loadData(b"""
            import QtQuick
            import QtQuick.Controls
            ApplicationWindow {
                width: 600; height: 800; visible: true
                InstrumentPane { anchors.fill: parent; appBackend: backendForTest }
            }
        """, QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "app/quick/qml/InstrumentTest.qml")))
        self.assertTrue(self.engine.rootObjects(), self.warnings)
        self.window = self.engine.rootObjects()[0]
        self.pane = self.window.findChild(QtCore.QObject, "instrumentPane")
        self.app.processEvents()

    def tearDown(self):
        self.window.hide()
        self.engine.deleteLater()
        self.app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        self.backend.requestClose()
        for _ in range(20):
            self.app.processEvents()
        self.backend.deleteLater()
        self.app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def visual(self, name):
        def descendants(item):
            yield item
            for child in item.childItems():
                yield from descendants(child)
        return next((item for item in descendants(self.window.contentItem()) if item.objectName() == name), None)

    def test_panels_load_once_and_preserve_manual_targets_and_scroll(self):
        for index in range(8):
            loader = self.pane.findChild(QtCore.QObject, "instrumentLoader" + str(index))
            self.assertEqual(loader.property("active"), index == 0)
        target = self.visual("manualGateTarget_g1")
        self.visual("manualGateControls_g1").setProperty("checked", True)
        self.enter_gate_target(target, "0.123456")
        for _ in range(5):
            self.backend._instruments._read({"g1": {"set_voltage": .2, "current": 2e-9}}, "readback")
            self.app.processEvents()
        self.assertIs(self.visual("manualGateTarget_g1"), target)
        self.assertEqual(target.property("text"), "0.123456")
        self.pane.setProperty("section", 2)
        self.app.processEvents()
        scroller = self.pane.findChild(QtCore.QObject, "instrumentScroller2")
        flickable = scroller.property("contentItem")
        flickable.setProperty("contentY", 70.)
        old_y = flickable.property("contentY")
        for index in (3, 4, 5, 6, 7, 1, 2):
            self.pane.setProperty("section", index)
            self.app.processEvents()
        self.assertIs(self.pane.findChild(QtCore.QObject, "instrumentScroller2"), scroller)
        self.assertEqual(flickable.property("contentY"), old_y)
        self.assertEqual(self.warnings, [])

    def enter_gate_target(self, target, value):
        target.forceActiveFocus()
        target.selectAll()
        for char in value:
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key(ord(char)))

    def test_gate_target_follows_confirmations_and_preserves_newer_drafts(self):
        service = self.backend._instruments
        target = self.visual("manualGateTarget_g1")
        button = self.visual("manualGateRamp_g1")
        self.visual("manualGateControls_g1").setProperty("checked", True)
        self.assertEqual(target.property("text"), "")
        with (patch.object(service, "offline", False),
              patch.object(service.manager, "can_accept_gate_target", return_value=True),
              patch.object(service.manager, "protection_is_applied", return_value=True),
              patch.object(service.manager, "ramp_gate", return_value=True) as ramp):
            service._read({"g1": {"set_voltage": .25, "measured_voltage": .249},
                           "g2": {"set_voltage": 0}}, "Read")
            self.assertEqual(target.property("text"), "0.25")
            self.assertEqual(self.visual("manualGateTarget_g2").property("text"), "0")
            self.enter_gate_target(target, "0.50001")
            service._read({"g1": {"set_voltage": .3}}, "Read")
            self.assertEqual(target.property("text"), "0.50001")
            ramp.assert_not_called()
            self.assertTrue(button.property("enabled"))
            button.clicked.emit()
            ramp.assert_called_once_with("g1", .50001)
            self.enter_gate_target(target, "0.75001")
            service._manual_done("g1", True, "Done", {"set_voltage": .5})
            self.assertEqual(target.property("text"), "0.75001")
            button.clicked.emit()
            service._manual_done("g1", False, "Failed", {"set_voltage": .6})
            self.assertEqual(target.property("text"), "0.75001")
            button.clicked.emit()
            service._manual_done("g1", True, "Confirmed", {"set_voltage": .75})
            self.assertEqual(target.property("text"), "0.75")
            service._read({"g1": {"set_voltage": -.2}}, "Read")
            self.assertEqual(target.property("text"), "-0.2")
            service._read({"g1": {"measured_voltage": .249}}, "No setpoint")
            self.assertEqual(target.property("text"), "")
            self.assertFalse(button.property("enabled"))
        self.assertEqual(self.warnings, [])

    def test_rounded_ramp_returns_confirmed_setpoint_through_the_worker(self):
        from test_keithley_protection import ManualGateSession

        service = self.backend._instruments
        manager = service.manager
        session = ManualGateSession(.25)
        manager.sessions["g1"] = session
        manager.states["g1"] = "ok"
        manager._connected_modes["g1"] = "voltage_2w"
        manager._connected_protections["g1"] = manager._protection_for("g1")
        try:
            service._read({"g1": {"set_voltage": .25}}, "Read")
            self.visual("manualGateControls_g1").setProperty("checked", True)
            target = self.visual("manualGateTarget_g1")
            self.enter_gate_target(target, "0.35001")
            with patch.object(service, "offline", False):
                self.visual("manualGateRamp_g1").clicked.emit()
            self.assertTrue(manager._manual_worker.wait(3000))
            with patch.object(manager, "_start_manual_worker") as restart:
                self.app.processEvents()
                restart.assert_not_called()
            self.assertEqual(target.property("text"), "0.35")
            self.assertEqual(session.writes, [.35])
            self.assertIsNone(manager._manual_worker)
            self.assertEqual(self.warnings, [])
        finally:
            manager._manual_readback_timer.stop()
            manager.sessions["g1"] = None

    def test_gate_readouts_share_a_row_and_update_independently_of_setpoint(self):

        service = self.backend._instruments
        row = self.visual("manualGateReadings_g1")
        cells = row.childItems()
        self.assertEqual([cell.property("caption") for cell in cells], ["Commanded V", "Measured V", "Measured I"])
        with patch("app.quick.instruments.datetime") as clock:
            clock.now.return_value.strftime.return_value = "12:34:56"
            service._read({"g1": {"set_voltage": 1, "measured_voltage": .999, "current": -2e-9}}, "Read")
        service._manual_done("g1", True, "Ramp complete", {"set_voltage": 2})
        for width in (336, 540):
            self.window.setWidth(width)
            QtTest.QTest.qWait(30)
            self.assertEqual([cell.property("value") for cell in cells], ["2 V", "999 mV", "-2 nA"])
            self.assertEqual(len({cell.y() for cell in cells}), 1)
            for left, right in zip(cells, cells[1:]):
                self.assertLessEqual(left.x() + left.width(), right.x())
            self.assertLessEqual(cells[-1].x() + cells[-1].width(), row.width() + 1)
            for cell in cells:
                value = cell.childItems()[1]
                self.assertLessEqual(value.property("contentWidth"), value.width() + 1)
        devices = {device["name"]: device for device in service.devices}
        self.assertEqual(devices["g1"]["readbackTime"], "12:34:56")
        self.assertEqual(devices["g2"]["readbackTime"], "")
        service._read({"g1": {"error": "timeout"}}, "Read failed")
        self.app.processEvents()
        self.assertEqual([cell.property("value") for cell in cells], ["—", "—", "—"])
        self.assertEqual(next(d for d in service.devices if d["name"] == "g1")["readbackTime"], "")
        self.assertEqual(self.warnings, [])

    def test_magnet_telemetry_preserves_edit_identity_focus_and_draft(self):
        self.pane.setProperty("section", 2)
        self.app.processEvents()
        target = self.visual("field_target_field")
        self.assertIsNotNone(target)
        target.forceActiveFocus()
        target.setProperty("text", "0.123456")
        for i in range(5):
            self.backend._magnet._snapshot("1000", SimpleNamespace(field_t=i * .01))
            self.backend._magnet._report("Synthetic thermal status")
            self.app.processEvents()
        self.assertIs(self.visual("field_target_field"), target)
        self.assertTrue(target.property("activeFocus"))
        self.assertEqual(target.property("text"), "0.123456")
        self.assertEqual(self.backend._magnet._values["target_field"], 0.)
        self.assertEqual(self.warnings, [])

    def type_letters(self, text):
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key.Key_A, QtCore.Qt.KeyboardModifier.ControlModifier)
        for letter in text:
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key(ord(letter.upper())))
        self.app.processEvents()

    def test_sample_tab_commits_keep_the_next_editor_focused_and_typing(self):
        self.backend._instruments.setValue("user", "before")
        self.backend._instruments.setValue("device_id", "beforedevice")
        self.pane.setProperty("section", 5)
        self.app.processEvents()
        editors = {key: self.visual("field_" + key) for key in ("user", "device_id", "base")}
        editors["user"].forceActiveFocus()
        self.type_letters("operator")
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertEqual(self.backend._instruments.save_root.user, "operator")
        self.assertIs(self.window.activeFocusItem(), editors["device_id"])
        self.type_letters("sample")
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertEqual(self.backend._instruments.save_root.device_id, "sample")
        self.assertEqual(self.backend._instruments.settings.value("path/device_id"), "sample")
        self.assertIs(self.window.activeFocusItem(), editors["base"])
        for key, editor in editors.items():
            self.assertIs(self.visual("field_" + key), editor)
        self.assertEqual(self.warnings, [])

    def test_sample_descriptor_refresh_keeps_drafts_and_updates_folder_and_lock(self):
        self.pane.setProperty("section", 5)
        self.app.processEvents()
        editors = {key: self.visual("field_" + key) for key in ("user", "device_id", "base")}
        editors["device_id"].forceActiveFocus()
        self.type_letters("draftsample")
        self.backend._instruments.setValue("user", "updatedoperator")
        folder = str(Path(os.environ["LOCALAPPDATA"]) / "selected")
        self.backend._instruments.setValue("base", folder)
        self.app.processEvents()
        for key, editor in editors.items():
            self.assertIs(self.visual("field_" + key), editor)
        self.assertIs(self.window.activeFocusItem(), editors["device_id"])
        self.assertEqual(editors["device_id"].property("text"), "draftsample")
        self.assertEqual(editors["user"].property("text"), "updatedoperator")
        self.assertEqual(editors["base"].property("text"), folder)
        self.assertNotEqual(self.backend._instruments.save_root.device_id, "draftsample")

        requested = QtTest.QSignalSpy(self.backend.chooseFolderRequested)
        editors["base"].forceActiveFocus()
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key.Key_B, QtCore.Qt.KeyboardModifier.AltModifier)
        self.app.processEvents()
        self.assertEqual(requested.count(), 1)
        self.backend._instruments._scan_busy = True
        try:
            self.backend._instruments.changed.emit()
            self.app.processEvents()
            for editor in editors.values():
                self.assertTrue(editor.property("readOnly"))
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key.Key_B, QtCore.Qt.KeyboardModifier.AltModifier)
            self.app.processEvents()
            self.assertEqual(requested.count(), 1)
        finally:
            self.backend._instruments._scan_busy = False
            self.backend._instruments.changed.emit()
        self.assertEqual(self.warnings, [])


if __name__ == "__main__":
    unittest.main()
