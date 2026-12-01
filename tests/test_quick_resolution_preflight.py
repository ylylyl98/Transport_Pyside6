import tempfile
import unittest
import time
from unittest.mock import patch
from PySide6.QtCore import QCoreApplication
from app.models import SaveRoot
from app.quick.measurements import MeasurementService
from tests.test_quick_measurements import FakeManager


class QuickResolutionPreflightTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.manager = FakeManager()
        self.service = MeasurementService(self.manager, SaveRoot(base=self.folder.name))
        self.addCleanup(self.service.deleteLater)

    def test_nonrepresentable_gate_target_is_rounded_in_each_mode(self):
        for mode in range(5):
            with self.subTest(mode=mode):
                self.service.mode = mode
                params = self.service.collect_params()
                if mode == 0:
                    params.vtg_set = .0001
                elif mode in (1, 4):
                    params.raw_vtg_start = .0001
                    params.raw_vtg_stop = .0001
                elif mode == 2:
                    params.vtg_start = .0001
                    params.vtg_stop = .0001
                else:
                    params.bias_conditions[0].vtg = .0001
                _, points = self.service._validate(params, mode)
                self.assertEqual(points[0]['vtg'], 0.)
                self.assertFalse(self.manager.claimed)

    def test_ramp_and_cached_source_range_are_enforced(self):
        self.service.mode = 1
        params = self.service.collect_params()
        params.vg_ramp = .0001
        with self.assertRaisesRegex(ValueError, 'ramp step'):
            self.service._validate(params, 1)
        self.service.mode = 0
        params = self.service.collect_params()
        params.vtg_set = 3.
        self.manager.sessions['g1'].cached_source_voltage_range_v = 2.
        with self.assertRaisesRegex(ValueError, 'source range'):
            self.service._validate(params, 0)

    def test_reserved_refresh_rejects_new_range_before_worker_start(self):
        app = QCoreApplication.instance() or QCoreApplication([])
        self.service.mode = 0
        params = self.service.collect_params()
        params.vtg_set = .5
        required, points = self.service._validate(params, 0)
        gate = self.manager.sessions['g1']
        def change_range():
            self.assertIn('g1', self.manager.claimed)
            gate.cached_source_voltage_range_v = .2
            return .2
        gate.refresh_source_voltage_range = change_range
        self.service._begin_preflight(params, 0, required, points)
        deadline = time.monotonic() + 3
        while self.service._preflight_thread is not None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        self.assertIsNone(self.service._preflight_thread)
        self.assertIn('source range', self.service.message)
        self.assertFalse(self.manager.claimed)
        self.assertIsNone(self.service.worker)

    def test_summary_shows_cached_range_without_hardware_io(self):
        self.service.mode = 0
        self.assertIn('G1: 20 V range / 0.0005 V step', self.service.resolutionSummary)
        self.manager.sessions['g1'].cached_source_voltage_range_v = None
        self.assertIn('G1: resolution unconfirmed', self.service.resolutionSummary)

    def test_summary_warns_when_sweep_step_is_below_source_resolution(self):
        self.service.mode = 0
        self.assertFalse(self.service.resolutionWarning)
        source = self.manager.sessions['g3']
        source.identity = 'KEITHLEY INSTRUMENTS INC.,MODEL 236,,A10'
        source.cached_source_voltage_range_v = 110.
        self.service._values[0]['vds_step'] = .002
        summary = self.service.resolutionSummary
        self.assertIn('G3 / Vds: sweep step 0.002 V is smaller than the 0.01 V source resolution', summary)
        self.assertTrue(self.service.resolutionWarning)
        self.service._values[0]['vds_step'] = .01
        self.assertFalse(self.service.resolutionWarning)

    def test_summary_warns_for_raw_gate_scan_and_map_steps(self):
        gate = self.manager.sessions['g1']
        gate.identity = 'KEITHLEY INSTRUMENTS INC.,MODEL 236,,A10'
        gate.cached_source_voltage_range_v = 110.
        self.service.mode = 1
        self.service._values[1].update(mode='Raw', raw_vtg_active=True, raw_vtg_start=0., raw_vtg_stop=.1, n_points=51)
        self.assertIn('G1 / Vtg: sweep step 0.002 V', self.service.resolutionSummary)
        self.service.mode = 2
        self.service._values[2].update(coordinate_mode='Raw', axis_fast='Vtg', axis_slow='None', vtg_step=.005)
        self.assertIn('G1 / Vtg: sweep step 0.005 V', self.service.resolutionSummary)
        self.service._values[2].update(coordinate_mode='Derived')
        self.assertFalse(self.service.resolutionWarning)

    def test_refreshed_resolution_updates_execution_snapshot(self):
        app = QCoreApplication.instance() or QCoreApplication([])
        self.service.mode = 0
        params = self.service.collect_params()
        params.vtg_set = .00074
        gate = self.manager.sessions['g1']
        gate.cached_source_voltage_range_v = 2.
        required, points = self.service._validate(params, 0)
        self.assertEqual(points[0]['vtg'], .00075)
        def change_range():
            gate.cached_source_voltage_range_v = 20.
            return 20.
        gate.refresh_source_voltage_range = change_range
        with patch.object(self.service, '_rates', return_value=(1., 1., {})), \
             patch.object(self.service, '_launch') as launch:
            self.service._begin_preflight(params, 0, required, points)
            deadline = time.monotonic() + 3
            while self.service._preflight_thread is not None and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.005)
            self.assertIsNone(self.service._preflight_thread)
            self.assertEqual(points[0]['vtg'], .0005)
            self.assertEqual(params.vtg_set, .00074)
            launch.assert_called_once()
        self.service._release()
