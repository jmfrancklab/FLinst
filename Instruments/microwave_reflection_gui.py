"""Standalone reflection GUI, based on microwave_tuning_gui.

The MWtune layout originated with Eli Bendersky and Ondrej Holesovsky
under a public-domain license.
"""

import sys
import configparser
from contextlib import ExitStack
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
from Instruments.microwave_reflection_worker import (
    RF_PATHS,
    POWER_LIMITS,
    SCOPE_SCALES,
    validate_sweep,
)

LIVE_PLOT_POINTS = 2000

# {{{ Read connections from the working directory, as MWtune does, without
#     importing SpinCore. Missing settings leave acquisition disabled.
config = configparser.ConfigParser(interpolation=None)
config.read("active.ini")
PROLOGIX_IP = (
    config.get("network_params", "prologix_ip", fallback="").strip() or None
)
try:
    PROLOGIX_PORT = config.getint(
        "network_params", "prologix_port", fallback=1234
    )
    GIGATRONICS_ADDRESS = config.getint(
        "network_params", "gigatronics_address", fallback=None
    )
except ValueError:
    PROLOGIX_PORT = GIGATRONICS_ADDRESS = None
GDS_IP = config.get("network_params", "gds_ip", fallback="").strip()
try:
    GDS_PORT = config.getint("network_params", "gds_port", fallback=0)
except ValueError:
    GDS_PORT = 0  # An invalid scope port only disables scope acquisition.
# }}}


