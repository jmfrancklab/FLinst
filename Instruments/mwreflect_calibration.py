"""Paired direct-source measurements for HP 423A calibration."""

from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import PySide6.QtWidgets as qt6w
from PySide6.QtCore import Qt
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from pyspecdata import nddata_hdf5

from Instruments.mwreflect_curve import DetectorCalibration, repeat_statistics

from Instruments.microwave_reflection_worker import (
    CalibrationWorker,
    reference_powers,
)


class CalibrationDialog(qt6w.QDialog):
    def __init__(self, parent, ip, port, address):
        super().__init__(parent)
        self.setPalette(parent.palette())
        self.setAutoFillBackground(True)
        self.setWindowTitle("HP 423A calibration")
        self.setWindowModality(Qt.ApplicationModal)
        self.setWindowFlag(Qt.WindowCloseButtonHint)
        self.network = dict(
            prologix_ip=ip, prologix_port=port, gpib_address=address
        )
        self.worker = self.raw = self.reference_path = None
        self.records = {}
        self.closing = False
        layout = qt6w.QVBoxLayout(self)
        self.stage = qt6w.QComboBox()
        self.stage.addItem("Gigatronics reference", "reference")
        self.stage.addItem("Scope — HP 423A detector", "detector")
        receivers = parent.measurement_combo
        self.stage.setPalette(receivers.palette())
        for i, name in enumerate(("Gigatronics", "Scope")):
            receiver = receivers.model().item(receivers.findData(name))
            self.stage.model().item(i).setEnabled(receiver.isEnabled())
        if not self.stage.model().item(0).isEnabled():
            self.stage.setCurrentIndex(1)
        stages = qt6w.QFormLayout()
        stages.addRow("Calibration stage", self.stage)
        layout.addLayout(stages)
        self.instructions = qt6w.QLabel()
        self.instructions.setWordWrap(True)
        layout.addWidget(self.instructions)
        form = qt6w.QFormLayout()
        layout.addLayout(form)
        self.points = qt6w.QSpinBox()
        self.points.setRange(2, 100001)
        self.points.setValue(101)
        form.addRow("Frequency points (5–9 GHz)", self.points)
        self.start_power = qt6w.QLineEdit()
        self.stop_power = qt6w.QLineEdit()
        self.step = qt6w.QLineEdit()
        form.addRow("Start power / dBm", self.start_power)
        form.addRow("Stop power / dBm", self.stop_power)
        form.addRow("Power step / dB", self.step)
        self.settling = qt6w.QDoubleSpinBox()
        self.settling.setRange(0, 10000)
        self.settling.setValue(10)
        form.addRow("Additional settling / ms", self.settling)

        self.start_button = qt6w.QPushButton("Acquire Reference")
        self.stop_button = qt6w.QPushButton("Stop")
        self.save_button = qt6w.QPushButton("Save Reference…")
        self.load_button = qt6w.QPushButton("Load Reference…")
        row = qt6w.QHBoxLayout()
        layout.addLayout(row)
        for button, callback in [
            (self.start_button, self.start),
            (self.stop_button, self.stop),
            (self.save_button, self.save),
            (self.load_button, self.load),
        ]:
            row.addWidget(button)
            button.clicked.connect(callback)
            button.setAutoDefault(False)
        self.progress = qt6w.QProgressBar()
        layout.addWidget(self.progress)
        self.status = qt6w.QLabel(
            "Three fresh readings per frequency and power."
        )
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.inspector = qt6w.QGroupBox("Reference readings")
        inspect_form = qt6w.QFormLayout(self.inspector)
        self.level = qt6w.QSpinBox()
        self.point = qt6w.QSpinBox()
        for label, field in [
            ("Power index", self.level),
            ("Frequency index", self.point),
        ]:
            inspect_form.addRow(label, field)
            field.setMinimum(1)
            field.valueChanged.connect(self.inspect)
        self.values = qt6w.QLabel()
        inspect_form.addRow(self.values)
        layout.addWidget(self.inspector)
        buttons = qt6w.QDialogButtonBox(qt6w.QDialogButtonBox.Close)
        self.review_button = buttons.addButton(
            "Review Curves…", qt6w.QDialogButtonBox.ActionRole
        )
        self.review_button.clicked.connect(self.review)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.stage.currentIndexChanged.connect(self.select_stage)
        self.select_stage()

    @property
    def detector(self):
        return self.stage.currentData() == "detector"

    def select_stage(self):
        self.raw, self.mean, self.scatter = self.records.get(
            self.stage.currentData(), (None, None, None)
        )
        if self.detector:
            self.instructions.setText(
                "With RF off, replace the Gigatronics sensor with the HP 423A "
                "at the same RF cable endpoint. Connect its output to the "
                "scope. Clipping widens the selected V/div and restarts "
                "the detector stage at one scale."
            )
            self.start_button.setText("Acquire Detector")
            self.save_button.setText("Save Paired Data…")
            self.status.setText(
                f"Reference: {self.reference_path.name}"
                if self.reference_path
                else "Load or save a complete Gigatronics reference."
            )
            if self.reference_path:
                self.show_grid(self.records["reference"][0])
        else:
            self.instructions.setText(
                "Connect the source directly to the Gigatronics sensor. "
                "Keep the same RF cable endpoint for the detector stage."
            )
            self.start_button.setText("Acquire Reference")
            self.save_button.setText("Save Reference…")
            self.status.setText(
                "Three fresh readings per frequency and power."
            )
        self.inspector.setTitle(
            "Detector readings" if self.detector else "Reference readings"
        )
        if self.raw is None:
            self.progress.setValue(0)
        else:
            self.show_readings()
        self.update_controls()

    def update_controls(self):
        idle = self.worker is None
        for field in (
            self.points,
            self.start_power,
            self.stop_power,
            self.step,
            self.settling,
        ):
            field.setEnabled(idle and not self.detector)
        self.review_button.setEnabled(idle)
        self.stage.setEnabled(idle)
        self.load_button.setEnabled(idle)
        self.start_button.setEnabled(
            idle and (not self.detector or self.reference_path is not None)
        )
        self.stop_button.setEnabled(not idle)
        self.save_button.setEnabled(idle and self.raw is not None)
        self.inspector.setVisible(idle and self.raw is not None)

    def start(self):
        if self.worker is not None or (
            self.detector and self.reference_path is None
        ):
            return
        try:
            if not all(
                w.text().strip()
                for w in (self.start_power, self.stop_power, self.step)
            ):
                raise ValueError(
                    "Enter the start power, stop power, and step."
                )
            powers = [
                float(w.text())
                for w in (self.start_power, self.stop_power, self.step)
            ]
            worker = CalibrationWorker(
                self.parent().source,
                *powers,
                reference=(
                    self.records["reference"][0] if self.detector else None
                ),
                **(
                    self.parent().scope_settings
                    if self.detector
                    else self.network
                ),
                points=self.points.value(),
                settling_ms=self.settling.value(),
                parent=self,
            )
        except ValueError as error:
            self.status.setText(f"Cannot start acquisition: {error}")
            return
        self.worker = worker
        if self.detector:
            self.records.pop("detector", None)
        else:
            self.records.clear()
            self.reference_path = None
        self.raw = None
        self.update_controls()
        self.progress.setRange(
            0, len(worker.powers) * len(worker.frequencies) * 3
        )
        self.progress.setValue(0)
        self.status.setText(f"Acquiring {self.stage.currentText()}…")
        worker.readings.connect(self.progress.setValue)
        worker.ranging.connect(self.status.setText)
        worker.result.connect(self.set_readings)
        worker.failed.connect(self.status.setText)
        worker.finished.connect(self.on_finished)
        worker.start()

    def stop(self):
        self.worker.stop()
        self.stop_button.setEnabled(False)
        self.status.setText("Stopping after the current instrument call…")

    def reject(self):
        if self.worker is not None:
            self.closing = True
            self.stop()
        else:
            super().reject()

    def on_finished(self):
        self.worker.deleteLater()
        self.worker = None
        self.update_controls()
        if (
            self.closing
            and self.raw is not None
            and not self.raw.get_prop("errors")
        ):
            self.reject()
            if self.parent().closing:
                self.parent().close()
        self.parent().closing = self.closing = False

    def set_readings(self, raw):
        if raw is None:
            return
        # {{{ An incomplete triplet leaves its mean and sample SD unset.
        #     Average meter readings in mW and preserve signed scope voltages.
        detector = raw.get_units() == "mV"
        stage = "detector" if detector else "reference"
        average, sd = repeat_statistics(raw)
        mean = raw["repeat", 0].C.name(stage + "_mean")
        mean.data = average if detector else 10 * np.log10(average)
        scatter = raw["repeat", 0].C.name(stage + "_scatter")
        scatter.set_units("mV" if detector else "mW")
        scatter.data = sd
        self.records[stage] = raw, mean, scatter
        # }}}
        self.select_stage()

    def show_readings(self):
        raw = self.raw
        self.level.setMaximum(raw.data.shape[0])
        self.point.setMaximum(raw.data.shape[1])
        self.level.setValue(1)
        self.point.setValue(1)
        self.inspect()
        count = int(np.isfinite(raw.data).sum())
        self.progress.setRange(0, raw.data.size)
        self.progress.setValue(count)
        message = (
            f"{raw.get_prop('status').capitalize()} · {count} / "
            f"{raw.data.size} readings · RF {raw.get_prop('rf_status')}"
        )
        if self.detector:
            message += (
                f" · {raw.get_prop('acq_params')['volts_per_div']:g} V/div"
            )
        self.status.setText(message)

    def inspect(self):
        if self.raw is None:
            return
        i, j = self.level.value() - 1, self.point.value() - 1
        if i >= self.raw.data.shape[0] or j >= self.raw.data.shape[1]:
            return
        readings = ", ".join(
            f"{v:g}" if np.isfinite(v) else "—" for v in self.raw.data[i, j]
        )
        units = self.raw.get_units()
        stats = "Incomplete triplet"
        if np.isfinite(self.mean.data[i, j]):
            stats = (
                f"Mean {self.mean.data[i, j]:g} {units} · "
                f"SD {self.scatter.data[i, j]:g} {self.scatter.get_units()}"
            )
        self.values.setText(
            f"{self.raw.getaxis('frequency')[j] / 1e9:.9g} GHz at "
            f"{self.raw.getaxis('source_power')[i]:g} dBm\n"
            f"Readings {readings} {units}\n{stats}"
        )

    def save(self):
        path = self.parent().output_path(
            self.save_button.text().rstrip("…"),
            "HDF5 (*.h5 *.hdf5)",
            [".h5", ".hdf5"],
        )
        if path is None:
            return
        try:
            with TemporaryDirectory(dir=path.parent) as directory:
                stages = (
                    ("reference", "detector")
                    if self.detector
                    else ("reference",)
                )
                for stage in stages:
                    for node in self.records[stage]:
                        node.hdf5_write(path.name, directory=directory)
                (Path(directory) / path.name).replace(path)
        except Exception as error:
            qt6w.QMessageBox.warning(
                self, "Calibration save failed", str(error)
            )
            return
        if not self.detector:
            self.reference_path = (
                path if self.raw.get_prop("status") == "complete" else None
            )
        self.status.setText(
            f"Saved {self.raw.get_prop('status')} "
            f"{self.stage.currentData()} data to {path}"
        )

    def load(self):
        filename, _ = qt6w.QFileDialog.getOpenFileName(
            self, "Load Reference", "", "HDF5 (*.h5 *.hdf5)"
        )
        if not filename:
            return
        path = Path(filename)
        try:
            raw = nddata_hdf5(
                path.name + "/reference_readings", directory=str(path.parent)
            )
            params = raw.get_prop("acq_params")
            powers = raw.getaxis("source_power")
            freq = raw.getaxis("frequency")
            status = raw.get_prop("status")
            if not (
                params["stage"] == "gigatronics_reference"
                and list(raw.dimlabels)
                == ["source_power", "frequency", "repeat"]
                and raw.get_units() == raw.get_units("source_power") == "dBm"
                and raw.get_units("frequency") == "Hz"
                and raw.data.shape == (len(powers), len(freq), 3)
                and np.array_equal(raw.getaxis("repeat"), [1, 2, 3])
                and 2 <= len(freq) == params["points"] <= 100001
                and np.array_equal(
                    freq, np.rint(np.linspace(5e9, 9e9, len(freq)))
                )
                and np.array_equal(
                    powers,
                    reference_powers(
                        params["start_dBm"],
                        params["stop_dBm"],
                        params["step_dB"],
                    ),
                )
                and 0 <= params["settling_ms"] <= 10000
                and status in ("complete", "canceled", "error")
                and bool(raw.get_prop("complete"))
                == np.isfinite(raw.data).all()
                and not np.isinf(raw.data).any()
                and not np.isin(raw.data, [-999.9, 9e40]).any()
                and (
                    status != "complete"
                    or (
                        np.isfinite(raw.data).all()
                        and raw.get_prop("rf_status") == "off"
                        and not raw.get_prop("errors")
                        and raw.get_prop("source_identification")["serial"]
                        and raw.get_prop("meter_identification")
                    )
                )
            ):
                raise ValueError(
                    "Inconsistent Gigatronics reference grid or status."
                )
        except Exception as error:
            qt6w.QMessageBox.warning(self, "Reference load failed", str(error))
            return
        self.reference_path = path if status == "complete" else None
        self.records.clear()
        self.set_readings(raw)
        self.show_grid(raw)
        self.status.setText(f"Loaded {status} reference from {path}")
        self.update_controls()

    def review(self):
        dialog = CurveReview(self)
        dialog.exec()
        dialog.deleteLater()

    def show_grid(self, raw):
        params = raw.get_prop("acq_params")
        self.points.setValue(params["points"])
        self.settling.setValue(params["settling_ms"])
        for field, key in [
            (self.start_power, "start_dBm"),
            (self.stop_power, "stop_dBm"),
            (self.step, "step_dB"),
        ]:
            field.setText(f"{params[key]:g}")


