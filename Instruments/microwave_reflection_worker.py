"""One reflection sweep, with instrument I/O confined to a Qt thread.

Meter commands follow the 8540C manual 30280, Rev. J, sections 3.13,
3.17.1, 3.19.1, 3.22, 3.27, and 3.30.2. Sensor calibration and zeroing
are bench prerequisites. No calibration or instrument reset is performed.
"""

from datetime import datetime, timezone
from threading import Event
from time import monotonic
import re
import numpy as np
import PySide6.QtCore as qt6c
from pyspecdata import nddata

# {{{ Share bench limits between the GUI and acquisition validation.
RF_PATHS = {
    "PE83CR006": (4e9, 8e9),
    "PE8403": (7e9, 12.4e9),
    "Direct": (5e9, 9e9),
}
POWER_LIMITS = {"Gigatronics": 20, "Scope": 17}


def validate_sweep(start_Hz, stop_Hz, power_dBm, rf_path, measurement):
    if rf_path not in RF_PATHS:
        raise ValueError("Select a circulator or direct source measurement")
    lower, upper = RF_PATHS[rf_path]
    lower, upper = max(5e9, lower), min(9e9, upper)
    if not lower <= start_Hz < stop_Hz <= upper:
        raise ValueError(
            f"Specify increasing limits within {lower / 1e9:g}–"
            f"{upper / 1e9:g} GHz for {rf_path}"
        )
    if measurement not in POWER_LIMITS:
        raise ValueError("Select a supported measurement device")
    maximum = POWER_LIMITS[measurement]
    if not -50 <= power_dBm <= maximum:
        raise ValueError(f"Specify source power within -50 to +{maximum} dBm")


# }}}


