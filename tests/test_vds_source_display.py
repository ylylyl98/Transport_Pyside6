import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore, QtWidgets

from app.device_manager import DeviceManager
from app.models import Connections, SaveRoot
from app.quick.parameters import build_params, convert, defaults, descriptor
from app.settings import get_app_settings
from app.ui.tabs.cosweep_tab import CoSweepTab
from app.ui.tabs.photocurrent_tab import PhotocurrentTab
from app.ui.widgets.safe_combo import SafeComboBox
from app.vds_source import (combo_value, populate_vds_source_combo, select_combo_value,
                            vds_source_label, vds_source_value)


class VdsSourceDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        cls.settings_dir = tempfile.TemporaryDirectory()
        QtCore.QSettings.setPath(QtCore.QSettings.Format.IniFormat, QtCore.QSettings.Scope.UserScope, cls.settings_dir.name)

    @classmethod
    def tearDownClass(cls):
        cls.settings_dir.cleanup()

    def test_label_and_value_mapping_accepts_old_and_new_text(self):
        self.assertEqual(vds_source_label("Keithley 2400"), "Keithley")
        self.assertEqual(vds_source_label("NI DAQ ao0"), "NI DAQ ao0")
        for text in ("Keithley", "Keithley 2400"):
            self.assertEqual(vds_source_value(text), "Keithley 2400")
        self.assertEqual(vds_source_value("None"), "None")

    def test_combo_shows_label_but_reads_and_selects_stored_value(self):
        combo = SafeComboBox()
        populate_vds_source_combo(combo, ["None", "Keithley 2400", "NI DAQ ao1"])
        self.assertEqual([combo.itemText(i) for i in range(3)], ["None", "Keithley", "NI DAQ ao1"])
        self.assertTrue(select_combo_value(combo, "Keithley 2400"))
        self.assertEqual((combo.currentText(), combo_value(combo)), ("Keithley", "Keithley 2400"))
        self.assertTrue(select_combo_value(combo, "NI DAQ ao1"))
        self.assertEqual(combo_value(combo), "NI DAQ ao1")
        self.assertTrue(select_combo_value(combo, "Keithley"))
        self.assertEqual(combo_value(combo), "Keithley 2400")
        self.assertFalse(select_combo_value(combo, "missing"))

    def test_cosweep_tab_displays_keithley_but_keeps_stored_value(self):
        tab = CoSweepTab(SaveRoot(base=self.settings_dir.name, device_id="X"), Connections(), DeviceManager(Connections()))
        self.addCleanup(tab.close)
        tab.cbo_source.setCurrentIndex(tab.cbo_source.findData("Keithley 2400"))
        self.assertEqual(tab.cbo_source.currentText(), "Keithley")
        self.assertEqual(tab.cbo_source.findText("Keithley 2400"), -1)
        tab.collect_params()
        self.assertEqual(tab.p.vds_source, "Keithley 2400")
        # Rebuilding the item list keeps the selection.
        tab._update_source_items()
        self.assertEqual(combo_value(tab.cbo_source), "Keithley 2400")
        # Settings written by this version stay readable by the old version.
        tab._save_tab_widget_settings(tab.SETTINGS_PREFIX, tab._settings_widgets())
        self.assertEqual(str(get_app_settings().value(f"{tab.SETTINGS_PREFIX}/source")), "Keithley 2400")

    def test_old_and_new_saved_settings_select_keithley_item(self):
        for saved in ("Keithley 2400", "Keithley"):
            with self.subTest(saved=saved):
                tab = CoSweepTab(SaveRoot(base=self.settings_dir.name, device_id="X"), Connections(), DeviceManager(Connections()))
                self.addCleanup(tab.close)
                tab.cbo_source.setCurrentIndex(tab.cbo_source.findText("None"))
                tab._apply_widget_setting(tab.cbo_source, saved)
                self.assertEqual(tab.cbo_source.currentText(), "Keithley")
                self.assertEqual(combo_value(tab.cbo_source), "Keithley 2400")

    def test_photocurrent_source_keeps_stored_value(self):
        tab = PhotocurrentTab(SaveRoot(base=self.settings_dir.name, device_id="X"), Connections(), DeviceManager(Connections()))
        self.addCleanup(tab.close)
        tab._vds_sources = lambda: ["Keithley 2400"]
        tab._update_source_items()
        self.assertEqual(tab.cbo_source.currentText(), "Keithley")
        tab.chk_use_vds.setChecked(True)
        tab.collect_params()
        self.assertEqual(tab.p.vds_source, "Keithley 2400")

    def test_quick_choice_displays_keithley_and_accepts_stored_value(self):
        spec = descriptor("vds_source", "Keithley 2400", 1)
        self.assertEqual(spec["options"][0], {"value": "Keithley 2400", "label": "Keithley"})
        self.assertEqual(convert("Keithley 2400", "Keithley 2400", "vds_source", 1), "Keithley 2400")
        with self.assertRaises(ValueError):
            convert("Keithley", "Keithley 2400", "vds_source", 1)
        self.assertEqual(build_params(defaults(1), 1).vds_source, "Keithley 2400")


if __name__ == "__main__":
    unittest.main()
