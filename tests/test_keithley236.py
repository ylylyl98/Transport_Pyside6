from __future__ import annotations

import os
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.device_manager import DeviceManager
from app.keithley_modes import KEITHLEY_MODE_OHM_4W, KEITHLEY_MODE_VOLTAGE_2W
from app.models import Connections
from app.voltage_resolution import source_resolution
from instruments import Keithley236VoltMode, detect_keithley_ddc_model
from instruments.instrument import InstrumentError, PyvisaInstrument

ADDRESS = "GPIB0::17::INSTR"
NO_ERROR = "ERS00000000000000000000000000"
SOME_ERROR = "ERS00000000000000000000000100"


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------
class _Resource:
    read_termination = None
    write_termination = None

    def __init__(self, replies):
        self.replies = replies
        self.log = []
        self.clears = 0
        self.closed = False

    def write(self, command, *args, **kwargs):
        self.log.append(("w", command))

    def query(self, command, *args, **kwargs):
        self.log.append(("q", command))
        reply = self.replies[command]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def clear(self):
        self.clears += 1

    def close(self):
        self.closed = True


class _Manager:
    def __init__(self, resource):
        self.resource = resource
        self.addresses = []

    def open_resource(self, address, **kwargs):
        self.addresses.append(address)
        return self.resource


_236_REPLIES = {
    "*IDN?": TimeoutError("no SCPI"),
    "U0X": "236A10  \r",
    "U1X": NO_ERROR + "\r",
}
_2400_REPLIES = {"*IDN?": "KEITHLEY INSTRUMENTS INC.,MODEL 2400,0824046,C21"}


class DetectionTests(unittest.TestCase):
    def test_detects_236_without_clear_and_flushes_first(self):
        resource = _Resource(_236_REPLIES)
        self.assertEqual(detect_keithley_ddc_model(ADDRESS, rm=_Manager(resource)), "236")
        writes = [c for k, c in resource.log if k == "w"]
        commands = [c for _k, c in resource.log]
        self.assertEqual(writes[0], "X")
        self.assertGreater(commands.index("U0X"), commands.index("X"))
        self.assertEqual(commands[-1], "U1X")
        self.assertEqual(resource.clears, 0)
        self.assertTrue(resource.closed)

    def test_238_is_detected(self):
        replies = dict(_236_REPLIES, U0X="238B01\r")
        self.assertEqual(detect_keithley_ddc_model(ADDRESS, rm=_Manager(_Resource(replies))), "238")

    def test_scpi_instrument_is_not_probed_further(self):
        resource = _Resource(_2400_REPLIES)
        self.assertEqual(detect_keithley_ddc_model(ADDRESS, rm=_Manager(resource)), "")
        self.assertEqual([c for _k, c in resource.log], ["*IDN?"])
        self.assertEqual(resource.clears, 0)
        self.assertTrue(resource.closed)

    def test_unknown_ddc_reply_and_open_failure_return_empty(self):
        resource = _Resource(dict(_236_REPLIES, U0X="486\r"))
        self.assertEqual(detect_keithley_ddc_model(ADDRESS, rm=_Manager(resource)), "")
        self.assertTrue(resource.closed)

        class Broken:
            def open_resource(self, *_args, **_kwargs):
                raise OSError("no such resource")

        self.assertEqual(detect_keithley_ddc_model(ADDRESS, rm=Broken()), "")

    def test_blocked_visa_runtime_returns_empty(self):
        # Under the offline sandbox pyvisa.ResourceManager raises; never propagate.
        with patch("instruments.Keithley236.pyvisa.ResourceManager", side_effect=RuntimeError("blocked")):
            self.assertEqual(detect_keithley_ddc_model(ADDRESS), "")


