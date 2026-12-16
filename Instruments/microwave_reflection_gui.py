"""Standalone reflection GUI, based on microwave_tuning_gui.

The MWtune layout originated with Eli Bendersky and Ondrej Holesovsky
under a public-domain license.
"""

import sys
import configparser
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
import PySide6.QtCore as qt6c
import PySide6.QtWidgets as qt6w
import PySide6.QtGui as qt6g
import matplotlib.backends.backend_qtagg as mqt6ag
from matplotlib.figure import Figure
from matplotlib.ticker import AutoLocator
from Instruments.microwave_reflection_worker import (
    RF_PATHS,
    POWER_LIMITS,
    validate_sweep,
)

# {{{ Read connections from the working directory, as MWtune does, without
#     importing SpinCore. Missing settings leave acquisition disabled.
config = configparser.ConfigParser(interpolation=None)
config.read("active.ini")
PROLOGIX_IP = (
    config.get("network_params", "prologix_ip", fallback="").strip() or None
)
PROLOGIX_PORT = config.getint("network_params", "prologix_port", fallback=1234)
GIGATRONICS_ADDRESS = config.getint(
    "network_params", "gigatronics_address", fallback=None
)
# }}}


class SamplingSpinBox(qt6w.QDoubleSpinBox):
    """Clamp typed out-of-range values instead of Qt's fallback minimum."""

    def fixup(self, text):
        value, valid = self.locale().toDouble(text)
        if not valid or not isfinite(value):
            value = self.value()
        value = max(self.minimum(), min(self.maximum(), value))
        return self.textFromValue(value)


