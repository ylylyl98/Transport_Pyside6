import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from app.analysis_plot_link import view_for_png
from app.png_export import export_analysis
import test_analysis_csv_export as fixtures


class AnalysisPictureTests(unittest.TestCase):
    setUp = fixtures.AnalysisCsvExportTests.setUp
    snapshot = fixtures.AnalysisCsvExportTests.snapshot

    def test_saved_png_reopens_its_original_view_after_another_cut_export(self):
        data = self.snapshot()
        first = export_analysis(data)
        data["view"]["fixed_value"] = -.9
        second = export_analysis(data)
        self.assertNotEqual(first["view_path"], second["view_path"])
        self.assertEqual(first["outputs"][0], second["outputs"][0])
        for file, expected in ((first["outputs"][0], first), (second["outputs"][1], second)):
            embedded = Path(file).read_bytes()
            self.assertEqual(view_for_png(embedded, None), Path(expected["view_path"]))
        custom = export_analysis(data, self.root / "chosen.png")
        for path in custom["outputs"]:
            self.assertEqual(view_for_png(Path(path).read_bytes(), None), Path(custom["view_path"]))

    def test_unrelated_images_and_unverified_metadata_do_not_restore(self):
        path = self.root / "missing_view.json"
        png = BytesIO()
        Image.new("RGB", (2, 2)).save(png, "PNG")
        self.assertIsNone(view_for_png(png.getvalue(), self.root))
        info = PngInfo()
        info.add_text("TransportAnalysisView", str(path))
        png = BytesIO()
        Image.new("RGB", (2, 2)).save(png, "PNG", pnginfo=info)
        path.write_text(json.dumps({"schema": "transport_plot_view_v1", "images": [{"sha256": "0" * 64}]}))
        with self.assertRaisesRegex(ValueError, "not found"):
            view_for_png(png.getvalue(), self.root)
        saved = {"schema": "transport_plot_view_v1", "images": [{"sha256": hashlib.sha256(png.getvalue()).hexdigest()}]}
        with tempfile.TemporaryDirectory() as moved:
            moved_view = Path(moved) / "moved_view.json"
            moved_view.write_text(json.dumps(saved))
            self.assertEqual(view_for_png(png.getvalue(), moved), moved_view)
