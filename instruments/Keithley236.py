"""Keithley 236/237/238 source-measure units (DDC command set, not SCPI).

The 236 family has no SCPI interpreter.  Commands are letters plus numbers and
are executed only when an ``X`` arrives, so every write issued by this module
ends with ``X``.  Two hazards shape the driver:

* A VISA device clear drops the output to standby, so this module never clears.
* Unterminated text corrupts the next command, so no write omits the ``X``.

``Keithley236VoltMode`` subclasses ``Keithley2400Base`` only to inherit its
bookkeeping (channels, locks, ramp helpers, validation); every method that
would send SCPI is overridden.  Voltage source ranges cannot be read back from
the instrument, so the driver owns the choice of range (see ``_source_range``).
"""
from __future__ import annotations

import math
import re

import pyvisa

from instruments.instrument import InstrumentError, PyvisaInstrument
from instruments.Keithley import Keithley2400Base
from app.keithley_modes import KEITHLEY_MODE_OHM_4W, KEITHLEY_MODE_VOLTAGE_2W


_DDC_MODEL_RE = re.compile(r"^(23[678])")
_FLOAT_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def detect_keithley_ddc_model(address: str, timeout_ms: int = 1500, rm=None) -> str:
    """Return "236"/"237"/"238" if ``address`` speaks the DDC command set, else "".

    Never sends a VISA clear (it would put a 236 in standby).  Any failure,
    including an unavailable VISA runtime, yields "" so callers fall back to the
    SCPI Keithley 2400 driver.  The resource is always closed.
    """
    inst = None
    own_rm = None
    try:
        if rm is None:
            own_rm = pyvisa.ResourceManager()
            rm = own_rm
        inst = rm.open_resource(address, timeout=timeout_ms)
        inst.read_termination = "\n"
        inst.write_termination = "\n"
        try:
            reply = str(inst.query("*IDN?")).strip()
            parts = [p.strip() for p in reply.split(",")]
            if "MODEL" in reply.upper() or (
                len(parts) >= 3 and re.match(r"^[A-Za-z][A-Za-z .&-]+$", parts[0])
            ):
                return ""
        except Exception:
            pass
        # Flush the stray unterminated *IDN? text, then ask for the model.
        inst.write("X")
        match = _DDC_MODEL_RE.match(str(inst.query("U0X")).strip())
        if not match:
            return ""
        inst.query("U1X")  # clears the IDDC error the probe caused
        return match.group(1)
    except Exception:
        return ""
    finally:
        if inst is not None:
            try:
                inst.close()
            except Exception:
                pass
        if own_rm is not None:
            try:
                own_rm.close()
            except Exception:
                pass


