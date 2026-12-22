"""USB control of the Mini-Circuits SSG-5N9G-RC through HIDAPI.

Uses sections 3.2, 3.6, 5.1, and 5.2.18 of the SSG Programming Manual,
23-Apr-26 (C3). Frequencies at the Python interface are in Hz and powers
are in dBm. Serialize access and use a with block for RF-off cleanup.
"""

import math
import hid


class MiniCircuitsSSG:
    """Control one SSG-5N9G-RC and verify RF-off when releasing USB."""

    def __init__(self, timeout_ms=1000):
        """Open the only USB source; response timeout is in milliseconds."""
        if type(timeout_ms) is not int or not 0 < timeout_ms < 2**31:
            raise ValueError("timeout_ms must be a positive 32-bit integer")
        self.timeout_ms = timeout_ms
        self.connection = None
        self._identified = False
        self._faulted = False
        devices = hid.enumerate(0x20CE, 0x0012)
        if not devices:
            raise OSError("No SSG USB device found")
        if len(devices) != 1:
            raise ValueError("Connect exactly one SSG USB source")

        self.connection = hid.device()
        try:
            self.connection.open_path(devices[0]["path"])
            self.model = self.respond(":MN?").removeprefix("MN=")
            if self.model != "SSG-5N9G-RC":
                raise ValueError(f"Expected SSG-5N9G-RC, got {self.model!r}")
            self.serial_number = self.respond(":SN?").removeprefix("SN=")
            if not self.serial_number:
                raise ValueError("Source returned an empty SCPI serial")
            # Some sources expose no USB serial descriptor; use SCPI then.
            usb_serial = devices[0]["serial_number"]
            if usb_serial and self.serial_number != usb_serial:
                raise ValueError(
                    "USB and SCPI serial numbers disagree: "
                    f"USB={usb_serial!r}, SCPI={self.serial_number!r}"
                )
            self._identified = True
            self.rf = False
            self.firmware = self.respond(":FIRMWARE?")

            # {{{ Intersect the reported limits with the guaranteed range.
            frequency_limits = []
            for limit in ["MIN", "MAX"]:
                fields = self.respond(f":FREQ:{limit}?").split()
                # Bare replies use MHz, like :FREQ? on firmware 2 112.
                value, unit = (
                    (fields[0], "MHz") if len(fields) == 1 else fields
                )
                frequency_limits.append(
                    float(value)
                    * {"hz": 1, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}[
                        unit.lower()
                    ]
                )
            power_limits = [
                float(self.respond(f":PWR:{limit}?"))
                for limit in ["MIN", "MAX"]
            ]
            if not all(
                math.isfinite(x) for x in frequency_limits + power_limits
            ):
                raise ValueError("Source returned nonfinite limits")
            self.frequency_limits = (
                max(5e9, frequency_limits[0]),
                min(9e9, frequency_limits[1]),
            )
            self.power_limits = (
                max(-50.0, power_limits[0]),
                min(20.0, power_limits[1]),
            )
            if any(
                lower >= upper
                for lower, upper in [self.frequency_limits, self.power_limits]
            ):
                raise ValueError("Source returned incompatible limits")
            # }}}
        except Exception as error:
            self.__exit__(type(error), error, error.__traceback__)
            raise

    def __enter__(self):
        """Return the open source for a block of instrument operations."""
        return self

    def __exit__(self, exception_type, exception_value, traceback):
        """Close the source and preserve any original operation failure."""
        try:
            self.close()
        except Exception as error:
            if exception_value is None:
                raise
            exception_value.add_note(f"Source cleanup also failed: {error}")

    def respond(self, command):
        """Send one ASCII command and read its 64-byte USB response.

        A failed exchange invalidates the session: a late response must not
        be mistaken for the reply to the next command. Close and reconnect.
        """
        if self.connection is None:
            raise RuntimeError("Source connection is closed")
        if self._faulted:
            raise RuntimeError("USB exchange failed; close and reconnect")
        payload = command.encode("ascii")
        if not 1 <= len(payload) <= 63 or any(
            x < 32 or x > 126 for x in payload
        ):
            raise ValueError("SCPI command must be 1–63 printable ASCII bytes")
        # {{{ HIDAPI needs report ID zero before the 64-byte device payload.
        #     Command code 42 carries SCPI for the SSG-xG series. Unnumbered
        #     input reports contain just the 64-byte device payload.
        report = b"\x00\x2a" + payload.ljust(63, b"\x00")
        try:
            if self.connection.write(report) != len(report):
                raise OSError("Incomplete SSG USB write")
            reply = bytes(self.connection.read(64, self.timeout_ms))
            if not reply:
                raise TimeoutError(f"No SSG response to {command!r}")
            if len(reply) != 64 or reply[0] != 42:
                raise OSError(f"Invalid SSG USB report for {command!r}")
            end = reply.index(0, 1)
            response = reply[1:end].decode("ascii").strip()
            if not response or any(
                ord(x) < 32 or ord(x) > 126 for x in response
            ):
                raise ValueError(f"Invalid SSG response to {command!r}")
            return response
        except Exception:
            self._faulted = True
            raise
        # }}}

    def write(self, command, accepted=("1",)):
        """Send a command and require one of its documented acknowledgments."""
        response = self.respond(command)
        if response not in accepted:
            raise RuntimeError(f"Source rejected {command!r}: {response!r}")

    @property
    def freq(self):
        """Read the frequency setting in Hz; the SCPI reply is in MHz."""
        frequency = float(self.respond(":FREQ?")) * 1e6
        if not math.isfinite(frequency):
            raise ValueError("Source returned a nonfinite frequency")
        return frequency

    @freq.setter
    def freq(self, frequency):
        """Set frequency in Hz, at the source's 1 Hz resolution."""
        frequency = float(frequency)
        if (
            not self.frequency_limits[0]
            <= frequency
            <= self.frequency_limits[1]
            or not frequency.is_integer()
        ):
            raise ValueError(
                f"Frequency must be whole Hz within {self.frequency_limits}"
            )
        # The manual gives both numeric and text frequency acknowledgments.
        self.write(f":FREQ:{frequency:.0f}Hz", ("1", "Frequency Set"))

    @property
    def power(self):
        """Read the output power setting in dBm."""
        power = float(self.respond(":PWR?"))
        if not math.isfinite(power):
            raise ValueError("Source returned a nonfinite power")
        return power

    @power.setter
    def power(self, power_dBm):
        """Set output power in dBm within the guaranteed operating range."""
        power_dBm = float(power_dBm)
        if not self.power_limits[0] <= power_dBm <= self.power_limits[1]:
            raise ValueError(f"Power must be within {self.power_limits} dBm")
        self.write(f":PWR:{power_dBm:g}")

    @property
    def rf(self):
        """Return True for RF on and False for RF off."""
        state = self.respond(":PWR:RF?")
        if state not in ["ON", "OFF"]:
            raise ValueError(f"Unexpected RF state: {state!r}")
        return state == "ON"

    @rf.setter
    def rf(self, enabled):
        """Enable or disable RF and verify the reported output state."""
        if type(enabled) is not bool:
            raise ValueError("RF state must be True or False")
        self.write(":PWR:RF:ON" if enabled else ":PWR:RF:OFF")
        if self.rf != enabled:
            raise RuntimeError("Source RF state did not match the command")

    def close(self):
        """Disable RF and close USB, reporting any unconfirmed shutdown."""
        if self.connection is None:
            return
        # {{{ Confirm RF off on a healthy session. On a faulted stream,
        #     try a raw RF-off write and report that it could not be verified.
        try:
            if self._identified:
                if self._faulted:
                    # A stale reply cannot confirm shutdown. Send RF off
                    # once, but require the caller to check the instrument.
                    self.connection.write(
                        b"\x00\x2a" + b":PWR:RF:OFF".ljust(63, b"\x00")
                    )
                    raise RuntimeError(
                        "USB session failed; RF-off is unconfirmed."
                        " Check the source output."
                    )
                self.rf = False
        except Exception as error:
            raise RuntimeError(
                "RF shutdown is unconfirmed. Check the source output."
            ) from error
        finally:
            connection, self.connection = self.connection, None
            connection.close()
        # }}}
