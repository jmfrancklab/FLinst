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

    progress emits an independent nddata snapshot and the requested count.
    result emits the final (possibly empty or incomplete) trace, after
    cleanup. It emits None only if trace allocation fails. failed includes
    acquisition and cleanup errors. Wait for QThread.finished before
    releasing this object or starting another sweep; never terminate it.
    A pending instrument call finishes or times out before cancellation.
    """

    progress = qt6c.Signal(object, int)
    result = qt6c.Signal(object)
    failed = qt6c.Signal(str)

    def __init__(
        self,
        start_Hz,
        stop_Hz,
        power_dBm,
        *,
        source_serial,
        prologix_ip,
        gpib_address,
        prologix_port=1234,
        points=101,
        settling_ms=10.0,
        parent=None,
    ):
        super().__init__(parent)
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
            "source_serial": source_serial,
            "prologix_ip": prologix_ip,
            "prologix_port": prologix_port,
            "gpib_address": gpib_address,
            "sensor_model_configured": "80401A",
            "frequency_resolution_Hz": 1.0,
            "meter_trigger": "TR2",
            "meter_averaging": "auto",
            "gpib_read_timeout_ms": 3000,
        }
        self.cancel = Event()

    def stop(self):
        """Request cancellation without touching any instrument."""
        self.cancel.set()

    def check_meter(self, meter, command=None):
        """Reject command, execution, and measurement errors (ESR bits 3–5)."""
        meter.write("*ESR?")
        response = meter.readline(complete=True)
        if (
            len(response) != 3
            or not response.isascii()
            or not response.isdigit()
        ):
            raise ValueError(f"Malformed meter status: {response!r}")
        status = int(response)
        if status > 255 or status & 0x38:
            context = f" after {command!r}" if command else ""
            raise ValueError(
                f"Gigatronics reported error status {status}{context}"
            )

    def run(self):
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
            # Empty serial means automatic selection and survives HDF5 storage.
            if self.settings["source_serial"] is None:
                data.get_prop("acq_params")["source_serial"] = ""
            data.set_prop(
                "started_utc", datetime.now(timezone.utc).isoformat()
            )
            data.set_prop("status", "in_progress")
            if self.cancel.is_set():
                return

            # {{{ Import drivers only when an explicitly requested sweep runs.
            from Instruments.minicircuits_ssg import MiniCircuitsSSG
            from Instruments.gpib_eth import prologix_connection
            from Instruments.gigatronics import gigatronics

            rf_status = "unconfirmed"
            source = MiniCircuitsSSG(self.settings["source_serial"])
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
                timeout=5,
            )
            connection.socket.sendall(b"++read_tmo_ms 3000\r")
            meter = gigatronics(connection, self.settings["gpib_address"])
            meter.write("TR0")
            meter.write("*IDN?")
            identification = meter.readline(complete=True)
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
            source.set_power(self.settings["power_dBm"])
            data.set_prop("source_power_readback_dBm", source.get_power())
            if not np.isclose(
                data.get_prop("source_power_readback_dBm"),
                self.settings["power_dBm"],
                atol=0.05,
                rtol=0,
            ):
                raise ValueError("Source power readback differs from request")
            # }}}

            for index, frequency in enumerate(self.frequencies):
                if self.cancel.is_set():
                    break
                source.set_freq(frequency)
                readback = source.get_freq()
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
                    source.set_rf(True)
                if self.cancel.wait(self.settings["settling_ms"] / 1000):
                    break
                meter.write("TR2")
                # Read once: read_power() retries could conceal a bad reading.
                response = meter.readline(complete=True)
                if (
                    re.fullmatch(
                        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
                        r"(?:[Ee][+-]?[0-9]+)?",
                        response.strip(),
                    )
                    is None
                ):
                    raise ValueError(
                        f"Malformed reflected power: {response!r}"
                    )
                power = float(response)
                if not np.isfinite(power) or power == -999.9:
                    raise ValueError(f"Invalid reflected power: {response!r}")
                self.check_meter(meter)
                data.data[index] = power
                count += 1
                self.progress.emit(data["frequency", :count].C, len(data.data))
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
                            else "cancelled"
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
