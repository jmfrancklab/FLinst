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
        prologix_ip,
        gpib_address,
        prologix_port=1234,
        points=101,
        settling_ms=10.0,
        parent=None,
    ):
        """Validate sweep settings and build the frequency grid."""
        super().__init__(parent)
        self.source = source
        if not 5e9 <= start_Hz < stop_Hz <= 9e9:
            raise ValueError("Specify increasing limits within 5–9 GHz")
        if not -50 <= power_dBm <= 20:
            raise ValueError("Specify source power within -50 to +20 dBm")
        if type(points) is not int or not 2 <= points <= 100001:
            raise ValueError("Specify 2–100001 sweep points")
        if not 0 <= settling_ms <= 10000:
            raise ValueError("Specify additional settling within 0–10000 ms")
        self.frequencies = np.rint(np.linspace(start_Hz, stop_Hz, points))
        if np.any(np.diff(self.frequencies) < 1):
            raise ValueError("Sweep points must be separated by at least 1 Hz")
        if not prologix_ip or type(gpib_address) is not int:
            raise ValueError("Configure the Prologix IP and GPIB address")
        if not 0 <= gpib_address <= 30:
            raise ValueError("GPIB address must be between 0 and 30")
        if type(prologix_port) is not int or not 1 <= prologix_port <= 65535:
            raise ValueError("Invalid Prologix TCP port")
        self.settings = {
            "start_Hz": float(start_Hz),
            "stop_Hz": float(stop_Hz),
            "power_dBm": float(power_dBm),
            "points": points,
            "settling_ms": float(settling_ms),
            "prologix_ip": prologix_ip,
            "prologix_port": prologix_port,
            "gpib_address": gpib_address,
            "sensor_model_configured": "80401A",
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

    def run(self):
        """Acquire one sweep and publish its final trace after RF cleanup."""
        source = meter = connection = data = None
        count = 0
        errors = []
        rf_status = "not_connected"
        started = monotonic()
        try:
            data = (
                nddata(np.full(len(self.frequencies), np.nan), "frequency")
                .setaxis("frequency", self.frequencies.copy())
                .set_units("frequency", "Hz")
                .set_units("dBm")
                .name("reflection")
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
                source.freq = frequency
                readback = source.freq
                if (
                    not np.isfinite(readback)
                    or abs(readback - frequency) > 0.5
                ):
                    raise ValueError("Source frequency readback mismatch")
                meter.write(f"AE FR {frequency:.0f} HZ")
                if self.cancel.is_set():
                    break
                if index == 0:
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
            errors.append(
                "\n".join([str(error)] + getattr(error, "__notes__", []))
            )
        finally:
            # {{{ Disable RF first; report every cleanup failure independently.
            for name, instrument in [
                ("Source", source),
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
                    errors.append(f"{name} cleanup failed: {error}")
            # }}}
            if data is not None:
                data = data["frequency", :count].C
                data.set_prop("complete", count == len(self.frequencies))
                data.set_prop(
                    "status",
                    (
                        "error"
                        if errors
                        else (
                            "complete"
                            if count == len(self.frequencies)
                            else "canceled"
                        )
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
