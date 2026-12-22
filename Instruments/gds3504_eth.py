"""GW Instek GDS-3504 acquisition over its Ethernet Socket Server."""

import math
import socket
from time import monotonic, sleep

import numpy as np
from pyspecdata import nddata


class GDS3504:
    """Use one socket and one channel per measurement session."""

    def __init__(self, ip, port, channel=1, timeout=5):
        if type(channel) is not int or channel not in range(1, 5):
            raise ValueError("Select scope channel 1 through 4")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Specify a positive finite timeout in seconds")
        self._channel = channel
        self.timeout = timeout
        self._ch = f":CHAN{channel}"
        self.socket = socket.create_connection((ip, port), timeout)
        try:
            self.identification = self._query("*IDN?")
            fields = [
                field.strip() for field in self.identification.split(",")
            ]
            if (
                len(fields) != 4
                or fields[0].upper() not in ("GW", "GW INSTEK", "GW-INSTEK")
                or fields[1] != "GDS-3504"
                or not all(fields)
            ):
                raise ValueError(f"Expected a GDS-3504: {self.identification}")
        except Exception:
            self.socket.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        self.socket.close()

    @property
    def channel(self):
        return self._channel

    def _remaining(self, deadline):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("GDS-3504 response deadline expired")
        return remaining

    def _write(self, command, deadline):
        self.socket.settimeout(self._remaining(deadline))
        self.socket.sendall((command + "\n").encode("ascii"))

    def _query(self, command, *, binary=False, deadline=None):
        if deadline is None:
            deadline = monotonic() + self.timeout
        data = bytearray()
        start = end = None
        try:
            self._write(command, deadline)
            while True:
                self.socket.settimeout(self._remaining(deadline))
                chunk = self.socket.recv(8192)
                if not chunk:
                    raise ConnectionError(
                        f"Scope disconnected during {command}"
                    )
                data.extend(chunk)
                if not binary:
                    if len(data) > 4096:
                        raise ValueError("Oversized scope text response")
                    if b"\n" in data:
                        if data.index(10) != len(data) - 1:
                            raise ValueError("Unexpected extra scope response")
                        return data.decode("ascii").strip()
                    continue

                # {{{ The ASCII preamble precedes #<digits><byte count>.
                if end is None:
                    marker = data.find(b"#")
                    if marker > 4096 or (marker < 0 and len(data) > 4096):
                        raise ValueError("Oversized waveform preamble")
                    if marker < 0 or len(data) < marker + 2:
                        continue
                    digits = data[marker + 1] - ord("0")
                    if not 1 <= digits <= 9:
                        raise ValueError("Invalid waveform block header")
                    start = marker + 2 + digits
                    if len(data) < start:
                        continue
                    length = data[marker + 2 : start]
                    if not length.isdigit() or not 0 < int(length) <= 50000:
                        raise ValueError("Invalid waveform byte count")
                    end = start + int(length)
                # }}}
                if len(data) > end:
                    tail = data[end:]
                    if tail == b"\r":
                        continue
                    if tail not in (b"\n", b"\r\n"):
                        raise ValueError("Invalid waveform terminator")
                    return data[:marker].decode("ascii"), data[start:end]
        except Exception:
            # A partial response cannot be associated with the next query.
            self.socket.close()
            raise

    def _set(self, command, value):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{command} requires a finite value")
        deadline = monotonic() + self.timeout
        # The GDS-3504 requires NR3 notation for the bandwidth limit.
        argument = value
        if command.endswith(":BWL") and not isinstance(value, str):
            argument = f"{value:.3E}"
        self._write(f"{command} {argument}", deadline)
        actual = self._query(command + "?", deadline=deadline)
        if isinstance(value, str):
            long_form = {"VOLT": "VOLTAGE", "SAMP": "SAMPLE"}.get(value)
            matches = actual.upper() in (value, long_form)
        else:
            matches = math.isclose(float(actual), value, rel_tol=1e-6)
        if not matches:
            raise ValueError(f"{command}: requested {value}, read {actual!r}")

    @property
    def volts_per_div(self):
        return float(self._query(self._ch + ":SCAL?"))

    @volts_per_div.setter
    def volts_per_div(self, value):
        self._set(self._ch + ":SCAL", float(value))

    @property
    def offset_V(self):
        return float(self._query(self._ch + ":POS?"))

    @offset_V.setter
    def offset_V(self, value):
        self._set(self._ch + ":POS", float(value))

    @property
    def seconds_per_div(self):
        return float(self._query(":TIM:SCAL?"))

    @seconds_per_div.setter
    def seconds_per_div(self, value):
        self._set(":TIM:SCAL", float(value))

    def configure(self, volts_per_div=0.01, offset_V=0, seconds_per_div=0.001):
        """Stop acquisition, then set and verify the CW detector settings."""
        self.stop()
        for command, value in [
            (self._ch + ":DISP", "ON"),
            (self._ch + ":IMP", 1e6),
            (self._ch + ":COUP", "DC"),
            (self._ch + ":PROB:TYP", "VOLT"),
            (self._ch + ":PROB:RAT", 1),
            (self._ch + ":INV", "OFF"),
            (self._ch + ":BWL", 20000000),
            (":TIM:MOD", "MAIN"),
            (":TIM:POS", 0),
            (":ACQ:INTER", "SINC"),
            (":ACQ:MOD", "SAMP"),
            (":TRIG:MOD", "AUTO"),
        ]:
            self._set(command, value)
        self.volts_per_div = volts_per_div
        self.offset_V = offset_V
        self.seconds_per_div = seconds_per_div

    def stop(self):
        self._write(":STOP", monotonic() + self.timeout)

    def waveform(self):
        """Capture after settling. Time is measured from the first sample."""
        deadline = monotonic() + self.timeout
        # {{{ STOP to RUN clears the ready flag (programming manual, p. 24).
        self._write(":STOP", deadline)
        self._write(":RUN", deadline)
        try:
            while True:
                state = self._query(
                    f":ACQ{self.channel}:STAT?", deadline=deadline
                )
                if state == "1":
                    break
                if state != "0":
                    raise ValueError(f"Invalid waveform readiness: {state!r}")
                sleep(min(0.01, self._remaining(deadline)))
        finally:
            if self.socket.fileno() != -1:
                self.stop()
        # }}}
        header, payload = self._query(
            f":ACQ{self.channel}:MEM?", binary=True, deadline=deadline
        )
        fields = dict(
            field.split(",", 1) for field in header.split(";") if "," in field
        )
        count = int(fields["Memory Length"])
        if len(payload) != 2 * count:
            raise ValueError("Waveform length differs from the memory length")
        if (
            fields["Source"] != f"CH{self.channel}"
            or fields["Vertical Units"] != "V"
            or fields["Horizontal Units"].upper() != "S"
            or fields["SincET Mode"].upper() != "REAL TIME"
            or float(fields["Probe"]) != 1
        ):
            raise ValueError(
                "Unexpected waveform channel, units, probe, or mode"
            )
        dt = float(fields["Sampling Period"])
        scale = float(fields["Vertical Scale"])
        offset = float(fields["Vertical Position"])
        if (
            not all(map(math.isfinite, (dt, scale, offset)))
            or min(dt, scale) <= 0
        ):
            raise ValueError("Invalid waveform scaling")
        # {{{ GDS-3000 programming manual (2024), pp. 26–27: 25 counts/div.
        codes = np.frombuffer(payload, dtype=">i2")
        data = nddata(codes / 25 * scale - offset, "t")
        data.setaxis("t", np.arange(count) * dt).set_units("t", "s")
        data.set_units("V").name(fields["Source"])
        data.set_prop(
            "clipped", bool(np.any((codes <= -125) | (codes >= 125)))
        )
        data.set_prop("waveform_header", fields)
        # }}}
        return data