# --------------------------------------------------------------------------
# Driver with a DDC fake
# --------------------------------------------------------------------------
class Fake236(Keithley236VoltMode):
    """Keithley236VoltMode over a small DDC state machine; records every command."""

    def __init__(self, *, operate=False, level=0.0, source_v=True, curr_comp=1e-6, max_voltage=20.0):
        # Skip Keithley2400Base.__init__: it opens a pyvisa ResourceManager.
        from threading import RLock
        self._name = "fake 236"
        self._address = ADDRESS
        self._requested_address = ADDRESS
        self._init_curr_comp = curr_comp
        self._max_source_voltage = max_voltage
        self._init_source_delay = 0.2
        self._operating_mode = KEITHLEY_MODE_VOLTAGE_2W
        self._identity = ""
        self.cached_source_voltage_range_v = None
        self.cached_source_voltage_range_error = ""
        self._connection_start_voltage = None
        self._output_channels = [self.VOLT_OUTPUT]
        self._input_channels = [self.CURR_INPUT, self.RES_INPUT]
        self._output_values = {self.VOLT_OUTPUT: None}
        self._input_values = {self.CURR_INPUT: None, self.RES_INPUT: None}
        self.lock = RLock()
        self._my_instr = None
        self._delay_ms = self._clamp_delay_ms(self._init_source_delay)
        self._takeover_level_v = 0.0
        # instrument state
        self.operate = operate
        self.level = level
        self.source_v = source_v
        self.comp = curr_comp
        self.comp_code = 4
        self.range_code = 3
        self.error_word = NO_ERROR
        self.error_on_compliance = False
        self.firmware = "A10"
        self.log: list[tuple[str, str]] = []  # ("w"|"q", command)

    # -- fake transport ----------------------------------------------------
    def _check_ddc(self, command):
        if command[:1] in ":*":
            raise AssertionError(f"SCPI command sent to a 236: {command!r}")

    def _write(self, command: str, print_command=False):
        self._check_ddc(command)
        self.log.append(("w", command))
        if not command.endswith("X"):
            raise AssertionError(f"unterminated DDC command {command!r}")
        for token in command.split("X")[:-1]:
            if token.startswith("N"):
                self.operate = token == "N1"
            elif token.startswith("F"):
                self.source_v = token.startswith("F0,0")
                self.operate = False  # F can drop operate
            elif token.startswith("B"):
                level, rng, _delay = token[1:].split(",")
                self.level, self.range_code = float(level), int(rng)
            elif token.startswith("L"):
                comp, code = token[1:].split(",")
                self.comp, self.comp_code = float(comp), int(code)
                if self.error_on_compliance:
                    self.error_word = SOME_ERROR

    def _query(self, command: str, print_command=False, print_response=False):
        self._check_ddc(command)
        self.log.append(("q", command))
        if command == "U0X":
            return "236" + self.firmware + "  \r"
        if command == "U1X":
            word, self.error_word = self.error_word, NO_ERROR
            return word + "\r"
        if command == "U3X":
            return f"MSTG01,0,0K0M000,0N{int(self.operate)}R1T4,0,0,0V0Y0\r"
        if command == "U4X":
            return f"IMPL,{self.comp_code:02d}F{'0' if self.source_v else '1'},0O0P0S0W1Z0\r"
        if command == "U5X":
            return "ICP" + ("%011.3E" % self.comp) + "\r"
        if command == "H0X":
            return "%+.3E,+1.2345E-07\r" % self.level
        raise AssertionError(f"unexpected query {command!r}")

    # -- helpers ------------------------------------------------------------
    def commands(self, kind=None):
        return [c for k, c in self.log if kind in (None, k)]

    def bias_writes(self):
        return [c for c in self.commands("w") if c.startswith("B")]


def _open_fake(instance):
    instance._my_instr = object()
    return instance


def _close_fake(instance):
    instance._my_instr = None


def connected_fake(**kwargs) -> Fake236:
    driver = Fake236(**kwargs)
    with (
        patch.object(PyvisaInstrument, "connect", autospec=True, side_effect=_open_fake),
        patch.object(PyvisaInstrument, "close", autospec=True, side_effect=_close_fake),
        patch("app.utils.time.sleep"),
    ):
        driver.connect()
    return driver