class CurveReview(qt6w.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("HP 423A calibration curves")
        self.setWindowModality(Qt.ApplicationModal)
        self.setWindowFlag(Qt.WindowCloseButtonHint)
        self.setPalette(parent.palette())
        self.setAutoFillBackground(True)
        self.resize(760, 540)
        self.curve = None
        layout = qt6w.QVBoxLayout(self)
        row = qt6w.QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(qt6w.QLabel("Frequency index"))
        self.frequency = qt6w.QSpinBox()
        self.frequency.setRange(1, 1)
        row.addWidget(self.frequency)
        row.addWidget(qt6w.QLabel("HP 423A detector ID"))
        self.identity = qt6w.QLineEdit()
        self.identity.setPlaceholderText("Serial number or bench label")
        row.addWidget(self.identity, 1)
        self.figure = Figure(layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.axes = self.figure.add_subplot(111)
        self.figure.set_facecolor("#202020")
        layout.addWidget(self.canvas, 1)
        self.status = qt6w.QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        buttons = qt6w.QDialogButtonBox(qt6w.QDialogButtonBox.Close)
        buttons.addButton(
            "Open Data…", qt6w.QDialogButtonBox.ActionRole
        ).clicked.connect(self.load)
        self.save_button = buttons.addButton(
            "Save Calibration…", qt6w.QDialogButtonBox.ActionRole
        )
        self.save_button.clicked.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.frequency.valueChanged.connect(self.draw)
        self.identity.textChanged.connect(self.update_save)
        self.status.setText(
            "Open a paired HDF5 measurement or a saved calibration."
        )
        if "detector" in parent.records:
            try:
                self.curve = DetectorCalibration(
                    parent.records["reference"][0],
                    parent.records["detector"][0],
                )
            except (ValueError, KeyError) as error:
                self.status.setText(str(error))
        self.draw()

    def update_save(self):
        self.save_button.setEnabled(
            bool(
                self.curve
                and "Valid" in self.curve.reason
                and self.identity.text().strip()
            )
        )

    def draw(self):
        self.axes.clear()
        self.axes.set_facecolor("#202020")
        self.axes.tick_params(colors="white")
        for spine in self.axes.spines.values():
            spine.set_color("white")
        self.axes.xaxis.label.set_color("white")
        self.axes.yaxis.label.set_color("white")
        self.axes.set_xlabel("Polarity-corrected detector voltage / mV")
        self.axes.set_ylabel("Gigatronics reference power / mW")
        self.frequency.setEnabled(self.curve is not None)
        if self.curve is not None:
            curve = self.curve
            self.frequency.setMaximum(len(curve.reason))
            j = self.frequency.value() - 1
            hz = curve.power.getaxis("frequency")[j]
            valid = curve.reason[j] == "Valid"
            self.axes.errorbar(
                curve.voltage.data[:, j],
                curve.power.data[:, j],
                xerr=curve.voltage.get_error()[:, j],
                yerr=curve.power.get_error()[:, j],
                fmt="o-" if valid else "o",
                capsize=3,
                color="#70baff" if valid else "#ff917e",
            )
            self.axes.set_title(f"{hz / 1e9:.9g} GHz", color="white")
            domain = curve.coverage.data[j]
            coverage = (
                f"{domain[0]:g} to {domain[1]:g} mV"
                if valid
                else f"Rejected: {curve.reason[j]}"
            )
            count = curve.reason.count("Valid")
            self.status.setText(
                f"{coverage} · {count}/{len(curve.reason)} "
                "valid frequencies. Error bars show one sample SD."
            )
        self.update_save()
        self.canvas.draw_idle()

    def load(self):
        filename, _ = qt6w.QFileDialog.getOpenFileName(
            self, "Open Paired Data or Calibration", "", "HDF5 (*.h5 *.hdf5)"
        )
        if not filename:
            return
        try:
            curve = DetectorCalibration.load(filename, allow_pair=True)
        except Exception as error:
            qt6w.QMessageBox.warning(
                self, "Cannot open calibration data", str(error)
            )
            return
        self.curve = curve
        self.frequency.setValue(1)
        self.identity.setText(curve.detector_id)
        self.draw()

    def save(self):
        path = (
            self.parent()
            .parent()
            .output_path(
                "Save Calibration", "HDF5 (*.h5 *.hdf5)", [".h5", ".hdf5"]
            )
        )
        if path is not None:
            try:
                self.curve.save(path, self.identity.text())
            except Exception as error:
                qt6w.QMessageBox.warning(
                    self, "Calibration save failed", str(error)
                )
                return
            self.status.setText(
                f"Saved calibration for {self.curve.detector_id} to {path}"
            )