class Keithley236VoltMode(Keithley2400Base):
    """2-wire voltage source on a Keithley 236/237/238."""

    CURRENT_RANGES_A = (1e-9, 1e-8, 1e-7, 1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1)
    VOLTAGE_RANGES_V = (1.1, 11.0, 110.0)
    MAX_SOURCE_VOLTAGE_LIMIT_V = 110.0
    MAX_CURRENT_COMPLIANCE_A = 0.1
    # 0.1 % of the 1 nA range is 1 pA, but ``1e-9 * 0.001`` evaluates a hair
    # above 1e-12 in floating point, so keep the minimum just clear of it.
    MIN_CURRENT_COMPLIANCE_A = 2e-12
    # Integration: 0 = 416 us, 1 = 4 ms, 2 = 16.67 ms (one 60 Hz cycle), 3 = 20 ms.
    INTEGRATION_CODE = 2
    MAX_DELAY_MS = 65000

    # Largest |level| of a pre-existing output being ramped down on connect;
    # keeps the programmed range wide enough for the level being zeroed.
    _takeover_level_v = 0.0
    _delay_ms = 100

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._delay_ms = self._clamp_delay_ms(self._init_source_delay)
        self._takeover_level_v = 0.0

    # ------------------------------------------------------------------ helpers
    @classmethod
    def _clamp_delay_ms(cls, delay_s: float) -> int:
        try:
            value = int(round(float(delay_s) * 1000.0))
        except (TypeError, ValueError, OverflowError):
            value = 0
        return max(0, min(cls.MAX_DELAY_MS, value))

    def _q(self, command: str) -> str:
        return str(self._query(command)).strip()

    def _ddc_write(self, command: str) -> None:
        if not command.endswith("X"):
            raise InstrumentError(self.name, f"DDC command must end with X: {command!r}")
        self._write(command)

    def _source_range(self) -> tuple[int, float]:
        """(range code, range V) the driver programs with every ``B`` command.

        The 236 cannot report its source range, so the driver chooses the
        smallest instrument range that covers the configured maximum source
        voltage (and any pre-existing level being zeroed on connect).
        """
        needed = max(float(self._max_source_voltage), float(self._takeover_level_v))
        for index, range_v in enumerate(self.VOLTAGE_RANGES_V):
            if needed <= range_v * (1.0 + 1e-9):
                return index + 1, range_v
        return len(self.VOLTAGE_RANGES_V), self.VOLTAGE_RANGES_V[-1]

    def _bias_command(self, volt: float) -> str:
        return "B%.5E,%d,%dX" % (float(volt), self._source_range()[0], self._delay_ms)

    def _compliance_command(self, current_a: float) -> str:
        code = self.CURRENT_RANGES_A.index(self.recommended_current_range(current_a)) + 1
        return "L%.5E,%dX" % (float(current_a), code)

    def _read_source_and_measure(self) -> tuple[float, float]:
        """Trigger one reading (``H0X``) and return (source value, measured value)."""
        raw = self._q("H0X")
        values = _FLOAT_RE.findall(raw)
        if len(values) < 2:
            raise InstrumentError(self.name, f"Unexpected 236 reading: {raw!r}")
        return float(values[0]), float(values[1])

    # ----------------------------------------------------------------- identity
    def get_identity(self):
        raw = self._q("U0X")
        match = re.match(r"^(23[678])(\S*)", raw)
        if not match:
            raise InstrumentError(self.name, f"Not a Keithley 236/237/238: U0X returned {raw!r}")
        self.identity_raw = raw
        self.model = match.group(1)
        self.firmware = match.group(2)
        # Shaped like an SCPI *IDN? so app.voltage_resolution finds "MODEL <n>".
        self._identity = f"KEITHLEY INSTRUMENTS INC.,MODEL {self.model},,{self.firmware}"
        return self._identity

    @property
    def model_label(self) -> str:
        """Detected model for status text, e.g. ``Keithley 236 (A10)``."""
        model = getattr(self, "model", "")
        if not model:
            return ""
        firmware = getattr(self, "firmware", "")
        return f"Keithley {model} ({firmware})" if firmware else f"Keithley {model}"

    # ------------------------------------------------------------------ connect
    def connect(self):
        self.cached_source_voltage_range_v = None
        self.cached_source_voltage_range_error = ""
        try:
            PyvisaInstrument.connect(self)
            # Bare X flushes stray unterminated text before the first query;
            # U1X then clears the error word.
            self._write("X")
            self._identity = self.get_identity().strip()
            self._q("U1X")
            self._ddc_write("G5,2,0X")  # readings: source + measure, no prefix
            self._ddc_write("R1X")  # triggers enabled
            self._connection_start_voltage = self._ramp_existing_voltage_source_to_zero()
            self.configure_mode(KEITHLEY_MODE_VOLTAGE_2W)
        except Exception:
            if self.connected:
                try:
                    PyvisaInstrument.close(self)
                except Exception:
                    pass
            print(f"Keithley {self.address} connection failed.")
            raise
        return self

    def _ramp_existing_voltage_source_to_zero(self) -> float | None:
        """Read and safely zero an existing voltage-source level on connect."""
        if "F0,0" not in self._q("U4X"):
            # Not source-V DC; configure sets F0,0X and handles the output.
            return None
        if "N1" not in self._q("U3X"):
            # Standby: nothing is applied to the sample.  Configure programs
            # 0 V before the output is switched on.
            self._output_values[self.VOLT_OUTPUT] = 0.0
            return None
        start, _measured = self._read_source_and_measure()
        if not math.isfinite(start):
            raise InstrumentError(self.name, "Existing voltage setpoint is not finite; connection was aborted.")
        if math.isclose(start, 0.0, abs_tol=1e-9):
            self._output_values[self.VOLT_OUTPUT] = 0.0
            return start
        if abs(start) > self.VOLTAGE_RANGES_V[-1]:
            # A 237 on its 1100 V range: this driver cannot ramp it down safely.
            raise InstrumentError(
                self.name,
                f"Existing {start:g} V output exceeds the supported ±{self.VOLTAGE_RANGES_V[-1]:g} V range; "
                "reduce it at the front panel before connecting.",
            )

        from app.constants import SAFE_RAMP_STEP_T, SAFE_RAMP_STEP_V
        from app.utils import ramp_quantized
        from app.voltage_resolution import validate_source_targets

        self._takeover_level_v = abs(start)
        try:
            quantum = validate_source_targets(self, [0.0], self.name, SAFE_RAMP_STEP_V, refresh=True)

            def write_existing_voltage(value: float):
                self._ddc_write(self._bias_command(value) + "H0X")

            ramp_quantized(
                write_existing_voltage, start, 0.0, SAFE_RAMP_STEP_V, SAFE_RAMP_STEP_T,
                quantum, allow_unaligned_start=True,
            )
        finally:
            self._takeover_level_v = 0.0
            self.cached_source_voltage_range_v = None
        self._output_values[self.VOLT_OUTPUT] = 0.0
        return start

    # --------------------------------------------------------------- properties
    @property
    def current_compliance(self) -> float:
        if not self.connected:
            return float(self._init_curr_comp)
        return float(self._q("U5X")[3:])

    @property
    def source_function(self):
        u4 = self._q("U4X")
        if "F0," in u4:
            return "VOLT"
        if "F1," in u4:
            return "CURR"
        return u4

    @property
    def sense_function(self):
        return "CURR" if "F0," in self._q("U4X") else "VOLT"

    @property
    def trigger_count(self):
        # The 236 has no trigger-count setting; each H0X is one reading.
        return 1

    @property
    def source_delay(self) -> float:
        if not self.connected:
            return float("nan")
        return self._delay_ms / 1000.0

    def set_source_delay(self, delay: float):
        """Store the delay (third field of ``B``, ms); sent with the next bias."""
        with self.lock:
            self._delay_ms = self._clamp_delay_ms(delay)

    # ------------------------------------------------------------------- output
    def turn_on_output(self):
        with self.lock:
            self._ddc_write("N1X")

    def turn_off_output(self):
        with self.lock:
            self._ddc_write("N0X")

    def is_output_enabled(self) -> bool:
        """Return the confirmed operate/standby state from the machine status."""
        return "N1" in self._q("U3X")

    def set_2wire_voltage_source_mode(self):
        with self.lock:
            # F can drop operate, so only send it when not already source-V DC.
            if "F0,0" not in self._q("U4X"):
                self._ddc_write("F0,0X")
            self._ddc_write("G5,2,0X")
            self._ddc_write("S%dX" % self.INTEGRATION_CODE)
            self._ddc_write("R1X")
            self.set_current_compliance(self._init_curr_comp)
            self.cached_source_voltage_range_v = None
            # Program 0 V (with the chosen range) BEFORE the output goes on.
            self._ddc_write(self._bias_command(0.0))
            self._output_values[self.VOLT_OUTPUT] = 0.0
            self._operating_mode = KEITHLEY_MODE_VOLTAGE_2W
            self.verify_protection_settings()
            self._ddc_write("N1X")
            self._ddc_write("H0X")
            if not self.is_output_enabled():
                raise InstrumentError(self.name, "Output ON verification failed after configuring 0 V.")

    def set_4wire_ohm_mode(self):
        raise InstrumentError(self.name, "4-wire ohm mode is not supported on the Keithley 236.")

    def configure_mode(self, mode: str):
        if mode == KEITHLEY_MODE_OHM_4W:
            self.set_4wire_ohm_mode()
        else:
            self.set_2wire_voltage_source_mode()

    # ------------------------------------------------------------------ measure
    def _measure_voltage_mode(self):
        volt, curr = self._read_source_and_measure()
        self._input_values[self.CURR_INPUT] = curr
        self._input_values[self.RES_INPUT] = None
        self._output_values[self.VOLT_OUTPUT] = volt
        return {self.CURR_INPUT: curr, self.VOLT_OUTPUT: volt}

    def get_voltage_setpoint(self) -> float:
        """Return the voltage level currently applied by the source.

        The 236 has no bias query, so this triggers a reading (``H0X``) and
        returns its source value.  In standby (output off) nothing is applied,
        so the last programmed level is returned without triggering.
        """
        if self._operating_mode != KEITHLEY_MODE_VOLTAGE_2W:
            raise InstrumentError(self.name, "Keithley is not configured for 2-wire voltage source mode.")
        with self.lock:
            if not self.is_output_enabled():
                voltage = self._output_values.get(self.VOLT_OUTPUT)
                voltage = 0.0 if voltage is None else float(voltage)
            else:
                voltage = self._read_source_and_measure()[0]
            if not math.isfinite(voltage):
                raise InstrumentError(self.name, "Voltage setpoint readback is not finite; ramp was aborted.")
            return voltage

    def _write_voltage(self, volt: float):
        volt = float(volt)
        if not math.isfinite(volt):
            raise InstrumentError(self.name, "Voltage setpoint must be finite.")
        if abs(volt) > self._max_source_voltage + 1e-12:
            raise InstrumentError(
                self.name,
                f"Requested {volt:g} V exceeds the configured ±{self._max_source_voltage:g} V limit.",
            )
        from app.voltage_resolution import source_resolution, rounded_source_target
        if source_resolution(self) is not None:
            volt = rounded_source_target(self, volt, self.name, limit=self._max_source_voltage)
        with self.lock:
            # Bias and trigger in one write so the level is applied immediately.
            self._ddc_write(self._bias_command(volt) + "H0X")
            self._output_values[self.VOLT_OUTPUT] = volt

    # --------------------------------------------------------------- protection
    def set_current_compliance(self, current_a: float):
        current_a = self._validated_current_compliance(current_a)
        with self.lock:
            self._ddc_write(self._compliance_command(current_a))
            if self.is_output_enabled():
                # DC settings only take effect at the next trigger.
                self._ddc_write("H0X")
            self._init_curr_comp = current_a

    def apply_protection_settings(
        self,
        current_compliance_a: float,
        max_source_voltage_v: float,
    ) -> dict[str, object]:
        """Apply and verify live voltage-source limits without changing the level.

        The source range is chosen by the driver and is sent with the next
        ``B`` command; the instrument cannot report it back.
        """
        current_compliance_a = self._validated_current_compliance(current_compliance_a)
        max_source_voltage_v = self._validated_source_voltage_limit(max_source_voltage_v)
        self.recommended_current_range(current_compliance_a)
        with self.lock:
            old_compliance = self._init_curr_comp
            old_voltage_limit = self._max_source_voltage
            old_cached_range = self.cached_source_voltage_range_v
            try:
                self._q("U1X")  # drop stale errors (the SCPI driver sends *CLS)
                self.set_current_compliance(current_compliance_a)
                self.cached_source_voltage_range_v = None
                self._max_source_voltage = max_source_voltage_v
                self._program_source_range()
                return self.verify_protection_settings()
            except Exception:
                self._init_curr_comp = old_compliance
                self._max_source_voltage = old_voltage_limit
                self.cached_source_voltage_range_v = old_cached_range
                raise

    def _program_source_range(self) -> None:
        """Send the driver-chosen range now, keeping the present level.

        The range only travels inside a ``B`` command, so the present level is
        re-sent with the new range.  When the present level does not fit the
        new range (a limit lowered below a live output) nothing is sent and
        the range follows with the next in-limit setpoint instead.
        """
        operating = self.is_output_enabled()
        level = self.get_voltage_setpoint()
        if abs(level) > self._source_range()[1] * (1.0 + 1e-9):
            return
        self._ddc_write(self._bias_command(level) + ("H0X" if operating else ""))

    def refresh_source_voltage_range(self) -> float:
        """Publish the driver-chosen source range; nothing is sent to the instrument.

        ``cached_source_voltage_range_v`` is the range this driver programs
        with every ``B`` command, not an instrument readback (the 236 has none).
        """
        with self.lock:
            value = float(self._source_range()[1])
            self.cached_source_voltage_range_v = value
            self.cached_source_voltage_range_error = ""
            return value

    def read_protection_settings(self, include_trip: bool = True) -> dict[str, object]:
        with self.lock:
            try:
                current_compliance = float(self._q("U5X")[3:])
                match = re.search(r"L,(\d+)", self._q("U4X"))
                if not match:
                    raise ValueError("Unexpected U4X response (no compliance range)")
                code = int(match.group(1))
                if code > len(self.CURRENT_RANGES_A):
                    raise ValueError(f"Unexpected current range code {code}")
                source_voltage_range = float(self._source_range()[1])
            except Exception as ex:
                self.cached_source_voltage_range_v = None
                self.cached_source_voltage_range_error = str(ex)
                raise
            # Driver-chosen range (the 236 cannot report it); see _source_range.
            self.cached_source_voltage_range_v = source_voltage_range
            self.cached_source_voltage_range_error = ""
            autorange = code == 0
            # No verified compliance-trip indicator is known for the 236.
            return {
                "max_source_voltage_v": float(self._max_source_voltage),
                "source_voltage_range_v": source_voltage_range,
                "current_range_a": None if autorange else self.CURRENT_RANGES_A[code - 1],
                "current_autorange": autorange,
                "current_compliance_a": current_compliance,
                "current_compliance_tripped": None,
            }

    def verify_protection_settings(self) -> dict[str, object]:
        errors = self.read_instrument_errors()
        if errors:
            raise InstrumentError(self.name, "Keithley error word: " + "; ".join(errors))
        settings = self.read_protection_settings(include_trip=False)
        actual_compliance = float(settings["current_compliance_a"])
        actual_range = abs(float(settings["source_voltage_range_v"]))
        if not math.isclose(actual_compliance, self._init_curr_comp, rel_tol=0.02, abs_tol=1e-15):
            raise InstrumentError(
                self.name,
                f"Current compliance verification failed: requested {self._init_curr_comp:.6g} A, "
                f"instrument reports {actual_compliance:.6g} A.",
            )
        if actual_range * (1.0 + 1e-9) < self._max_source_voltage:
            raise InstrumentError(
                self.name,
                f"Voltage range verification failed: ±{self._max_source_voltage:g} V requested, "
                f"driver range is ±{actual_range:g} V.",
            )
        return settings

    def read_instrument_errors(self, maximum: int = 32) -> list[str]:
        """Read (and clear) the error status word; ``ERS`` + zeros means no error."""
        with self.lock:
            raw = self._q("U1X")
        digits = raw[3:] if raw.upper().startswith("ERS") else None
        if digits is not None and digits and set(digits) <= {"0"}:
            return []
        return [raw or "Unparseable empty error response"]