class Keithley236DriverTests(unittest.TestCase):
    def test_connect_in_standby_programs_zero_before_output_on_without_scpi(self):
        driver = connected_fake(operate=False, level=3.0)
        writes = driver.commands("w")
        self.assertFalse([c for c in driver.commands() if c[0] in ":*"])
        self.assertEqual(writes[0], "X")  # flush before any command
        self.assertIn("N1X", writes)
        bias = [i for i, c in enumerate(writes) if c.startswith("B")]
        self.assertEqual(writes[bias[0]], "B0.00000E+00,3,200X")
        self.assertLess(bias[0], writes.index("N1X"))
        self.assertNotIn("N0X", writes)
        # No ramp: standby output never carried the stale level to the sample.
        self.assertEqual(len(bias), 1)
        self.assertIsNone(driver.connection_start_voltage)
        self.assertTrue(driver.operate)
        self.assertEqual(driver.level, 0.0)
        self.assertIn("S2X", writes)
        self.assertEqual(driver.identity, "KEITHLEY INSTRUMENTS INC.,MODEL 236,,A10")
        self.assertEqual(driver.cached_source_voltage_range_v, 110.0)
        self.assertEqual(driver.operating_mode, KEITHLEY_MODE_VOLTAGE_2W)

    def test_connect_in_operate_ramps_existing_level_to_zero_before_configuring(self):
        driver = connected_fake(operate=True, level=0.12)
        writes = driver.commands("w")
        bias = [c for c in writes if c.startswith("B")]
        levels = [float(c[1:].split(",")[0]) for c in bias]
        self.assertGreater(len(levels), 2)
        self.assertEqual(levels[-1], 0.0)
        # Ramp (0.12 V -> 0 V, steps of at most 0.05 V) is monotonic.
        ramp = levels[:-1] if len(levels) > 1 else levels
        self.assertEqual(sorted(ramp, reverse=True), ramp)
        self.assertLessEqual(max(levels), 0.12)
        self.assertTrue(all(abs(a - b) <= 0.05 + 1e-9 for a, b in zip([0.12] + levels, levels)))
        # Every ramp write applies the level immediately and finishes before
        # the compliance/configuration commands.
        ramp_writes = [c for c in writes if c.startswith("B") and c.endswith("H0X")]
        self.assertTrue(ramp_writes)
        self.assertLess(writes.index(ramp_writes[-1]), max(i for i, c in enumerate(writes) if c.startswith("L")))
        self.assertAlmostEqual(driver.connection_start_voltage, 0.12)
        self.assertNotIn("N0X", writes)  # output never toggled
        self.assertNotIn("F0,0X", writes)  # already source-V DC
        self.assertFalse([c for c in driver.commands() if c[0] in ":*"])
        self.assertTrue(driver.operate)
        self.assertEqual(driver.level, 0.0)

    def test_connect_in_operate_at_zero_does_not_ramp(self):
        driver = connected_fake(operate=True, level=0.0)
        self.assertEqual(driver.connection_start_voltage, 0.0)
        self.assertNotIn("N0X", driver.commands("w"))

    def test_connect_with_other_source_function_sets_f00(self):
        driver = connected_fake(operate=True, level=2.0, source_v=False)
        self.assertIn("F0,0X", driver.commands("w"))
        self.assertTrue(driver.source_v)
        self.assertIsNone(driver.connection_start_voltage)
        self.assertEqual(driver.level, 0.0)
        self.assertTrue(driver.operate)

    def test_connect_rejects_non_236_and_closes_session(self):
        driver = Fake236()
        driver._query = lambda command, *a, **k: "9999\r"
        with (
            patch.object(PyvisaInstrument, "connect", autospec=True, side_effect=_open_fake),
            patch.object(PyvisaInstrument, "close", autospec=True, side_effect=_close_fake),
        ):
            with self.assertRaises(InstrumentError):
                driver.connect()
        self.assertFalse(driver.connected)

    def test_set_voltage_fast_writes_single_bias_and_trigger_string(self):
        driver = connected_fake()
        start = len(driver.log)
        driver.set_voltage_fast(1.0)
        sent = [c for k, c in driver.log[start:] if k == "w"]
        self.assertEqual(sent, ["B1.00000E+00,3,200XH0X"])
        self.assertEqual(driver.output_values["voltage"], 1.0)
        self.assertEqual(driver.level, 1.0)

    def test_range_code_follows_configured_limit(self):
        driver = connected_fake(max_voltage=10.0)
        driver.set_voltage_fast(2.0)
        self.assertEqual(driver.bias_writes()[-1], "B2.00000E+00,2,200XH0X")
        driver = connected_fake(max_voltage=1.0)
        driver.set_voltage_fast(0.5)
        self.assertEqual(driver.bias_writes()[-1], "B5.00000E-01,1,200XH0X")

    def test_set_voltage_fast_rejects_above_limit_without_writing(self):
        driver = connected_fake(max_voltage=5.0)
        start = len(driver.log)
        with self.assertRaises(InstrumentError):
            driver.set_voltage_fast(6.0)
        self.assertEqual(driver.log[start:], [])

    def test_set_voltage_rounds_to_range_resolution(self):
        driver = connected_fake(max_voltage=10.0)  # 11 V range, 1 mV step
        driver.set_voltage_fast(1.2344)
        self.assertEqual(driver.bias_writes()[-1], "B1.23400E+00,2,200XH0X")

    def test_acquire_parses_source_and_current(self):
        driver = connected_fake()
        driver.set_voltage_fast(1.0)
        result = driver.acquire()
        self.assertEqual(result, {"current": 1.2345e-07, "voltage": 1.0})
        self.assertEqual(driver.current, 1.2345e-07)
        self.assertIsNone(driver.resistance)

    def test_acquire_rejects_malformed_reading(self):
        driver = connected_fake()
        driver._query = lambda command, *a, **k: "garbage"
        with self.assertRaises(InstrumentError):
            driver.acquire()

    def test_get_voltage_setpoint_reads_source_value_when_operating(self):
        driver = connected_fake()
        driver.set_voltage_fast(0.5)
        self.assertEqual(driver.get_voltage_setpoint(), 0.5)
        driver.operate = False
        driver.level = 9.0  # stale hardware level must not be reported or triggered
        before = len(driver.log)
        self.assertEqual(driver.get_voltage_setpoint(), 0.5)
        self.assertNotIn("H0X", driver.commands()[before:])

    def test_apply_protection_settings_sends_new_range_at_present_level(self):
        driver = connected_fake()  # 20 V limit -> 110 V range (code 3), output at 0 V
        before = len(driver.commands("w"))
        driver.apply_protection_settings(1e-6, 1.0)
        self.assertIn("B0.00000E+00,1,200XH0X", driver.commands("w")[before:])

    def test_apply_protection_settings_keeps_range_when_level_exceeds_new_range(self):
        driver = connected_fake()
        driver.set_voltage_fast(5.0)
        before = len(driver.commands("w"))
        driver.apply_protection_settings(1e-6, 1.0)
        self.assertFalse([c for c in driver.commands("w")[before:] if c.startswith("B")])

    def test_apply_protection_settings_returns_expected_dict(self):
        driver = connected_fake()
        result = driver.apply_protection_settings(5e-7, 8.0)
        self.assertEqual(
            result,
            {
                "max_source_voltage_v": 8.0,
                "source_voltage_range_v": 11.0,
                "current_range_a": 1e-6,
                "current_autorange": False,
                "current_compliance_a": 5e-7,
                "current_compliance_tripped": None,
            },
        )
        self.assertEqual(driver.cached_source_voltage_range_v, 11.0)
        self.assertEqual(driver.max_source_voltage, 8.0)
        self.assertEqual(driver.read_protection_settings(), result)
        self.assertEqual(driver.current_compliance, 5e-7)
        # Output stays in operate: compliance is followed by a trigger.
        self.assertIn("L5.00000E-07,4X", driver.commands("w"))
        self.assertFalse([c for c in driver.commands() if c[0] in ":*"])

    def test_apply_protection_settings_restores_previous_values_on_failure(self):
        driver = connected_fake(curr_comp=1e-6, max_voltage=20.0)
        driver.error_on_compliance = True
        with self.assertRaises(InstrumentError):
            driver.apply_protection_settings(5e-7, 8.0)
        self.assertEqual(driver.max_source_voltage, 20.0)
        self.assertEqual(driver._init_curr_comp, 1e-6)
        self.assertEqual(driver.cached_source_voltage_range_v, 110.0)

    def test_apply_protection_settings_rejects_out_of_range_inputs_before_io(self):
        driver = connected_fake()
        start = len(driver.log)
        with self.assertRaises(ValueError):
            driver.apply_protection_settings(1e-6, 150.0)
        with self.assertRaises(ValueError):
            driver.apply_protection_settings(0.5, 10.0)
        self.assertEqual(driver.log[start:], [])

    def test_compliance_extremes_map_to_ranges(self):
        self.assertEqual(Keithley236VoltMode.recommended_current_range(1e-12 * 2), 1e-9)
        self.assertEqual(Keithley236VoltMode.recommended_current_range(0.1), 1e-1)

    def test_read_instrument_errors(self):
        driver = connected_fake()
        self.assertEqual(driver.read_instrument_errors(), [])
        driver.error_word = SOME_ERROR
        self.assertEqual(driver.read_instrument_errors(), [SOME_ERROR])
        self.assertEqual(driver.read_instrument_errors(), [])

    def test_output_state_and_delay(self):
        driver = connected_fake()
        self.assertTrue(driver.is_output_enabled())
        driver.turn_off_output()
        self.assertFalse(driver.is_output_enabled())
        driver.turn_on_output()
        self.assertTrue(driver.is_output_enabled())
        driver.set_source_delay(0.5)
        self.assertEqual(driver.source_delay, 0.5)
        driver.set_voltage_fast(1.0)
        self.assertEqual(driver.bias_writes()[-1], "B1.00000E+00,3,500XH0X")
        driver.set_source_delay(1000.0)
        self.assertEqual(driver.source_delay, 65.0)
        self.assertEqual((driver.source_function, driver.sense_function, driver.trigger_count), ("VOLT", "CURR", 1))

    def test_ohm_mode_is_unsupported(self):
        driver = connected_fake()
        with self.assertRaisesRegex(InstrumentError, "not supported on the Keithley 236"):
            driver.configure_mode(KEITHLEY_MODE_OHM_4W)
        with self.assertRaises(InstrumentError):
            driver.set_4wire_ohm_mode()

    def test_every_write_ends_with_x(self):
        driver = connected_fake(operate=True, level=0.05)
        driver.set_voltage_fast(1.0)
        driver.apply_protection_settings(2e-6, 15.0)
        driver.turn_off_output()
        for command in driver.commands("w"):
            self.assertTrue(command.endswith("X"), command)
            self.assertRegex(command, r"^[A-Z]")


