"""Mouse/keyboard checks for the file-list and comparison workflow."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

if os.environ.get("TRANSPORT_OFFLINE_VERIFICATION") != "1":
    raise unittest.SkipTest("Use verify_offline.py")

from PySide6 import QtCore, QtGui, QtQml, QtQuickControls2, QtTest
from app.quick.history import HistoryBackend
from app.quick.plot import register_types


class HistoryWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.folder = Path(self.scratch.name)
        self.path = self.folder / "map.csv"
        self.path.write_text("Vtg,Vbg,Ids_DC\nV,V,A\n0,1,2\n1,1,4\n0,2,3\n1,2,8\n")
        self.path.with_name("map_metadata.json").write_text(json.dumps({"measurement": "map_2d"}))
        self.backend = HistoryBackend(self.folder, settings=QtCore.QSettings(
            str(self.folder / "settings.ini"), QtCore.QSettings.IniFormat), autostart=False)
        self.addCleanup(self.backend.shutdown)
        QtQuickControls2.QQuickStyle.setStyle("Fusion")
        register_types()
        self.engine = QtQml.QQmlApplicationEngine()
        self.warnings = []
        self.engine.warnings.connect(lambda errors: self.warnings.extend(str(e) for e in errors))
        self.engine.rootContext().setContextProperty("historyBackend", self.backend)
        self.engine.rootContext().setContextProperty("historyConnected", False)
        self.engine.load(QtCore.QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1]
                                                     / "app/quick/qml/HistoryWindow.qml")))
        self.assertTrue(self.engine.rootObjects(), "\n".join(self.warnings))
        self.window = self.engine.rootObjects()[0]
        # The offscreen platform reports an 800px screen. Remove the initial
        # screen-size bindings before exercising a production-size window.
        QtQml.QQmlProperty(self.window, "width").write(1100)
        QtQml.QQmlProperty(self.window, "height").write(760)
        self.window.requestActivate()
        self.backend.refresh()
        self.drain()
        self.backend.selectType("map_2d")
        self.backend.setChecked(str(self.path), True)
        self.drain()

    def tearDown(self):
        self.window.setProperty("visible", False)
        del self.window
        del self.engine

    def drain(self):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            QtCore.QCoreApplication.processEvents()
            if not self.backend.busy:
                QtTest.QTest.qWait(30)
                return
            QtTest.QTest.qWait(5)
        self.fail("History worker did not finish")

    def item(self, name):
        item = self.window.findChild(QtCore.QObject, name)
        self.assertIsNotNone(item, name)
        return item

    def click(self, name):
        item = self.item(name)
        center = item.mapToScene(QtCore.QPointF(item.property("width") / 2,
                                               item.property("height") / 2)).toPoint()
        QtTest.QTest.mouseClick(self.window, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, center)
        QtTest.QTest.qWait(30)
        return item

    def type_text(self, text):
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_A, QtCore.Qt.ControlModifier)
        for character in text:
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key(ord(character.upper())))
        QtTest.QTest.qWait(30)

    def test_search_and_expand_preserve_selection_and_export_readiness(self):
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_F, QtCore.Qt.ControlModifier)
        QtTest.QTest.qWait(30)
        self.assertTrue(self.item("historySearch").property("activeFocus"))
        self.type_text("absent")
        deadline = time.monotonic() + 2
        while self.backend.files and time.monotonic() < deadline:
            QtTest.QTest.qWait(10)
        self.assertEqual(self.backend.files, [])
        self.assertEqual(self.item("historySearch").property("text"), "absent")
        self.assertTrue(self.item("historySearch").property("activeFocus"))
        self.assertEqual(self.backend.selectedCount, 1)
        self.assertTrue(self.item("historyExportView").property("enabled"))
        self.click("historyClearFilters")
        self.assertEqual(len(self.backend.files), 1)
        self.assertTrue(self.backend.files[0]["checked"])
        self.click("historyExpandFiles")
        self.assertTrue(self.backend.expanded)
        self.assertFalse(self.item("historyMainPlot").property("visible"))
        self.click("historyExpandFiles")
        self.assertFalse(self.backend.expanded)
        self.assertTrue(self.backend.exportReady)
        self.assertEqual(self.warnings, [])

    def test_inline_map_range_mouse_keyboard_and_validation(self):
        self.assertFalse(self.item("historyRangeDialog").property("visible"))
        auto = self.item("historyRange_x_auto")
        self.assertTrue(auto.isVisible())
        self.assertTrue(auto.property("checked"))
        original = self.backend.rangeState["x"]["bounds"]
        self.click("historyRange_x_auto")
        self.assertFalse(auto.property("checked"))
        self.assertEqual(self.backend.rangeState["x"]["bounds"], original)
        self.assertFalse(self.backend.rangeState["x"]["auto"])
        self.click("historyRange_x_lower")
        self.type_text("3")
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Return)
        self.assertIn("increasing", self.backend.rangeState["x"]["error"])
        self.type_text("-1")
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Return)
        self.assertEqual(self.backend.rangeState["x"]["error"], "")
        self.assertEqual(self.backend.capture_view()["map_xlim"][0], -1)
        auto.forceActiveFocus()
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Space)
        QtTest.QTest.qWait(30)
        self.assertTrue(auto.property("checked"))
        self.assertTrue(self.backend.rangeState["x"]["auto"])
        self.assertEqual(self.backend.rangeState["x"]["bounds"], original)
        self.assertTrue(self.item("historyRange_x_lower").isVisible())
        self.assertFalse(self.item("historyRangeDialog").property("visible"))
        self.assertEqual(self.warnings, [])

    def test_typing_in_auto_bounds_fixes_only_the_edited_range(self):
        for axis, bound, value, key in (
            ("x", "lower", "-3.25", QtCore.Qt.Key_Return),
            ("y", "upper", "7.125", QtCore.Qt.Key_Tab),
            ("color", "lower", "-1e-7", QtCore.Qt.Key_Return),
        ):
            with self.subTest(axis=axis):
                before = self.backend.rangeState[axis]
                field = self.click(f"historyRange_{axis}_{bound}")
                self.assertTrue(self.backend.rangeState[axis]["auto"])
                self.type_text(value)
                self.assertEqual(float(field.property("text")), float(value))
                self.backend.rangeChanged.emit()
                self.assertTrue(self.backend.rangeState[axis]["auto"])
                QtTest.QTest.keyClick(self.window, key)
                expected = list(before["bounds"])
                expected[0 if bound == "lower" else 1] = float(value)
                self.assertEqual(self.backend.rangeState[axis]["bounds"], expected)
                self.assertFalse(self.backend.rangeState[axis]["auto"])
                auto = self.item(f"historyRange_{axis}_auto")
                self.assertFalse(auto.property("checked"))
                self.click(f"historyRange_{axis}_auto")
                self.assertTrue(auto.property("checked"))
                self.assertTrue(all(r["auto"] for r in self.backend.rangeState.values()))
        self.assertEqual(self.warnings, [])

    def test_escape_cancels_an_invalid_auto_bound(self):
        before = self.backend.rangeState["color"]["bounds"]
        field = self.click("historyRange_color_lower")
        self.type_text(str(before[1] + 1))
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Return)
        color = self.backend.rangeState["color"]
        self.assertTrue(color["error"])
        self.assertTrue(color["auto"])
        self.assertTrue(self.item("historyRange_color_auto").property("checked"))
        self.assertEqual(color["bounds"], before)
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Escape)
        self.assertFalse(self.backend.rangeState["color"]["error"])
        self.assertTrue(self.backend.rangeState["color"]["auto"])
        self.assertEqual(float(field.property("text")), before[0])
        self.assertEqual(self.warnings, [])

    def test_clicking_checked_auto_applies_the_bound_being_edited(self):
        original = self.backend.rangeState["x"]["bounds"]
        self.click("historyRange_x_lower")
        self.type_text("-3")
        auto = self.item("historyRange_x_auto")
        self.assertTrue(auto.property("checked"))
        self.click("historyRange_x_auto")
        self.assertFalse(auto.property("checked"))
        self.assertEqual(self.backend.rangeState["x"]["bounds"], [-3, original[1]])
        self.click("historyRange_x_auto")
        self.assertTrue(auto.property("checked"))
        self.assertEqual(self.backend.rangeState["x"]["bounds"], original)
        self.assertEqual(self.warnings, [])

    def test_dark_theme_supports_the_same_file_and_range_actions(self):
        self.backend.setDark(True)
        self.drain()
        self.test_search_and_expand_preserve_selection_and_export_readiness()
        self.test_inline_map_range_mouse_keyboard_and_validation()

    def test_one_click_exports_map_and_cut_to_measurement_named_folder(self):
        self.assertTrue(self.backend.cutReady)
        original = self.path.read_bytes()
        self.click("historyExportView")
        deadline = time.monotonic() + 30
        while self.backend.status.startswith("Exporting") and time.monotonic() < deadline:
            QtTest.QTest.qWait(25)
        self.assertTrue(self.backend.status.startswith("Saved "), self.backend.status)
        folder = self.path.with_suffix("")
        views = list(folder.glob("*_view.json"))
        self.assertEqual(len(views), 1)
        saved = json.loads(views[0].read_text(encoding="utf-8"))
        for group in ("images", "csv_files"):
            self.assertEqual({item["kind"] for item in saved[group]}, {"heatmap", "cut"})
            for item in saved[group]:
                output = Path(item["path"])
                self.assertEqual(output.parent, folder)
                signal = saved["view"]["signal"]
                self.assertEqual(output.stem, signal if item["kind"] == "heatmap" else
                                 f"{signal}_{saved['view']['fixed_axis']}{saved['view']['fixed_value']:.12g}V")
                self.assertGreater(output.stat().st_size, 0)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual([path for path in self.path.parent.iterdir() if path.is_dir()], [folder])
        self.backend.refresh()
        self.drain()
        self.assertEqual([record.path for record in self.backend._records], [self.path])
        self.assertEqual(self.warnings, [])

    def test_reverse_map_axes_and_colors_roundtrip(self):
        from app.analysis_csv_export import csv_bytes
        from app.png_export import export_analysis

        canvas = self.item("historyMainPlot").findChild(QtCore.QObject, "nativePlot")

        def cell_colors():
            QtTest.QTest.qWait(90)
            image = self.window.grabWindow()
            scale = image.width() / self.window.width()
            rect = canvas.panels()[0][1]
            colors = []
            # Keep color samples inside the cells and away from the cut guide.
            for y in (.2, .8):
                for x in (.2, .8):
                    point = canvas.mapToScene(QtCore.QPointF(rect.x() + x * rect.width(),
                                                             rect.y() + y * rect.height()))
                    colors.append(image.pixelColor((point * scale).toPoint()).rgba())
            return colors

        original_csv = csv_bytes(self.backend.export_snapshot(), "heatmap")
        tl, tr, bl, br = cell_colors()
        self.assertEqual(len({tl, tr, bl, br}), 4)
        self.click("historyRange_x_reverse")
        self.assertEqual(cell_colors(), [tr, tl, br, bl])
        self.click("historyRange_y_reverse")
        self.assertEqual(cell_colors(), [br, bl, tr, tl])
        cuts = QtTest.QSignalSpy(self.backend.plotModel.cutRequested)
        rect = canvas.panels()[0][1]
        point = canvas.mapToScene(rect.topLeft() + QtCore.QPointF(rect.width() / 4, rect.height() / 4))
        QtTest.QTest.mouseClick(self.window, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, point.toPoint())
        self.drain()
        self.assertEqual(cuts.count(), 1)
        self.assertEqual(cuts.at(0), [1.0, 1.0])
        self.click("historyRange_color_reverse")
        final_colors = cell_colors()
        self.assertEqual((final_colors[1], final_colors[2]), (tr, bl))
        # The form edits numeric minima/maxima independently of display direction.
        self.backend.setRange("x", False, "-0.5", "1.5")
        self.assertEqual(self.backend.rangeState["x"]["bounds"], [-0.5, 1.5])
        self.assertTrue(self.backend.rangeState["y"]["auto"])
        snapshot = self.backend.export_snapshot()
        self.assertEqual(snapshot["view"]["map_xlim"], [1.5, -0.5])
        self.assertGreater(*snapshot["view"]["map_ylim"])
        exported = export_analysis(snapshot, self.folder / "flipped.png", heatmap_only=True)
        self.assertEqual(Path(exported["csv_outputs"][0]).read_bytes(), original_csv)
        for axis in ("x", "y", "color"):
            self.click(f"historyRange_{axis}_reverse")
        self.backend.restoreView(exported["view_path"])
        self.drain()
        self.assertEqual(cell_colors(), final_colors)
        for axis in ("x", "y", "color"):
            self.assertTrue(self.item(f"historyRange_{axis}_reverse").property("checked"))
        self.assertFalse(self.backend.rangeState["x"]["auto"])
        self.assertTrue(self.backend.rangeState["y"]["auto"])
        self.assertEqual(self.warnings, [])

    def test_heatmap_range_headings_follow_measured_coordinates_and_units(self):
        self.path.write_text("Vtg,Vbg,Vds,Ids_DC\nV,V,mV,A\n"
                             "0,1,10,2\n1,1,20,4\n0,2,20,3\n1,2,30,8\n")
        self.path.with_name("map_metadata.json").write_text(json.dumps(
            {"measurement": "map_2d", "params": {"axis_fast": "Vtg", "axis_slow": "Vbg"}}))
        self.backend.refresh()
        self.drain()
        QtQml.QQmlProperty(self.window, "height").write(700)
        x_heading = self.item("historyRange_x_heading")
        y_heading = self.item("historyRange_y_heading")

        def headings(x, y):
            self.assertTrue(self.backend.hasMap)
            for heading, expected in ((x_heading, x), (y_heading, y)):
                self.assertTrue(heading.isVisible())
                self.assertEqual(heading.property("text"), expected)
                self.assertGreaterEqual(heading.width() + 1, heading.property("implicitWidth"))

        headings("X · Vtg (V)", "Y · Vbg (V)")
        self.backend.setOption("x", "Vds")
        self.drain()
        headings("X · Vds (mV)", "Y · Vbg (V)")
        self.backend.setOption("map_y", "Vtg")
        self.drain()
        headings("X · Vds (mV)", "Y · Vtg (V)")
        self.backend.setOption("x", "Vbg")
        self.drain()
        headings("X · Vbg (V)", "Y · Vtg (V)")
        self.assertEqual(self.warnings, [])

    def test_inline_palette_selects_the_named_colors_after_reversing(self):
        palette = self.item("historyMapPalette")
        self.assertTrue(palette.isVisible())
        self.assertEqual(palette.property("currentText"), "RdBu_r")
        self.click("historyRange_color_reverse")
        self.assertEqual(palette.property("currentText"), "RdBu")
        for name in ("RdBu_r", "viridis", "RdBu"):
            index = self.backend.plotModel.colorMapOptions.index(name)
            palette.setProperty("currentIndex", index)
            palette.activated.emit(index)
            self.drain()
            self.assertEqual(self.backend.plotModel.colorMap, name)
            self.assertEqual(self.backend.export_snapshot()["view"]["cmap"], name)
            self.assertFalse(self.item("historyRange_color_reverse").property("checked"))
        self.assertEqual(self.warnings, [])

    def test_measured_cut_optional_second_y_and_independent_ranges(self):
        self.click("historyCutTab")
        second = self.item("historyCutSecondYSignal")
        self.assertFalse(second.property("enabled"))
        self.assertEqual(second.property("currentText"), "None")
        self.path.write_text("Vtg,Vbg,Ids_DC,Ids_X,Ids_Y\nV,V,A,A,A\n"
                             "0,1,2,20,200\n1,1,4,40,400\n0,2,3,30,300\n1,2,8,80,800\n")
        self.backend.refresh()
        self.drain()
        self.backend.setOption("fixed_value", "2")
        self.drain()
        self.backend.setRange("x", False, "-0.25", "1.25")
        self.backend.setRange("y", False, "0.75", "2.25")
        self.backend.setRange("color", False, "0", "10")
        original_map = {axis: self.backend.rangeState[axis] for axis in ("x", "y", "color")}
        original_cut = (self.backend.state["fixed_axis"], self.backend.state["fixed_value"])
        QtQml.QQmlProperty(self.window, "height").write(700)
        self.assertFalse(self.item("historyMapRanges").isVisible())
        cut = self.item("historyCutPlot")
        self.assertTrue(cut.isVisible())
        self.assertGreater(cut.height(), 180)
        self.assertTrue(second.property("enabled"))
        self.assertEqual(second.property("currentText"), "None")
        self.assertIsNone(self.window.findChild(QtCore.QObject, "historyRange_cut_y2_lower"))
        match_spans = self.item("historyCutMatchYSpans")
        self.assertFalse(match_spans.isVisible())

        def select_signal(signal):
            choices = list(second.property("model"))
            self.click("historyCutSecondYSignal")
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Home)
            for _ in range(choices.index(signal)):
                QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Down)
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Return)
            self.drain()
            self.assertEqual(second.property("currentText"), signal)

        def edit_bound(item, value):
            item.forceActiveFocus()
            self.type_text(value)
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Return)
            self.drain()

        select_signal("Ids_X")
        right = self.item("historyRange_cut_y2_lower")
        self.assertTrue(right.isVisible())
        self.assertTrue(match_spans.isVisible())
        self.assertTrue(match_spans.property("enabled"))
        self.assertGreater(cut.height(), 180)
        match_pos = match_spans.mapToScene(QtCore.QPointF())
        self.assertLessEqual(match_pos.x() + match_spans.width(), self.window.width())
        model = self.backend.cutPlotModel
        self.assertEqual(model.overlayChannels, ["Ids_DC", "Ids_X"])
        self.assertEqual(model.overlayAxis, "dual")
        left = self.item("historyRange_cut_y_lower")
        right_before = self.backend.rangeState["cut_y2"]["bounds"]
        edit_bound(left, "-1")
        self.assertEqual(self.backend.rangeState["cut_y"]["bounds"][0], -1)
        self.assertEqual(self.backend.rangeState["cut_y2"]["bounds"], right_before)
        self.assertFalse(self.item("historyRange_cut_y_auto").property("checked"))
        edit_bound(right, "9999")
        self.assertTrue(self.backend.rangeState["cut_y2"]["error"])
        self.assertFalse(match_spans.property("enabled"))
        self.assertEqual(self.backend.rangeState["cut_y2"]["bounds"], right_before)
        self.assertTrue(self.item("historyRange_cut_y2_auto").property("checked"))
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Escape)
        self.assertFalse(self.backend.rangeState["cut_y2"]["error"])
        self.assertTrue(match_spans.property("enabled"))
        left_before = self.backend.rangeState["cut_y"]["bounds"]
        self.click("historyCutMatchYSpans")
        self.assertEqual(self.backend.rangeState["cut_y"]["bounds"], left_before)
        matched_right = self.backend.rangeState["cut_y2"]["bounds"]
        self.assertNotEqual(matched_right, left_before)
        self.assertAlmostEqual(matched_right[1] - matched_right[0], left_before[1] - left_before[0])
        self.assertAlmostEqual(sum(matched_right) / 2, sum(right_before) / 2)
        self.assertFalse(self.item("historyRange_cut_y2_auto").property("checked"))
        edit_bound(right, "10")
        self.assertEqual(self.backend.rangeState["cut_y2"]["bounds"][0], 10)
        self.assertEqual(self.backend.rangeState["cut_y"]["bounds"][0], -1)
        select_signal("Ids_Y")
        self.assertEqual(model.overlayChannels, ["Ids_DC", "Ids_Y"])
        self.assertEqual(self.backend.rangeState["cut_y"]["bounds"][0], -1)
        select_signal("None")
        self.assertIsNone(self.window.findChild(QtCore.QObject, "historyRange_cut_y2_lower"))
        self.assertFalse(match_spans.isVisible())
        self.assertEqual(model.layout, "single")
        self.assertEqual(self.backend.state["signal"], "Ids_DC")
        self.assertEqual((self.backend.state["fixed_axis"], self.backend.state["fixed_value"]), original_cut)
        self.assertEqual({axis: self.backend.rangeState[axis] for axis in ("x", "y", "color")}, original_map)
        self.click("historyHeatmapTab")
        self.assertTrue(self.item("historyMapRanges").isVisible())
        self.assertFalse(self.item("historyCutControls").isVisible())
        self.assertEqual(self.warnings, [])

    def test_measured_cut_right_y_step_buttons(self):
        self.path.write_text("Vtg,Vbg,Ids_DC,Ids_X,Ids_Y\nV,V,A,A,A\n"
                             "0,1,2,28,200\n1,1,4,22,400\n0,2,3,35,300\n1,2,8,40,800\n")
        self.backend.refresh()
        self.drain()
        self.backend.setOption("cut_signal_y2", "Ids_X")
        self.drain()
        QtQml.QQmlProperty(self.window, "height").write(700)
        self.click("historyCutTab")
        step = self.item("historyCutRightYStep")
        down = self.item("historyCutRightYDown")
        up = self.item("historyCutRightYUp")
        self.assertEqual(step.property("placeholderText"), "10%")
        self.assertGreater(self.item("historyCutPlot").height(), 180)
        for item in (step, down, up):
            self.assertTrue(item.isVisible())
            self.assertLessEqual(item.mapToScene(QtCore.QPointF()).x() + item.width(), self.window.width())

        left_before = self.backend.rangeState["cut_y"]
        right_before = self.backend.rangeState["cut_y2"]["bounds"]
        self.click("historyCutRightYUp")
        step_size = (right_before[1] - right_before[0]) / 10
        shifted = self.backend.rangeState["cut_y2"]["bounds"]
        for actual, original in zip(shifted, right_before):
            self.assertAlmostEqual(actual, original + step_size)
        self.assertEqual(self.backend.rangeState["cut_y"], left_before)
        self.assertFalse(self.item("historyRange_cut_y2_auto").property("checked"))

        self.click("historyCutRightYStep")
        self.type_text(" ")
        self.click("historyCutRightYDown")
        shifted = self.backend.rangeState["cut_y2"]["bounds"]
        for actual, original in zip(shifted, right_before):
            self.assertAlmostEqual(actual, original)
        self.click("historyCutRightYStep")
        self.type_text("0")
        self.assertTrue(step.property("invalid"))
        self.assertFalse(down.property("enabled"))
        self.assertFalse(up.property("enabled"))
        self.click("historyCutRightYDown")
        self.assertEqual(self.backend.rangeState["cut_y2"]["bounds"], shifted)
        self.click("historyCutRightYStep")
        self.type_text("2e0")
        self.assertFalse(step.property("invalid"))
        left = self.item("historyRange_cut_y_lower")
        left.forceActiveFocus()
        self.type_text("99")
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Return)
        self.assertTrue(self.backend.rangeState["cut_y"]["error"])
        self.assertTrue(down.property("enabled"))
        self.assertTrue(up.property("enabled"))
        for _ in range(2):
            self.click("historyCutRightYDown")
        self.assertEqual(float(step.property("text")), 2)
        for actual, original in zip(self.backend.rangeState["cut_y2"]["bounds"], shifted):
            self.assertAlmostEqual(actual, original - 4)
        self.assertEqual(self.backend.rangeState["cut_y"]["bounds"], left_before["bounds"])
        left.forceActiveFocus()
        QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Escape)

        self.backend.setOption("normalization", "max_abs")
        self.drain()
        self.assertEqual(step.property("text"), "")
        self.click("historyCutRightYStep")
        self.type_text("1")
        self.backend.setOption("cut_signal_y2", "Ids_Y")
        self.drain()
        self.assertEqual(step.property("text"), "")
        self.assertEqual(self.warnings, [])

    def test_measured_cut_left_y_can_follow_or_stay_pinned_as_map_signal_changes(self):
        self.path.write_text("Vtg,Vbg,Ids_DC,Ids_X,Ids_Y\nV,V,A,A,A\n"
                             "0,1,2,28,200\n1,1,4,22,400\n0,2,3,35,300\n1,2,8,40,800\n")
        self.backend.refresh()
        self.drain()
        QtQml.QQmlProperty(self.window, "height").write(700)
        self.click("historyCutTab")
        left = self.item("historyCutLeftYSignal")
        self.assertEqual(left.property("currentText"), "Follow map")
        self.assertEqual(self.backend.rangeState["cut_y"]["signal"], self.backend.state["signal"])
        self.assertGreater(self.item("historyCutPlot").height(), 180)

        def choose(name, signal):
            item = self.item(name)
            choices = list(item.property("model"))
            self.click(name)
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Home)
            for _ in range(choices.index(signal)):
                QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Down)
            QtTest.QTest.keyClick(self.window, QtCore.Qt.Key_Return)
            self.drain()
            self.assertEqual(item.property("currentText"), signal)

        choose("historyCutLeftYSignal", "Ids_X")
        self.assertEqual(self.backend.state["signal"], "Ids_DC")
        self.assertEqual(self.backend.rangeState["cut_y"]["signal"], "Ids_X")
        choose("historyCutSecondYSignal", "Ids_Y")
        step = self.click("historyCutRightYStep")
        self.type_text("2")

        choose("historySignal", "Ids_Y")
        self.assertEqual(self.backend.state["signal"], "Ids_Y")
        self.assertEqual(self.backend.cutPlotModel.overlayChannels, ["Ids_X", "Ids_Y"])
        self.assertEqual(left.property("currentText"), "Ids_X")
        self.assertEqual(step.property("text"), "2")

        choose("historyCutSecondYSignal", "Ids_DC")
        self.assertEqual(self.backend.cutPlotModel.overlayChannels, ["Ids_X", "Ids_DC"])
        self.assertEqual(step.property("text"), "")
        choose("historyCutLeftYSignal", "Follow map")
        self.assertEqual(self.backend.state["cut_signal_y1"], "")
        self.assertEqual(self.backend.state["signal"], "Ids_Y")
        self.assertEqual(self.backend.cutPlotModel.overlayChannels, ["Ids_Y", "Ids_DC"])
        self.assertGreater(self.item("historyCutPlot").height(), 180)
        self.assertEqual(self.warnings, [])

    def test_partitions_fit_minimum_and_desktop_sizes_in_both_themes(self):
        for dark in (False, True):
            self.backend.setDark(dark)
            for width, height in ((1900, 1000), (1520, 800), (1100, 700)):
                with self.subTest(dark=dark, width=width):
                    QtQml.QQmlProperty(self.window, "width").write(width)
                    QtQml.QQmlProperty(self.window, "height").write(height)
                    self.drain()
                    settings = self.item("historySettings")
                    for group in settings.childItems():
                        if group.isVisible():
                            self.assertGreaterEqual(group.x(), 0)
                            self.assertLessEqual(group.x() + group.width(), settings.width() + 1)
                    setup = self.item("historyMapSetup")
                    ranges = self.item("historyMapRanges")
                    setup_pos = setup.mapToScene(QtCore.QPointF())
                    range_pos = ranges.mapToScene(QtCore.QPointF())
                    if width == 1900:
                        self.assertAlmostEqual(range_pos.y(), setup_pos.y(), delta=2)
                        self.assertGreaterEqual(range_pos.x(), setup_pos.x() + setup.width())
                        signal = self.item("historySignal")
                        restore = self.item("historyRestoreView")
                        signal_pos = signal.mapToScene(QtCore.QPointF())
                        restore_pos = restore.mapToScene(QtCore.QPointF())
                        self.assertAlmostEqual(signal_pos.y(), restore_pos.y(), delta=2)
                        self.assertLessEqual(signal_pos.x() + signal.width(), restore_pos.x())
                    elif width == 1100:
                        self.assertGreaterEqual(range_pos.y(), setup_pos.y() + setup.height())
                        self.assertAlmostEqual(range_pos.x(), setup_pos.x(), delta=2)
                    for axis in ("x", "y", "color"):
                        for index, bound in enumerate(("lower", "upper")):
                            field = self.item(f"historyRange_{axis}_{bound}")
                            self.assertTrue(field.isVisible())
                            self.assertAlmostEqual(float(field.property("text")),
                                                   self.backend.rangeState[axis]["bounds"][index])
                            position = field.mapToScene(QtCore.QPointF())
                            self.assertGreaterEqual(position.x(), 0)
                            self.assertLessEqual(position.x() + field.width(), width + 1)
                            self.assertGreaterEqual(position.y(), 0)
                            self.assertLessEqual(position.y() + field.height(), height + 1)
                    main = self.item("historyMainPlot")
                    self.assertGreater(main.property("height"), 180)
                    origin = main.mapToScene(QtCore.QPointF())
                    self.assertGreaterEqual(origin.x(), 0)
                    self.assertLessEqual(origin.x() + main.property("width"), width)
                    tabs = self.item("historyPlotTabs")
                    self.assertEqual(tabs.property("visible"), width < 1900)
                    self.assertIn(self.backend.state["signal"], self.item("historyHeatmapTab").property("text"))
                    cut_text = self.item("historyCutTab").property("text")
                    self.assertIn(self.backend.state["fixed_axis"], cut_text)
                    self.assertEqual(float(cut_text.rsplit("=", 1)[1]), self.backend.state["fixed_value"])
                    if not tabs.property("visible"):
                        for caption_name, plot_name in (("historyHeatmapTitle", "historyMainPlot"),
                                                        ("historyCutTitle", "historyCutPlot")):
                            caption, plot = self.item(caption_name), self.item(plot_name)
                            self.assertAlmostEqual(caption.mapToScene(QtCore.QPointF()).x(),
                                                   plot.mapToScene(QtCore.QPointF()).x(), delta=1)
                            self.assertAlmostEqual(caption.property("width"), plot.property("width"), delta=1)
        self.assertEqual(self.warnings, [])

    def test_file_splitter_drag_persists_the_new_partition_width(self):
        QtQml.QQmlProperty(self.window, "width").write(1520)
        self.drain()
        pane = self.item("historyFilePane")
        previous = pane.property("width")
        right = pane.mapToScene(QtCore.QPointF(previous, pane.property("height") / 2)).toPoint()
        start = right + QtCore.QPoint(5, 0)
        end = start + QtCore.QPoint(60, 0)
        QtTest.QTest.mousePress(self.window, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, start)
        QtTest.QTest.mouseMove(self.window, end, 30)
        QtTest.QTest.mouseRelease(self.window, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, end)
        QtTest.QTest.qWait(30)
        self.assertGreater(pane.property("width"), previous + 30)
        self.assertAlmostEqual(self.backend.layout["fileWidth"], pane.property("width"), delta=1)
        self.assertTrue(self.backend.exportReady)
        self.assertEqual(self.warnings, [])