class ReceiverCheck(qt6c.QThread):
    """Identify the receivers independently before enabling acquisition."""

    def __init__(self, receiver):
        super().__init__()
        self.receiver = receiver
        self.error = None  # Pending until identification finishes.

    def run(self):
        path = Path.cwd() / "active.ini"
        try:
            if self.receiver == "Gigatronics":
                from Instruments.mwreflect_connection import meter_identity

                if (
                    not PROLOGIX_IP
                    or not PROLOGIX_PORT
                    or not 1 <= PROLOGIX_PORT <= 65535
                    or GIGATRONICS_ADDRESS is None
                    or not 0 <= GIGATRONICS_ADDRESS <= 30
                ):
                    self.error = (
                        "Set prologix_ip, prologix_port and "
                        f"gigatronics_address in {path}."
                    )
                    return
                meter_identity(PROLOGIX_IP, PROLOGIX_PORT, GIGATRONICS_ADDRESS)
            else:
                from Instruments.gds3504_eth import GDS3504

                if not GDS_IP or not 1 <= GDS_PORT <= 65535:
                    self.error = f"Set gds_ip and gds_port in {path}."
                    return
                with GDS3504(GDS_IP, GDS_PORT):
                    pass  # Opening the socket verifies the scope identity.
        except Exception as error:
            hint = (
                "Check the Prologix connection and GPIB address."
                if self.receiver == "Gigatronics"
                else "Check the Ethernet cable and scope Socket Server."
            )
            self.error = f"{str(error) or type(error).__name__} {hint}"
        else:
            self.error = ""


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
        self.checks = {name: ReceiverCheck(name) for name in POWER_LIMITS}
        for check in self.checks.values():
            check.finished.connect(self.set_receivers)
        self.worker = None
        self.calibration = None
        self.curve = None
        self.retained_curves = {}
        self.data = None
        self.live_data = self.live_power = None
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
        self.settings_button.setFocus()

    @property
    def calibrated(self):
        return (
            self.measurement_combo.currentData() == "Scope"
            and self.scope_display.currentIndex() == 1
        )

    @property
    def settings_error(self):
        if self.measurement_combo.currentIndex() < 0:
            combo = self.measurement_combo
            details = [
                f"{combo.itemData(i)}: {combo.model().item(i).toolTip()}"
                for i in range(combo.count())
                if combo.model().item(i).toolTip()
            ]
            return " ".join([combo.placeholderText(), *details])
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
            if not GDS_IP or not 1 <= GDS_PORT <= 65535:
                return "Set gds_ip and gds_port in active.ini."
            if self.calibrated:
                if self.curve is None:
                    return "Load a saved HP 423A calibration."
                if (
                    self.curve.detector_id
                    and not self.confirm_detector.isChecked()
                ):
                    return "Confirm the connected detector ID in Settings."
        elif not PROLOGIX_IP or GIGATRONICS_ADDRESS is None:
            return "Set Prologix IP and GPIB address in active.ini."
        return ""

    @qt6c.Slot()
    def set_receivers(self):
        """Enable identified receivers without changing a selection in use."""
        combo = self.measurement_combo
        first = -1
        for i in range(combo.count()):
            error = self.checks[combo.itemData(i)].error
            item = combo.model().item(i)
            item.setEnabled(error == "")
            item.setToolTip(error or "")
            if self.calibration is not None:
                self.calibration.stage.model().item(i).setEnabled(error == "")
            if item.isEnabled() and first < 0:
                first = i
        if combo.currentIndex() >= 0:
            return
        if first >= 0:
            combo.setCurrentIndex(first)
        elif all(check.error is not None for check in self.checks.values()):
            combo.setPlaceholderText("No receiver found.")
            self.on_setup_change()

    def on_setup_change(self):
        scope = self.measurement_combo.currentData() == "Scope"
        self.scope_box.setVisible(scope)
        calibrated = self.calibrated
        for control in (self.load_curve_button, self.coverage_text):
            control.setVisible(calibrated)
        self.confirm_detector.setVisible(
            bool(calibrated and self.curve and self.curve.detector_id)
        )
        if not calibrated:
            self.confirm_detector.setChecked(False)
        for field in (*self.scope_choices.values(), self.scope_offset):
            field.setEnabled(not calibrated)
        if calibrated and self.curve is not None:
            params = self.curve.raw[1].get_prop("acq_params")
            for key, field in self.scope_choices.items():
                field.setCurrentIndex(field.findData(float(params[key])))
            self.scope_offset.setValue(params["offset_V"])
        self.scope_box.layout().setRowVisible(
            self.scope_scale,
            not (calibrated and self.curve and self.curve.by_scale),
        )
        measurement = self.measurement_combo.currentData()
        self.calibration_button.setVisible(measurement is not None)
        if measurement is not None:
            maximum = POWER_LIMITS[measurement]
            self.textbox_power.validator().setTop(maximum)
            self.textbox_power.setToolTip(
                f"Allowed: -50 to +{maximum} dBm. Rounded to the nearest "
                "0.1 dBm. Choose a suitable bench power."
            )
        rf_path = self.rf_path_combo.currentData()
        self.setup_summary.setText(
            f"{self.measurement_combo.currentText()}  ·  "
            f"{rf_path or 'Select an RF path in Settings'}"
            if measurement
            else self.measurement_combo.placeholderText()
        )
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
        if calibrated:
            self.setup_summary.setText(
                self.setup_summary.text()
                + "  ·  Calibrated dBm"
                + (
                    f" ({self.curve.detector_id})"
                    if self.curve and self.curve.detector_id
                    else ""
                )
            )
        self.regen_plots()
        self.on_textchange()

    def on_textchange(self):
        """Update sweep controls and preview valid frequency limits."""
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
            decimals = self.step_unit.currentData()
            hz_per_unit = 10**decimals
            self.spinbox_points.setMaximum(min(100001, span + 1))
            if self.sender() is self.spinbox_step:
                self.spinbox_points.setValue(
                    round(span / (self.spinbox_step.value() * hz_per_unit)) + 1
                )
            self.spinbox_step.setDecimals(decimals)
            self.spinbox_step.setSingleStep(1 / hz_per_unit)
            self.spinbox_step.setRange(
                max(1, span / 100000) / hz_per_unit, span / hz_per_unit
            )
            self.spinbox_step.setValue(
                span / (self.spinbox_points.value() - 1) / hz_per_unit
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
            self.spinbox_settling,
            self.scope_box,
            self.calibration_button,
            self.mpl_toolbar,
            self.canvas,
            self.measurement_combo,
            self.rf_path_combo,
        ]:
            w.setEnabled(not busy)
        for control in (self.spinbox_step, self.step_unit):
            control.setEnabled(valid_range and not busy)
        # }}}

    def on_reset_screen(self):
        """Clear retained traces and reset the idle plot and progress bar."""
        if self.worker is not None or self.repeating:
            return
        self.traces.clear()
        self.retained_curves.clear()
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

    def output_path(self, title, file_filter, suffixes):
        """Confirm replacement after adding the requested file extension."""
        parent = qt6w.QApplication.activeModalWidget() or self
        filename, _ = qt6w.QFileDialog.getSaveFileName(
            parent,
            title,
            "",
            file_filter,
            options=qt6w.QFileDialog.DontConfirmOverwrite,
        )
        if not filename:
            return None
        destination = Path(filename)
        if destination.suffix.lower() not in suffixes:
            destination = Path(str(destination) + suffixes[0])
        if destination.exists():
            answer = qt6w.QMessageBox.question(
                parent,
                "Replace existing file?",
                f"Replace {destination}?",
                qt6w.QMessageBox.Yes | qt6w.QMessageBox.No,
                qt6w.QMessageBox.No,
            )
            if answer != qt6w.QMessageBox.Yes:
                return None
        return destination

    def save_file(self, kind):
        """Export the retained data or the plot to a user-selected path."""
        if self.worker is not None or self.repeating or not self.traces:
            return
        title, file_filter, suffixes = {
            "data": ("Save Data", "HDF5 (*.h5 *.hdf5)", [".h5", ".hdf5"]),
            "plot": ("Save Plot", "PNG (*.png)", [".png"]),
        }[kind]
        destination = self.output_path(title, file_filter, suffixes)
        if destination is None:
            return
        try:
            # {{{ Replace the destination only after the whole export succeeds.
            with TemporaryDirectory(
                prefix=".mwreflect-", dir=destination.parent
            ) as directory:
                temporary = Path(directory) / destination.name
                if kind == "data":
                    for index, data in enumerate(self.traces, start=1):
                        node = data.C.name(f"sweep_{index:03d}")
                        power = node.get_prop("power_dBm")
                        scales = node.get_prop("scope_volts_per_div")
                        if power is not None:
                            node.unset_prop("power_dBm")
                        if scales is not None:
                            node.unset_prop("scope_volts_per_div")
                        node.hdf5_write(temporary.name, directory=directory)
                        if scales is not None:
                            node.data = scales
                            node.set_units("V/div").hdf5_write(
                                temporary.name + "/scope_volts_per_div",
                                directory=directory,
                            )
                        if power is not None:
                            node.data = power
                            node.set_units("dBm").hdf5_write(
                                temporary.name + "/calibrated_power",
                                directory=directory,
                            )
                            node.data = np.isfinite(power)
                            node.set_units("1").hdf5_write(
                                temporary.name + "/power_valid",
                                directory=directory,
                            )
                    for key, curve in self.retained_curves.items():
                        curve.hdf5_write(
                            f"{temporary.name}/calibrations/{key}",
                            directory,
                            curve.detector_id,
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

    def on_calibrate(self):
        if (
            self.worker is not None
            or self.repeating
            or self.measurement_combo.currentIndex() < 0
        ):
            return
        if self.calibration is None:
            from Instruments.mwreflect_calibration import CalibrationDialog

            self.calibration = CalibrationDialog(
                self, PROLOGIX_IP, PROLOGIX_PORT, GIGATRONICS_ADDRESS
            )
        self.confirm_detector.setChecked(False)
        self.calibration.show()

    def load_curve(self):
        from Instruments.mwreflect_curve import DetectorCalibration

        filename, _ = qt6w.QFileDialog.getOpenFileName(
            self, "Load Detector Calibration", "", "HDF5 (*.h5 *.hdf5)"
        )
        if not filename:
            return
        self.confirm_detector.setChecked(False)
        try:
            curve = DetectorCalibration.load(filename)
            params = curve.raw[1].get_prop("acq_params")
            offset = params["offset_V"]
            if (
                any(
                    field.findData(float(params[key])) < 0
                    for key, field in self.scope_choices.items()
                )
                or any(
                    scale not in SCOPE_SCALES for scale in curve.by_scale or ()
                )
                or not self.scope_offset.minimum()
                <= offset
                <= self.scope_offset.maximum()
                or round(offset, self.scope_offset.decimals()) != offset
            ):
                raise ValueError("The saved scope settings cannot be applied.")
        except Exception as error:
            qt6w.QMessageBox.warning(
                self, "Calibration load failed", str(error)
            )
            return
        self.curve = curve
        self.confirm_detector.setText(
            f"Connected detector: {curve.detector_id}"
        )
        if curve.by_scale:
            scales = sorted(curve.by_scale)
            summary = (
                f"Auto · {len(scales)} scales, "
                f"{1000 * scales[0]:g}–{1000 * scales[-1]:g} mV/div"
            )
        else:
            covered = np.isfinite(curve.coverage.data[:, 0])
            bounds = curve.coverage.data[covered]
            summary = (
                f"{sum(covered)}/{len(covered)} valid frequencies. "
                f"{bounds[:, 0].min():g}–{bounds[:, 1].max():g} mV."
            )
        if curve.excluded_region:
            summary += f" · {curve.excluded_region}"
        self.coverage_text.setText(
            f"{Path(filename).name} · CH{params['channel']} · 5–9 GHz\n"
            + summary
        )
        self.on_setup_change()

    @property
    def scope_settings(self):
        return dict(
            gds_ip=GDS_IP,
            gds_port=GDS_PORT,
            channel=self.scope_channel.currentIndex() + 1,
            volts_per_div=self.scope_scale.currentData(),
            offset_V=self.scope_offset.value(),
            observation_ms=self.scope_observation.currentData(),
            polarity=self.scope_polarity.currentData(),
        )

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
        if self.calibration is not None and self.calibration.isVisible():
            self.repeating = False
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
                **self.scope_settings,
                curve=self.curve if self.calibrated else None,
                detector_id=(
                    self.curve.detector_id
                    if self.calibrated
                    and (
                        not self.curve.detector_id
                        or self.confirm_detector.isChecked()
                    )
                    else None
                ),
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
        # {{{ Slice calibrated power with the same indices as signed mV.
        #     Keep it outside nddata properties until after slicing, since
        #     pyspecdata copies all properties into each preview.
        power = batch.get_prop("power_dBm")
        if self.live_data is None:
            from pyspecdata import nddata

            self.live_data = (
                nddata(np.empty(self.progress_bar.maximum()), "frequency")
                .setaxis("frequency", self.worker.frequencies.copy())
                .set_units("frequency", batch.get_units("frequency"))
                .set_units(batch.get_units())
                .copy_props(batch)
            )
            if power is not None:
                self.live_data.unset_prop("power_dBm")
                self.live_power = np.empty_like(self.live_data.data)
        start = count - len(batch.data)
        self.live_data["frequency", start:count] = batch
        stride = ceil(count / LIVE_PLOT_POINTS)
        shown = slice((count - 1) % stride, count, stride)
        preview = self.live_data["frequency", shown]
        if power is not None:
            self.live_power[start:count] = power
            preview.set_prop("power_dBm", self.live_power[shown])
            if stride > 1:
                preview.set_prop(
                    "invalid_points", np.isnan(self.live_power[:count]).sum()
                )
        self.set_trace(preview)
        # }}}
        self.progress_bar.setValue(count)
        if not self.worker.cancel.is_set():
            message = (
                f"Acquiring: {count} / {self.progress_bar.maximum()} points"
            )
            scale = batch.get_prop("active_volts_per_div")
            if scale is not None:
                message += f" · {scale:g} V/div"
            self.status_text.setText(message)

    @qt6c.Slot(object)
    def set_trace(self, data):
        """Update the working trace while retaining up to six sweeps."""
        if data is not None and len(data.data):
            if self.traces and self.traces[-1] is self.data:
                self.traces[-1] = data
            else:
                self.traces.append(data)
                self.traces = self.traces[-6:]
                if self.worker is not None and self.worker.curve is not None:
                    curve = self.worker.curve
                    self.retained_curves[curve.file_sha256] = curve
                keys = {
                    t.get_prop("acq_params").get("calibration_sha256")
                    for t in self.traces
                }
                self.retained_curves = {
                    k: v for k, v in self.retained_curves.items() if k in keys
                }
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
        self.live_data = self.live_power = None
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
            scales = self.data.get_prop("scope_volts_per_div")
            if scales is not None and count:
                initial = self.data.get_prop("acq_params")["volts_per_div"]
                if self.data.get_prop("power_dBm") is not None:
                    message += f" Last scale: {scales[-1]:g} V/div."
                elif scales[-1] > initial:
                    message += f" Scale widened to {scales[-1]:g} V/div."
            self.status_text.setText(message)
        if (
            self.data is not None
            and self.data.get_prop("invalid_points") is not None
        ):
            invalid = self.data.get_prop("invalid_points")
            self.status_text.setText(
                self.status_text.text() + f" {invalid} outside calibration."
            )
        self.update_controls()
        if self.closing:
            self.close()
        elif self.repeating:
            # Yield to queued Stop/close events before starting another worker.
            self.repeat_timer.start(0)
        # }}}

    def closeEvent(self, event):
        """Wait for the active sweep or calibration to release the source."""
        if (
            self.calibration is not None
            and self.calibration.worker is not None
        ):
            self.closing = True
            self.calibration.reject()
            event.ignore()
            return
        self.on_stop()
        if self.worker is not None:
            self.closing = True
            event.ignore()
            return
        event.accept()

    def regen_plots(self):
        """Redraw sweep history and mark the last complete trace's minimum."""
        rf_path = self.rf_path_combo.currentData()
        measurement = self.measurement_combo.currentData()
        calibrated = self.calibrated
        traces = [
            data
            for data in self.traces
            if data.get_prop("acq_params")["rf_path"] == rf_path
            and data.get_prop("acq_params")["measurement"] == measurement
            and (
                not calibrated
                or (
                    self.curve is not None
                    and data.get_prop("acq_params").get("calibration_sha256")
                    == self.curve.file_sha256
                )
            )
        ]
        label = "Reflected power / dBm"
        if measurement == "Scope" and not calibrated:
            label = "Detector voltage (polarity corrected) / mV"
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
            preview = (
                self.data is not None
                and self.data.get_prop("status") == "in_progress"
            )
            latest = None
            for index, data in enumerate(traces):
                line = self.trace_lines[index - len(traces)]
                values = data.data
                if calibrated:
                    values = data.get_prop("power_dBm")
                elif measurement == "Scope":
                    values = (
                        values
                        * data.get_prop("acq_params")["detector_polarity"]
                    )
                status = data.get_prop("status")
                if rf_path != "Direct" and status == "complete":
                    latest = data, values
                stride = (
                    ceil(len(data.data) / LIVE_PLOT_POINTS) if preview else 1
                )
                line.set_data(
                    data.getaxis("frequency")[::stride] / 1e9,
                    values[::stride],
                )
                line.set_alpha(
                    1
                    if index == len(traces) - 1
                    else 0.5 * (index + 1) / len(traces)
                )
                # A reduced grid may skip a gap in calibration coverage.
                if calibrated and preview and data.get_prop("invalid_points"):
                    line.set_linestyle("None")
                else:
                    line.set_linestyle(
                        "--" if status in ["canceled", "error"] else "-"
                    )
            # {{{ Find the dip on the full grid, even during a new preview.
            #     A gap in calibrated power could hide a lower reading.
            if latest is not None and np.isfinite(latest[1]).all():
                data, values = latest
                index = values.argmin()
                frequency = data.getaxis("frequency")[index] / 1e9
                self.minimum_marker.set_data([frequency], [values[index]])
                units = "dBm" if calibrated else data.get_units()
                label = (
                    f"Latest complete minimum: {frequency:.9g} GHz, "
                    f"{values[index]:.3f} {units}"
                )
                if index in [0, len(data.data) - 1]:
                    label += " (endpoint; resonance unresolved)"
                self.minimum_text.set_text(label)
            # }}}
            self.axes.relim()
            self.axes.autoscale_view(scalex=False)
        else:
            self.axes.set_yticks([])
            self.axes.set_ylim(0, 1, auto=True)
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
            spine.set_color("#67727b")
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
        setup_layout = qt6w.QVBoxLayout(setup_box)
        setup_layout.setSpacing(3)
        self.measurement_combo = qt6w.QComboBox()
        self.measurement_combo.addItem(
            "Gigatronics 8541C/80401A", "Gigatronics"
        )
        self.measurement_combo.addItem("GDS-3504 + HP 423A", "Scope")
        self.measurement_combo.setPlaceholderText(
            "Checking measurement devices…"
        )
        palette = self.measurement_combo.palette()
        palette.setColor(
            qt6g.QPalette.Disabled, qt6g.QPalette.Text, qt6g.QColor("#888888")
        )
        self.measurement_combo.setPalette(palette)
        self.measurement_combo.setCurrentIndex(-1)
        for i in range(self.measurement_combo.count()):
            self.measurement_combo.model().item(i).setEnabled(False)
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
        setup_layout.addWidget(qt6w.QLabel("Measurement device"))
        setup_layout.addWidget(self.measurement_combo)
        setup_layout.addWidget(qt6w.QLabel("RF path (Circulator)"))
        setup_layout.addWidget(self.rf_path_combo)
        setup_layout.addWidget(self.band_label)
        for combo in [self.measurement_combo, self.rf_path_combo]:
            combo.currentIndexChanged.connect(self.on_setup_change)
        # }}}

        # {{{ Scope settings for the CW detector.
        self.scope_box = qt6w.QGroupBox("Oscilloscope")
        scope_form = qt6w.QFormLayout(self.scope_box)
        self.scope_channel = qt6w.QComboBox()
        for n in range(1, 5):
            self.scope_channel.addItem(f"CH{n}", n)
        self.scope_scale = qt6w.QComboBox()
        for value in SCOPE_SCALES:
            self.scope_scale.addItem(f"{value:g} V/div", value)
        self.scope_scale.setCurrentIndex(2)
        self.scope_scale.setToolTip(
            "Raw sweeps start here and widen on clipping. Detector "
            "calibration starts here when auto-scale is off. Calibrated "
            "power uses the saved scale."
        )
        self.scope_offset = qt6w.QDoubleSpinBox()
        self.scope_offset.setRange(-0.5, 0.5)
        self.scope_offset.setDecimals(3)
        self.scope_offset.setSuffix(" V")
        self.scope_observation = qt6w.QComboBox()
        for ms in [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]:
            self.scope_observation.addItem(f"{ms} ms", ms)
        self.scope_observation.setCurrentIndex(3)
        self.scope_polarity = qt6w.QComboBox()
        self.scope_polarity.addItem("Negative", -1)
        self.scope_polarity.addItem("Positive (Option 003)", 1)
        self.scope_choices = {
            "channel": self.scope_channel,
            "volts_per_div": self.scope_scale,
            "observation_ms": self.scope_observation,
            "detector_polarity": self.scope_polarity,
        }
        self.scope_display = qt6w.QComboBox()
        self.scope_display.addItems(["Raw voltage", "Calibrated power"])
        self.scope_display.currentIndexChanged.connect(self.on_setup_change)
        scope_form.addRow("Display", self.scope_display)
        self.load_curve_button = qt6w.QPushButton("Load Calibration…")
        self.load_curve_button.clicked.connect(self.load_curve)
        self.coverage_text = qt6w.QLabel("No calibration loaded.")
        self.coverage_text.setTextFormat(qt6c.Qt.PlainText)
        self.coverage_text.setWordWrap(True)
        self.confirm_detector = qt6w.QCheckBox()
        self.confirm_detector.toggled.connect(self.on_textchange)
        for field in (
            self.load_curve_button,
            self.coverage_text,
            self.confirm_detector,
        ):
            scope_form.addRow(field)
        self.calibration_button = qt6w.QPushButton("Calibrate Detector…")
        self.calibration_button.clicked.connect(self.on_calibrate)
        for label, control in [
            ("Channel", self.scope_channel),
            ("Voltage scale", self.scope_scale),
            ("Vertical offset", self.scope_offset),
            ("Observation time", self.scope_observation),
            ("Detector polarity", self.scope_polarity),
        ]:
            scope_form.addRow(label, control)
        setup_layout.addWidget(self.calibration_button)
        scope_settings = qt6w.QLabel(
            "1 MΩ · DC coupling · 1× · inversion off · 20 MHz bandwidth · "
            "normal acquisition."
        )
        scope_settings.setWordWrap(True)
        scope_form.addRow(scope_settings)
        # }}}

        # {{{ Display connection settings without editable controls.
        connection_box = qt6w.QGroupBox("Connections")
        connection_form = qt6w.QFormLayout(connection_box)
        for label, value in [
            ("Source selection", "Auto (single device)"),
            ("Prologix IP", PROLOGIX_IP),
            ("Prologix port", PROLOGIX_PORT),
            ("Scope IP", GDS_IP or None),
            ("Scope port", GDS_PORT or None),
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
        sampling_row.addWidget(qt6w.QLabel("Step"))
        sampling_row.addWidget(self.spinbox_step)
        self.step_unit = qt6w.QComboBox()
        for unit, decimals in [("Hz", 0), ("kHz", 3), ("MHz", 6)]:
            self.step_unit.addItem(unit, decimals)
        self.step_unit.currentIndexChanged.connect(self.on_sampling_edit)
        sampling_row.addWidget(self.step_unit)
        sampling_form.addRow("Points", sampling_row)
        sampling_form.addRow("Settling / ms", self.spinbox_settling)
        sampling_form.addRow(self.grid_cb)
        # }}}

        # {{{ Acquisition controls and separate data and plot exports.
        actions = qt6w.QHBoxLayout()
        self.draw_button = qt6w.QPushButton("&Re-Capture")
        self.draw_button.setStyleSheet(
            "QPushButton:enabled { background-color: #245568; color: white; }"
        )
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
            if w is self.save_data_button:
                actions.addStretch()
            actions.addWidget(w)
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

        # {{{ Let settings scroll independently so the plot keeps its height.
        settings = qt6w.QWidget()
        sidebar = qt6w.QVBoxLayout(settings)
        sidebar.setContentsMargins(0, 0, 0, 0)
        for box in [
            setup_box,
            sweep_box,
            sampling_box,
            self.scope_box,
            connection_box,
        ]:
            sidebar.addWidget(box)
        sidebar.addStretch()
        for form in [sweep_form, sampling_form, scope_form, connection_form]:
            form.setLabelAlignment(qt6c.Qt.AlignRight | qt6c.Qt.AlignVCenter)
            form.setHorizontalSpacing(6)
        scroll = qt6w.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(qt6w.QFrame.NoFrame)
        scroll.setWidget(settings)
        scroll.setFixedWidth(
            settings.minimumSizeHint().width()
            + scroll.verticalScrollBar().sizeHint().width()
        )
        self.settings_button = qt6w.QToolButton()
        self.settings_button.setText("Settings")
        self.settings_button.setCheckable(True)
        self.settings_button.setToolButtonStyle(
            qt6c.Qt.ToolButtonTextBesideIcon
        )
        self.settings_button.setArrowType(qt6c.Qt.RightArrow)
        self.settings_button.toggled.connect(scroll.setVisible)
        self.settings_button.toggled.connect(
            lambda opened: self.settings_button.setArrowType(
                qt6c.Qt.DownArrow if opened else qt6c.Qt.RightArrow
            )
        )
        scroll.hide()
        self.setup_summary = qt6w.QLabel()
        header = qt6w.QHBoxLayout()
        header.addWidget(self.settings_button)
        header.addWidget(self.setup_summary)
        header.addStretch()
        plot = qt6w.QVBoxLayout()
        plot.addWidget(self.canvas, 1)
        plot.addWidget(self.mpl_toolbar)
        plot.addLayout(actions)
        body = qt6w.QHBoxLayout()
        body.addWidget(scroll)
        body.addLayout(plot, 1)
        layout = qt6w.QVBoxLayout(self.main_frame)
        layout.addLayout(header)
        layout.addLayout(body, 1)
        self.setCentralWidget(self.main_frame)
        # }}}

        tab_order = [
            self.settings_button,
            self.measurement_combo,
            self.rf_path_combo,
            self.textbox1,
            self.textbox2,
            self.textbox_power,
            self.spinbox_points,
            self.spinbox_step,
            self.step_unit,
            self.spinbox_settling,
            self.grid_cb,
            self.scope_display,
            self.load_curve_button,
            self.confirm_detector,
            self.scope_channel,
            self.scope_scale,
            self.scope_offset,
            self.scope_observation,
            self.scope_polarity,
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
    #     Release USB before waiting for a slow receiver connection.
    from Instruments.minicircuits_ssg import MiniCircuitsSSG

    with ExitStack() as probes, MiniCircuitsSSG() as source:
        tunwin = ReflectionWindow(source)
        tunwin.show()
        for check in tunwin.checks.values():
            probes.callback(check.wait)
            check.start()
        try:
            app.exec()
        finally:
            # Never release USB while a worker still uses it.
            for window in (tunwin, tunwin.calibration):
                if window is not None and window.worker is not None:
                    window.worker.stop()
                    window.worker.wait()
    # }}}


if __name__ == "__main__":
    main()