class ReflectionWorker(qt6c.QThread):
    """Create once per sweep; call stop() from the GUI to cancel.

    progress emits new points as an independent nddata batch and the running
    point count. The first and last points are published immediately.
    result emits the final (possibly empty or incomplete) trace, after
    cleanup. It emits None only if trace allocation fails. failed includes
    acquisition and cleanup errors. Wait for QThread.finished before
    releasing this object or starting another sweep; never terminate it.
    A pending instrument call finishes or times out before cancellation.
    The source belongs to main's with block. Turn RF off after each sweep;
    main closes USB after the worker finishes.
    """

    calibration = False
    progress = qt6c.Signal(object, int)
    result = qt6c.Signal(object)
    failed = qt6c.Signal(str)

    def __init__(
        self,
        source,
        start_Hz,
        stop_Hz,
        power_dBm,
        *,
        rf_path,
        prologix_ip=None,
        gpib_address=None,
        measurement="Gigatronics",
        prologix_port=1234,
        gds_ip=None,
        gds_port=None,
        channel=1,
        volts_per_div=0.01,
        offset_V=0,
        observation_ms=10,
        polarity=-1,
        curve=None,
        detector_id=None,
        points=101,
        settling_ms=10.0,
        parent=None,
    ):
        """Validate sweep settings and build the frequency grid."""
        super().__init__(parent)
        self.source = source
        validate_sweep(start_Hz, stop_Hz, power_dBm, rf_path, measurement)
        if type(points) is not int or not 2 <= points <= 100001:
            raise ValueError("Specify 2–100001 sweep points")
        if not 0 <= settling_ms <= 10000:
            raise ValueError("Specify additional settling within 0–10000 ms")
        self.frequencies = np.rint(np.linspace(start_Hz, stop_Hz, points))
        if np.any(np.diff(self.frequencies) < 1):
            raise ValueError("Sweep points must be separated by at least 1 Hz")
        self.settings = {
            "measurement": measurement,
            "rf_path": rf_path,
            "rated_start_Hz": RF_PATHS[rf_path][0],
            "rated_stop_Hz": RF_PATHS[rf_path][1],
            "allowed_start_Hz": max(5e9, RF_PATHS[rf_path][0]),
            "allowed_stop_Hz": min(9e9, RF_PATHS[rf_path][1]),
            "start_Hz": float(start_Hz),
            "stop_Hz": float(stop_Hz),
            "power_dBm": float(power_dBm),
            "points": points,
            "settling_ms": float(settling_ms),
            "frequency_resolution_Hz": 1.0,
            "meter_trigger": "TR2",
            "meter_averaging": "auto",
        }
        self.cancel = Event()

    def stop(self):
        """Request cancellation without touching any instrument."""
        self.cancel.set()

    def check_meter(self, meter, command=None):
        """Reject command, execution, and measurement errors (ESR bits 3–5)."""
        meter.write("*ESR?")
        response = meter.readline()
        if re.fullmatch("[0-9]{3}", response) is None:
            raise ValueError(f"Malformed meter status: {response!r}")
        status = int(response)
        if status > 255 or status & 0x38:
            context = f" after {command!r}" if command else ""
            raise ValueError(
                f"Gigatronics reported error status {status}{context}"
            )

    def read_meter(self, meter):
        meter.write("TR2")
        # A read_power() retry could conceal a bad reading.
        response = meter.readline(complete=True)
        if not response.isascii() or "_" in response:
            raise ValueError(f"Malformed reflected power: {response!r}")
        value = float(response)
        if not np.isfinite(value) or value in (-999.9, 9e40):
            raise ValueError(f"Invalid reflected power: {response!r}")
        self.check_meter(meter)
        return value

    def run(self):
        """Acquire one sweep and publish its final trace after RF cleanup."""
        source = meter = connection = data = None
        count = 0
        errors = []
        rf_status = "not_connected"
        started = monotonic()
        converted = None
        try:
            if self.curve is not None:
                converted = np.full(len(self.frequencies), np.nan)
            if self.calibration:
                data = (
                    nddata(
                        np.full(
                            (len(self.powers), len(self.frequencies), 3),
                            np.nan,
                        ),
                        ["source_power", "frequency", "repeat"],
                    )
                    .setaxis("source_power", self.powers)
                    .set_units("source_power", "dBm")
                    .setaxis("repeat", np.arange(1, 4))
                    .name(
                        "detector_readings"
                        if scope_mode
                        else "reference_readings"
                    )
                )
            else:
                data = nddata(
                    np.full(len(self.frequencies), np.nan), "frequency"
                )
                data.name(
                    "detector_voltage"
                    if scope_mode
                    else (
                        "source_power"
                        if self.settings["rf_path"] == "Direct"
                        else "reflection"
                    )
                )
            data.setaxis("frequency", self.frequencies.copy())
            data.set_units("frequency", "Hz").set_units(
                "mV" if scope_mode else "dBm"
            )
            data.set_prop("acq_params", self.settings.copy())
            data.set_prop(
                "started_utc", datetime.now(timezone.utc).isoformat()
            )
            data.set_prop("status", "in_progress")
            if self.cancel.is_set():
                return

            # {{{ Open the controller and identify the bench meter before
            #     changing source settings or enabling RF.
            from Instruments.gpib_eth import prologix_connection
            from Instruments.gigatronics import gigatronics

            source = self.source
            rf_status = "off"
            data.set_prop(
                "source_identification",
                {
                    "model": source.model,
                    "serial": source.serial_number,
                    "firmware": source.firmware,
                },
            )
            if self.cancel.is_set():
                return
            connection = prologix_connection(
                self.settings["prologix_ip"],
                self.settings["prologix_port"],
            )
            meter = gigatronics(connection, self.settings["gpib_address"])
            meter.write("TR0")
            meter.write("*IDN?")
            identification = meter.readline()
            fields = identification.split(",")
            if len(fields) != 4 or fields[:2] != ["GIGA-TRONICS", "8541C"]:
                raise ValueError(f"Expected an 8541C, got {identification!r}")
            data.set_prop("meter_identification", identification)
            # }}}

            # {{{ Select raw CW sensor A power with a fresh automatic average.
            #     The 8541C firmware 4.12 rejects CH 1 EN; AP selects sensor A.
            for command in [
                "AP",
                "CW A",
                "LG",
                "RL0",
                "AE OF0",
                "AE FA",
            ]:
                if self.cancel.is_set():
                    return
                meter.write(command)
                self.check_meter(meter, command)
            source.power = self.settings["power_dBm"]
            data.set_prop("source_power_readback_dBm", source.power)
            if not np.isclose(
                data.get_prop("source_power_readback_dBm"),
                self.settings["power_dBm"],
                atol=0.05,
                rtol=0,
            ):
                raise ValueError("Source power readback differs from request")
            # }}}

            # {{{ Update the source and sensor correction before each trigger.
            #     Commit a point only after both the reading and status pass.
            published = 0
            last_progress = monotonic()
            for index, frequency in enumerate(self.frequencies):
                if self.cancel.is_set():
                    break
                if index == 0:
                    source.power = self.powers[level]
                    readback = source.power
                    if not self.calibration:
                        data.set_prop("source_power_readback_dBm", readback)
                    if not np.isclose(
                        readback, self.powers[level], atol=0.05, rtol=0
                    ):
                        raise ValueError(
                            "Source power readback differs from request"
                        )
                frequency = self.frequencies[index]
                source.freq = frequency
                readback = source.freq
                if (
                    not np.isfinite(readback)
                    or abs(readback - frequency) > 0.5
                ):
                    raise ValueError("Source frequency readback mismatch")
                if meter is not None:
                    meter.write(f"AE FR {frequency:.0f} HZ")
                if self.cancel.is_set():
                    break
                if count == 0:
                    rf_status = "unconfirmed"
                    source.rf = True
                if self.cancel.wait(self.settings["settling_ms"] / 1000):
                    break
                meter.write("TR2")
                power = meter.read_power()
                if power == -999.9:
                    raise ValueError("Gigatronics returned invalid power")
                self.check_meter(meter)
                data.data[index] = power
                count += 1
                # {{{ Queue only points acquired since the last notification.
                #     Batch fast readings to give the GUI time to draw.
                now = monotonic()
                if count in (1, len(data.data)) or now - last_progress >= 0.1:
                    self.progress.emit(
                        data["frequency", published:count].C, count
                    )
                    published = count
                    last_progress = now
                # }}}
            # }}}
        except Exception as error:
            errors.extend([str(error), *getattr(error, "__notes__", [])])
            if isinstance(error, OSError):
                errors.append(
                    "Check the source USB connection and the receiver's "
                    "Ethernet connection. Verify the address and port in "
                    "active.ini before retrying."
                )
        finally:
            # {{{ Disable RF first; report every cleanup failure independently.
            for name, instrument in [
                ("Source", source),
                ("Scope", scope),
                ("Meter", meter),
                ("Prologix", connection),
            ]:
                if instrument is None:
                    continue
                try:
                    if name == "Source":
                        try:
                            source.rf = False
                        except Exception:
                            # A failed USB exchange needs close()'s raw
                            # RF-off attempt before the session is released.
                            source.close()
                            raise
                    else:
                        instrument.close()
                    if name == "Source":
                        rf_status = "off"
                except Exception as error:
                    if name == "Source":
                        rf_status = "unconfirmed"
                        errors.append(
                            "Verify RF is off at the source before handling "
                            "the RF connection."
                        )
                    errors.append(f"{name} cleanup failed: {error}")
            # }}}
            if data is not None:
                complete = count == data.data.size
                if not self.calibration:
                    data = data["frequency", :count].C
                if converted is not None:
                    power = converted[:count].copy()
                    data.set_prop("power_dBm", power)
                    data.set_prop("invalid_points", int(np.isnan(power).sum()))
                data.set_prop("complete", complete)
                data.set_prop(
                    "status",
                    (
                        "error"
                        if errors
                        else ("complete" if complete else "canceled")
                    ),
                )
                data.set_prop("rf_status", rf_status)
                data.set_prop("errors", "\n".join(errors))
                data.set_prop(
                    "finished_utc", datetime.now(timezone.utc).isoformat()
                )
                data.set_prop("elapsed_s", monotonic() - started)
            self.result.emit(data)
            if errors:
                self.failed.emit("\n".join(errors))