# --------------------------------------------------------------------------
# Resolution and device manager
# --------------------------------------------------------------------------
class ResolutionTests(unittest.TestCase):
    def test_source_resolution_for_each_range(self):
        for model in ("236", "237", "238"):
            for source_range, quantum in ((1.1, 1e-4), (11.0, 1e-3), (110.0, 1e-2)):
                session = SimpleNamespace(
                    identity=f"KEITHLEY INSTRUMENTS INC.,MODEL {model},,A10",
                    cached_source_voltage_range_v=source_range,
                )
                self.assertEqual(source_resolution(session), quantum, (model, source_range))

    def test_sweep_step_warning_only_below_resolution(self):
        from app.voltage_resolution import sweep_step_warning, trajectory_step_warning
        self.assertIn("sweep step 0.002 V is smaller than the 0.01 V source resolution",
                      sweep_step_warning("G3 / Vds", 0.002, 0.01))
        self.assertEqual(sweep_step_warning("G3 / Vds", 0.01, 0.01), "")
        self.assertEqual(sweep_step_warning("G3 / Vds", 0.0, 0.01), "")
        ramp = [0.002 * index for index in range(11)]
        self.assertIn("G1 / Vtg: sweep step 0.002 V", trajectory_step_warning("G1 / Vtg", ramp, 0.01))
        self.assertEqual(trajectory_step_warning("G1 / Vtg", ramp, 0.001), "")
        # A fixed source, and one short step among normal ones, do not warn.
        self.assertEqual(trajectory_step_warning("G2 / Vbg", [0.5] * 11, 0.01), "")
        self.assertEqual(trajectory_step_warning("G1 / Vtg", [0.0, 0.05, 0.1, 0.101, 0.15, 0.2], 0.01), "")

    def test_unsupported_range_is_unconfirmed(self):
        session = SimpleNamespace(
            identity="KEITHLEY INSTRUMENTS INC.,MODEL 236,,A10", cached_source_voltage_range_v=20.0
        )
        self.assertIsNone(source_resolution(session))


