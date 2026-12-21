"""Paired direct-source measurements for HP 423A calibration."""

from datetime import datetime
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


def save_regions(parent, regions, detector_id=None):
    """Write independent HDF5 files together in a new folder."""
    folder = qt6w.QFileDialog.getExistingDirectory(
        parent, "Choose a location for a new HP 423A folder"
    )
    if not folder:
        return
    kind = "calibrations" if detector_id else "pairs"
    dest = Path(folder) / f"HP423A_{kind}_{datetime.now():%Y%m%d_%H%M%S_%f}"
    with TemporaryDirectory(dir=folder) as directory:
        staged = Path(directory) / dest.name
        staged.mkdir()
        for i, region in enumerate(regions, 1):
            raw = region.raw[1] if detector_id else region[1][0]
            params = raw.get_prop("acq_params")
            name = (
                f"{i:02d}_{1000 * params['volts_per_div']:g}mV_div_"
                f"{params['start_dBm']:g}_to_{params['stop_dBm']:g}dBm.h5"
            )
            if detector_id:
                region.hdf5_write(name, str(staged), detector_id)
            else:
                for stage in region:
                    for node in stage:
                        node.hdf5_write(name, directory=str(staged))
        staged.rename(dest)
    parent.status.setText(f"Saved {len(regions)} {kind} in {dest}")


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
        self.regions = []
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
        self.auto_scale = qt6w.QCheckBox("Auto-scale by power region")
        self.auto_scale.setChecked(True)
        self.auto_scale.setToolTip(
            "Start from the 7 GHz HP 423A ranges with 20% headroom. "
            "Clear to use one scale starting at the selected V/div."
        )
        form.addRow(self.auto_scale)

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
        self.region = qt6w.QComboBox()
        inspect_form.addRow(self.region)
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
        self.region.currentIndexChanged.connect(self.select_stage)
        self.select_stage()

    @property
    def detector(self):
        return self.stage.currentData() == "detector"

    def select_stage(self):
        if self.detector and self.region.currentIndex() >= 0:
            self.records["detector"] = self.regions[
                self.region.currentIndex()
            ][1]
        self.raw, self.mean, self.scatter = self.records.get(
            self.stage.currentData(), (None, None, None)
        )
        self.auto_scale.setVisible(self.detector)
        self.region.setVisible(self.detector and len(self.regions) > 1)
        if self.detector:
            self.instructions.setText(
                "With RF off, replace the Gigatronics sensor with the HP 423A "
                "at the same RF cable endpoint. Connect its output to the "
                "scope. Auto-scale measures shared endpoints on both scales. "
                "Clipping retries only the current region."
            )
            self.start_button.setText("Acquire Detector")
            self.save_button.setText(
                "Save All Pairs…"
                if len(self.regions) > 1
                else "Save Paired Data…"
            )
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
        self.auto_scale.setEnabled(idle)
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
                auto_scale=self.detector and self.auto_scale.isChecked(),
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
        self.regions.clear()
        self.region.clear()
        if self.detector:
            self.records.pop("detector", None)
        else:
            self.records.clear()
            self.reference_path = None
        self.raw = None
        self.update_controls()
        levels = len(worker.powers) + max(0, len(worker.regions) - 1)
        self.progress.setRange(0, levels * len(worker.frequencies) * 3)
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
        if detector:
            # {{{ Pair this scale only with its measured reference levels.
            powers = raw.getaxis("source_power")
            reference = self.records["reference"]
            axis = reference[0].getaxis("source_power")
            first = int(np.searchsorted(axis, powers[0]))
            if len(powers) != len(axis):
                reference = tuple(
                    node["source_power", first : first + len(powers)].C
                    for node in reference
                )
                for node in reference:
                    node.get_prop("acq_params").update(
                        start_dBm=float(powers[0]), stop_dBm=float(powers[-1])
                    )
            self.regions.append((reference, self.records[stage]))
            scale = raw.get_prop("acq_params")["volts_per_div"]
            self.region.addItem(
                f"{powers[0]:g} to {powers[-1]:g} dBm · {scale:g} V/div"
            )
            self.region.setCurrentIndex(len(self.regions) - 1)
            # }}}
        else:
            self.select_stage()

    def show_readings(self):
        raw = self.raw
        self.level.setMaximum(raw.data.shape[0])
        self.point.setMaximum(raw.data.shape[1])
        self.level.setValue(1)
        self.point.setValue(1)
        self.inspect()
        if self.worker is None:
            self.progress.setRange(0, raw.data.size)
            self.progress.setValue(int(np.isfinite(raw.data).sum()))
        message = (
            f"{raw.get_prop('status').capitalize()} · "
            f"{self.progress.value()} / {self.progress.maximum()} readings "
            f"· RF {raw.get_prop('rf_status')}"
        )
        if self.detector and len(self.regions) > 1:
            message += f" · Region {self.region.currentIndex() + 1}"
        elif self.detector:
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
        if self.detector and len(self.regions) > 1:
            try:
                save_regions(self, self.regions)
            except Exception as error:
                qt6w.QMessageBox.warning(self, "Pair save failed", str(error))
            return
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
                    self.regions[0]
                    if self.detector
                    else (self.records["reference"],)
                )
                for stage in stages:
                    for node in stage:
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
        self.region.clear()
        self.regions.clear()
        self.records.clear()
        self.reference_path = path if status == "complete" else None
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
        layout = qt6w.QVBoxLayout(self)
        self.region = qt6w.QComboBox()
        layout.addWidget(self.region)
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
        for i, (reference, detector) in enumerate(parent.regions):
            try:
                curve = DetectorCalibration(reference[0], detector[0])
            except (ValueError, KeyError) as error:
                curve = str(error)
            self.region.addItem(parent.region.itemText(i), curve)
        self.region.setCurrentIndex(parent.region.currentIndex())
        self.region.currentIndexChanged.connect(self.draw)
        self.draw()

    @property
    def valid_curves(self):
        return [
            curve
            for i in range(self.region.count())
            if isinstance(
                curve := self.region.itemData(i), DetectorCalibration
            )
            and "Valid" in curve.reason
        ]

    def update_save(self):
        count = len(self.valid_curves)
        total = self.region.count()
        self.save_button.setText(
            f"Save Valid Regions ({count}/{total})…"
            if total > 1
            else "Save Calibration…"
        )
        self.save_button.setEnabled(
            bool(count and self.identity.text().strip())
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
        self.region.setVisible(self.region.count() > 1)
        curve = self.region.currentData()
        self.frequency.setEnabled(isinstance(curve, DetectorCalibration))
        if isinstance(curve, str):
            self.status.setText(curve)
        elif curve is not None:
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
        self.region.clear()
        self.region.addItem(Path(filename).name, curve)
        self.frequency.setValue(1)
        self.identity.setText(curve.detector_id)

    def save(self):
        try:
            if self.region.count() > 1:
                save_regions(
                    self, self.valid_curves, self.identity.text().strip()
                )
                return
            path = (
                self.parent()
                .parent()
                .output_path(
                    "Save Calibration", "HDF5 (*.h5 *.hdf5)", [".h5", ".hdf5"]
                )
            )
            if path is not None:
                curve = self.region.currentData()
                curve.save(path, self.identity.text())
                self.status.setText(
                    f"Saved calibration for {curve.detector_id} to {path}"
                )
        except Exception as error:
            qt6w.QMessageBox.warning(
                self, "Calibration save failed", str(error)
            )
