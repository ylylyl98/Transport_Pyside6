import csv
import io
import tempfile
import unittest
from pathlib import Path

import numpy as np

from app.curve_cache import SnapshotCache
from app.curve_history import HistoryRecord, comparison_traces, load_curve


CSV = ('B_measured_T,B_Keithley_T,Ids_DC,Ids_Keithley,Direction,Field_reversal_warning,Field_quality,Field_quality_warning\n'
       '0,0.01,1,10,forward,False,accepted,\n'
       '1,1.01,2,20,forward,True,readback_reversal,\n'
       '2,2.01,3,30,forward,False,accepted_offset,"coverage_gap,endpoint_offset"\n')


class AnalysisFieldQualityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'bfield_transport_data.csv'
        self.path.write_text(CSV, encoding='utf-8')

    def record(self):
        stat = self.path.stat()
        return HistoryRecord(self.path, 'bfield_transport', '2026-11-23T10:00:00', 'finished', '',
                             ('B_measured_T', 'B_Keithley_T', 'Ids_DC', 'Ids_Keithley'), {}, {},
                             (stat.st_mtime_ns, stat.st_size))

    def snapshot(self, signal):
        traces, warnings = comparison_traces([self.record()], 'B_measured_T', signal)
        self.assertEqual(warnings, [])
        return {'mode': 'curve', 'kind': 'bfield_transport', 'signal': signal,
                'x_name': 'B_measured_T', 'x_unit': 'T', 'y_unit': 'A',
                'records': [{'path': str(self.path), 'created_at': '2026-11-23T10:00:00', 'status': 'finished',
                             'fingerprint': [1, 2], 'metadata': {}}],
                'traces': [{'path': str(t.path), 'x': t.x, 'y': t.y, 'direction': t.direction,
                            'condition': t.condition, 'reversal_warning': t.reversal_warning,
                            'quality_warning': list(t.quality_warning), 'x_name': t.x_name} for t in traces],
                'view': {'direction': 'All', 'pass': 'All rows', 'normalization': 'raw', 'legend': True},
                'warnings': []}

    def rows(self, snapshot):
        from app.analysis_csv_export import csv_bytes
        return list(csv.reader(io.StringIO(csv_bytes(snapshot, 'curve').decode('utf-8-sig'))))

    def test_saved_quality_text_and_field_source_survive_cache(self):
        for cache in (None, SnapshotCache()):
            curve = load_curve(self.path, 'B_measured_T', 'Ids_Keithley', cache)
            self.assertEqual(curve.quality_warning, ('', '', 'coverage_gap,endpoint_offset'))
            self.assertEqual(curve.x_name, 'B_Keithley_T')
            np.testing.assert_allclose(curve.x, [.01, 1.01, 2.01])
        self.assertEqual(load_curve(self.path, 'B_measured_T', 'Ids_DC').x_name, 'B_measured_T')
        traces, _ = comparison_traces([self.record()], 'B_measured_T', 'Ids_Keithley')
        self.assertEqual(traces[0].quality_warning, ('', '', 'coverage_gap,endpoint_offset'))
        self.assertEqual(traces[0].x_name, 'B_Keithley_T')

    def test_files_without_quality_column_carry_no_flags(self):
        self.path.write_text('B_measured_T,Ids_DC\n0,1\n1,2\n', encoding='utf-8')
        curve = load_curve(self.path, 'B_measured_T', 'Ids_DC')
        self.assertEqual(curve.quality_warning, ())

    def test_csv_names_real_field_column_and_adds_flag_columns(self):
        rows = self.rows(self.snapshot('Ids_Keithley'))
        self.assertEqual(rows[0], ['B_Keithley_T', 'Ids_Keithley', 'Readback reversal', 'Field quality warning'])
        self.assertEqual(rows[1], ['T', 'A', '', ''])
        self.assertIn('B_Keithley_T', rows[2][1])
        self.assertEqual(rows[3:], [['0.01', '10.0', '0', ''], ['1.01', '20.0', '1', ''],
                                    ['2.01', '30.0', '0', 'coverage_gap,endpoint_offset']])

    def test_csv_layout_is_unchanged_without_flagged_points(self):
        snapshot = self.snapshot('Ids_DC')
        for trace in snapshot['traces']:
            trace['reversal_warning'] = np.zeros(3, dtype=bool)
            trace['quality_warning'] = ['', '', '']
        rows = self.rows(snapshot)
        self.assertEqual(rows[0], ['B_measured_T', 'Ids_DC'])
        self.assertEqual(rows[3:], [['0.0', '1.0'], ['1.0', '2.0'], ['2.0', '3.0']])

    def test_png_marks_quality_points_and_labels_real_field_column(self):
        from app.png_export import build_analysis_figure
        fig = build_analysis_figure(self.snapshot('Ids_Keithley'))
        axis = fig.axes[0]
        self.assertEqual(axis.get_xlabel(), 'B_Keithley_T (T)')
        labels = [text.get_text() for text in axis.get_legend().get_texts()]
        self.assertEqual(labels.count('Readback reversal'), 1)
        self.assertEqual(labels.count('Field quality warning'), 1)
        quality = next(c for c in axis.collections if c.get_label() == 'Field quality warning')
        np.testing.assert_allclose(quality.get_offsets()[:, 0], [2.01])

    def test_quick_plot_keeps_quality_flags_and_legend(self):
        from app.quick.plot import PlotModel
        model = PlotModel()
        model.setTraces([{'x': [1, 2], 'y': [3, 4], 'quality_warning': ['', 'coverage_gap']}])
        trace, _, _ = next(model.traces('Ids_DC'))
        np.testing.assert_array_equal(trace.columns['Field_quality_warning'].values, [0, 1])
        self.assertEqual(model.legendEntries.count('Field quality warning'), 1)
        self.assertNotIn('Readback reversal', model.legendEntries)
        model.setTraces([{'x': [1, 2], 'y': [3, 4]}])
        self.assertNotIn('Field quality warning', model.legendEntries)


if __name__ == '__main__':
    unittest.main()