class DeviceStub:
    instances: list = []
    identity = "KEITHLEY INSTRUMENTS INC.,MODEL 236,,A10"
    cached_source_voltage_range_v = 110.0
    connection_start_voltage = None

    def __init__(self, name, address, curr_comp, max_source_voltage):
        self.name, self.address = name, address
        self.curr_comp, self.max_source_voltage = curr_comp, max_source_voltage
        self.closed = False
        DeviceStub.instances.append(self)

    def connect(self):
        return self

    def close(self):
        self.closed = True

    def read_protection_settings(self, include_trip=True):
        return {
            "max_source_voltage_v": self.max_source_voltage,
            "source_voltage_range_v": 110.0,
            "current_range_a": 1e-6,
            "current_autorange": False,
            "current_compliance_a": self.curr_comp,
            "current_compliance_tripped": None,
        }

    def apply_protection_settings(self, current_compliance, max_voltage):
        self.curr_comp, self.max_source_voltage = float(current_compliance), float(max_voltage)
        return self.read_protection_settings(include_trip=False)


class Emitter:
    def __init__(self):
        self.events = []

    def emit(self, *args):
        self.events.append(args)


class DeviceManagerTests(unittest.TestCase):
    def test_uses_236_driver_when_probe_detects_ddc(self):
        DeviceStub.instances.clear()
        manager = DeviceManager(Connections(gate1="GPIB::11", gate1_max_voltage_v=7.0, gate1_current_compliance_a=2e-6))
        emitter = Emitter()
        with (
            patch("app.device_manager.detect_keithley_ddc_model", return_value="236") as probe,
            patch("app.device_manager.Keithley236VoltMode", DeviceStub),
            patch("app.device_manager.Keithley2400VoltMode") as scpi_driver,
        ):
            manager._connect_keithley("g1", emitter)
        probe.assert_called_once_with("GPIB::11")
        scpi_driver.assert_not_called()
        self.assertIs(manager.sessions["g1"], DeviceStub.instances[-1])
        self.assertEqual(emitter.events[-1][:2], ("g1", "ok"))
        self.assertEqual(DeviceStub.instances[-1].max_source_voltage, 7.0)

    def test_connection_status_names_the_detected_model(self):
        self.assertEqual(connected_fake().model_label, "Keithley 236 (A10)")
        DeviceStub.instances.clear()
        manager = DeviceManager(Connections(gate1="GPIB::11"))
        emitter = Emitter()
        with (
            patch("app.device_manager.detect_keithley_ddc_model", return_value="236"),
            patch("app.device_manager.Keithley236VoltMode", DeviceStub),
            patch.object(DeviceStub, "model_label", "Keithley 236 (A10)", create=True),
        ):
            manager._connect_keithley("g1", emitter)
        self.assertTrue(emitter.events[-1][2].startswith("Keithley 236 (A10); 2-wire Voltage Source; "))

    def test_manual_step_below_source_resolution_is_reported(self):
        from app.device_manager import GateStepWorker

        class Session:
            identity = "KEITHLEY INSTRUMENTS INC.,MODEL 236,,A10"
            cached_source_voltage_range_v = 110.0
            _max_source_voltage = 20.0
            writes: list = []

            def refresh_source_voltage_range(self):
                return self.cached_source_voltage_range_v

            def get_voltage_setpoint(self):
                return 0.0

            def set_voltage_fast(self, value):
                self.writes.append(value)

        session = Session()
        worker = GateStepWorker("g1", session, 0.002, 20.0)
        worker.run()
        self.assertTrue(worker.success, worker.message)
        self.assertEqual(session.writes, [])
        self.assertIn("smaller than the 0.01 V source resolution", worker.message)

    def test_scpi_driver_used_when_probe_finds_no_ddc(self):
        DeviceStub.instances.clear()
        manager = DeviceManager(Connections(gate1="GPIB::11"))
        with (
            patch("app.device_manager.detect_keithley_ddc_model", return_value=""),
            patch("app.device_manager.Keithley236VoltMode") as ddc_driver,
            patch("app.device_manager.Keithley2400VoltMode", DeviceStub),
        ):
            manager._connect_keithley("g1", Emitter())
        ddc_driver.assert_not_called()
        self.assertIs(manager.sessions["g1"], DeviceStub.instances[-1])

    def test_ohm_mode_on_236_is_rejected_and_slot_left_disconnected(self):
        manager = DeviceManager(Connections(gate2="GPIB::12", gate2_mode=KEITHLEY_MODE_OHM_4W))
        emitter = Emitter()
        with (
            patch("app.device_manager.detect_keithley_ddc_model", return_value="236"),
            patch("app.device_manager.Keithley236VoltMode") as ddc_driver,
            patch("app.device_manager.Keithley2400OhmMode") as ohm_driver,
        ):
            manager._connect_keithley("g2", emitter)
        ddc_driver.assert_not_called()
        ohm_driver.assert_not_called()
        self.assertIsNone(manager.sessions["g2"])
        self.assertEqual(
            emitter.events[-1],
            ("g2", "err", "Keithley 236 supports only 2-wire Voltage Source mode"),
        )

    @unittest.skipUnless(os.environ.get("TRANSPORT_OFFLINE_VERIFICATION"), "needs the offline hardware guard")
    def test_probe_is_blocked_safely_under_the_offline_sandbox(self):
        # No patching: with real hardware blocked the probe must return "" fast.
        self.assertEqual(detect_keithley_ddc_model("GPIB::11"), "")


if __name__ == "__main__":
    unittest.main()
