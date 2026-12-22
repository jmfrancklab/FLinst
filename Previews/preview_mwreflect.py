"""Offline MWreflect preview. Run python Previews/preview_mwreflect.py."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from pyspecdata import nddata


class PreviewMeter:
    def __init__(self, controller, address):
        self.command = ""

    def write(self, command):
        self.command = command

    def readline(self):
        if self.command == "*IDN?":
            return "GIGA-TRONICS,8541C,MOCK,PREVIEW"
        if self.command == "*ESR?":
            return "000"
        raise ValueError(f"Unexpected preview query {self.command!r}")

    def read_power(self):
        if self.command != "TR2":
            raise ValueError(f"Unexpected preview query {self.command!r}")
        return preview_power()

    def close(self):
        pass


def preview_power():
    loss = 0
    calibrating = window.calibration and window.calibration.isVisible()
    if source.rf_path != "Direct" and not calibrating:
        loss = 18 / (1 + ((source.freq - 7.5e9) / 75e6) ** 2)
    return source.power - loss


class PreviewScope:
    identification = "GW,GDS-3504,MOCK,PREVIEW"

    def __init__(self, ip, port, channel):
        self.channel = channel

    def configure(self, scale, offset, seconds_per_div):
        self.volts_per_div = scale
        self.offset_V = offset
        self.interval = 10 * seconds_per_div / 100

    def waveform(self):
        volts = -0.1 * 10 ** (preview_power() / 10)
        data = nddata(np.full(100, volts), "t")
        data.set_prop(
            "waveform_header",
            {
                "Sampling Period": self.interval,
                "Horizontal Scale": self.interval * 10,
                "Vertical Scale": self.volts_per_div,
                "Vertical Position": self.offset_V,
            },
        )
        data.set_prop(
            "clipped", abs(volts + self.offset_V) >= 5 * self.volts_per_div
        )
        return data

    def close(self):
        pass


if __name__ == "__main__":
    # Preview the working tree even when FLInst is installed.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from Instruments import microwave_reflection_gui as gui

    # SINGLE_USE_EXCEPTION Keep QApplication alive while building the window.
    app = gui.qt6w.QApplication(sys.argv)
    # SINGLE_USE_EXCEPTION The preview callbacks also read this source.
    source = SimpleNamespace(
        model="Mock SSG", serial_number="MOCK", firmware="PREVIEW", rf=False
    )
    with (
        patch.object(gui, "PROLOGIX_IP", "preview.invalid"),
        patch.object(gui, "GIGATRONICS_ADDRESS", 7),
        patch.object(gui, "GDS_IP", "preview.invalid"),
        patch.object(gui, "GDS_PORT", 12345),
        patch("Instruments.gds3504_eth.GDS3504", PreviewScope),
        patch("Instruments.gpib_eth.prologix_connection", return_value=Mock()),
        patch("Instruments.gigatronics.gigatronics", PreviewMeter),
        patch("socket.socket.connect", side_effect=RuntimeError("Mock only")),
    ):
        window = gui.ReflectionWindow(source)
        for check in window.checks.values():
            check.error = ""
        window.set_receivers()
        window.setWindowTitle("MWreflect — mock instrument preview")
        window.fig.suptitle("Mock instrument data", color="white")
        window.rf_path_combo.currentIndexChanged.connect(
            lambda: setattr(
                source, "rf_path", window.rf_path_combo.currentData()
            )
        )
        window.rf_path_combo.setCurrentIndex(
            window.rf_path_combo.findData("PE83CR006")
        )
        window.textbox1.setText("7")
        window.textbox2.setText("8")
        window.textbox_power.setText("-10")
        window.show()
        app.exec()