class ReflectionWindow(qt6w.QMainWindow):
    def __init__(self, source, parent=None):
        self.source = source
        qt6w.QMainWindow.__init__(self, parent)
        self.setWindowTitle("MWreflect — resonator reflection")
        self.setGeometry(20, 20, 1500, 800)
        self.worker = None
        self.data = None
        self.traces = []
        self.repeating = False
        self.closing = False
        self.acquisition_error = ""
        self.repeat_timer = qt6c.QTimer(self)
        self.repeat_timer.setSingleShot(True)
        self.repeat_timer.timeout.connect(self.on_recapture)
        self.sweep_clock = qt6c.QElapsedTimer()
        self.last_elapsed = None
        self.elapsed_timer = qt6c.QTimer(self)
        self.elapsed_timer.setInterval(100)
        self.elapsed_timer.timeout.connect(self.update_elapsed)

        # {{{ Keep text readable on the dark background on every platform.
        palette = self.palette()
        for role in [
            qt6g.QPalette.Window,
            qt6g.QPalette.Base,
            qt6g.QPalette.Button,
            qt6g.QPalette.ToolTipBase,
        ]:
            palette.setColor(role, qt6g.QColor("#202020"))
        for role in [
            qt6g.QPalette.WindowText,
            qt6g.QPalette.Text,
            qt6g.QPalette.ButtonText,
            qt6g.QPalette.ToolTipText,
            qt6g.QPalette.PlaceholderText,
        ]:
            palette.setColor(role, qt6g.QColor("white"))
        self.setPalette(palette)
        self.setAutoFillBackground(True)
        # }}}

        self.create_menu()
        self.create_main_frame()
        self.create_status_bar()
        self.on_setup_change()
        self.measurement_combo.setFocus()

    @property
    def settings_error(self):
        if self.rf_path_combo.currentData() is None:
            return "Select a circulator or direct source measurement."
        if not self.textbox_power.hasAcceptableInput():
            maximum = POWER_LIMITS[self.measurement_combo.currentData()]
            return f"Enter source power within -50 to +{maximum} dBm."
        if not all(
            w.hasAcceptableInput() for w in [self.textbox1, self.textbox2]
        ):
            return "Enter frequency limits within 5–9 GHz."
        try:
            validate_sweep(
                float(self.textbox1.text()) * 1e9,
                float(self.textbox2.text()) * 1e9,
                float(self.textbox_power.text()),
                self.rf_path_combo.currentData(),
                self.measurement_combo.currentData(),
            )
        except ValueError as error:
            return str(error)
        if self.measurement_combo.currentData() == "Scope":
            return "Scope acquisition is not available yet."
        if not PROLOGIX_IP or GIGATRONICS_ADDRESS is None:
            return "Set Prologix IP and GPIB address in active.ini."
        return ""

    def on_setup_change(self):
        scope = self.measurement_combo.currentData() == "Scope"
        self.scope_box.setVisible(scope)
        maximum = POWER_LIMITS[self.measurement_combo.currentData()]
        self.textbox_power.validator().setTop(maximum)
        self.textbox_power.setToolTip(
            f"Allowed: -50 to +{maximum} dBm. "
            "Rounded to the nearest 0.1 dBm. Choose a suitable bench power."
        )
        rf_path = self.rf_path_combo.currentData()
        if rf_path is None:
            self.band_label.setText("Select an RF path before acquisition.")
        else:
            lower, upper = RF_PATHS[rf_path]
            label = "Source" if rf_path == "Direct" else "Circulator"
            self.band_label.setText(
                f"{label} band: {lower / 1e9:g}–{upper / 1e9:g} GHz; "
                f"allowed sweep: {max(5, lower / 1e9):g}–"
                f"{min(9, upper / 1e9):g} GHz."
            )
        self.regen_plots()
        self.on_textchange()

    def on_textchange(self):
        self.on_sampling_edit()
        self.update_controls()
        self.status_text.setText(self.settings_error or "Ready to acquire.")
        # Only change the displayed limits when both entries are valid.
        if not all(
            w.hasAcceptableInput() for w in [self.textbox1, self.textbox2]
        ):
            return
        lower = float(self.textbox1.text())
        upper = float(self.textbox2.text())
        if lower >= upper:
            return
        if (
            not any(len(line.get_xdata()) for line in self.trace_lines)
            and self.worker is None
        ):
            self.axes.set_xlim(lower, upper)
            self.canvas.draw_idle()

    def on_sampling_edit(self):
        if not all(
            w.hasAcceptableInput() for w in [self.textbox1, self.textbox2]
        ):
            return
        span = round(float(self.textbox2.text()) * 1e9) - round(
            float(self.textbox1.text()) * 1e9
        )
        if span < 1:
            return
        # {{{ Preserve both endpoints and show the achievable mean step.
        #     Source frequencies are rounded to whole Hz by the worker.
        with (
            qt6c.QSignalBlocker(self.spinbox_points),
            qt6c.QSignalBlocker(self.spinbox_step),
        ):
            self.spinbox_points.setMaximum(min(100001, span + 1))
            if self.sender() is self.spinbox_step:
                self.spinbox_points.setValue(
                    round(span / self.spinbox_step.value()) + 1
                )
            self.spinbox_step.setRange(max(1, span / 100000), span)
            self.spinbox_step.setValue(
                span / (self.spinbox_points.value() - 1)
            )
        # }}}

    def on_power_edit(self):
        if self.textbox_power.hasAcceptableInput():
            self.textbox_power.setText(
                f"{float(self.textbox_power.text()):.1f}"
            )

    def update_controls(self):
        busy = self.worker is not None or self.repeating or self.closing
        valid_range = all(
            w.hasAcceptableInput() for w in [self.textbox1, self.textbox2]
        ) and float(self.textbox1.text()) < float(self.textbox2.text())
        valid = not self.settings_error
        self.draw_button.setEnabled(valid and not busy)
        self.repeat_button.setEnabled(valid and not busy)
        for control in [
            self.save_data_button,
            self.save_plot_button,
            self.plot_save_action,
            self.reset_screen_button,
        ]:
            control.setEnabled(bool(self.traces) and not busy)
        self.stop_button.setEnabled(
            self.repeating
            or (self.worker is not None and not self.worker.cancel.is_set())
        )
        for w in [
            self.textbox1,
            self.textbox2,
            self.textbox_power,
            self.spinbox_points,
            self.spinbox_step,
            self.spinbox_settling,
            self.mpl_toolbar,
            self.canvas,
            self.measurement_combo,
            self.rf_path_combo,
        ]:
            w.setEnabled(not busy)
        self.spinbox_step.setEnabled(valid_range and not busy)

    def on_reset_screen(self):
        if self.worker is not None or self.repeating:
            return
        self.traces.clear()
        self.data = None
        self.last_elapsed = None
        self.progress_bar.setValue(0)
        self.update_elapsed()
        self.axes.set_xlim(5, 9)
        self.axes.set_ylim(0, 1)
        self.mpl_toolbar.update()
        self.regen_plots()
        self.on_textchange()
        if not self.acquisition_error:
            self.status_text.setText(
                "Screen cleared; retained traces removed."
            )

    def save_file(self, kind):
        if self.worker is not None or self.repeating or not self.traces:
            return
        title, file_filter, suffixes = {
            "data": ("Save Data", "HDF5 (*.h5 *.hdf5)", [".h5", ".hdf5"]),
            "plot": ("Save Plot", "PNG (*.png)", [".png"]),
        }[kind]
        filename, _ = qt6w.QFileDialog.getSaveFileName(
            self,
            title,
            "",
            file_filter,
            options=qt6w.QFileDialog.DontConfirmOverwrite,
        )
        if not filename:
            return
        destination = Path(filename)
        if destination.suffix.lower() not in suffixes:
            destination = Path(str(destination) + suffixes[0])
        if destination.exists():
            answer = qt6w.QMessageBox.question(
                self,
                "Replace existing file?",
                f"Replace {destination}?",
                qt6w.QMessageBox.Yes | qt6w.QMessageBox.No,
                qt6w.QMessageBox.No,
            )
            if answer != qt6w.QMessageBox.Yes:
                return
        try:
            # {{{ Replace the destination only after the whole export succeeds.
            with TemporaryDirectory(
                prefix=".mwreflect-", dir=destination.parent
            ) as directory:
                temporary = Path(directory) / destination.name
                if kind == "data":
                    for index, data in enumerate(self.traces, start=1):
                        data.C.name(f"sweep_{index:03d}").hdf5_write(
                            temporary.name, directory=directory
                        )
                else:
                    self.fig.savefig(
                        temporary,
                        format="png",
                        dpi=self.dpi,
                        facecolor=self.axes.get_facecolor(),
                        transparent=False,
                    )
                temporary.replace(destination)
            # }}}
        except Exception as error:
            qt6w.QMessageBox.warning(self, title + " failed", str(error))
            return
        self.statusBar().showMessage(f"Saved {destination}", 5000)

    def on_repeat(self):
        if not self.repeat_button.isEnabled():
            return
        self.repeating = True
        self.on_recapture()

    def on_recapture(self):
        if self.worker is not None or self.closing:
            return
        try:
            self.on_power_edit()
            if self.settings_error:
                raise ValueError(self.settings_error)
            from Instruments.microwave_reflection_worker import (
                ReflectionWorker,
            )

            worker = ReflectionWorker(
                self.source,
                float(self.textbox1.text()) * 1e9,
                float(self.textbox2.text()) * 1e9,
                float(self.textbox_power.text()),
                rf_path=self.rf_path_combo.currentData(),
                measurement=self.measurement_combo.currentData(),
                prologix_ip=PROLOGIX_IP,
                prologix_port=PROLOGIX_PORT,
                gpib_address=GIGATRONICS_ADDRESS,
                points=int(self.spinbox_points.value()),
                settling_ms=self.spinbox_settling.value(),
                parent=self,
            )
        except (ValueError, ImportError) as error:
            self.repeating = False
            self.update_controls()
            self.status_text.setText(f"Cannot start sweep: {error}")
            return
        self.worker = worker
        self.data = None
        self.acquisition_error = ""
        self.sweep_clock.start()
        self.elapsed_timer.start()
        self.update_elapsed()
        self.progress_bar.setRange(0, int(self.spinbox_points.value()))
        self.progress_bar.setValue(0)
        self.axes.set_xlim(
            float(self.textbox1.text()), float(self.textbox2.text())
        )
        self.axes.set_autoscaley_on(True)
        self.mpl_toolbar.update()
        self.regen_plots()
        self.status_text.setText("Connecting instruments; preparing sweep…")
        worker.progress.connect(self.on_progress)
        worker.result.connect(self.set_trace)
        worker.failed.connect(self.on_failure)
        worker.finished.connect(self.on_finished)
        self.update_controls()
        worker.start()

    def on_stop(self):
        self.repeating = False
        self.repeat_timer.stop()
        if self.worker is not None:
            self.worker.stop()
            self.status_text.setText(
                "Stopping — waiting for instrument I/O and RF-off cleanup…"
            )
        self.update_controls()

    @qt6c.Slot(object, int)
    def on_progress(self, data, requested):
        self.set_trace(data)
        self.progress_bar.setValue(len(data.data))
        if not self.worker.cancel.is_set():
            self.status_text.setText(
                f"Acquiring: {len(data.data)} / {requested} points"
            )

    @qt6c.Slot(object)
    def set_trace(self, data):
        # Keep at most six traces, including the current partial sweep.
        if data is not None and len(data.data):
            if self.traces and self.traces[-1] is self.data:
                self.traces[-1] = data
            else:
                self.traces.append(data)
                self.traces = self.traces[-6:]
        self.data = data
        self.regen_plots()

    def update_elapsed(self):
        if self.worker is not None:
            message = f"Sweep: {self.sweep_clock.elapsed() / 1000:.1f} s"
            if self.last_elapsed is not None:
                message += f" | Last: {self.last_elapsed:.1f} s"
        elif self.last_elapsed is not None:
            message = f"Last sweep: {self.last_elapsed:.1f} s"
        else:
            message = "Sweep: —"
        self.elapsed_text.setText(message)

    @qt6c.Slot(str)
    def on_failure(self, message):
        self.acquisition_error = message

    @qt6c.Slot()
    def on_finished(self):
        # Keep the worker alive and controls locked until cleanup has finished.
        self.worker.deleteLater()
        self.worker = None
        self.elapsed_timer.stop()
        self.last_elapsed = (
            self.data.get_prop("elapsed_s")
            if self.data is not None
            else self.sweep_clock.elapsed() / 1000
        )
        self.update_elapsed()
        if (
            self.acquisition_error
            or self.data is None
            or self.data.get_prop("status") != "complete"
        ):
            self.repeating = False
        if self.acquisition_error:
            self.status_text.setText(
                "Sweep failed — retained data may be incomplete. "
                + self.acquisition_error
            )
            # A failed shutdown must remain visible, including during close.
            self.closing = False
            qt6w.QMessageBox.warning(
                self, "MWreflect acquisition failed", self.acquisition_error
            )
        elif self.data is not None:
            count = len(self.data.data)
            if self.data.get_prop("status") == "complete":
                message = f"Complete: {count} points. RF off."
            else:
                message = f"Stopped: {count} points retained (incomplete)."
                if self.data.get_prop("rf_status") == "off":
                    message += " RF off."
            self.status_text.setText(message)
        self.update_controls()
        if self.closing:
            self.close()
        elif self.repeating:
            # Yield to queued Stop/close events before starting another worker.
            self.repeat_timer.start(0)

    def closeEvent(self, event):
        self.on_stop()
        if self.worker is not None:
            self.closing = True
            event.ignore()
            return
        event.accept()

    def regen_plots(self):
        rf_path = self.rf_path_combo.currentData()
        measurement = self.measurement_combo.currentData()
        traces = [
            data
            for data in self.traces
            if data.get_prop("acq_params")["rf_path"] == rf_path
            and data.get_prop("acq_params")["measurement"] == measurement
        ]
        label = "Reflected power / dBm"
        if measurement == "Scope":
            label = "Detector voltage / mV"
        elif rf_path == "Direct":
            label = "Source power / dBm"
        self.axes.set_ylabel(label, color="white")
        self.axes.grid(self.grid_cb.isChecked())
        self.minimum_marker.set_data([], [])
        self.minimum_text.set_text("")
        for line in self.trace_lines[: len(self.trace_lines) - len(traces)]:
            line.set_data([], [])
        if traces:
            self.axes.yaxis.set_major_locator(AutoLocator())
            lower = min(d.getaxis("frequency")[0] for d in traces) / 1e9
            upper = max(d.getaxis("frequency")[-1] for d in traces) / 1e9
            if self.worker is not None:
                lower = min(lower, self.worker.settings["start_Hz"] / 1e9)
                upper = max(upper, self.worker.settings["stop_Hz"] / 1e9)
            if lower < upper:
                self.axes.set_xlim(lower, upper)
            for index, data in enumerate(traces):
                line = self.trace_lines[index - len(traces)]
                line.set_data(data.getaxis("frequency") / 1e9, data.data)
                line.set_alpha(
                    1
                    if index == len(traces) - 1
                    else 0.5 * (index + 1) / len(traces)
                )
                line.set_linestyle(
                    "--"
                    if data.get_prop("status") in ["canceled", "error"]
                    else "-"
                )
            self.axes.relim()
            self.axes.autoscale_view(scalex=False)
            for data in reversed(traces):
                if rf_path == "Direct":
                    break
                if data.get_prop("status") != "complete":
                    continue
                frequency = data.getaxis("frequency") / 1e9
                index = data.data.argmin()
                power = data.data[index]
                self.minimum_marker.set_data([frequency[index]], [power])
                label = (
                    f"Latest complete minimum: {frequency[index]:.9g} GHz, "
                    f"{power:.3f} dBm"
                )
                if index in [0, len(frequency) - 1]:
                    label += " (endpoint; resonance unresolved)"
                self.minimum_text.set_text(label)
                break
        else:
            self.axes.set_yticks([])
            self.axes.set_ylim(0, 1, auto=True)
        self.canvas.draw_idle()

    def create_main_frame(self):
        self.main_frame = qt6w.QWidget()
        self.dpi = 100
        self.fig = Figure((5.0, 4.0), dpi=self.dpi, layout="constrained")
        self.canvas = mqt6ag.FigureCanvasQTAgg(self.fig)
        self.canvas.setParent(self.main_frame)
        # {{{ Match MWtune's transparent figure and navigation toolbar.
        self.fig.set_facecolor("none")
        self.canvas.setStyleSheet("background-color:transparent;")
        self.axes = self.fig.add_subplot(111)
        self.axes.set_xlabel("Frequency / GHz", color="white")
        self.axes.set_ylabel("Reflected power / dBm", color="white")
        self.axes.set_facecolor("#202020")
        self.axes.tick_params(colors="white", grid_color="#606060")
        for spine in self.axes.spines.values():
            spine.set_color("white")
        self.axes.set_xlim(5, 9)
        self.axes.set_yticks([])  # There are no measured powers yet.
        self.trace_lines = [
            self.axes.plot([], [], ".-", color="#70d6ff")[0] for _ in range(6)
        ]
        (self.minimum_marker,) = self.axes.plot([], [], "o", color="#ffdd66")
        self.minimum_text = self.axes.text(
            0.02,
            0.98,
            "",
            transform=self.axes.transAxes,
            va="top",
            color="white",
        )
        self.mpl_toolbar = mqt6ag.NavigationToolbar2QT(
            self.canvas, self.main_frame
        )
        for action in self.mpl_toolbar.actions():
            if action.text() == "Save":
                self.plot_save_action = action
                action.triggered.disconnect()
                action.triggered.connect(lambda: self.save_file("plot"))
                action.setToolTip("Save the displayed figure as PNG.")
        # }}}

        # {{{ Select the measurement device and the physical RF path.
        setup_box = qt6w.QGroupBox("Measurement setup")
        setup_grid = qt6w.QGridLayout(setup_box)
        self.measurement_combo = qt6w.QComboBox()
        self.measurement_combo.addItem(
            "Gigatronics 8541C/80401A", "Gigatronics"
        )
        self.measurement_combo.addItem("GDS-3504 + HP 423A", "Scope")
        self.rf_path_combo = qt6w.QComboBox()
        self.rf_path_combo.addItem("Select RF path…", None)
        for name, (lower, upper) in RF_PATHS.items():
            self.rf_path_combo.addItem(
                (
                    "Direct Source Measurement -- Without circulator"
                    if name == "Direct"
                    else f"{name} ({lower / 1e9:g}–{upper / 1e9:g} GHz)"
                ),
                name,
            )
        self.band_label = qt6w.QLabel()
        self.band_label.setWordWrap(True)
        setup_grid.addWidget(qt6w.QLabel("Measurement device"), 0, 0)
        setup_grid.addWidget(self.measurement_combo, 0, 1)
        setup_grid.addWidget(qt6w.QLabel("RF path"), 0, 2)
        setup_grid.addWidget(self.rf_path_combo, 0, 3)
        setup_grid.addWidget(self.band_label, 1, 0, 1, 4)
        for combo in [self.measurement_combo, self.rf_path_combo]:
            combo.currentIndexChanged.connect(self.on_setup_change)
        # }}}

        # {{{ Preview scope settings; acquisition is enabled in a later batch.
        self.scope_box = qt6w.QGroupBox("Oscilloscope")
        scope_grid = qt6w.QGridLayout(self.scope_box)
        self.scope_channel = qt6w.QComboBox()
        self.scope_channel.addItems([f"CH{n}" for n in range(1, 5)])
        self.scope_scale = qt6w.QComboBox()
        for value in [0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5]:
            self.scope_scale.addItem(f"{value:g} V/div", value)
        self.scope_scale.setCurrentIndex(2)
        self.scope_offset = qt6w.QDoubleSpinBox()
        self.scope_offset.setRange(-0.5, 0.5)
        self.scope_offset.setDecimals(3)
        self.scope_offset.setSuffix(" V")
        self.scope_observation = qt6w.QDoubleSpinBox()
        self.scope_observation.setRange(1, 1000)
        self.scope_observation.setValue(10)
        self.scope_observation.setSuffix(" ms")
        self.scope_polarity = qt6w.QComboBox()
        self.scope_polarity.addItems(["Negative", "Positive (Option 003)"])
        self.calibration_button = qt6w.QPushButton("Calibrate Detector…")
        self.calibration_button.setEnabled(False)
        self.calibration_button.setToolTip(
            "Detector calibration is not available yet."
        )
        for index, (label, control) in enumerate(
            [
                ("Channel", self.scope_channel),
                ("Voltage scale", self.scope_scale),
                ("Vertical offset", self.scope_offset),
                ("Observation time", self.scope_observation),
                ("Detector polarity", self.scope_polarity),
            ]
        ):
            row, column = divmod(index, 3)
            scope_grid.addWidget(qt6w.QLabel(label), row, 2 * column)
            scope_grid.addWidget(control, row, 2 * column + 1)
            control.setEnabled(False)
        scope_grid.addWidget(self.calibration_button, 1, 4, 1, 2)
        scope_grid.addWidget(
            qt6w.QLabel(
                "1 MΩ · DC coupling · 1× · inversion off · 20 MHz bandwidth · "
                "normal acquisition. Scope acquisition is not available yet."
            ),
            2,
            0,
            1,
            6,
        )
        # }}}

        # {{{ Display connection settings without editable controls.
        connection_box = qt6w.QGroupBox("Connections")
        connection_form = qt6w.QFormLayout(connection_box)
        for label, value in [
            ("Source selection", "Auto (single device)"),
            ("Prologix IP", PROLOGIX_IP),
            ("TCP port", PROLOGIX_PORT),
            ("8541C GPIB address", GIGATRONICS_ADDRESS),
        ]:
            connection_form.addRow(
                label,
                qt6w.QLabel("Not configured" if value is None else str(value)),
            )
        # }}}

        # {{{ First launch requires explicit frequency limits and power.
        sweep_box = qt6w.QGroupBox("Sweep")
        sweep_form = qt6w.QFormLayout(sweep_box)
        self.textbox1 = qt6w.QLineEdit()
        self.textbox2 = qt6w.QLineEdit()
        self.textbox_power = qt6w.QLineEdit()
        for label, w, lower, upper, decimals in [
            ("Start / GHz", self.textbox1, 5.0, 9.0, 9),
            ("Stop / GHz", self.textbox2, 5.0, 9.0, 9),
            ("Source power / dBm", self.textbox_power, -50.0, 20.0, 9),
        ]:
            validator = qt6g.QDoubleValidator(lower, upper, decimals, w)
            validator.setNotation(qt6g.QDoubleValidator.StandardNotation)
            validator.setLocale(qt6c.QLocale.c())
            w.setValidator(validator)
            w.setPlaceholderText("Enter value")
            sweep_form.addRow(label, w)
        for w in [self.textbox1, self.textbox2, self.textbox_power]:
            w.textChanged.connect(self.on_textchange)
        self.textbox_power.editingFinished.connect(self.on_power_edit)
        # }}}

        # {{{ Sampling controls and MWtune's grid checkbox.
        sampling_box = qt6w.QGroupBox("Sampling")
        sampling_form = qt6w.QFormLayout(sampling_box)
        self.spinbox_points = SamplingSpinBox()
        self.spinbox_points.setDecimals(0)
        self.spinbox_points.setRange(2, 100001)
        self.spinbox_points.setValue(101)
        self.spinbox_step = SamplingSpinBox()
        self.spinbox_step.setDecimals(0)
        self.spinbox_step.setRange(1, 4e9)
        self.spinbox_step.setToolTip(
            "Mean frequency step rounded to Hz; device resolution is 1 Hz. "
            "Both endpoints are retained, with at most 100001 points. "
            "Individual spacings may differ by 1 Hz after rounding."
        )
        for w in [self.spinbox_points, self.spinbox_step]:
            w.setKeyboardTracking(False)
            w.setCorrectionMode(qt6w.QAbstractSpinBox.CorrectToNearestValue)
            w.valueChanged.connect(self.on_sampling_edit)
        self.spinbox_settling = qt6w.QDoubleSpinBox()
        self.spinbox_settling.setRange(0, 10000)
        self.spinbox_settling.setDecimals(1)
        self.spinbox_settling.setValue(10)
        self.spinbox_settling.setToolTip(
            "Additional source settling time before each meter reading."
        )
        self.grid_cb = qt6w.QCheckBox("Show &Grid")
        self.grid_cb.stateChanged.connect(self.regen_plots)
        sampling_row = qt6w.QHBoxLayout()
        sampling_row.addWidget(self.spinbox_points)
        sampling_row.addWidget(qt6w.QLabel("Frequency step / Hz"))
        sampling_row.addWidget(self.spinbox_step)
        sampling_form.addRow("Points", sampling_row)
        sampling_form.addRow("Settling / ms", self.spinbox_settling)
        sampling_form.addRow(self.grid_cb)
        # }}}

        # {{{ Acquisition controls and separate data and plot exports.
        self.button_vbox = qt6w.QVBoxLayout()
        self.draw_button = qt6w.QPushButton("&Re-Capture")
        self.repeat_button = qt6w.QPushButton("Repeat")
        self.stop_button = qt6w.QPushButton("Stop")
        self.save_data_button = qt6w.QPushButton("Save Data")
        self.save_plot_button = qt6w.QPushButton("Save Plot")
        self.reset_screen_button = qt6w.QPushButton("Reset Screen")
        for w in [
            self.draw_button,
            self.repeat_button,
            self.stop_button,
            self.save_data_button,
            self.save_plot_button,
            self.reset_screen_button,
        ]:
            self.button_vbox.addWidget(w)
        self.draw_button.setToolTip(
            "Enter frequency limits and power; set connections in active.ini."
        )
        self.draw_button.clicked.connect(self.on_recapture)
        self.repeat_button.setToolTip("Repeat sweeps until Stop or an error.")
        self.repeat_button.clicked.connect(self.on_repeat)
        self.stop_button.setToolTip("Stop after pending instrument I/O.")
        self.stop_button.clicked.connect(self.on_stop)
        self.save_data_button.setToolTip("Save all retained traces as HDF5.")
        self.save_data_button.clicked.connect(lambda: self.save_file("data"))
        self.save_plot_button.setToolTip("Save the displayed figure as PNG.")
        self.save_plot_button.clicked.connect(lambda: self.save_file("plot"))
        self.reset_screen_button.setToolTip(
            "Clear all retained traces. Save Data first to keep them."
        )
        self.reset_screen_button.clicked.connect(self.on_reset_screen)
        # }}}

        # {{{ Keep MWtune's plot, toolbar, and lower row of box layouts.
        hbox = qt6w.QHBoxLayout()
        for w in [connection_box, sweep_box, sampling_box]:
            hbox.addWidget(w)
        hbox.addLayout(self.button_vbox)
        vbox = qt6w.QVBoxLayout()
        vbox.addWidget(self.canvas, 1)
        vbox.addWidget(self.mpl_toolbar)
        vbox.addWidget(setup_box)
        vbox.addWidget(self.scope_box)
        vbox.addLayout(hbox)
        self.main_frame.setLayout(vbox)
        self.setCentralWidget(self.main_frame)
        # }}}

        tab_order = [
            self.measurement_combo,
            self.rf_path_combo,
            self.textbox1,
            self.textbox2,
            self.textbox_power,
            self.spinbox_points,
            self.spinbox_step,
            self.spinbox_settling,
            self.grid_cb,
            self.draw_button,
            self.repeat_button,
            self.stop_button,
            self.save_data_button,
            self.save_plot_button,
            self.reset_screen_button,
        ]
        for first, second in zip(tab_order[:-1], tab_order[1:]):
            qt6w.QWidget.setTabOrder(first, second)

    def create_status_bar(self):
        self.status_text = qt6w.QLabel()
        self.status_text.setWordWrap(True)
        self.statusBar().addWidget(self.status_text, 1)
        self.elapsed_text = qt6w.QLabel("Sweep: —")
        self.elapsed_text.setToolTip(
            "Elapsed time includes connection setup and RF-off cleanup."
        )
        self.statusBar().addPermanentWidget(self.elapsed_text)
        self.progress_bar = qt6w.QProgressBar()
        self.progress_bar.setRange(0, 101)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%v / %m points")
        self.progress_bar.setMaximumWidth(200)
        self.statusBar().addPermanentWidget(self.progress_bar)

    def create_menu(self):
        self.file_menu = self.menuBar().addMenu("&File")
        quit_action = qt6g.QAction("&Quit", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)
        self.file_menu.addAction(quit_action)


def main():
    app = qt6w.QApplication(sys.argv)
    # {{{ Like MWtune, main owns the source for the window's lifetime.
    #     Importing HIDAPI here also keeps its macOS run loop alive.
    from Instruments.minicircuits_ssg import MiniCircuitsSSG

    with MiniCircuitsSSG() as source:
        tunwin = ReflectionWindow(source)
        tunwin.show()
        try:
            app.exec()
        finally:
            # Never release USB while a worker still uses it.
            if tunwin.worker is not None:
                tunwin.worker.stop()
                tunwin.worker.wait()
    # }}}


if __name__ == "__main__":
    main()
