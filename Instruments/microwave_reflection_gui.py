"""Standalone reflection GUI, based on microwave_tuning_gui.

The MWtune layout originated with Eli Bendersky and Ondrej Holesovsky
under a public-domain license.
"""

import sys
import configparser
from math import ceil, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np
import PySide6.QtCore as qt6c
import PySide6.QtWidgets as qt6w
import PySide6.QtGui as qt6g
import matplotlib.backends.backend_qtagg as mqt6ag
from matplotlib.figure import Figure
from matplotlib.ticker import AutoLocator

LIVE_PLOT_POINTS = 2000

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
        """Clamp a typed value to the displayed limits using Qt's locale."""
        value, valid = self.locale().toDouble(text)
        if not valid or not isfinite(value):
            value = self.value()
        value = max(self.minimum(), min(self.maximum(), value))
        return self.textFromValue(value)


class ReflectionWindow(qt6w.QMainWindow):
    """Run sweeps on a worker thread and display or export retained traces."""

    def __init__(self, source, parent=None):
        """Build an idle window using a source owned by the caller."""
        self.source = source
        qt6w.QMainWindow.__init__(self, parent)
        self.setWindowTitle("MWreflect — resonator reflection")
        self.setGeometry(20, 20, 1500, 800)
        self.worker = None
        self.data = None
        self.live_data = None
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
        self.regen_plots()
        self.update_controls()
        self.textbox1.setFocus()

    def on_textchange(self):
        """Update sweep controls and preview valid frequency limits."""
        self.on_sampling_edit()
        self.update_controls()
        if (
            self.textbox_power.text()
            and not self.textbox_power.hasAcceptableInput()
        ):
            self.status_text.setText(
                "Source power must be between -50 and +20 dBm; "
                "values above +22 dBm are prohibited."
            )
            return
        # Only change the displayed limits when both entries are valid.
        if not all(
            w.hasAcceptableInput() for w in [self.textbox1, self.textbox2]
        ):
            return
        lower = float(self.textbox1.text())
        upper = float(self.textbox2.text())
        if lower >= upper:
            self.status_text.setText(
                "Start frequency must be less than stop frequency."
            )
            return
        if not self.traces and self.worker is None:
            self.axes.set_xlim(lower, upper)
            self.canvas.draw_idle()

    def on_sampling_edit(self):
        """Keep the point count and mean step consistent with the endpoints."""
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
        """Round valid source power to the instrument's 0.1 dBm resolution."""
        if self.textbox_power.hasAcceptableInput():
            self.textbox_power.setText(
                f"{float(self.textbox_power.text()):.1f}"
            )

    def update_controls(self):
        """Enable only the actions permitted by the sweep state and inputs."""
        # {{{ Between repeats the worker is briefly absent, but the settings
        #     and retained traces must stay locked until repetition stops.
        busy = self.worker is not None or self.repeating or self.closing
        valid_range = all(
            w.hasAcceptableInput() for w in [self.textbox1, self.textbox2]
        ) and float(self.textbox1.text()) < float(self.textbox2.text())
        valid = valid_range and self.textbox_power.hasAcceptableInput()
        configured = bool(PROLOGIX_IP) and GIGATRONICS_ADDRESS is not None
        self.draw_button.setEnabled(valid and configured and not busy)
        self.repeat_button.setEnabled(valid and configured and not busy)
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
        ]:
            w.setEnabled(not busy)
        self.spinbox_step.setEnabled(valid_range and not busy)
        # }}}

    def on_reset_screen(self):
        """Clear retained traces and reset the idle plot and progress bar."""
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
        """Export the retained data or the plot to a user-selected path."""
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
        """Start successive sweeps using the current sweep settings."""
        if not self.repeat_button.isEnabled():
            return
        self.repeating = True
        self.on_recapture()

    def on_recapture(self):
        """Start a worker for the current settings and wire up its signals."""
        if self.worker is not None or self.closing:
            return
        try:
            self.on_power_edit()
            if not self.textbox_power.hasAcceptableInput():
                raise ValueError("Source power must be -50 to +20 dBm")
            from Instruments.microwave_reflection_worker import (
                ReflectionWorker,
            )

            worker = ReflectionWorker(
                self.source,
                float(self.textbox1.text()) * 1e9,
                float(self.textbox2.text()) * 1e9,
                float(self.textbox_power.text()),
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
        """Cancel repetition and request that the active worker stop."""
        self.repeating = False
        self.repeat_timer.stop()
        if self.worker is not None:
            self.worker.stop()
            self.status_text.setText(
                "Stopping — waiting for instrument I/O and RF-off cleanup…"
            )
        self.update_controls()

    @qt6c.Slot(object, int)
    def on_progress(self, batch, count):
        """Add new points to the live preview and update the point count."""
        # {{{ Accumulate batches in a fixed-size buffer. Draw at most 2000
        #     points ending at the latest reading. The final trace is full.
        if self.live_data is None:
            from pyspecdata import nddata

            self.live_data = (
                nddata(np.empty(self.progress_bar.maximum()), "frequency")
                .setaxis("frequency", self.worker.frequencies.copy())
                .set_units("frequency", batch.get_units("frequency"))
                .set_units(batch.get_units())
                .copy_props(batch)
            )
        self.live_data["frequency", count - len(batch.data) : count] = batch
        stride = ceil(count / LIVE_PLOT_POINTS)
        self.set_trace(
            self.live_data["frequency", (count - 1) % stride : count : stride]
        )
        # }}}
        self.progress_bar.setValue(count)
        if not self.worker.cancel.is_set():
            self.status_text.setText(
                f"Acquiring: {count} / {self.progress_bar.maximum()} points"
            )

    @qt6c.Slot(object)
    def set_trace(self, data):
        """Update the working trace while retaining up to six sweeps."""
        if data is not None and len(data.data):
            if not self.traces:
                self.axes.yaxis.set_major_locator(AutoLocator())
            if self.traces and self.traces[-1] is self.data:
                self.traces[-1] = data
            else:
                self.traces.append(data)
                self.traces = self.traces[-6:]
        self.data = data
        self.regen_plots()

    def update_elapsed(self):
        """Show the current sweep time and the previous sweep's duration."""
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
        """Record the failure for display when the worker finishes."""
        self.acquisition_error = message

    @qt6c.Slot()
    def on_finished(self):
        """Retire the worker and handle a pending close or repeat."""
        # {{{ A failed sweep stops repetition and keeps the error visible.
        #     Stop and close events can still cancel a scheduled restart.
        self.worker.deleteLater()
        self.worker = None
        self.live_data = None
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
        if self.data is not None:
            self.progress_bar.setValue(len(self.data.data))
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
        # }}}

    def closeEvent(self, event):
        """Defer closing while the worker releases the instruments."""
        self.on_stop()
        if self.worker is not None:
            self.closing = True
            event.ignore()
            return
        event.accept()

    def regen_plots(self):
        """Redraw sweep history and mark the last complete trace's minimum."""
        self.axes.grid(self.grid_cb.isChecked())
        self.minimum_marker.set_data([], [])
        self.minimum_text.set_text("")
        for line in self.trace_lines[
            : len(self.trace_lines) - len(self.traces)
        ]:
            line.set_data([], [])
        if self.traces:
            lower = min(d.getaxis("frequency")[0] for d in self.traces) / 1e9
            upper = max(d.getaxis("frequency")[-1] for d in self.traces) / 1e9
            if self.worker is not None:
                lower = min(lower, self.worker.settings["start_Hz"] / 1e9)
                upper = max(upper, self.worker.settings["stop_Hz"] / 1e9)
            if lower < upper:
                self.axes.set_xlim(lower, upper)
            preview = (
                self.data is not None
                and self.data.get_prop("status") == "in_progress"
            )
            for index, data in enumerate(self.traces):
                line = self.trace_lines[index - len(self.traces)]
                stride = (
                    ceil(len(data.data) / LIVE_PLOT_POINTS) if preview else 1
                )
                line.set_data(
                    data.getaxis("frequency")[::stride] / 1e9,
                    data.data[::stride],
                )
                line.set_alpha(
                    1
                    if index == len(self.traces) - 1
                    else 0.5 * (index + 1) / len(self.traces)
                )
                line.set_linestyle(
                    "--"
                    if data.get_prop("status") in ["canceled", "error"]
                    else "-"
                )
            self.axes.relim()
            self.axes.autoscale_view(scalex=False)
            # {{{ Partial traces remain visible, but only a complete sweep
            #     provides the displayed minimum.
            for data in reversed(self.traces):
                if data.get_prop("status") != "complete":
                    continue
                index = data.data.argmin()
                frequency = data.getaxis("frequency")[index] / 1e9
                power = data.data[index]
                self.minimum_marker.set_data([frequency], [power])
                label = (
                    f"Latest complete minimum: {frequency:.9g} GHz, "
                    f"{power:.3f} dBm"
                )
                if index in [0, len(data.data) - 1]:
                    label += " (endpoint; resonance unresolved)"
                self.minimum_text.set_text(label)
                break
            # }}}
        else:
            self.axes.set_yticks([])
        self.canvas.draw_idle()

    def create_main_frame(self):
        """Build the plot, connection display, and sweep controls."""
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
        # Match the ungrouped numeric format parsed by Python's float().
        numeric_locale = qt6c.QLocale.c()
        numeric_locale.setNumberOptions(
            numeric_locale.numberOptions()
            | qt6c.QLocale.NumberOption.RejectGroupSeparator
        )
        for label, w, lower, upper, decimals in [
            ("Start / GHz", self.textbox1, 5.0, 9.0, 9),
            ("Stop / GHz", self.textbox2, 5.0, 9.0, 9),
            ("Source power / dBm", self.textbox_power, -50.0, 20.0, 9),
        ]:
            validator = qt6g.QDoubleValidator(lower, upper, decimals, w)
            validator.setNotation(qt6g.QDoubleValidator.StandardNotation)
            validator.setLocale(numeric_locale)
            w.setValidator(validator)
            w.setPlaceholderText("Enter value")
            sweep_form.addRow(label, w)
        for w in [self.textbox1, self.textbox2, self.textbox_power]:
            w.textChanged.connect(self.on_textchange)
        self.textbox_power.editingFinished.connect(self.on_power_edit)
        self.textbox_power.setToolTip(
            "Allowed: -50 to +20 dBm (below the requested +22 dBm ceiling). "
            "Rounded to the nearest 0.1 dBm. Choose a suitable bench power."
        )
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
        vbox.addLayout(hbox)
        self.main_frame.setLayout(vbox)
        self.setCentralWidget(self.main_frame)
        # }}}

        tab_order = [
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
        """Add the acquisition status, elapsed time, and point count."""
        self.status_text = qt6w.QLabel(
            "Enter frequency limits and power to acquire."
            if PROLOGIX_IP and GIGATRONICS_ADDRESS is not None
            else "Set Prologix IP and GPIB address in active.ini."
        )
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
        """Route File > Quit through the window's deferred close handler."""
        self.file_menu = self.menuBar().addMenu("&File")
        quit_action = qt6g.QAction("&Quit", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)
        self.file_menu.addAction(quit_action)


def main():
    """Own the USB source for the event loop and wait for worker shutdown."""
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
