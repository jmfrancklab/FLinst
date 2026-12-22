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
SCOPE_SCALES = (0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5)


# SINGLE_USE_EXCEPTION Also used by the GUI to validate edits before capture.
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
        }
        if measurement == "Scope":
            if (
                not gds_ip
                or type(gds_port) is not int
                or not 1 <= gds_port <= 65535
            ):
                raise ValueError("Configure gds_ip and gds_port in active.ini")
            if channel not in (1, 2, 3, 4) or polarity not in (-1, 1):
                raise ValueError("Invalid scope channel or detector polarity")
            if not (
                SCOPE_SCALES[0] <= volts_per_div <= SCOPE_SCALES[-1]
                and np.isfinite(offset_V)
                and 1 <= observation_ms <= 1000
            ):
                raise ValueError(
                    "Invalid scope scale, offset, or observation time"
                )
            self.settings.update(
                gds_ip=gds_ip,
                gds_port=gds_port,
                channel=channel,
                volts_per_div=volts_per_div,
                offset_V=offset_V,
                observation_ms=observation_ms,
                detector_polarity=polarity,
                detector_model="HP 423A",
                impedance_ohm=1000000,
                coupling="DC",
                probe_ratio=1,
                bandwidth_Hz=20000000,
                acquisition_mode="sample",
                invert=False,
            )
        else:
            if not prologix_ip or type(gpib_address) is not int:
                raise ValueError("Configure the Prologix IP and GPIB address")
            if not 0 <= gpib_address <= 30:
                raise ValueError("GPIB address must be between 0 and 30")
            if (
                type(prologix_port) is not int
                or not 1 <= prologix_port <= 65535
            ):
                raise ValueError("Invalid Prologix TCP port")
            self.settings.update(
                prologix_ip=prologix_ip,
                prologix_port=prologix_port,
                gpib_address=gpib_address,
                sensor_model_configured="80401A",
                meter_trigger="TR2",
                meter_averaging="auto",
            )
        self.curve = curve
        if curve is not None:
            if (
                measurement != "Scope"
                or self.calibration
                or not curve.file_sha256
                or detector_id != curve.detector_id
            ):
                raise ValueError(
                    "Confirm the detector on the saved calibration."
                )
            expected = curve.raw[1].get_prop("acq_params")
            if any(
                self.settings[k] != expected[k]
                for k in (
                    "channel",
                    "volts_per_div",
                    "offset_V",
                    "observation_ms",
                    "detector_polarity",
                    "impedance_ohm",
                    "coupling",
                    "probe_ratio",
                    "bandwidth_Hz",
                    "acquisition_mode",
                    "invert",
                )
            ):
                raise ValueError("Scope settings differ from the calibration.")
            self.settings.update(
                calibration_sha256=curve.file_sha256, detector_id=detector_id
            )
        self.powers = [power_dBm]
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

    def run(self):
        self.acquire()

    def acquire(self):
        """Acquire one sweep and publish its final trace after RF cleanup."""
        source = meter = scope = connection = data = None
        scope_mode = self.settings["measurement"] == "Scope"
        count = 0
        errors = []
        rf_status = "not_connected"
        started = monotonic()
        converted = scales = None
        curves = self.curve.by_scale if self.curve is not None else None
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
            # {{{ Verify the selected measuring instrument before enabling RF.
            if scope_mode:
                from Instruments.gds3504_eth import GDS3504

                scope = GDS3504(
                    self.settings["gds_ip"],
                    self.settings["gds_port"],
                    self.settings["channel"],
                )
                data.set_prop("scope_identification", scope.identification)
                if self.curve is not None:
                    identity = self.curve.raw[1].get_prop(
                        "scope_identification"
                    )
                    saved = [x.strip() for x in identity.split(",")]
                    actual = [
                        x.strip() for x in scope.identification.split(",")
                    ]
                    if (
                        len(saved) < 3
                        or not saved[2]
                        or saved[:3] != actual[:3]
                        or scope.channel != self.settings["channel"]
                    ):
                        raise ValueError(
                            "Scope identity or channel differs "
                            "from calibration."
                        )
                scale = self.settings["volts_per_div"]
                ranges = SCOPE_SCALES
                if self.curve is not None:
                    ranges = sorted(curves) if curves else (scale,)
                offset = self.settings["offset_V"]
                observation_ms = self.settings["observation_ms"]
                timebase = observation_ms / 10000
                if not self.calibration and (self.curve is None or curves):
                    scales = np.empty(len(self.frequencies))
                scope.configure(scale, offset, timebase)
            else:
                from Instruments.gpib_eth import prologix_connection
                from Instruments.gigatronics import gigatronics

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
                    raise ValueError(
                        f"Expected an 8541C, got {identification!r}"
                    )
                data.set_prop("meter_identification", identification)
                # Firmware 4.12 selects sensor A with AP.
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
            # }}}

            # {{{ Update the source and sensor correction before each trigger.
            #     Commit a point only after both the reading and status pass.
            published = 0
            last_progress = monotonic()
            repeats = 3 if self.calibration else 1
            while count < data.data.size:
                if self.cancel.is_set():
                    break
                level, index = divmod(count // repeats, len(self.frequencies))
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
                for repeat in range(repeats):
                    if self.cancel.is_set():
                        return
                    if scope is not None:
                        # {{{ Find an unclipped range at this frequency.
                        #     A calibration can use only its measured scales.
                        previous_scale = scale
                        tried = set()
                        while True:
                            trace = scope.waveform()
                            header = trace.get_prop("waveform_header")
                            for field, requested, unit in (
                                ("Horizontal Scale", timebase, "s/div"),
                                ("Vertical Scale", scale, "V/div"),
                                ("Vertical Position", offset, "V"),
                            ):
                                actual = float(header[field])
                                if not np.isclose(
                                    actual, requested, rtol=1e-4, atol=1e-9
                                ):
                                    raise ValueError(
                                        f"{field} at {frequency / 1e9:.9g} "
                                        f"GHz: requested {requested:g} "
                                        f"{unit}, scope reported {actual:g} "
                                        f"{unit}. Check the timebase, voltage "
                                        "scale, and offset. Retry without "
                                        "changing the front panel."
                                    )
                            clipped = trace.get_prop("clipped")
                            step = 1
                            if not clipped:
                                # {{{ Average the centered time window.
                                #     The scope may return extra memory.
                                interval_ms = 1000 * float(
                                    header["Sampling Period"]
                                )
                                samples = round(observation_ms / interval_ms)
                                if not 1 <= samples <= len(trace.data):
                                    raise ValueError(
                                        f"Cannot average {observation_ms:g} "
                                        f"ms at {frequency / 1e9:.9g} GHz. "
                                        "Check the scope timebase and "
                                        "record length, then retry."
                                    )
                                start = (len(trace.data) - samples) // 2
                                value = (
                                    1000
                                    * trace.data[
                                        start : start + samples
                                    ].mean()
                                )
                                # }}}
                                if not np.isfinite(value):
                                    raise ValueError(
                                        "Invalid detector voltage. Check "
                                        "the channel for a stable DC trace."
                                    )
                                if not curves:
                                    break
                                curve = curves[scale]
                                converted[index] = curve.power_dBm(
                                    frequency, value
                                )
                                if np.isfinite(converted[index]):
                                    break
                                # {{{ Recheck a weak signal at a finer scale.
                                #     Never oscillate across a coverage gap.
                                freq = curve.coverage.getaxis("frequency")
                                hi = np.searchsorted(freq, frequency)
                                lo = hi if freq[hi] == frequency else hi - 1
                                bounds = curve.coverage.data[lo : hi + 1]
                                if not np.isfinite(bounds).all():
                                    break
                                if value * curve.polarity < max(bounds[:, 0]):
                                    step = -1
                                # }}}
                            if self.cancel.is_set():
                                return
                            tried.add(scale)
                            if step > 0:
                                target = next(
                                    (v for v in ranges if v > scale), None
                                )
                            else:
                                target = next(
                                    (v for v in reversed(ranges) if v < scale),
                                    None,
                                )
                            if target is None or (
                                not clipped and target in tried
                            ):
                                if not clipped:
                                    break
                                if self.curve is not None:
                                    hint = (
                                        "Lower the source power within the "
                                        "calibration range or recalibrate "
                                        "at a larger V/div."
                                    )
                                else:
                                    hint = (
                                        "Maximum scale reached. Reduce "
                                        "source power or adjust the offset."
                                    )
                                raise ValueError(
                                    f"CH{self.settings['channel']} waveform "
                                    f"clipped at {frequency / 1e9:.9g} GHz "
                                    f"({scale:g} V/div). {hint}"
                                )
                            scale = target
                            scope.volts_per_div = scale
                            if self.cancel.is_set():
                                return
                            scope.offset_V = offset
                            if self.cancel.is_set():
                                return
                        # }}}
                        if scales is not None:
                            scales[index] = scale
                        # {{{ Keep one scale within each detector region.
                        #     Resolve multiple clips here before restarting.
                        if self.calibration and scale != previous_scale:
                            if self.cancel.is_set():
                                return
                            restart = count > 0
                            if restart:
                                source.rf = False
                                data.data.fill(np.nan)
                                count = 0
                                self.readings.emit(self.reading_offset)
                            params = data.get_prop("acq_params")
                            params["volts_per_div"] = scale
                            self.ranging.emit(
                                f"Clipping at {frequency / 1e9:g} GHz. "
                                f"Retrying {self.powers[0]:g} to "
                                f"{self.powers[-1]:g} dBm at {scale:g} V/div."
                            )
                            if restart:
                                break
                        # }}}
                    else:
                        meter.write("TR2")
                        value = meter.read_power()
                        if not np.isfinite(value) or value in (-999.9, 9e40):
                            raise ValueError(
                                f"Invalid Gigatronics reading ({value:g}) "
                                f"at {frequency / 1e9:.9g} GHz, source "
                                f"{self.powers[level]:g} dBm. Check sensor A "
                                "and the RF path. With RF off, zero the "
                                "sensor in place before retrying."
                            )
                        self.check_meter(meter)
                    data.data[
                        (level, index, repeat) if self.calibration else index
                    ] = value
                    count += 1
                    if self.calibration:
                        self.readings.emit(self.reading_offset + count)
                    elif converted is not None and not curves:
                        converted[index] = self.curve.power_dBm(
                            frequency, value
                        )
                # {{{ Queue only points acquired since the last notification.
                #     Batch fast readings to give the GUI time to draw.
                if self.calibration:
                    continue
                now = monotonic()
                if count in (1, len(data.data)) or now - last_progress >= 0.1:
                    batch = data["frequency", published:count].C
                    if converted is not None:
                        batch.set_prop(
                            "power_dBm", converted[published:count].copy()
                        )
                    if scales is not None:
                        batch.set_prop("active_volts_per_div", scale)
                    self.progress.emit(batch, count)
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
                if scales is not None:
                    data.set_prop("scope_volts_per_div", scales[:count].copy())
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
        return data


# SINGLE_USE_EXCEPTION Also used when loading a saved reference grid.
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
    ranging = qt6c.Signal(str)

    def __init__(
        self,
        source,
        start_dBm,
        stop_dBm,
        step_dB,
        *,
        reference=None,
        auto_scale=False,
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
        self.reading_offset = 0
        self.regions = []
        if scope and auto_scale:
            # {{{ HP 423A at 7 GHz, zero offset, 20% headroom. Assign
            #     each interval to the scale for its higher power. Adjacent
            #     regions measure their shared endpoint on both scales.
            limits = [-16, -12, -9, -5, 1, 6, 12, 17]
            ranges = np.searchsorted(limits, powers[1:])
            edges = np.r_[0, np.flatnonzero(np.diff(ranges)) + 1, len(ranges)]
            for first, last in zip(edges[:-1], edges[1:]):
                self.regions.append(
                    (powers[first : last + 1], SCOPE_SCALES[ranges[first]])
                )
            # }}}
        del self.settings["power_dBm"]
        self.settings.update(
            start_dBm=start_dBm,
            stop_dBm=stop_dBm,
            step_dB=step_dB,
            repeats=3,
            stage="detector_voltage" if scope else "gigatronics_reference",
        )

    def run(self):
        if not self.regions:
            return super().run()
        for powers, scale in self.regions:
            if self.cancel.is_set():
                break
            self.powers = powers
            self.settings.update(
                start_dBm=float(powers[0]),
                stop_dBm=float(powers[-1]),
                volts_per_div=scale,
            )
            self.ranging.emit(
                f"Detector: {powers[0]:g} to {powers[-1]:g} dBm "
                f"at {scale:g} V/div"
            )
            raw = self.acquire()
            if raw is None or raw.get_prop("status") != "complete":
                break
            self.reading_offset += raw.data.size
