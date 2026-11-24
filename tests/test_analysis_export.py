import json
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

import test_analysis_csv_export as fixtures


LONG_MEASUREMENT = (
    'TYMoTe2EID1_1.67K0T_REFImgon_ACDCMoS2E1_DCMoS2E2_AmpMoTe2E1_'
    'Doping-3to3_Vds-3to-1V_E0_rVtg1_17Hz_LIA20mV_Pre10nA_DragDrive_'
    'Rs10MOhm_ACout50mV_VacEst11mV_20261122_184848.csv'
)


class AutomaticExportTests(unittest.TestCase):
    setUp = fixtures.AnalysisCsvExportTests.setUp
    snapshot = fixtures.AnalysisCsvExportTests.snapshot

    def dual_cut_snapshot(self):
        snapshot = self.snapshot()
        secondary = {**snapshot['records'][0], 'path': str(self.root / 'secondary.csv')}
        snapshot['records'].append(secondary)
        snapshot['cut_secondary'] = {
            'signal': 'raw_X', 'x_name': 'Doping', 'x_unit': 'V', 'y_unit': 'V',
            'traces': [{'path': secondary['path'], 'x': np.array([-.5, 0.]), 'y': np.array([1.25, 6.5])}],
        }
        snapshot['view'].update(
            cut_signal_y2='raw_X',
            cut_y_views={
                'I_drag_X': {'ylim': [1e-12, 8e-12], 'manual_y': [True]},
                'raw_X': {'ylim': [0., 10.], 'manual_y': [True]},
            },
        )
        return snapshot

    def test_dual_cut_png_and_csv_keep_independent_ranges_and_full_data(self):
        from PIL import Image
        from app.png_export import build_analysis_figure, export_analysis
        snapshot = self.dual_cut_snapshot()
        snapshot['view']['xlim'] = [-.7, -.1]
        figure = build_analysis_figure(snapshot, cut_only=True)
        left, right = figure.axes
        self.assertTrue(left.get_shared_x_axes().joined(left, right))
        self.assertEqual(left.get_ylim(), (1., 8.))
        self.assertEqual(right.get_ylim(), (0., 10.))
        self.assertEqual(left.get_ylabel(), 'I_drag_X (pA)')
        self.assertEqual(right.get_ylabel(), 'raw_X (V)')
        self.assertEqual(left.get_title(), 'Vds=\u22121.15 V')
        self.assertEqual(right.get_title(), '')
        title = 'I_drag_X + raw_X · Vds=\u22121.15 V'
        figure.clear()

        result = export_analysis(snapshot, self.root / 'chosen.png', cut_only=True)
        rows = fixtures.AnalysisCsvExportTests.read_csv(self, result['csv_outputs'][0])
        self.assertEqual(rows[0], ['Doping', 'I_drag_X', 'Doping', 'raw_X'])
        self.assertEqual(rows[1], ['V', 'A', 'V', 'V'])
        self.assertIn('secondary.csv', rows[2][2])
        self.assertEqual(rows[3:], [['-1.5', '3.7028462316839085e-12', '-0.5', '1.25'],
                                   ['-0.75', 'nan', '0.0', '6.5'], ['0.0', '5e-12', '', '']])
        with Image.open(result['outputs'][0]) as image:
            self.assertEqual(image.size, (432, 292))
            self.assertEqual(image.info['Title'], title)
            self.assertIn('Right Y: raw_X (V)', image.info['Description'])

    def test_independent_single_cut_uses_its_own_signal_prefix_and_amplitude(self):
        from app.png_export import build_analysis_figure

        snapshot = self.snapshot()
        snapshot.update(signal='Ids_DC', cut_signal='I_drag_X')
        snapshot['map']['z'] *= 1e8  # Microamp heatmap and picoamp cut.
        snapshot['view']['cut_y_views'] = {'I_drag_X': {'ylim': [1e-12, 7e-12]}}
        cut = build_analysis_figure(snapshot, cut_only=True)
        self.assertEqual(cut.axes[0].get_ylim(), (1., 7.))
        self.assertEqual(cut.axes[0].get_ylabel(), 'I_drag_X (pA)')
        cut.clear()
        heatmap = build_analysis_figure(snapshot, map_only=True)
        self.assertEqual(heatmap.axes[-1].get_ylabel(), 'Ids_DC (µA)')
        heatmap.clear()

    def test_switching_heatmap_reuses_pinned_running_cut(self):
        from app.png_export import build_analysis_figure, export_analysis

        snapshot = self.dual_cut_snapshot()
        for record in snapshot['records']:
            record['status'] = 'running'
        snapshot['cut_signal'] = snapshot['view']['cut_signal_y1'] = snapshot['signal']
        first = export_analysis(snapshot)
        snapshot['signal'] = snapshot['view']['signal'] = 'I_drive_X'
        second = export_analysis(snapshot)
        self.assertNotEqual(first['view_path'], second['view_path'])
        self.assertNotEqual(first['outputs'][0], second['outputs'][0])
        self.assertEqual(first['outputs'][1], second['outputs'][1])
        self.assertEqual(first['csv_outputs'][1], second['csv_outputs'][1])
        for options in ({'map_only': True}, {'cut_only': True}):
            figure = build_analysis_figure(snapshot, **options)
            self.assertEqual(figure.texts, [])
            figure.clear()
        with Image.open(second['outputs'][1]) as cut:
            self.assertIn('Running', cut.info['Description'])
        snapshot['view']['cut_y_views']['raw_X']['ylim'] = [2., 12.]
        shifted = export_analysis(snapshot)
        self.assertNotEqual(second['outputs'][1], shifted['outputs'][1])
        self.assertEqual(second['csv_outputs'][1], shifted['csv_outputs'][1])

    def test_compact_map_renderer_preserves_previous_images_and_reuses_their_csvs(self):
        from app.png_export import build_analysis_figure, export_analysis

        snapshot = self.snapshot()

        def full_size(snapshot, **kwargs):
            return build_analysis_figure(snapshot, automatic=True, **kwargs)

        with (patch('app.analysis_export._MAP_IMAGE_RENDERER', 1),
              patch('app.png_export.build_analysis_figure', side_effect=full_size)):
            previous = export_analysis(snapshot)
        previous_images = {path: Path(path).read_bytes() for path in previous['outputs']}
        current = export_analysis(snapshot)
        self.assertEqual(current['csv_outputs'], previous['csv_outputs'])
        self.assertTrue(set(current['outputs']).isdisjoint(previous_images))
        for path, content in previous_images.items():
            self.assertEqual(Path(path).read_bytes(), content)
            with Image.open(path) as original:
                self.assertEqual(original.size, (1200, 900))
        saved = json.loads(Path(current['view_path']).read_text(encoding='utf-8'))
        self.assertEqual(saved['image'], {'width': 432, 'height': 292, 'dpi': 96})
        for path in current['outputs']:
            with Image.open(path) as compact:
                self.assertEqual(compact.size, (432, 292))

    def test_exported_view_restores_distinct_heatmap_and_both_cut_signals(self):
        from app.png_export import export_analysis
        from app.plot_snapshot import load_snapshot, save_snapshot
        from tests.test_quick_history import QuickHistoryTests

        history = QuickHistoryTests()
        history.setUp()
        self.addCleanup(history.doCleanups)
        source = history.write(
            'three-signals.csv', 'map_2d',
            'Vtg,Vbg,Ids_DC,raw_X,Ids_Keithley\nV,V,A,V,A\n'
            '0,0,1e-6,1,3e-9\n1,0,2e-6,2,6e-9\n'
            '0,1,3e-6,3,9e-9\n1,1,4e-6,4,12e-9\n',
        )
        backend = history.backend
        backend.refresh()
        history.drain()
        backend.selectType('map_2d')
        backend.setChecked(str(source), True)
        history.drain()
        backend.setOption('signal', 'Ids_DC')
        history.drain()
        backend.setOption('cut_signal_y1', 'raw_X')
        history.drain()
        backend.setOption('cut_signal_y2', 'Ids_Keithley')
        history.drain()
        backend.setRange('cut_y', False, '0', '6')
        backend.setRange('cut_y2', False, '1e-9', '2e-8')
        archive = save_snapshot(backend.export_snapshot(), self.root / 'displayed.npz')
        snapshot = load_snapshot(archive)
        self.assertEqual(snapshot['signal'], 'Ids_DC')
        self.assertEqual(snapshot['cut_signal'], 'raw_X')
        self.assertEqual(snapshot['cut_secondary']['signal'], 'Ids_Keithley')
        exported = export_analysis(snapshot, self.root / 'displayed.png')
        before = Path(exported['csv_outputs'][1]).read_bytes()
        heatmap_rows = fixtures.AnalysisCsvExportTests.read_csv(self, exported['csv_outputs'][0])
        cut_rows = fixtures.AnalysisCsvExportTests.read_csv(self, exported['csv_outputs'][1])
        self.assertEqual(heatmap_rows[1], ['V', 'A', 'A'])
        self.assertIn('Signal="Ids_DC"', heatmap_rows[2][0])
        self.assertEqual(cut_rows[0][1::2], ['raw_X', 'Ids_Keithley'])
        self.assertEqual(cut_rows[1][1::2], ['V', 'A'])
        with Image.open(exported['outputs'][0]) as heatmap, Image.open(exported['outputs'][1]) as cut:
            self.assertEqual(heatmap.info['Title'], 'Ids_DC')
            self.assertIn('Signal: Ids_DC (µA)', heatmap.info['Description'])
            self.assertTrue(cut.info['Title'].startswith('raw_X + Ids_Keithley · '))
            self.assertIn('Signal: raw_X (V)', cut.info['Description'])
            self.assertIn('Right Y: Ids_Keithley (nA)', cut.info['Description'])
        self.assertEqual([Path(path).name for path in exported['outputs']],
                         ['displayed_heatmap.png', 'displayed_cut.png'])

        automatic = export_analysis(snapshot)
        self.assertEqual(Path(automatic['outputs'][0]).name, 'Ids_DC.png')
        self.assertTrue(Path(automatic['outputs'][1]).stem.startswith('raw_X_'))
        self.assertEqual(Path(automatic['view_path']).name, 'Ids_DC_view.json')
        sidecar = json.loads(Path(automatic['view_path']).read_text(encoding='utf-8'))
        self.assertEqual(sidecar['view']['signal'], 'Ids_DC')
        self.assertEqual(sidecar['view']['cut_signal_y1'], 'raw_X')
        self.assertEqual(sidecar['view']['cut_signal_y2'], 'Ids_Keithley')
        backend.setOption('cut_signal_y1', '')
        history.drain()
        followed = export_analysis(backend.export_snapshot())
        self.assertEqual(followed['outputs'][0], automatic['outputs'][0])
        self.assertEqual(followed['csv_outputs'][0], automatic['csv_outputs'][0])
        self.assertNotEqual(followed['outputs'][1], automatic['outputs'][1])
        self.assertNotEqual(followed['csv_outputs'][1], automatic['csv_outputs'][1])

        backend.setOption('cut_signal_y2', '')
        history.drain()
        backend.setRange('cut_y', True, '', '')
        backend.restoreView(exported['view_path'])
        history.drain()
        view = backend.export_snapshot()
        self.assertEqual(view['signal'], 'Ids_DC')
        self.assertEqual(view['cut_signal'], 'raw_X')
        self.assertEqual(view['cut_secondary']['signal'], 'Ids_Keithley')
        self.assertEqual(backend.rangeState['cut_y']['bounds'], [0., 6.])
        self.assertEqual(backend.rangeState['cut_y2']['bounds'], [1e-9, 2e-8])
        self.assertFalse(backend.rangeState['cut_y']['auto'])
        self.assertFalse(backend.rangeState['cut_y2']['auto'])
        repeated = export_analysis(view, self.root / 'restored.png')
        self.assertEqual(before, Path(repeated['csv_outputs'][1]).read_bytes())

    def test_secondary_range_and_signal_changes_reuse_the_heatmap_only(self):
        from PIL import Image
        from app.png_export import export_analysis
        snapshot = self.dual_cut_snapshot()
        first = export_analysis(snapshot)
        snapshot['view']['cut_y_views']['raw_X']['ylim'] = [-5., 20.]
        ranged = export_analysis(snapshot)
        self.assertEqual(first['outputs'][0], ranged['outputs'][0])
        self.assertEqual(first['csv_outputs'], ranged['csv_outputs'])
        self.assertNotEqual(first['outputs'][1], ranged['outputs'][1])
        snapshot['cut_secondary']['signal'] = snapshot['view']['cut_signal_y2'] = 'raw_Y'
        snapshot['view']['cut_y_views']['raw_Y'] = {'ylim': [0., 10.], 'manual_y': [True]}
        changed = export_analysis(snapshot)
        self.assertEqual(first['outputs'][0], changed['outputs'][0])
        self.assertEqual(first['csv_outputs'][0], changed['csv_outputs'][0])
        self.assertNotEqual(ranged['outputs'][1], changed['outputs'][1])
        self.assertNotEqual(ranged['csv_outputs'][1], changed['csv_outputs'][1])
        with Image.open(changed['outputs'][0]) as image:
            self.assertEqual(image.info['Title'], 'I_drag_X')
            self.assertNotIn('raw_Y', image.info['Description'])
        restored = json.loads(Path(changed['view_path']).read_text(encoding='utf-8'))
        self.assertEqual(restored['view']['cut_signal_y2'], 'raw_Y')
        self.assertEqual(restored['view']['cut_y_views']['raw_Y']['ylim'], [0., 10.])

    def test_single_available_cut_series_still_exports_the_cut(self):
        from app.png_export import build_analysis_figure, export_analysis
        for missing_right in (False, True):
            with self.subTest(missing_right=missing_right):
                snapshot = self.dual_cut_snapshot()
                series = snapshot['cut_secondary'] if missing_right else snapshot
                series['traces'] = []
                figure = build_analysis_figure(snapshot, cut_only=True)
                left, right = figure.axes
                self.assertEqual(bool(left.lines), missing_right)
                self.assertEqual(bool(right.lines), not missing_right)
                self.assertEqual(right.get_ylabel(), 'raw_X (V)')
                figure.clear()
                result = export_analysis(snapshot, self.root / 'available.png')
                self.assertEqual(len(result['outputs']), 2)
                rows = fixtures.AnalysisCsvExportTests.read_csv(self, result['csv_outputs'][1])
                self.assertEqual(rows[0], ['Doping', 'I_drag_X' if missing_right else 'raw_X'])

    def test_short_names_preserve_conditions_and_exact_source_in_csv(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        source = self.root / 'D1_Doping-1.5to1.5V_DragDrive_Rs100kOhm_ACout50mV_VacEst11mV_LIA20mV_Pre10nA_20261002_175020.csv'
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(source)
        result = export_analysis(snapshot, heatmap_only=True)
        folder = source.with_suffix('')
        self.assertEqual(Path(result['view_path']), folder / 'I_drag_X_view.json')
        self.assertEqual(Path(result['outputs'][0]), folder / 'I_drag_X.png')
        rows = fixtures.AnalysisCsvExportTests.read_csv(self, result['csv_outputs'][0])
        self.assertIn(source.name, rows[2][0])
        self.assertIn(str(source).replace('\\', '\\\\'), rows[2][0])
        snapshot['view'].update(fixed_axis='Doping', fixed_value=-.75)
        cut = export_analysis(snapshot, cut_only=True)
        self.assertEqual(Path(cut['outputs'][0]), folder / 'I_drag_X_D-0.75V.png')

    def test_automatic_names_share_source_folder_and_preserve_run_identity(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        result = export_analysis(snapshot)
        folder = Path(snapshot['records'][0]['path']).with_suffix('')
        self.assertEqual({Path(p).parent for p in result['outputs'] + result['csv_outputs']}, {folder})
        self.assertEqual({Path(p).name for p in result['csv_outputs']},
                         {'I_drag_X.csv', 'I_drag_X_Vds-1.15V.csv'})
        self.assertEqual(Path(result['outputs'][0]).name, 'I_drag_X.png')
        self.assertEqual(Path(result['view_path']), folder / 'I_drag_X_view.json')
        with Image.open(result['outputs'][0]) as heatmap, Image.open(result['outputs'][1]) as cut:
            self.assertEqual(heatmap.info['Title'], 'I_drag_X')
            self.assertEqual(cut.info['Title'], 'I_drag_X · Vds=−1.15 V')
            self.assertNotIn('Vds=−1.15 V', cut.info['Description'])
        saved = json.loads(Path(result['view_path']).read_text(encoding='utf-8'))
        self.assertEqual(saved['view']['fixed_value'], -1.15)
        self.assertEqual(saved['view']['primary_path'], snapshot['map']['path'])
        self.assertEqual(saved['sources'][0]['path'], snapshot['records'][0]['path'])
        self.assertEqual(saved['automatic_source'], snapshot['records'][0]['path'])

    def long_source_snapshot(self):
        snapshot = self.snapshot()
        stem = 'D1_Doping-1.5to1.5_DragDrive_Rs100kOhm_17Hz_'
        stem += 'a' * (252 - len(str(self.root)) - 1 - len(stem))
        source = self.root / (stem + '.csv')
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(source)
        return snapshot, source

    def test_long_source_uses_readable_shorter_folder_and_short_artifact_names(self):
        from PIL import Image
        from app.png_export import export_analysis
        snapshot, source = self.long_source_snapshot()
        first = export_analysis(snapshot)
        folder = Path(first['view_path']).parent
        self.assertEqual(folder.parent, source.parent)
        self.assertTrue(folder.name.startswith('D1_D-1.5to1.5_DD_Rs100kOhm_17Hz'))
        self.assertEqual([Path(output).name for output in first['outputs']],
                         ['I_drag_X.png', 'I_drag_X_Vds-1.15V.png'])
        for path in first['outputs'] + first['csv_outputs'] + [first['view_path']]:
            self.assertLessEqual(len(path.encode('utf-16-le')) // 2, 259)
        with Image.open(first['outputs'][0]) as image:
            self.assertEqual(json.loads(image.info['SourceFiles']), [str(source)])
            image.verify()
        with patch('app.png_export.build_analysis_figure', side_effect=AssertionError('unexpected redraw')):
            repeat = export_analysis(snapshot)
        self.assertEqual(first['outputs'], repeat['outputs'])
        self.assertEqual(first['csv_outputs'], repeat['csv_outputs'])

    def test_supplied_long_measurement_folder_fits_short_and_deep_parents(self):
        from app.analysis_export import export_folder
        from app.export_paths import validate_export_path
        from app.png_export import export_analysis
        short_source = Path(self.root.anchor) / 'm' / LONG_MEASUREMENT
        self.assertEqual(export_folder(short_source), short_source.with_suffix(''))
        source = self.root / 'photocurrent' / 'TYMoTe2EID1' / '2026-11-22' / 'map_2d' / LONG_MEASUREMENT
        snapshot = self.snapshot()
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(source)
        result = export_analysis(snapshot, heatmap_only=True)
        folder = Path(result['view_path']).parent
        self.assertEqual(folder.parent, source.parent)
        self.assertNotEqual(folder.name, source.stem)
        self.assertTrue(folder.name.startswith('TYMoTe2EID1_'))
        self.assertIn('_D-3to3_', folder.name)
        self.assertTrue(folder.name.endswith('_20261122_184848'))
        self.assertEqual(export_folder(source), folder)
        for path in result['outputs'] + result['csv_outputs'] + [result['view_path']]:
            self.assertEqual(Path(path), validate_export_path(path))
        snapshot.update(signal='Reservoir_temperature_K')
        other_signal = export_analysis(snapshot, cut_only=True)
        self.assertEqual(Path(other_signal['view_path']).parent, folder)

    def test_existing_long_png_is_not_reused_as_an_office_compatible_output(self):
        from app.png_export import export_analysis
        from app.analysis_export import _view_key
        snapshot, _source = self.long_source_snapshot()
        first = export_analysis(snapshot, heatmap_only=True)
        folder = Path(first['view_path']).parent
        legacy_png = folder / ('x' * (260 - len(str(folder)) - 5) + '.png')
        self.assertGreater(len(str(legacy_png).encode('utf-16-le')) // 2, 259)
        Path(first['outputs'][0]).replace(legacy_png)
        view_path = Path(first['view_path'])
        payload = json.loads(view_path.read_text(encoding='utf-8'))
        payload['images'][0]['path'] = str(legacy_png)
        payload['export_key'] = _view_key(payload)
        view_path.write_text(json.dumps(payload), encoding='utf-8')
        original = legacy_png.read_bytes()
        repaired = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(repaired['outputs'], first['outputs'])
        self.assertEqual(first['csv_outputs'], repaired['csv_outputs'])
        self.assertEqual(legacy_png.read_bytes(), original)

    def test_version_suffix_stays_in_same_folder_without_losing_old_view(self):
        from app.png_export import export_analysis
        snapshot, _source = self.long_source_snapshot()
        first = export_analysis(snapshot, heatmap_only=True)
        original = Path(first['outputs'][0]).read_bytes()
        snapshot['view']['cmap'] = 'viridis'
        second = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(Path(second['outputs'][0]), Path(first['outputs'][0]).with_name('I_drag_X_v02.png'))
        self.assertEqual(Path(second['view_path']).parent, Path(first['view_path']).parent)
        self.assertEqual(Path(first['outputs'][0]).read_bytes(), original)
        self.assertEqual(first['csv_outputs'], second['csv_outputs'])
        self.assertLessEqual(len(second['outputs'][0]), 259)

    def test_extended_source_prefix_is_not_exposed_in_output_paths(self):
        from app.png_export import export_analysis
        snapshot, source = self.long_source_snapshot()
        extended = '\\\\?\\' + str(source)
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = extended
        result = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(Path(result['view_path']).parent.parent, source.parent)
        for path in result['outputs'] + result['csv_outputs'] + [result['view_path']]:
            self.assertFalse(path.startswith('\\\\?\\'))

    def test_save_as_checks_json_path_before_creating_any_export_files(self):
        from app.png_export import export_analysis
        filename = 'a' * (254 - len(str(self.root)) - 1 - 4) + '.png'
        with self.assertRaisesRegex(ValueError, '259'):
            export_analysis(self.snapshot(), self.root / filename, heatmap_only=True)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_versioned_export_cannot_exceed_total_path_budget(self):
        from app.png_export import export_analysis
        from app.analysis_export import _reserve
        filename = 'a' * (259 - len(str(self.root)) - 1 - 4) + '.png'
        existing = self.root / filename
        existing.write_bytes(b'original user image')
        reserved = []
        with self.assertRaisesRegex(ValueError, '259'):
            _reserve(existing, reserved)
        self.assertEqual(reserved, [])
        self.assertEqual(existing.read_bytes(), b'original user image')

    def test_repeat_reuses_files_and_does_not_redraw(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        first = export_analysis(snapshot)
        paths = first['outputs'] + first['csv_outputs'] + [first['view_path']]
        before = {p: Path(p).stat().st_mtime_ns for p in paths}
        with patch('app.png_export.build_analysis_figure', side_effect=AssertionError('unexpected redraw')):
            second = export_analysis(snapshot)
        self.assertEqual(first['outputs'], second['outputs'])
        self.assertEqual(first['csv_outputs'], second['csv_outputs'])
        self.assertEqual(first['view_path'], second['view_path'])
        self.assertEqual(before, {p: Path(p).stat().st_mtime_ns for p in paths})

    def test_auto_visible_color_changes_png_but_keeps_full_csv_once(self):
        from app.png_export import build_analysis_figure, export_analysis
        snapshot = self.snapshot()
        snapshot['view']['clim_auto'] = True
        first = export_analysis(snapshot, heatmap_only=True)
        original_csv = Path(first['csv_outputs'][0]).read_bytes()
        snapshot['view']['map_xlim'] = [-1.6, -1.4]
        figure = build_analysis_figure(snapshot, map_only=True)
        np.testing.assert_allclose(figure.axes[0].collections[0].get_clim(), [3.7028462316839085, 6])
        figure.clear()
        zoom = export_analysis(snapshot, heatmap_only=True)
        self.assertNotEqual(first['outputs'], zoom['outputs'])
        self.assertEqual(first['csv_outputs'], zoom['csv_outputs'])
        self.assertEqual(Path(zoom['csv_outputs'][0]).read_bytes(), original_csv)
        snapshot['view'].update(clim_auto=False, clim=[0, 10e-12], map_ylim=[-1.16, -1.14])
        fixed = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(first['csv_outputs'], fixed['csv_outputs'])
        rows = fixtures.AnalysisCsvExportTests.read_csv(self, fixed['csv_outputs'][0])
        self.assertEqual((len(rows), len(rows[0])), (5, 4))
        self.assertEqual(len(list(Path(fixed['view_path']).parent.glob('*.csv'))), 1)

    def test_existing_exact_source_folder_is_preserved(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        legacy = Path(snapshot['records'][0]['path']).with_suffix('')
        legacy.mkdir()
        (legacy / 'notes.txt').write_text('existing export notes')
        first = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(Path(first['view_path']).parent, legacy)
        self.assertEqual((legacy / 'notes.txt').read_text(), 'existing export notes')

    def test_owned_legacy_compact_folder_remains_the_source_folder(self):
        from app.analysis_export import compact_stem, export_folder
        source = self.root / 'sample_Doping-1to1_DragDrive_20261002_175020.csv'
        legacy = source.with_name(compact_stem(source.stem))
        legacy.mkdir()
        (legacy / 'I_drag_X_view.json').write_text(json.dumps({
            'schema': 'transport_plot_view_v1', 'view': {},
            'sources': [{'path': str(source)}],
        }), encoding='utf-8')
        self.assertEqual(export_folder(source), legacy)

    def test_empty_compact_measurement_folder_is_used_and_reused(self):
        from app.analysis_export import export_folder
        from app.png_export import export_analysis

        source = self.root / 'photocurrent' / 'TYMoTe2EID1' / '2026-11-22' / 'map_2d' / LONG_MEASUREMENT
        folder = export_folder(source)
        self.assertTrue(folder.name.startswith('TYMoTe2EID1_'))
        self.assertNotEqual(folder.name, source.stem)
        folder.mkdir(parents=True)
        snapshot = self.snapshot()
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(source)

        exported = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(Path(exported['view_path']).parent, folder)
        self.assertEqual(Path(exported['outputs'][0]), folder / 'I_drag_X.png')
        self.assertEqual(Path(exported['csv_outputs'][0]), folder / 'I_drag_X.csv')
        with patch('app.png_export.build_analysis_figure', side_effect=AssertionError('unexpected redraw')):
            repeated = export_analysis(snapshot, heatmap_only=True)
        for key in ('view_path', 'outputs', 'csv_outputs'):
            self.assertEqual(repeated[key], exported[key])
        self.assertEqual(list(source.parent.iterdir()), [folder])

    def test_owned_hash_folder_stays_intact_when_readable_folder_is_available(self):
        import hashlib
        import os

        from app.png_export import export_analysis

        source = self.root / 'sample_Doping-1to1_DragDrive_20261002_175020.csv'
        source_id = hashlib.sha256(os.path.normcase(source.name).encode('utf-8')).hexdigest()[:10]
        legacy = source.parent / f'src-{source_id}'
        legacy.mkdir()
        view = legacy / 'I_drag_X_view.json'
        view.write_text(json.dumps({
            'schema': 'transport_plot_view_v1', 'view': {},
            'sources': [{'path': str(source)}],
        }), encoding='utf-8')
        original = view.read_bytes()
        snapshot = self.snapshot()
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(source)

        result = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(Path(result['view_path']).parent, source.with_suffix(''))
        self.assertEqual(list(legacy.iterdir()), [view])
        self.assertEqual(view.read_bytes(), original)

    def test_long_unbroken_folder_names_resolve_conflicting_ownership_readably(self):
        from app.analysis_export import export_folder
        from app.png_export import export_analysis

        stem = 'SampleMeasurement' + 'a' * 170
        parent = self.root / 'measurement-exports'
        sources = [parent / f'{stem}{suffix}.csv' for suffix in ('first', 'second')]
        results = []
        for source in sources:
            snapshot = self.snapshot()
            snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(source)
            result = export_analysis(snapshot, heatmap_only=True)
            folder = Path(result['view_path']).parent
            self.assertTrue(folder.name.startswith('SampleMeasurement'))
            self.assertEqual(folder.parent, parent)
            self.assertEqual(export_folder(source), folder)
            results.append(result)
        first, second = [Path(result['view_path']).parent for result in results]
        self.assertNotEqual(first, second)
        self.assertTrue(second.name.endswith('_02'))
        self.assertEqual(export_folder(sources[0]), first)
        self.assertEqual(export_folder(sources[1]), second)
        first.rename(parent / 'archived-first-run')
        self.assertEqual(export_folder(sources[1]), second)

    def test_literal_source_name_cannot_reuse_another_sources_compact_names(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        parent = self.root / ('parents_' + 'a' * 60)
        parent.mkdir()
        origin = 'run_D-1to1_DD_' + 'a' * 75 + '_20261002_175020.csv'
        first_source = parent / origin.replace('D-1to1_DD', 'Doping-1to1_DragDrive')
        second_source = parent / origin
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(first_source)
        first = export_analysis(snapshot, heatmap_only=True)
        first_manifest = Path(first['view_path'])
        first_contents = first_manifest.read_bytes()
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(second_source)
        second = export_analysis(snapshot, heatmap_only=True)
        self.assertNotEqual(first_manifest.parent, Path(second['view_path']).parent)
        self.assertEqual({first_manifest.parent.parent, Path(second['view_path']).parent.parent}, {parent})
        self.assertEqual(first_manifest.read_bytes(), first_contents)
        self.assertEqual(Path(second['view_path']).name, 'I_drag_X_view.json')
        self.assertNotEqual(first['outputs'], second['outputs'])
        self.assertNotEqual(first['csv_outputs'], second['csv_outputs'])
        with patch('app.png_export.build_analysis_figure', side_effect=AssertionError('unexpected redraw')):
            repeat = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(second['csv_outputs'], repeat['csv_outputs'])
        self.assertEqual(second['view_path'], repeat['view_path'])

    def test_existing_user_path_is_preserved_and_unrelated_manifest_is_not_read(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        source = self.root / 'D1_20261002_175020.csv'
        snapshot['records'][0]['path'] = snapshot['map']['path'] = snapshot['traces'][0]['path'] = str(source)
        source.write_text('original measurement', encoding='utf-8')
        folder = source.with_suffix('')
        folder.mkdir()
        occupied = folder / 'I_drag_X.csv'
        occupied.write_text('user data', encoding='utf-8')
        unrelated = self.root / 'other_view.json'
        unrelated.write_text('unrelated document', encoding='utf-8')
        read_text = Path.read_text

        def read_owned_manifest(path, *args, **kwargs):
            self.assertNotEqual(path, unrelated)
            return read_text(path, *args, **kwargs)

        with patch.object(Path, 'read_text', read_owned_manifest):
            result = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(source.read_text(encoding='utf-8'), 'original measurement')
        self.assertEqual(occupied.read_text(encoding='utf-8'), 'user data')
        self.assertEqual(Path(result['csv_outputs'][0]).name, 'I_drag_X_v02.csv')

    def test_cut_and_colormap_changes_reuse_unaffected_artifacts(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        first = export_analysis(snapshot)
        snapshot['view']['fixed_value'] = -.9
        snapshot['traces'][0]['y'] = np.array([6e-12, 7e-12, 8e-12])
        cut = export_analysis(snapshot)
        self.assertEqual(first['outputs'][0], cut['outputs'][0])
        self.assertEqual(first['csv_outputs'][0], cut['csv_outputs'][0])
        self.assertNotEqual(first['outputs'][1], cut['outputs'][1])
        self.assertTrue(cut['csv_outputs'][1].endswith('_Vds-0.9V.csv'))
        snapshot['view']['cmap'] = 'viridis'
        color = export_analysis(snapshot)
        self.assertNotEqual(cut['outputs'][0], color['outputs'][0])
        self.assertTrue(color['outputs'][0].endswith('I_drag_X_v02.png'))
        self.assertEqual(cut['csv_outputs'], color['csv_outputs'])
        self.assertEqual(cut['outputs'][1], color['outputs'][1])
        snapshot['view']['map_xlim'] = [-1., 0.]
        zoom = export_analysis(snapshot)
        self.assertNotEqual(color['outputs'][0], zoom['outputs'][0])
        self.assertEqual(color['csv_outputs'], zoom['csv_outputs'])

    def test_changed_data_and_missing_or_edited_file_are_not_reused(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        first = export_analysis(snapshot, heatmap_only=True)
        Path(first['csv_outputs'][0]).write_text('user edited file', encoding='utf-8')
        second = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(Path(first['csv_outputs'][0]).read_text(), 'user edited file')
        self.assertNotEqual(first['csv_outputs'], second['csv_outputs'])
        self.assertEqual(first['outputs'], second['outputs'])
        snapshot['map']['z'][0, 0] = 9e-12
        third = export_analysis(snapshot, heatmap_only=True)
        self.assertNotEqual(second['outputs'], third['outputs'])
        self.assertNotEqual(second['csv_outputs'], third['csv_outputs'])
        Path(third['outputs'][0]).unlink()
        repaired = export_analysis(snapshot, heatmap_only=True)
        self.assertTrue(Path(repaired['outputs'][0]).is_file())
        Path(repaired['outputs'][0]).write_bytes(b'edited image')
        protected = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(Path(repaired['outputs'][0]).read_bytes(), b'edited image')
        self.assertNotEqual(protected['outputs'], repaired['outputs'])

    def test_edited_view_json_is_preserved_and_not_reused_for_restore(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        first = export_analysis(snapshot, heatmap_only=True)
        path = Path(first['view_path'])
        edited = json.loads(path.read_text(encoding='utf-8'))
        edited['view']['map_xlim'] = [100, 200]
        path.write_text(json.dumps(edited), encoding='utf-8')
        second = export_analysis(snapshot, heatmap_only=True)
        saved = json.loads(Path(second['view_path']).read_text(encoding='utf-8'))
        self.assertEqual(saved['view']['map_xlim'], [-1.6, .1])
        self.assertEqual(json.loads(path.read_text())['view']['map_xlim'], [100, 200])

    def test_saved_condition_and_title_changes_invalidate_export(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        first = export_analysis(snapshot, heatmap_only=True)
        metadata = snapshot['records'][0]['metadata']
        metadata['save_root']['device_id'] = 'D2'
        metadata['params'].update(n_sample=3, delay=.4)
        second = export_analysis(snapshot, heatmap_only=True)
        self.assertNotEqual(first['outputs'], second['outputs'])
        self.assertNotEqual(first['csv_outputs'], second['csv_outputs'])
        rows = fixtures.AnalysisCsvExportTests.read_csv(self, second['csv_outputs'][0])
        self.assertIn('"n_sample": 3', rows[2][0])
        self.assertIn('"delay": 0.4', rows[2][0])

    def test_title_change_replaces_image_and_reuses_unchanged_csv(self):
        from app.plot_export_labels import captions
        from app.png_export import export_analysis
        snapshot = self.snapshot()

        def legacy_caption(*args, **kwargs):
            _title, detail, differences = captions(*args, **kwargs)
            return 'Older device heading', detail, differences

        with patch('app.plot_export_labels.captions', side_effect=legacy_caption), \
                patch('app.png_export.captions', side_effect=legacy_caption):
            first = export_analysis(snapshot, heatmap_only=True)
        second = export_analysis(snapshot, heatmap_only=True)
        self.assertEqual(first['csv_outputs'], second['csv_outputs'])
        self.assertNotEqual(first['outputs'], second['outputs'])
        with Image.open(first['outputs'][0]) as old, Image.open(second['outputs'][0]) as current:
            self.assertEqual(old.info['Title'], 'Older device heading')
            self.assertEqual(current.info['Title'], 'I_drag_X')
            self.assertEqual(old.info['Description'], current.info['Description'])

    def test_failed_batch_cleans_new_artifacts_but_keeps_reused_heatmap(self):
        from app.png_export import export_analysis
        snapshot = self.snapshot()
        first = export_analysis(snapshot, heatmap_only=True)
        folder = Path(first['view_path']).parent
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        with patch('app.png_export._write_png', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                export_analysis(snapshot)
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})

    def test_csv_collision_in_save_as_preserves_existing_file(self):
        from app.png_export import export_analysis
        existing = self.root / 'map_heatmap.csv'
        existing.write_text('original user data', encoding='utf-8')
        result = export_analysis(self.snapshot(), self.root / 'map.png')
        self.assertEqual(existing.read_text(), 'original user data')
        self.assertTrue(all('_02' in Path(path).name for path in result['outputs'] + result['csv_outputs']))

    def test_csv_and_view_write_failures_leave_no_partial_batch(self):
        from app.png_export import export_analysis
        from app.analysis_csv_export import write_bytes_atomic
        for suffix in ('.csv', '.json'):
            with self.subTest(suffix=suffix):
                snapshot = self.snapshot()
                from app.analysis_export import export_folder
                folder = export_folder(snapshot['records'][0]['path'])
                def fail(path, data):
                    if Path(path).suffix == suffix:
                        raise OSError('write interrupted')
                    write_bytes_atomic(path, data)
                with patch('app.analysis_export.write_bytes_atomic', side_effect=fail):
                    with self.assertRaisesRegex(OSError, 'write interrupted'):
                        export_analysis(snapshot)
                self.assertEqual(list(folder.iterdir()), [])

    def test_origin_limit_is_checked_before_creating_export_files(self):
        from app.png_export import export_analysis
        filename = 'a' * (260 - len(str(self.root)) - 1 - 4) + '.png'
        with self.assertRaisesRegex(ValueError, '259'):
            export_analysis(self.snapshot(), self.root / filename, heatmap_only=True)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_utf16_budget_counts_non_bmp_characters(self):
        from app.analysis_csv_export import validate_csv_path
        path = self.root / ('a' * (259 - len(str(self.root)) - 1 - 4))
        validate_csv_path(str(path) + '.csv')
        with self.assertRaisesRegex(ValueError, '259'):
            validate_csv_path(str(path)[:-1] + '\U0001f600.csv')

    def test_exported_cut_is_not_rediscovered_as_a_new_measurement(self):
        from app.png_export import export_analysis
        from app.curve_history import discover_history
        folder = self.root / 'map_2d'
        folder.mkdir()
        source = folder / 'measurement.csv'
        source.write_text('Doping,Vds,I_drag_X\nV,V,A\n0,-1,1e-12\n', encoding='utf-8')
        snapshot = self.snapshot()
        snapshot['map']['path'] = snapshot['records'][0]['path'] = snapshot['traces'][0]['path'] = str(source)
        snapshot['traces'].append({**snapshot['traces'][0]})
        export_analysis(snapshot)
        records, warnings = discover_history(self.root)
        self.assertEqual(warnings, [])
        self.assertEqual([record.path for record in records], [source])

    def test_history_does_not_open_unpublished_export_csvs(self):
        from app.analysis_csv_export import temporary_path
        from app.curve_history import discover_history
        target = self.root / 'export.csv'
        target.touch()
        staging = temporary_path(target)
        staging.write_bytes(b'partially written data')
        opened = []
        open_file = Path.open

        def track_open(path, *args, **kwargs):
            opened.append(path)
            return open_file(path, *args, **kwargs)

        with patch.object(Path, 'open', track_open):
            records, warnings = discover_history(self.root)
        self.assertEqual((records, warnings), ([], []))
        self.assertNotIn(target, opened)
        self.assertNotIn(staging, opened)


if __name__ == '__main__':
    unittest.main()