def reference_powers(start_dBm, stop_dBm, step_dB):
    values = np.array([start_dBm, stop_dBm, step_dB]) * 10
    if not np.all(np.isfinite(values)) or not np.allclose(
        values, np.rint(values), rtol=0, atol=1e-8
    ):
        raise ValueError("Enter powers and step in increments of 0.1 dB.")
    if not -50 <= start_dBm < stop_dBm <= POWER_LIMITS["Scope"]:
        raise ValueError("Enter increasing powers within −50 to +17 dBm.")
    if not 0.1 <= step_dB <= stop_dBm - start_dBm + 1e-8:
        raise ValueError("Enter a positive step within the power span.")
    first, last, step = np.rint(values).astype(int)
    if (last - first) % step:
        raise ValueError("The power step must land on the stop power.")
    return np.arange(first, last + 1, step) / 10


class CalibrationWorker(ReflectionWorker):
    """Acquire three readings per cell of the direct-source grid."""

    calibration = True
    readings = qt6c.Signal(int)

    def __init__(
        self,
        source,
        start_dBm,
        stop_dBm,
        step_dB,
        *,
        reference=None,
        **settings,
    ):
        scope = reference is not None
        if scope:
            identity = reference.get_prop("source_identification")
            if (source.model, source.serial_number) != (
                identity["model"],
                identity["serial"],
            ):
                raise ValueError(
                    "Source model or serial differs from the reference."
                )
        powers = reference_powers(start_dBm, stop_dBm, step_dB)
        super().__init__(
            source,
            5e9,
            9e9,
            start_dBm,
            rf_path="Direct",
            measurement="Scope" if scope else "Gigatronics",
            **settings,
        )
        if scope and not (
            reference.get_prop("status") == "complete"
            and np.array_equal(
                reference.getaxis("frequency"), self.frequencies
            )
            and np.array_equal(reference.getaxis("source_power"), powers)
        ):
            raise ValueError(
                "A complete reference on the same grid is required."
            )
        self.powers = powers
        del self.settings["power_dBm"]
        self.settings.update(
            start_dBm=start_dBm,
            stop_dBm=stop_dBm,
            step_dB=step_dB,
            repeats=3,
            stage="detector_voltage" if scope else "gigatronics_reference",
        )
