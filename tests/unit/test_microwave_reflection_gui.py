import importlib.util
import contextlib
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import numpy as np
import h5py
from pyspecdata import nddata, nddata_hdf5
import PySide6.QtWidgets as qt6w
from PySide6.QtTest import QTest
import test_microwave_reflection_worker as worker_tests

# {{{ Use the real Qt worker with the existing controlled instrument fixtures.
spec = importlib.util.spec_from_file_location(
    "reflection_gui",
    pathlib.Path(__file__).resolve().parents[2]
    / "Instruments/microwave_reflection_gui.py",
)
# SINGLE_USE_EXCEPTION Used by tests after loading the module.
gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gui)
# Keep a QApplication alive even when the QCoreApplication tests run first.
app = qt6w.QApplication.instance() or qt6w.QApplication([])
# }}}


class TestReflectionGUI(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="mwreflect-test-")
        self.addCleanup(self.directory.cleanup)
        self.bench = worker_tests.TestReflectionWorker()
        self.bench.setUp()
        self.addCleanup(self.bench.doCleanups)
        for patcher in [
            mock.patch.dict(
                sys.modules,
                {
                    "Instruments.microwave_reflection_worker": (
                        worker_tests.module
                    )
                },
            ),
            mock.patch.object(gui, "PROLOGIX_IP", "test.invalid"),
            mock.patch.object(gui, "PROLOGIX_PORT", 1234),
            mock.patch.object(gui, "GIGATRONICS_ADDRESS", 13),
            mock.patch.object(gui, "GDS_IP", ""),
            mock.patch.object(gui, "GDS_PORT", 0),
            mock.patch.object(qt6w.QMessageBox, "warning"),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.gate = threading.Event()
        with mock.patch(
            "socket.socket", side_effect=AssertionError("Network")
        ):
            self.window = gui.ReflectionWindow(self.bench.source)
            for check in self.window.checks.values():
                check.error = ""
            self.window.set_receivers()
            self.window.show()
            app.processEvents()

    def tearDown(self):
        self.gate.set()
        self.window.on_stop()
        if self.window.worker is not None:
            self.window.worker.stop()
            self.assertTrue(self.window.worker.wait(5000))
        app.processEvents()
        self.window.close()
        app.processEvents()

    def wait_until(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(5)
        self.assertTrue(predicate())

    def enter_settings(self):
        self.window.rf_path_combo.setCurrentIndex(1)
        self.window.textbox1.setText("5")
        self.window.textbox2.setText("7")
        self.window.textbox_power.setText("-10")
        self.window.spinbox_points.setValue(3)

    def pause_second_read(self, event):
        if event == ("read", "TR2") and self.bench.events.count(event) == 2:
            if not self.gate.wait(3):
                raise TimeoutError("Test did not release the meter")

    def hold_cleanup(self, event):
        if event == ("rf", False) and not self.gate.wait(5):
            raise TimeoutError("Test did not release source cleanup")

    def test_startup_is_idle_and_connection_fields_are_not_editable(self):
        """Check the default plot, read-only connections, and tab order."""
        w = self.window
        self.assertFalse(self.bench.events)
        self.assertIsNone(w.rf_path_combo.currentData())
        self.assertFalse(w.scope_box.isVisible())
        self.assertEqual(w.spinbox_points.value(), 101)
        self.assertEqual(w.spinbox_settling.value(), 10)
        self.assertEqual(w.axes.get_xlabel(), "Frequency / GHz")
        self.assertEqual(w.axes.get_ylabel(), "Reflected power / dBm")
        self.assertEqual(w.axes.xaxis.label.get_color(), "white")
        self.assertFalse(w.measurement_combo.isVisible())
        QTest.keyClick(w.settings_button, gui.qt6c.Qt.Key_Space)
        self.assertTrue(w.measurement_combo.isVisible())
        connections = next(
            box
            for box in w.findChildren(qt6w.QGroupBox)
            if box.title() == "Connections"
        )
        self.assertFalse(connections.findChildren(qt6w.QLineEdit))
        w.measurement_combo.setFocus()
        for control in [
            w.rf_path_combo,
            w.textbox1,
            w.textbox2,
            w.textbox_power,
        ]:
            QTest.keyClick(app.focusWidget(), gui.qt6c.Qt.Key_Tab)
            self.assertIs(app.focusWidget(), control)

    def test_explicit_range_power_and_connections_are_required(self):
        """Enter valid and invalid sweep settings to verify that acquisition
        starts only with explicit limits, power, and a configured
        connection.
        """
        self.assertFalse(self.window.draw_button.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())
        self.window.textbox1.setText("5")
        self.window.textbox2.setText("7")
        self.assertFalse(self.window.draw_button.isEnabled())
        self.window.textbox_power.setText("-10")
        self.assertFalse(self.window.draw_button.isEnabled())
        self.window.on_recapture()
        self.assertFalse(self.bench.events)
        self.window.rf_path_combo.setCurrentIndex(1)
        self.assertTrue(self.window.draw_button.isEnabled())
        self.assertTrue(self.window.repeat_button.isEnabled())
        self.window.textbox2.setText("5")
        self.assertFalse(self.window.draw_button.isEnabled())
        self.enter_settings()
        with mock.patch.object(gui, "PROLOGIX_IP", None):
            self.window.update_controls()
            self.assertFalse(self.window.draw_button.isEnabled())
        self.assertFalse(self.bench.events)

    def test_group_separators_cannot_start_a_sweep(self):
        """Reject grouped numbers so accepted input can be parsed as floats."""
        for field, text in [
            (self.window.textbox1, "0,005"),
            (self.window.textbox2, "0,007"),
            (self.window.textbox_power, "-0,010"),
        ]:
            with self.subTest(text=text):
                self.enter_settings()
                field.setText(text)
                self.assertFalse(field.hasAcceptableInput())
                self.assertFalse(self.window.draw_button.isEnabled())
                self.assertFalse(self.window.repeat_button.isEnabled())

    def test_startup_selects_only_identified_receivers(self):
        """Enable only identified receivers in both windows."""
        for meter, scope, selected in [
            (True, False, "Gigatronics"),
            (False, True, "Scope"),
            (True, True, "Gigatronics"),
            (False, False, None),
        ]:
            with (
                self.subTest(meter=meter, scope=scope),
                mock.patch.object(gui, "GDS_IP", "scope.invalid"),
                mock.patch.object(gui, "GDS_PORT", 3002),
                mock.patch(
                    "Instruments.mwreflect_connection.meter_identity",
                    side_effect=None if meter else TimeoutError("No meter"),
                ) as meter_probe,
                mock.patch(
                    "Instruments.gds3504_eth.GDS3504",
                    side_effect=None if scope else TimeoutError("No scope"),
                ) as scope_probe,
            ):
                window = gui.ReflectionWindow(self.bench.source)
                combo = window.measurement_combo
                self.assertEqual(combo.currentIndex(), -1)
                self.assertIn("Checking", window.status_text.text())
                self.assertFalse(window.draw_button.isEnabled())
                for check in window.checks.values():
                    check.start()
                for check in window.checks.values():
                    self.assertTrue(check.wait(2000))
                app.processEvents()
                meter_probe.assert_called_once_with("test.invalid", 1234, 13)
                scope_probe.assert_called_once_with("scope.invalid", 3002)
                self.assertEqual(combo.currentData(), selected)
                window.rf_path_combo.setCurrentIndex(1)
                window.textbox1.setText("5")
                window.textbox2.setText("7")
                window.textbox_power.setText("-10")
                self.assertEqual(
                    window.draw_button.isEnabled(), meter or scope
                )
                self.assertEqual(
                    window.repeat_button.isEnabled(), meter or scope
                )
                window.on_calibrate()
                if selected is None:
                    self.assertIsNone(window.calibration)
                    for text in ["No receiver", "GPIB", "Socket Server"]:
                        self.assertIn(text, window.status_text.text())
                else:
                    dialog = window.calibration
                    for box in [combo, dialog.stage]:
                        self.assertEqual(
                            box.model().item(0).isEnabled(), meter
                        )
                        self.assertEqual(
                            box.model().item(1).isEnabled(), scope
                        )
                    self.assertEqual(dialog.detector, not meter)
                    dialog.close()
                window.close()
        self.assertFalse(self.bench.events)

    def test_slow_meter_does_not_block_or_replace_scope(self):
        """Keep the scope usable while the Prologix handshake is pending."""
        window = self.window
        combo = window.measurement_combo
        combo.setCurrentIndex(-1)
        for check in window.checks.values():
            check.error = None
        window.set_receivers()
        self.enter_settings()
        with (
            mock.patch.object(gui, "GDS_IP", "scope.invalid"),
            mock.patch.object(gui, "GDS_PORT", 3002),
            mock.patch(
                "Instruments.mwreflect_connection.meter_identity",
                side_effect=lambda *args: self.gate.wait(5),
            ),
            mock.patch("Instruments.gds3504_eth.GDS3504"),
        ):
            for check in window.checks.values():
                check.start()
            try:
                self.wait_until(lambda: combo.currentData() == "Scope")
                self.assertTrue(window.checks["Gigatronics"].isRunning())
                self.assertFalse(combo.model().item(0).isEnabled())
                self.assertTrue(window.draw_button.isEnabled())
                self.assertTrue(window.repeat_button.isEnabled())
                window.on_calibrate()
                stage = window.calibration.stage
                self.assertFalse(stage.model().item(0).isEnabled())
            finally:
                self.gate.set()
                for check in window.checks.values():
                    self.assertTrue(check.wait(2000))
            app.processEvents()
            self.assertEqual(combo.currentData(), "Scope")
            self.assertTrue(combo.model().item(0).isEnabled())
            self.assertTrue(stage.model().item(0).isEnabled())
            self.assertEqual(stage.currentData(), "detector")
            window.calibration.close()
        self.assertFalse(self.bench.events)

    def test_excess_power_cannot_start_single_or_repeat_sweep(self):
        """Try excessive and nonfinite power through both sweep controls so
        neither can issue an invalid RF request.
        """
        self.enter_settings()
        for power in ["20.1", "22", "22.1", "23", "100", "nan", "inf"]:
            with self.subTest(power=power):
                self.window.textbox_power.setText(power)
                self.assertFalse(
                    self.window.textbox_power.hasAcceptableInput()
                )
                self.assertFalse(self.window.draw_button.isEnabled())
                self.assertFalse(self.window.repeat_button.isEnabled())
                self.window.on_recapture()
                self.window.on_repeat()
                self.assertIsNone(self.window.worker)
                self.assertFalse(self.bench.events)
        self.window.textbox_power.setText("20")
        self.assertTrue(self.window.draw_button.isEnabled())

    def test_path_switch_preserves_limits_and_blocks_invalid_sweeps(self):
        self.enter_settings()
        for index, lower, upper in [(1, 5, 8), (2, 7, 9), (3, 5, 9)]:
            with self.subTest(index=index):
                self.window.rf_path_combo.setCurrentIndex(index)
                self.window.textbox1.setText(str(lower))
                self.window.textbox2.setText(str(upper))
                self.assertTrue(self.window.draw_button.isEnabled())
                self.assertIn(
                    f"allowed sweep: {lower}–{upper} GHz",
                    self.window.band_label.text(),
                )
                self.window.textbox2.setText(f"{upper + 1e-9:.9f}")
                self.assertFalse(self.window.draw_button.isEnabled())
                self.window.on_recapture()
                self.assertIsNone(self.window.worker)
        self.window.rf_path_combo.setCurrentIndex(2)
        self.assertEqual(self.window.textbox1.text(), "5")
        self.assertEqual(self.window.textbox2.text(), "9.000000001")
        self.window.textbox2.setText("9")
        self.assertIn("7–9 GHz", self.window.settings_error)
        self.assertFalse(self.window.repeat_button.isEnabled())
        self.window.rf_path_combo.setCurrentIndex(3)
        self.assertTrue(self.window.draw_button.isEnabled())
        self.assertFalse(self.bench.events)

    def test_unconfigured_scope_limits_power_and_never_starts_acquisition(
        self,
    ):
        self.enter_settings()
        self.window.settings_button.click()
        self.window.textbox_power.setText("20")
        self.window.measurement_combo.setCurrentIndex(1)
        self.assertTrue(self.window.scope_box.isVisible())
        self.assertEqual(self.window.textbox_power.text(), "20")
        self.assertFalse(self.window.textbox_power.hasAcceptableInput())
        self.assertIn("+17 dBm", self.window.settings_error)
        self.window.textbox_power.setText("17")
        self.assertTrue(self.window.textbox_power.hasAcceptableInput())
        self.assertIn("gds_port", self.window.settings_error)
        self.assertFalse(self.window.draw_button.isEnabled())
        self.assertFalse(self.window.repeat_button.isEnabled())
        self.assertTrue(self.window.calibration_button.isEnabled())
        self.assertEqual(self.window.scope_channel.currentText(), "CH1")
        self.assertEqual(self.window.scope_scale.currentData(), 0.01)
        self.assertEqual(self.window.scope_observation.currentData(), 10)
        self.assertEqual(
            self.window.axes.get_ylabel(),
            "Detector voltage (polarity corrected) / mV",
        )
        self.window.on_recapture()
        self.window.on_repeat()
        self.assertIsNone(self.window.worker)
        self.assertFalse(self.bench.events)
        self.window.measurement_combo.setCurrentIndex(0)
        self.window.textbox_power.setText("20")
        self.assertTrue(self.window.draw_button.isEnabled())

    def open_reference(self):
        self.window.measurement_combo.setCurrentIndex(1)
        self.window.calibration_button.click()
        dialog = self.window.calibration
        self.assertTrue(dialog.isVisible())
        self.assertFalse(self.bench.events)
        self.bench.source.get_power.side_effect = lambda: (
            self.bench.source.set_power.call_args.args[0]
        )
        dialog.points.setValue(3)
        dialog.settling.setValue(0)
        dialog.start_power.setText("-10")
        dialog.stop_power.setText("-9")
        dialog.step.setText("1")
        return dialog

    def test_reference_grid_three_triggers_linear_mean_and_reload(self):
        dialog = self.open_reference()
        self.bench.powers = iter(["-10", "-20", "-30"] * 6)
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        raw = dialog.raw
        self.assertEqual(raw.get_prop("status"), "complete")
        self.assertIsNone(dialog.reference_path)
        self.assertEqual(raw.get_prop("rf_status"), "off")
        self.assertEqual(
            raw.get_prop("meter_identification"), self.bench.identification
        )
        self.assertEqual(
            raw.get_prop("source_identification")["serial"], "123"
        )
        np.testing.assert_equal(raw.data.shape, (2, 3, 3))
        np.testing.assert_equal(raw.getaxis("source_power"), [-10, -9])
        np.testing.assert_equal(raw.getaxis("frequency"), [5e9, 7e9, 9e9])
        np.testing.assert_equal(raw.getaxis("repeat"), [1, 2, 3])
        mean = 10 * np.log10((0.1 + 0.01 + 0.001) / 3)
        sd = np.std([0.1, 0.01, 0.001], ddof=1)
        np.testing.assert_allclose(dialog.mean.data, mean)
        np.testing.assert_allclose(dialog.scatter.data, sd)
        events = [
            e
            for e in self.bench.events
            if e[0] in ("power", "frequency")
            or e == ("write", "TR2")
            or (e[0] == "write" and e[1].startswith("AE FR"))
        ]
        expected = []
        for power in (-10, -9):
            expected.append(("power", power))
            for freq in (5e9, 7e9, 9e9):
                expected.extend(
                    [("frequency", freq), ("write", f"AE FR {freq:.0f} HZ")]
                    + [("write", "TR2")] * 3
                )
        self.assertEqual(events, expected)
        self.assertEqual(self.bench.events.count(("tcp.open",)), 1)
        self.assertFalse(self.window.traces)
        destination = pathlib.Path(self.directory.name) / "reference.h5"
        with mock.patch.object(
            qt6w.QFileDialog,
            "getSaveFileName",
            return_value=(str(destination), ""),
        ) as save:
            dialog.save_button.click()
        self.assertIs(save.call_args.args[0], dialog)
        self.assertEqual(dialog.reference_path, destination)
        for original in (raw, dialog.mean, dialog.scatter):
            loaded = nddata_hdf5(
                f"{destination.name}/{original.name()}",
                directory=self.directory.name,
            )
            self.assertEqual(loaded.get_units(), original.get_units())
            self.assertEqual(
                loaded.get_prop("started_utc"), raw.get_prop("started_utc")
            )
            np.testing.assert_array_equal(loaded.data, original.data)
        dialog.points.setValue(21)
        with mock.patch.object(
            qt6w.QFileDialog,
            "getOpenFileName",
            return_value=(str(destination), ""),
        ):
            dialog.load_button.click()
        self.assertIn("Loaded complete", dialog.status.text())
        self.assertEqual(dialog.points.value(), 3)
        for axis in raw.dimlabels:
            np.testing.assert_array_equal(
                dialog.raw.getaxis(axis), raw.getaxis(axis)
            )

    def test_invalid_reference_file_preserves_the_current_reference(self):
        dialog = self.open_reference()
        self.bench.powers = iter(["-10"] * 18)
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        path = pathlib.Path(self.directory.name) / "reference.h5"
        with mock.patch.object(self.window, "output_path", return_value=path):
            dialog.save_button.click()
        original = dialog.raw
        broken = original.C.setaxis("frequency", [5e9, 6e9, 9e9])
        broken.hdf5_write("invalid.h5", directory=self.directory.name)
        with mock.patch.object(
            qt6w.QFileDialog,
            "getOpenFileName",
            return_value=(str(path.with_name("invalid.h5")), ""),
        ):
            dialog.load_button.click()
        self.assertEqual(dialog.reference_path, path)
        self.assertIs(dialog.raw, original)
        qt6w.QMessageBox.warning.assert_called_once()
        before = path.read_bytes()
        with (
            mock.patch.object(self.window, "output_path", return_value=path),
            mock.patch.object(
                dialog.scatter, "hdf5_write", side_effect=OSError("disk full")
            ),
        ):
            dialog.save_button.click()
        self.assertEqual(path.read_bytes(), before)

    def test_reference_invalid_first_reading_reports_source_settings(self):
        dialog = self.open_reference()
        dialog.start_power.setText("-50")
        dialog.stop_power.setText("-49")
        self.bench.powers = iter(["+9.0000E+40"])
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        self.assertIn("5 GHz", dialog.status.text())
        self.assertIn("-50 dBm", dialog.status.text())
        self.assertIn("9e+40", dialog.status.text())
        self.assertIn("RF off", dialog.status.text())
        self.assertTrue(np.isnan(dialog.raw.data).all())
        self.assertEqual(dialog.raw.get_prop("rf_status"), "off")
        self.assertEqual(self.bench.events.count(("write", "TR2")), 1)

    def test_reference_partial_triplet_cancel_failure_save_and_reload(self):
        dialog = self.open_reference()
        path = pathlib.Path(self.directory.name) / "partial.h5"
        for error in (False, True):
            with self.subTest(error=error):
                self.bench.powers = iter(["-15", "-999.9"])
                self.bench.hook = (
                    None
                    if error
                    else lambda event: (
                        dialog.worker.stop()
                        if event == ("read", "TR2")
                        else None
                    )
                )
                dialog.start_button.click()
                self.wait_until(lambda: dialog.worker is None)
                status = "error" if error else "canceled"
                self.assertEqual(dialog.raw.get_prop("status"), status)
                self.assertFalse(dialog.raw.get_prop("complete"))
                self.assertIsNone(dialog.reference_path)
                self.assertEqual(dialog.raw.get_prop("rf_status"), "off")
                self.assertEqual(np.isfinite(dialog.raw.data).sum(), 1)
                self.assertIn("-15, —, —", dialog.values.text())
                self.assertTrue(np.isnan(dialog.mean.data).all())
                with mock.patch.object(
                    self.window, "output_path", return_value=path
                ):
                    dialog.save_button.click()
                with mock.patch.object(
                    qt6w.QFileDialog,
                    "getOpenFileName",
                    return_value=(str(path), ""),
                ):
                    dialog.load_button.click()
                self.assertIn(f"Loaded {status}", dialog.status.text())
                self.assertIsNone(dialog.reference_path)

    def test_reference_close_waits_for_rf_off_and_preserves_cleanup_error(
        self,
    ):
        for fail in (True, False):
            with self.subTest(fail=fail):
                self.bench.events.clear()
                self.bench.failures.clear()
                dialog = self.open_reference()
                self.bench.powers = iter(["-10"])
                gate = threading.Event()

                def hold_read(event):
                    if event == ("read", "TR2"):
                        gate.wait(3)

                self.bench.hook = hold_read
                if fail:
                    self.bench.failures[("rf", False)] = OSError(
                        "RF-off failed"
                    )
                dialog.start_button.click()
                self.wait_until(lambda: ("read", "TR2") in self.bench.events)
                self.window.close()
                self.assertTrue(self.window.isVisible())
                gate.set()
                self.wait_until(lambda: dialog.worker is None)
                self.assertEqual(self.window.isVisible(), fail)
                self.assertEqual(dialog.isVisible(), fail)
                self.assertIn(("rf", False), self.bench.events)
                if fail:
                    self.assertIn("RF-off failed", dialog.status.text())
                    self.assertIsNone(dialog.reference_path)
                    dialog.close()

    def test_calibration_window_dismisses_and_reopens(self):
        dialog = self.open_reference()
        box = dialog.findChild(qt6w.QDialogButtonBox)
        for close in (
            box.button(qt6w.QDialogButtonBox.Close).click,
            lambda: QTest.keyClick(dialog, gui.qt6c.Qt.Key_Escape),
            dialog.close,
        ):
            close()
            self.assertFalse(dialog.isVisible())
            self.assertTrue(self.window.isVisible())
            self.assertIsNone(app.activeModalWidget())
            self.window.calibration_button.click()
            self.assertTrue(dialog.isVisible())
        self.assertFalse(self.bench.events)

    def test_calibration_close_button_waits_for_active_read(self):
        self.enter_settings()
        dialog = self.open_reference()
        self.bench.hook = self.pause_second_read
        dialog.start_button.click()
        self.wait_until(lambda: self.bench.events.count(("read", "TR2")) == 2)
        with (
            mock.patch.object(gui, "GDS_IP", "scope.invalid"),
            mock.patch.object(gui, "GDS_PORT", 3002),
        ):
            self.window.update_controls()
            self.assertFalse(self.window.settings_error)
            self.window.on_recapture()
            self.window.on_repeat()
            self.assertIsNone(self.window.worker)
            self.assertFalse(self.window.repeating)
        box = dialog.findChild(qt6w.QDialogButtonBox)
        box.button(qt6w.QDialogButtonBox.Close).click()
        self.assertTrue(dialog.isVisible())
        self.gate.set()
        self.wait_until(lambda: not dialog.isVisible())
        self.assertTrue(self.window.isVisible())
        self.assertEqual(dialog.raw.get_prop("status"), "canceled")
        self.assertEqual(dialog.raw.get_prop("rf_status"), "off")
        self.assertIsNone(app.activeModalWidget())

    def test_scope_calibration_requires_saved_reference_and_pairs_readings(
        self,
    ):
        dialog = self.open_reference()
        scope = self.bench.scope_fixture()
        self.enterContext(mock.patch.object(gui, "GDS_IP", "mock"))
        self.enterContext(mock.patch.object(gui, "GDS_PORT", 1234))
        dialog.stage.setCurrentIndex(1)
        self.assertFalse(dialog.start_button.isEnabled())
        dialog.stage.setCurrentIndex(0)
        self.bench.powers = iter(["-10"] * 18)
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        reference = dialog.raw
        dialog.stage.setCurrentIndex(1)
        self.assertFalse(dialog.start_button.isEnabled())
        dialog.stage.setCurrentIndex(0)
        path = pathlib.Path(self.directory.name) / "reference.h5"
        with mock.patch.object(self.window, "output_path", return_value=path):
            dialog.save_button.click()
        dialog.stage.setCurrentIndex(1)
        self.assertFalse(dialog.step.isEnabled())
        self.assertTrue(dialog.start_button.isEnabled())
        with mock.patch.object(self.bench.source, "serial_number", "wrong"):
            dialog.start_button.click()
        self.assertIsNone(dialog.worker)
        self.assertIn("serial", dialog.status.text())
        scope.configure.assert_not_called()
        self.bench.powers = iter(["-1", "-2", "-3"] * 6)
        dialog.start_button.click()
        self.assertFalse(dialog.stage.isEnabled())
        self.wait_until(lambda: dialog.worker is None)
        self.assertEqual(dialog.raw.get_prop("status"), "complete")
        self.assertEqual(dialog.raw.get_prop("rf_status"), "off")
        self.assertEqual(scope.waveform.call_count, 18)
        scope.configure.assert_called_once_with(0.01, 0, 0.001)
        np.testing.assert_allclose(dialog.mean.data, -2)
        np.testing.assert_allclose(dialog.scatter.data, 1)
        for axis in reference.dimlabels:
            np.testing.assert_equal(
                reference.getaxis(axis), dialog.raw.getaxis(axis)
            )
        self.assertIn("Readings -1, -2, -3 mV", dialog.values.text())
        path = path.with_name("paired.h5")
        with mock.patch.object(self.window, "output_path", return_value=path):
            dialog.save_button.click()
        for data in (
            *dialog.records["reference"],
            *dialog.records["detector"],
        ):
            saved = nddata_hdf5(
                f"{path.name}/{data.name()}", directory=self.directory.name
            )
            np.testing.assert_array_equal(saved.data, data.data)
            self.assertEqual(saved.get_units(), data.get_units())
        # All three reference powers read the same value in this fixture.
        # The review must expose the rejected frequency and allow closing.
        observed = []

        def inspect_review():
            review = app.activeModalWidget()
            try:
                review.frequency.setValue(2)
                review.identity.setText("Test detector")
                observed.append(
                    (
                        review.axes.get_title(),
                        review.status.text(),
                        review.save_button.isEnabled(),
                    )
                )
            finally:
                review.reject()

        gui.qt6c.QTimer.singleShot(0, inspect_review)
        dialog.review_button.click()
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0][0], "7 GHz")
        self.assertIn("Rejected: Reference power", observed[0][1])
        self.assertFalse(observed[0][2])
        self.assertTrue(dialog.isVisible())
        dialog.stage.setCurrentIndex(0)
        self.assertIs(dialog.raw, reference)
        dialog.stage.setCurrentIndex(1)
        # {{{ Clip during the second power level. The wider range must
        #     apply to every reading, including the first power level.
        self.bench.powers = iter(
            [-1] * 10 + [-160, -160, -160] + [-2] * 9 + [-160] * 9
        )
        self.bench.events.clear()
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        self.assertEqual(dialog.raw.get_prop("status"), "complete")
        self.assertEqual(dialog.raw.get_prop("rf_status"), "off")
        self.assertEqual(
            dialog.raw.get_prop("acq_params")["volts_per_div"], 0.05
        )
        self.assertIn("0.05 V/div", dialog.status.text())
        self.assertEqual(dialog.progress.value(), 18)
        np.testing.assert_allclose(dialog.raw.data[0], -2)
        np.testing.assert_allclose(dialog.raw.data[1], -160)
        self.assertEqual(
            [e[1] for e in self.bench.events if e[0] == "power"],
            [-10, -9, -10, -9],
        )
        self.assertEqual(
            [e[1] for e in self.bench.events if e[0] == "rf"],
            [True, False, True, False],
        )
        self.assertIs(dialog.records["reference"][0], reference)
        with mock.patch.object(self.window, "output_path", return_value=path):
            dialog.save_button.click()
        saved = nddata_hdf5(
            f"{path.name}/detector_readings", directory=self.directory.name
        )
        self.assertEqual(saved.get_prop("acq_params")["volts_per_div"], 0.05)
        np.testing.assert_array_equal(saved.data, dialog.raw.data)
        # }}}

    def open_detector_regions(self):
        dialog = self.open_reference()
        self.enterContext(mock.patch.object(gui, "GDS_IP", "mock"))
        self.enterContext(mock.patch.object(gui, "GDS_PORT", 3002))
        dialog.start_power.setText("-30")
        dialog.stop_power.setText("-10")
        dialog.step.setText("5")
        self.bench.powers = iter(np.repeat([-30, -25, -20, -15, -10], 9))
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        path = pathlib.Path(self.directory.name) / "reference.h5"
        with mock.patch.object(self.window, "output_path", return_value=path):
            dialog.save_button.click()
        dialog.stage.setCurrentIndex(1)
        self.bench.events.clear()
        return dialog, self.bench.scope_fixture()

    def test_detector_regions_load_and_sweep_without_a_label(self):
        from Instruments.mwreflect_calibration import CurveReview
        from Instruments.mwreflect_curve import DetectorCalibration

        dialog, scope = self.open_detector_regions()
        self.bench.powers = iter(np.repeat([-1, -3, -7, -6, -17, -16, -35], 9))
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        self.assertEqual(dialog.progress.value(), 63)
        self.assertIn("63 / 63 readings", dialog.status.text())
        self.assertEqual(scope.waveform.call_count, 63)
        self.assertEqual(
            [e[1] for e in self.bench.events if e[0] == "power"],
            [-30, -25, -20, -20, -15, -15, -10],
        )
        dialog.region.setCurrentIndex(0)
        np.testing.assert_array_equal(dialog.raw.data[-1], -7)
        self.assertEqual(dialog.records["reference"][0].data.shape, (5, 3, 3))
        review = CurveReview(dialog)
        self.assertEqual(review.region.count(), 3)
        self.assertTrue(review.save_button.isEnabled())
        folder = pathlib.Path(self.directory.name)
        pairs, saved = folder / "pairs.h5", folder / "saved.h5"
        with mock.patch.object(
            self.window, "output_path", side_effect=[pairs, saved]
        ):
            dialog.save_button.click()
            review.save_button.click()
        review.close()
        for path in (pairs, saved):
            curves = DetectorCalibration.load(path)
            self.assertFalse(curves.detector_id)
            self.assertEqual(len(curves.regions), 3)
            for curve, scale, levels, first in zip(
                curves.regions,
                [0.002, 0.005, 0.01],
                [[-30, -25, -20], [-20, -15], [-15, -10]],
                [-1, -6, -16],
            ):
                reference, detector = curve.raw
                np.testing.assert_array_equal(reference.data[:, 0, 0], levels)
                np.testing.assert_array_equal(detector.data[0], first)
                self.assertEqual(
                    detector.get_prop("acq_params")["volts_per_div"], scale
                )
                self.assertEqual(
                    reference.get_prop("acq_params")["start_dBm"], levels[0]
                )
        with mock.patch.object(
            qt6w.QFileDialog,
            "getOpenFileName",
            return_value=(str(dialog.reference_path), ""),
        ):
            dialog.load_button.click()
        self.assertEqual(dialog.region.count(), 0)
        self.assertIsNone(dialog.raw)
        self.assertTrue(dialog.start_button.isEnabled())

        dialog.close()
        w = self.window
        self.enter_settings()
        w.spinbox_settling.setValue(0)
        w.scope_display.setCurrentIndex(1)
        scope.channel = 1
        with mock.patch.object(
            qt6w.QFileDialog, "getOpenFileName", return_value=(str(pairs), "")
        ):
            w.load_curve_button.click()
        self.assertIn("3 scales", w.coverage_text.text())
        self.assertTrue(w.draw_button.isEnabled())
        # {{{ A clip, a dip, then a reading above the finer curve's range.
        self.bench.powers = iter([-35, -35, -35, -2, -2, -3, -8, -17])
        w.draw_button.click()
        self.wait_until(lambda: w.worker is None)
        np.testing.assert_allclose(
            w.data.get_prop("power_dBm"), [-10, -25, -15]
        )
        np.testing.assert_allclose(
            w.data.get_prop("scope_volts_per_div"), [0.01, 0.002, 0.005]
        )
        self.assertEqual(w.data.get_prop("rf_status"), "off")
        # }}}
        output = folder / "sweep.h5"
        with mock.patch.object(w, "output_path", return_value=output):
            w.save_file("data")
        with h5py.File(output, "r") as h:
            np.testing.assert_allclose(
                h["scope_volts_per_div/sweep_001/data/data"][:],
                [0.01, 0.002, 0.005],
            )
            np.testing.assert_allclose(
                h["calibrated_power/sweep_001/data/data"][:], [-10, -25, -15]
            )
            self.assertEqual(
                len(h[f"calibrations/{w.curve.file_sha256}/regions"]), 3
            )

    def test_clip_retries_only_current_region_and_stop_keeps_curves(self):
        from Instruments.mwreflect_calibration import CurveReview
        from Instruments.mwreflect_curve import DetectorCalibration

        dialog, scope = self.open_detector_regions()
        # {{{ Clip the second region, then stop during the third.
        self.bench.powers = iter(
            [-1] * 9
            + [-3] * 9
            + [-7] * 9
            + [-6] * 9
            + [-30, -30]
            + [-8] * 9
            + [-30] * 9
            + [-16]
        )
        self.bench.hook = lambda event: (
            dialog.worker.stop()
            if event[0] == "capture" and scope.waveform.call_count == 57
            else None
        )
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        self.assertEqual(
            [e[1] for e in self.bench.events if e[0] == "power"],
            [-30, -25, -20, -20, -15, -20, -15, -15],
        )
        self.assertEqual(dialog.raw.get_prop("status"), "canceled")
        self.assertEqual(dialog.raw.get_prop("rf_status"), "off")
        self.assertEqual(dialog.progress.maximum(), 63)
        dialog.region.setCurrentIndex(1)
        self.assertEqual(
            dialog.raw.get_prop("acq_params")["volts_per_div"], 0.01
        )
        np.testing.assert_array_equal(dialog.raw.data[0], -8)
        review = CurveReview(dialog)
        review.identity.setText("HP-test")
        self.assertEqual(len(review.valid_curves), 2)
        self.assertTrue(review.save_button.isEnabled())
        review.close()
        # }}}
        # {{{ Reopen the interrupted run without any in-memory curves.
        pairs = pathlib.Path(self.directory.name) / "interrupted.h5"
        saved = pairs.with_name("completed.h5")
        with mock.patch.object(self.window, "output_path", return_value=pairs):
            dialog.save_button.click()
        original = pairs.read_bytes()
        dialog.regions.clear()
        dialog.region.clear()
        review = CurveReview(dialog)
        with mock.patch.object(
            qt6w.QFileDialog, "getOpenFileName", return_value=(str(pairs), "")
        ):
            review.load()
        qt6w.QMessageBox.warning.assert_not_called()
        self.assertEqual(len(review.valid_curves), 2)
        self.assertIn("canceled", review.region.itemText(2))
        with mock.patch.object(self.window, "output_path", return_value=saved):
            review.save_button.click()
        review.close()
        for path in (pairs, saved):
            curve = DetectorCalibration.load(path)
            self.assertEqual(len(curve.regions), 2)
            np.testing.assert_array_equal(
                curve.regions[-1].power.getaxis("source_power"), [-20, -15]
            )
            self.assertTrue(np.isnan(curve.by_scale[0.01].power_dBm(5e9, -35)))
        self.assertEqual(pairs.read_bytes(), original)
        # }}}

    def test_reference_invalid_settings_open_no_measurement_connection(self):
        dialog = self.open_reference()
        for start, stop, step in [
            ("", "", ""),
            ("-10", "17.1", "1"),
            ("-10", "-11", "1"),
            ("-10", "-9", "0.3"),
            ("-10", "-9", "0.05"),
            ("-10", "-9", "0"),
            ("-10", "-9", "nan"),
        ]:
            with self.subTest(start=start, stop=stop, step=step):
                dialog.start_power.setText(start)
                dialog.stop_power.setText(stop)
                dialog.step.setText(step)
                dialog.start_button.click()
                self.assertIsNone(dialog.worker)
                self.assertIn("Cannot start", dialog.status.text())
                self.assertFalse(self.bench.events)

    def load_live_calibration(self):
        from Instruments.mwreflect_calibration import CurveReview

        dialog = self.open_reference()
        scope = self.bench.scope_fixture()
        scope.channel = 1
        self.enterContext(mock.patch.object(gui, "GDS_IP", "mock"))
        self.enterContext(mock.patch.object(gui, "GDS_PORT", 1234))
        path = pathlib.Path(self.directory.name) / "reference.h5"
        self.bench.powers = iter(["0"] * 9 + ["10"] * 9)
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        with mock.patch.object(self.window, "output_path", return_value=path):
            dialog.save_button.click()
        dialog.stage.setCurrentIndex(1)
        # A clipped first capture must never enter the saved curve.
        self.bench.powers = iter([-60] + [-1] * 9 + [-3] * 9)
        dialog.start_button.click()
        self.wait_until(lambda: dialog.worker is None)
        path = path.with_name("calibration.h5")
        review = CurveReview(dialog)
        review.show()
        review.identity.setText("HP-test")
        with mock.patch.object(
            qt6w.QFileDialog,
            "getSaveFileName",
            return_value=(str(path.with_suffix("")), ""),
        ) as save:
            review.save_button.click()
        self.assertIs(save.call_args.args[0], review)
        review.close()
        dialog.close()
        w = self.window
        self.enter_settings()
        w.spinbox_settling.setValue(0)
        w.scope_channel.setCurrentIndex(1)
        w.scope_scale.setCurrentIndex(5)
        w.scope_display.setCurrentIndex(1)
        self.assertFalse(w.draw_button.isEnabled())
        with mock.patch.object(
            qt6w.QFileDialog, "getOpenFileName", return_value=(str(path), "")
        ):
            w.load_curve_button.click()
        self.assertIn("3/3 valid frequencies", w.coverage_text.text())
        self.assertEqual(w.scope_channel.currentText(), "CH1")
        self.assertEqual(w.scope_scale.currentData(), 0.02)
        self.assertFalse(w.scope_scale.isEnabled())
        self.assertFalse(w.draw_button.isEnabled())
        w.confirm_detector.click()
        self.assertTrue(w.draw_button.isEnabled())
        self.bench.events.clear()
        return scope, path

    def test_calibrated_preview_keeps_power_and_voltage_aligned(self):
        """Check multiple batches and a dip omitted from the reduced grid."""
        self.enter_settings()
        w = self.window
        scope = self.bench.scope_fixture()
        scope.channel = 1
        self.enterContext(mock.patch.object(gui, "GDS_IP", "mock"))
        self.enterContext(mock.patch.object(gui, "GDS_PORT", 3002))
        self.enterContext(mock.patch.object(gui, "LIVE_PLOT_POINTS", 3))
        w.measurement_combo.setCurrentIndex(1)
        w.spinbox_points.setValue(7)
        w.spinbox_settling.setValue(0)
        params = self.bench.make_worker(
            measurement="Scope", gds_ip="mock", gds_port=3002
        ).settings
        detector = nddata(np.zeros(1), "frequency")
        detector.set_prop("acq_params", params)
        detector.set_prop("scope_identification", scope.identification)
        w.curve = mock.Mock(
            raw=(None, detector),
            file_sha256="test",
            detector_id="HP-test",
            by_scale=None,
        )
        w.scope_display.setCurrentIndex(1)
        w.confirm_detector.click()
        self.bench.powers = iter([-7, -1, -6, -5, -4, -3, -2] * 2)
        power = [-5, -30, -6, -7, -8, -9, -10]
        w.curve.power_dBm.side_effect = power + [-5] * 2 + [np.nan] + [-8] * 4
        self.bench.hook = self.hold_cleanup
        for sweep in range(2):
            self.gate.clear()
            w.draw_button.click()
            self.wait_until(lambda: w.progress_bar.value() == 7)
            line = w.trace_lines[-1]
            np.testing.assert_allclose(line.get_xdata(), [5, 6, 7])
            np.testing.assert_allclose(w.data.data, [-7, -5, -2])
            np.testing.assert_allclose(
                line.get_ydata(), [-5, -8, -8] if sweep else [-5, -7, -10]
            )
            if sweep:
                self.assertEqual(line.get_linestyle(), "None")
                self.assertIn("-30.000 dBm", w.minimum_text.get_text())
            self.gate.set()
            self.wait_until(lambda: w.worker is None)
            self.assertEqual(len(line.get_ydata()), 7)
            if not sweep:
                np.testing.assert_allclose(line.get_ydata(), power)
        self.assertEqual(line.get_linestyle(), "-")
        self.assertTrue(np.isnan(line.get_ydata()[2]))
        self.assertEqual(w.minimum_text.get_text(), "")
        self.assertIn("1 outside calibration", w.status_text.text())
        w.scope_display.setCurrentIndex(0)
        np.testing.assert_allclose(line.get_ydata(), [7, 1, 6, 5, 4, 3, 2])
        self.assertIn("1.000 mV", w.minimum_text.get_text())

    def test_live_calibration_history_gaps_and_export(self):
        _, path = self.load_live_calibration()
        w = self.window
        self.bench.powers = iter(["-3", "-2", "-3", "-1", "-0.1", "-2"])
        w.draw_button.click()
        self.wait_until(lambda: w.worker is None)
        mid = 10 * np.log10(5.5)
        np.testing.assert_allclose(
            w.trace_lines[-1].get_ydata(), [10, mid, 10]
        )
        self.assertIn(f"6 GHz, {mid:.3f} dBm", w.minimum_text.get_text())
        w.draw_button.click()
        self.wait_until(lambda: w.worker is None)
        np.testing.assert_allclose(
            w.trace_lines[-1].get_ydata(), [0, np.nan, mid], atol=1e-12
        )
        self.assertEqual(w.minimum_text.get_text(), "")
        self.assertIn("1 outside calibration", w.status_text.text())
        w.scope_display.setCurrentIndex(0)
        np.testing.assert_allclose(w.trace_lines[-1].get_ydata(), [1, 0.1, 2])
        self.assertTrue(w.scope_scale.isEnabled())
        self.bench.powers = iter(["-3"] * 3)
        w.draw_button.click()
        self.wait_until(lambda: w.worker is None)
        w.scope_display.setCurrentIndex(1)
        self.assertFalse(w.confirm_detector.isChecked())
        self.assertEqual(
            sum(bool(len(l.get_xdata())) for l in w.trace_lines), 2
        )
        path.unlink()
        output = path.with_name("sweeps.h5")
        with mock.patch.object(w, "output_path", return_value=output):
            w.save_file("data")
        saved = nddata_hdf5(
            "sweeps.h5/sweep_002", directory=self.directory.name
        )
        np.testing.assert_allclose(saved.data, [-1, -0.1, -2])
        self.assertEqual(saved.get_units(), "mV")
        from Instruments.mwreflect_curve import DetectorCalibration

        def read(node):
            return nddata_hdf5(
                f"sweeps.h5/{node}", directory=self.directory.name
            )

        mask = read("power_valid/sweep_002")
        power = read("calibrated_power/sweep_002")
        np.testing.assert_equal(mask.data, [True, False, True])
        np.testing.assert_equal(
            power.getaxis("frequency"), saved.getaxis("frequency")
        )
        self.assertEqual(power.get_units(), "dBm")
        key = saved.get_prop("acq_params")["calibration_sha256"]
        with h5py.File(output, "r") as file:
            self.assertEqual(list(file["calibrations"]), [key])
            self.assertEqual(
                list(file["calibrated_power"]), ["sweep_001", "sweep_002"]
            )
        stored = DetectorCalibration(
            read(f"calibrations/{key}/reference_readings"),
            read(f"calibrations/{key}/detector_readings"),
        )
        self.assertEqual(
            read(f"calibrations/{key}/coverage").get_prop("detector_id"),
            "HP-test",
        )
        np.testing.assert_allclose(
            power.data,
            stored.power_dBm(saved.getaxis("frequency"), saved.data),
        )
        np.testing.assert_allclose(power.data, [0, np.nan, mid], atol=1e-12)
        self.assertEqual(
            saved.get_prop("acq_params")["detector_id"], "HP-test"
        )
        self.assertEqual(
            saved.get_prop("acq_params")["calibration_sha256"],
            w.curve.file_sha256,
        )
        w.rf_path_combo.setCurrentIndex(3)
        w.confirm_detector.setChecked(True)
        self.bench.powers = iter(["-2"] * 3)
        w.draw_button.click()
        self.wait_until(lambda: w.worker is None)
        self.assertEqual(w.axes.get_ylabel(), "Source power / dBm")
        self.assertEqual(w.minimum_text.get_text(), "")

    def test_changing_calibrations_keeps_sweeps_paired_with_original_curve(
        self,
    ):
        from Instruments.mwreflect_curve import DetectorCalibration

        _, path = self.load_live_calibration()
        w = self.window
        self.bench.powers = iter(["-2"] * 6)
        w.draw_button.click()
        self.wait_until(lambda: w.worker is None)
        old_key = w.curve.file_sha256
        # Replacing a file at the same path must preserve earlier exports.
        DetectorCalibration.load(path).save(path, "Second detector")
        with mock.patch.object(
            qt6w.QFileDialog, "getOpenFileName", return_value=(str(path), "")
        ):
            w.load_curve_button.click()
        self.assertNotEqual(w.curve.file_sha256, old_key)
        self.assertFalse(w.draw_button.isEnabled())
        self.assertFalse(any(len(line.get_xdata()) for line in w.trace_lines))
        w.confirm_detector.click()
        w.draw_button.click()
        self.wait_until(lambda: w.worker is None)
        with mock.patch.object(
            w, "output_path", return_value=path.with_name("both.h5")
        ):
            w.save_file("data")
        for key, label in [
            (old_key, "HP-test"),
            (w.curve.file_sha256, "Second detector"),
        ]:
            node = nddata_hdf5(
                f"both.h5/calibrations/{key}/coverage",
                directory=self.directory.name,
            )
            self.assertEqual(node.get_prop("detector_id"), label)
        with mock.patch.object(
            qt6w.QFileDialog,
            "getOpenFileName",
            return_value=(str(path.with_name("reference.h5")), ""),
        ):
            w.load_curve_button.click()
        self.assertFalse(w.draw_button.isEnabled())
        self.assertFalse(w.confirm_detector.isChecked())

    def test_live_calibration_configuration_errors_precede_rf(self):
        scope, _ = self.load_live_calibration()
        w = self.window
        for error in ("identity", "channel", "readback"):
            with self.subTest(error=error):
                scope.identification = (
                    "GW,GDS-3504,OTHER,1.20"
                    if error == "identity"
                    else "GW,GDS-3504,MOCK,1.20"
                )
                scope.channel = 2 if error == "channel" else 1
                if error == "readback":
                    scope.configure.side_effect = ValueError(
                        "Scope scale readback mismatch"
                    )
                w.repeat_button.click()
                self.wait_until(lambda: w.worker is None)
                self.assertFalse(w.repeating)
                self.assertTrue(w.acquisition_error)
                self.assertNotIn(("rf", True), self.bench.events)
                self.assertEqual(w.data.get_prop("rf_status"), "off")
        w.scope_scale.setCurrentIndex(0)
        w.on_recapture()
        self.assertIsNone(w.worker)
        self.assertIn("Scope settings differ", w.status_text.text())

    def test_live_calibration_repeat_stops_with_partial_signed_data(self):
        self.load_live_calibration()
        w = self.window
        self.bench.powers = iter(["-2"] * 6)
        started = threading.Event()

        def hold_second_sweep(event):
            if (
                event == ("capture", 5e9)
                and self.bench.events.count(event) == 2
            ):
                started.set()
                self.gate.wait(3)

        self.bench.hook = hold_second_sweep
        w.repeat_button.click()
        self.wait_until(started.is_set)
        self.assertFalse(w.load_curve_button.isEnabled())
        w.stop_button.click()
        self.gate.set()
        self.wait_until(lambda: w.worker is None)
        self.assertEqual([len(t.data) for t in w.traces], [3, 1])
        self.assertEqual(w.data.get_prop("status"), "canceled")
        np.testing.assert_allclose(w.data.data, [-2])
        np.testing.assert_allclose(
            w.data.get_prop("power_dBm"), [10 * np.log10(5.5)]
        )
        self.assertEqual(w.data.get_prop("rf_status"), "off")

    def test_scope_plot_and_hdf5_preserve_the_measured_sign(self):
        self.bench.scope_fixture()
        self.bench.powers = iter([-10, -70, -30, -12])
        self.enterContext(mock.patch.object(gui, "GDS_IP", "mock"))
        self.enterContext(mock.patch.object(gui, "GDS_PORT", 1234))
        self.enterContext(mock.patch.object(gui, "PROLOGIX_IP", None))
        self.enter_settings()
        self.window.measurement_combo.setCurrentIndex(1)
        self.window.draw_button.click()
        self.assertFalse(self.window.scope_box.isEnabled())
        self.wait_until(lambda: self.window.worker is None)
        np.testing.assert_allclose(
            self.window.trace_lines[-1].get_ydata(), [10, 30, 12]
        )
        self.assertIn("5 GHz, 10.000 mV", self.window.minimum_text.get_text())
        self.assertIn("widened to 0.02 V/div", self.window.status_text.text())
        self.assertEqual(self.window.scope_scale.currentData(), 0.01)
        self.window.scope_polarity.setCurrentIndex(1)
        self.bench.powers = iter(["8", "2", "7"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertIn("6 GHz, 2.000 mV", self.window.minimum_text.get_text())
        np.testing.assert_allclose(
            self.window.trace_lines[-2].get_ydata(), [10, 30, 12]
        )
        destination = pathlib.Path(self.directory.name) / "detector.h5"
        with mock.patch.object(
            qt6w.QFileDialog,
            "getSaveFileName",
            return_value=(str(destination), ""),
        ):
            self.window.save_file("data")
        loaded = nddata_hdf5(
            "detector.h5/sweep_001", directory=self.directory.name
        )
        np.testing.assert_allclose(loaded.data, [-10, -30, -12])
        self.assertEqual(loaded.get_units(), "mV")
        self.assertEqual(loaded.get_prop("acq_params")["volts_per_div"], 0.01)
        for index, expected in [(1, [0.01, 0.02, 0.02]), (2, [0.01] * 3)]:
            scales = nddata_hdf5(
                f"detector.h5/scope_volts_per_div/sweep_{index:03d}",
                directory=self.directory.name,
            )
            np.testing.assert_array_equal(scales.data, expected)
            np.testing.assert_array_equal(
                scales.getaxis("frequency"), loaded.getaxis("frequency")
            )
            self.assertEqual(scales.get_units(), "V/div")
        self.assertEqual(
            loaded.get_prop("acq_params")["detector_polarity"], -1
        )
        self.assertEqual(
            loaded.get_prop("acq_params")["impedance_ohm"], 1000000
        )

    def test_direct_trace_has_no_resonance_marker_and_keeps_path_metadata(
        self,
    ):
        self.enter_settings()
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        reflected = self.window.data
        self.window.rf_path_combo.setCurrentIndex(3)
        self.assertEqual(self.window.axes.get_ylabel(), "Source power / dBm")
        self.assertTrue(
            all(not len(x.get_xdata()) for x in self.window.trace_lines)
        )
        self.assertEqual(self.window.minimum_text.get_text(), "")
        self.window.textbox2.setText("9")
        self.bench.powers = iter(["-10", "-11", "-12"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        direct = self.window.data
        self.assertEqual(direct.name(), "source_power")
        self.assertEqual(direct.get_prop("acq_params")["rf_path"], "Direct")
        self.assertEqual(self.window.minimum_text.get_text(), "")
        self.assertEqual(len(self.window.minimum_marker.get_xdata()), 0)
        self.assertEqual(len(self.window.traces), 2)
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_xdata(), [5, 7, 9]
        )
        self.window.rf_path_combo.setCurrentIndex(1)
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_xdata(), [5, 6, 7]
        )
        self.assertIn("6 GHz", self.window.minimum_text.get_text())
        self.assertIs(self.window.traces[0], reflected)
        destination = pathlib.Path(self.directory.name) / "paths.h5"
        with mock.patch.object(
            qt6w.QFileDialog,
            "getSaveFileName",
            return_value=(str(destination), ""),
        ):
            self.window.save_file("data")
        for index, original in enumerate([reflected, direct], start=1):
            loaded = nddata_hdf5(
                f"paths.h5/sweep_{index:03d}", directory=self.directory.name
            )
            self.assertEqual(
                loaded.get_prop("acq_params"), original.get_prop("acq_params")
            )

    def test_single_sweep_plots_progress_and_marks_measured_minimum(self):
        """Pause a sweep mid-read to check live progress, then verify that
        completion restores controls and marks the lowest measured point.
        """
        self.enter_settings()
        self.bench.hook = self.pause_second_read
        self.window.draw_button.click()
        first_worker = self.window.worker
        self.assertIs(first_worker.source, self.bench.source)
        self.window.on_recapture()
        self.assertIs(self.window.worker, first_worker)
        for control in [
            self.window.textbox1,
            self.window.step_unit,
            self.window.measurement_combo,
            self.window.rf_path_combo,
            self.window.canvas,
            self.window.mpl_toolbar,
        ]:
            self.assertFalse(control.isEnabled())
        self.wait_until(lambda: self.window.progress_bar.value() == 1)
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_ydata(), [-10]
        )
        self.assertEqual(len(self.window.minimum_marker.get_xdata()), 0)
        self.assertTrue(self.window.stop_button.isEnabled())
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_xdata(), [5, 6, 7]
        )
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_ydata(), [-10, -30, -12]
        )
        np.testing.assert_array_equal(
            self.window.minimum_marker.get_data(), [[6], [-30]]
        )
        self.assertEqual(self.window.data.get_prop("status"), "complete")
        self.assertEqual(self.window.data.get_prop("rf_status"), "off")
        self.assertIn(
            "6 GHz, -30.000 dBm", self.window.minimum_text.get_text()
        )
        self.assertIn(
            "Complete: 3 points. RF off.", self.window.status_text.text()
        )
        self.assertTrue(self.window.canvas.isEnabled())
        self.assertTrue(self.window.draw_button.isEnabled())
        self.assertTrue(self.window.textbox1.isEnabled())
        self.assertTrue(self.window.step_unit.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())
        for button in [
            self.window.save_data_button,
            self.window.save_plot_button,
        ]:
            self.assertTrue(button.isEnabled())
        self.assertTrue(self.window.plot_save_action.isEnabled())

    def test_endpoint_minimum_does_not_claim_a_resolved_resonance(self):
        """Put the lowest reading at the edge of the sweep so the display
        identifies the resonance as unresolved.
        """
        self.enter_settings()
        self.bench.powers = iter(["-40", "-20", "-10"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertIn(
            "unresolved",
            self.window.minimum_text.get_text(),
        )

    def test_large_sweep_keeps_all_points_after_live_preview(self):
        """Draw a reduced preview while preserving every measured point."""
        self.enter_settings()
        self.window.spinbox_points.setValue(2010)
        self.window.spinbox_settling.setValue(0)
        self.bench.powers = iter(range(2010))
        self.bench.hook = self.hold_cleanup
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.progress_bar.value() == 2010)
        preview = self.window.trace_lines[-1].get_ydata()
        self.assertLess(len(preview), 2010)
        self.assertEqual(preview[-1], 2009)
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        np.testing.assert_array_equal(self.window.data.data, np.arange(2010))

    def test_stop_retains_partial_trace_and_keeps_event_loop_responsive(self):
        """Stop during a pending read and check that the window remains
        responsive and keeps the points already acquired.
        """
        self.enter_settings()
        self.bench.hook = self.pause_second_read
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.progress_bar.value() == 1)
        self.window.stop_button.click()
        self.window.resize(1100, 700)
        self.window.grid_cb.setChecked(True)
        app.processEvents()
        self.assertFalse(self.window.stop_button.isEnabled())
        self.assertFalse(self.window.draw_button.isEnabled())
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.data.get_prop("status"), "canceled")
        self.assertEqual(len(self.window.data.data), 2)
        self.assertFalse(self.window.data.get_prop("complete"))
        self.assertEqual(self.window.trace_lines[-1].get_linestyle(), "--")
        self.assertIn("incomplete", self.window.status_text.text())
        self.assertEqual(len(self.window.minimum_marker.get_xdata()), 0)
        self.assertEqual(self.window.data.get_prop("rf_status"), "off")

    def test_failure_retains_data_and_a_new_capture_reconnects(self):
        """Fail a sweep after one point and verify that its data survives and
        the next capture opens a fresh meter connection.
        """
        self.enter_settings()
        self.bench.powers = iter(["-10", "bad"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(len(self.window.data.data), 1)
        self.assertEqual(self.window.data.get_prop("status"), "error")
        qt6w.QMessageBox.warning.assert_called_once()
        self.assertTrue(self.window.draw_button.isEnabled())
        self.bench.powers = iter(["-11", "-35", "-13"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.data.get_prop("status"), "complete")
        self.assertEqual(self.bench.events.count(("tcp.open",)), 2)
        first_close = self.bench.events.index(("tcp.close",))
        self.assertEqual(self.bench.events[first_close + 1], ("tcp.open",))

    def test_close_waits_for_cleanup_without_blocking(self):
        """Close during an active read to verify that the window remains
        responsive until the worker disables RF and releases the connection.
        """
        self.enter_settings()
        self.bench.hook = self.pause_second_read
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.progress_bar.value() == 1)
        self.window.close()
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.closing)
        app.processEvents()
        self.gate.set()
        self.wait_until(lambda: not self.window.isVisible())
        self.assertIsNone(self.window.worker)
        self.assertEqual(
            self.bench.events[-3:],
            [("rf", False), ("meter.close",), ("tcp.close",)],
        )

    def test_shutdown_failure_cancels_close_and_reports_unconfirmed_rf(self):
        """Simulate failed RF shutdown on close so the window stays open and
        the operator sees that RF is unconfirmed.
        """
        self.enter_settings()
        self.bench.failures[("rf", False)] = OSError("RF unconfirmed")
        self.bench.hook = self.pause_second_read
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.progress_bar.value() == 1)
        self.window.close()
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.closing)
        self.assertIn("RF unconfirmed", self.window.status_text.text())
        self.assertNotIn("RF off.", self.window.status_text.text())
        qt6w.QMessageBox.warning.assert_called_once()

    def repeat_powers(self, event):
        if event == ("tcp.open",):
            number = self.bench.events.count(event)
            self.bench.powers = iter(
                [str(-10 - number), str(-30 - number), str(-12 - number)]
            )

    def test_repeat_runs_sequentially_and_retains_the_latest_sweeps(self):
        """Run seven consecutive sweeps and check that each connection closes
        before the next opens and only the six newest sweeps remain.
        """
        self.enter_settings()
        self.bench.hook = self.repeat_powers

        def stop_after_seven(count):
            if count == 3 and self.bench.events.count(("tcp.open",)) == 7:
                self.window.on_stop()

        self.window.progress_bar.valueChanged.connect(stop_after_seven)
        self.window.repeat_button.click()
        self.assertFalse(self.window.repeat_button.isEnabled())
        self.wait_until(
            lambda: self.window.worker is None and not self.window.repeating
        )
        self.assertFalse(self.window.repeating)
        self.assertEqual(self.bench.events.count(("tcp.open",)), 7)
        self.assertEqual(len(self.window.traces), 6)
        for number, data in enumerate(self.window.traces, start=2):
            np.testing.assert_array_equal(
                data.data, [-10 - number, -30 - number, -12 - number]
            )
            self.assertEqual(data.get_prop("status"), "complete")
        for index, event in enumerate(self.bench.events):
            if event == ("tcp.open",) and index:
                self.assertEqual(self.bench.events[index - 1], ("tcp.close",))
        alphas = [line.get_alpha() for line in self.window.trace_lines]
        self.assertEqual(alphas, sorted(alphas))
        self.assertEqual(alphas[-1], 1)
        self.assertLess(alphas[0], alphas[-2])
        self.assertIn("-37.000 dBm", self.window.minimum_text.get_text())
        self.assertEqual(len(self.window.minimum_marker.get_xdata()), 1)
        self.assertIn("Last sweep:", self.window.elapsed_text.text())
        self.assertEqual(
            self.window.last_elapsed,
            self.window.traces[-1].get_prop("elapsed_s"),
        )
        self.assertFalse(self.window.elapsed_timer.isActive())
        self.assertFalse(self.window.repeat_timer.isActive())

    def test_history_keeps_each_grid_and_the_latest_complete_minimum(self):
        """Capture different frequency grids and then fail a sweep to verify
        that old traces retain their axes and the last complete minimum
        stays visible.
        """
        self.enter_settings()
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        first = self.window.data
        self.window.textbox1.setText("7")
        self.window.textbox2.setText("8")
        self.window.spinbox_points.setValue(2)
        self.bench.powers = iter(["-15", "-25"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertIs(self.window.traces[0], first)
        np.testing.assert_array_equal(
            self.window.trace_lines[-2].get_xdata(), [5, 6, 7]
        )
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_xdata(), [7, 8]
        )
        np.testing.assert_array_equal(self.window.axes.get_xlim(), [5, 8])
        self.assertIn(
            "8 GHz, -25.000 dBm", self.window.minimum_text.get_text()
        )
        self.assertIn("endpoint", self.window.minimum_text.get_text())

        self.window.spinbox_points.setValue(3)
        self.bench.powers = iter(["-50", "bad"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(len(self.window.traces), 3)
        self.assertEqual(self.window.traces[-1].get_prop("status"), "error")
        self.assertIn(
            "8 GHz, -25.000 dBm", self.window.minimum_text.get_text()
        )

    def test_stop_between_repeat_sweeps_cancels_pending_restart(self):
        """Press Stop between sweeps so a restart already scheduled by Repeat
        is canceled.
        """
        self.enter_settings()
        self.bench.hook = self.repeat_powers
        self.window.repeat_button.click()
        # This slot runs after the GUI finished slot has scheduled the timer.
        self.window.worker.finished.connect(self.window.on_stop)
        self.wait_until(lambda: self.window.worker is None)
        QTest.qWait(50)
        self.assertFalse(self.window.repeating)
        self.assertFalse(self.window.repeat_timer.isActive())
        self.assertEqual(self.bench.events.count(("tcp.open",)), 1)
        self.assertTrue(self.window.draw_button.isEnabled())

    def test_partial_repeat_keeps_the_previous_complete_minimum(self):
        """Interrupt a repeated sweep and verify that its partial readings do
        not displace the previous complete sweep's minimum.
        """
        self.enter_settings()
        self.bench.hook = self.repeat_powers

        def pause_next_sweep(event):
            self.repeat_powers(event)
            if (
                event == ("read", "TR2")
                and self.bench.events.count(event) == 5
            ):
                if not self.gate.wait(3):
                    raise TimeoutError("Test did not release the meter")

        self.bench.hook = pause_next_sweep
        self.window.repeat_button.click()
        self.wait_until(
            lambda: (
                len(self.window.traces) == 2
                and self.window.progress_bar.value() == 1
            )
        )
        self.assertEqual(
            self.window.traces[-1].get_prop("status"), "in_progress"
        )
        np.testing.assert_array_equal(
            self.window.minimum_marker.get_data(), [[6], [-31]]
        )
        self.window.stop_button.click()
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.traces[-1].get_prop("status"), "canceled")
        self.assertEqual(len(self.window.traces[-1].data), 2)
        np.testing.assert_array_equal(
            self.window.minimum_marker.get_data(), [[6], [-31]]
        )

    def test_close_between_repeat_sweeps_cancels_pending_restart(self):
        """Close between repeated sweeps to verify that the pending restart
        cannot open instruments or enable RF again.
        """
        self.enter_settings()
        self.bench.hook = self.repeat_powers
        self.window.repeat_button.click()
        self.window.worker.finished.connect(self.window.close)
        self.wait_until(lambda: not self.window.isVisible())
        QTest.qWait(50)
        self.assertFalse(self.window.repeat_timer.isActive())
        self.assertEqual(self.bench.events.count(("tcp.open",)), 1)
        self.assertEqual(self.bench.events.count(("meter.open",)), 1)
        self.assertEqual(self.bench.events.count(("rf", True)), 1)

    def test_stop_while_connecting_updates_elapsed_time_without_rf(self):
        """Hold the connection open while stopping to verify that elapsed time
        updates and cancellation keeps RF off.
        """
        self.enter_settings()

        def hold_connection(event):
            if event == ("tcp.open",):
                if not self.gate.wait(3):
                    raise TimeoutError("Test did not release source open")

        self.bench.hook = hold_connection
        self.window.repeat_button.click()
        before = self.window.elapsed_text.text()
        self.wait_until(lambda: self.window.elapsed_text.text() != before)
        self.window.stop_button.click()
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.data.get_prop("status"), "canceled")
        self.assertFalse(self.window.traces)
        self.assertNotIn(("rf", True), self.bench.events)
        self.assertFalse(self.window.repeating)

    def test_stop_during_cleanup_prevents_repeat(self):
        """Press Stop while RF shutdown is pending so the finished sweep is
        retained and Repeat cannot start again.
        """
        self.enter_settings()

        def hold_cleanup(event):
            if event == ("rf", False):
                if not self.gate.wait(3):
                    raise TimeoutError("Test did not release source cleanup")

        self.bench.hook = hold_cleanup
        self.window.repeat_button.click()
        self.wait_until(lambda: self.window.progress_bar.value() == 3)
        self.window.stop_button.click()
        self.assertFalse(self.window.draw_button.isEnabled())
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        QTest.qWait(50)
        self.assertEqual(self.bench.events.count(("tcp.open",)), 1)
        self.assertEqual(self.window.data.get_prop("status"), "complete")

    def test_repeat_errors_never_restart_automatically(self):
        """Fail a reading and then cleanup in separate repeat runs to verify
        that each error stops automatic acquisition.
        """
        self.enter_settings()
        for failure in ["reading", "cleanup"]:
            with self.subTest(failure=failure):
                self.bench.events.clear()
                self.bench.powers = iter(
                    ["-10", "bad"]
                    if failure == "reading"
                    else ["-10", "-30", "-12"]
                )
                if failure == "cleanup":
                    self.bench.failures[("rf", False)] = OSError(
                        "RF unconfirmed"
                    )
                self.window.repeat_button.click()
                self.wait_until(lambda: self.window.worker is None)
                QTest.qWait(50)
                self.assertFalse(self.window.repeating)
                self.assertFalse(self.window.repeat_timer.isActive())
                self.assertEqual(self.bench.events.count(("tcp.open",)), 1)
                self.assertEqual(self.window.data.get_prop("status"), "error")

    def test_invalid_repeat_settings_open_nothing_and_leave_idle(self):
        """Try an invalid repeat range and check that the GUI stays idle and
        never opens the instruments.
        """
        self.enter_settings()
        self.window.textbox2.setText("5")
        self.window.repeat_button.click()
        self.assertIsNone(self.window.worker)
        self.assertFalse(self.window.repeating)
        self.assertFalse(self.window.elapsed_timer.isActive())
        self.assertFalse(self.bench.events)
        self.assertFalse(self.window.repeat_button.isEnabled())

    def test_hdf5_roundtrip_preserves_all_traces_units_and_metadata(self):
        """Reload exported complete and partial sweeps to verify that HDF5
        preserves each trace, its frequency axis, units, and metadata.
        """
        self.enter_settings()
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.window.textbox1.setText("6")
        self.window.textbox2.setText("8")
        self.window.spinbox_points.setValue(2)
        self.bench.powers = iter(["-7", "-20"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.window.spinbox_points.setValue(3)
        self.bench.powers = iter(["-8", "bad"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        destination = pathlib.Path(self.directory.name) / "reflection.h5"
        with mock.patch.object(
            qt6w.QFileDialog,
            "getSaveFileName",
            return_value=(str(destination), ""),
        ):
            self.window.save_data_button.click()
        with h5py.File(destination, "r") as saved:
            self.assertEqual(
                list(saved), ["sweep_001", "sweep_002", "sweep_003"]
            )
        for index, original in enumerate(self.window.traces, start=1):
            loaded = nddata_hdf5(
                f"reflection.h5/sweep_{index:03d}",
                directory=self.directory.name,
            )
            np.testing.assert_array_equal(loaded.data, original.data)
            np.testing.assert_array_equal(
                loaded.getaxis("frequency"), original.getaxis("frequency")
            )
            self.assertEqual(loaded.get_units("frequency"), "Hz")
            self.assertEqual(loaded.get_units(), "dBm")
            for key in original.get_prop():
                if key != "name":
                    self.assertEqual(
                        loaded.get_prop(key), original.get_prop(key)
                    )
            self.assertEqual(original.name(), "reflection")
        self.assertFalse(loaded.get_prop("complete"))
        self.assertEqual(loaded.get_prop("status"), "error")

    def test_canceled_dialogs_and_declined_replacements_change_nothing(self):
        """Cancel save dialogs and decline replacements to verify that existing
        data and plot files are left intact.
        """
        self.enter_settings()
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        for kind, suffix in [("data", ".h5"), ("plot", ".png")]:
            destination = pathlib.Path(self.directory.name) / (
                "existing" + suffix
            )
            destination.write_bytes(b"original file")
            with (
                mock.patch.object(
                    qt6w.QFileDialog, "getSaveFileName", return_value=("", "")
                ),
                mock.patch.object(qt6w.QMessageBox, "question") as question,
            ):
                self.window.save_file(kind)
                question.assert_not_called()
            with (
                mock.patch.object(
                    qt6w.QFileDialog,
                    "getSaveFileName",
                    return_value=(str(destination.with_suffix("")), ""),
                ),
                mock.patch.object(
                    qt6w.QMessageBox,
                    "question",
                    return_value=qt6w.QMessageBox.No,
                ) as question,
            ):
                self.window.save_file(kind)
                question.assert_called_once()
                self.assertIn(str(destination), question.call_args.args[2])
            self.assertEqual(destination.read_bytes(), b"original file")

    def test_confirmed_replacement_and_failed_export_preserve_the_destination(
        self,
    ):
        """Approve a replacement and then simulate a write failure so the last
        good export is preserved and the error is visible.
        """
        self.enter_settings()
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        destination = pathlib.Path(self.directory.name) / "existing.hdf5"
        destination.write_bytes(b"old file")
        with (
            mock.patch.object(
                qt6w.QFileDialog,
                "getSaveFileName",
                return_value=(str(destination), ""),
            ),
            mock.patch.object(
                qt6w.QMessageBox, "question", return_value=qt6w.QMessageBox.Yes
            ),
        ):
            self.window.save_file("data")
            with h5py.File(destination, "r") as saved:
                self.assertEqual(list(saved), ["sweep_001"])
            original_bytes = destination.read_bytes()
            with mock.patch.object(
                nddata, "hdf5_write", side_effect=OSError("disk full")
            ):
                self.window.save_file("data")
            self.assertEqual(destination.read_bytes(), original_bytes)
            self.assertFalse(list(destination.parent.glob(".mwreflect-*")))
            self.assertIn(
                "disk full", qt6w.QMessageBox.warning.call_args.args[2]
            )

    def test_png_export_preserves_the_displayed_view_and_existing_file(self):
        """Save the zoomed plot without disturbing the view and preserve the
        existing file on export failure.
        """
        self.enter_settings()
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.window.axes.set_xlim(5.4, 6.4)
        destination = pathlib.Path(self.directory.name) / "view"
        with mock.patch.object(
            qt6w.QFileDialog,
            "getSaveFileName",
            return_value=(str(destination), ""),
        ):
            self.window.plot_save_action.trigger()
        png = gui.qt6g.QImage(str(destination.with_suffix(".png")))
        self.assertFalse(png.isNull())
        self.assertEqual(png.pixelColor(0, 0).name(), "#202020")
        self.assertEqual(png.pixelColor(0, 0).alpha(), 255)
        self.assertEqual(
            (png.width(), png.height()), self.window.canvas.get_width_height()
        )
        np.testing.assert_array_equal(self.window.axes.get_xlim(), [5.4, 6.4])
        original = destination.with_suffix(".png").read_bytes()
        with (
            mock.patch.object(
                qt6w.QFileDialog,
                "getSaveFileName",
                return_value=(str(destination), ""),
            ),
            mock.patch.object(
                qt6w.QMessageBox, "question", return_value=qt6w.QMessageBox.Yes
            ),
            mock.patch.object(
                self.window.fig, "savefig", side_effect=OSError("PNG failure")
            ),
        ):
            self.window.save_plot_button.click()
        self.assertEqual(
            destination.with_suffix(".png").read_bytes(), original
        )

    def test_saving_is_disabled_during_acquisition_and_between_repeats(self):
        """Attempt to save during and between repeat sweeps so a changing trace
        cannot be exported until the sweep stops.
        """
        self.enter_settings()
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.bench.events.clear()
        self.bench.powers = iter(["-10", "-20", "-30"])
        self.bench.hook = self.pause_second_read
        self.window.repeat_button.click()
        self.wait_until(lambda: self.window.progress_bar.value() == 1)
        with mock.patch.object(qt6w.QFileDialog, "getSaveFileName") as dialog:
            for kind in ["data", "plot"]:
                self.window.save_file(kind)
            dialog.assert_not_called()
        self.assertFalse(self.window.save_data_button.isEnabled())
        self.assertFalse(self.window.save_plot_button.isEnabled())
        self.assertFalse(self.window.plot_save_action.isEnabled())
        self.window.on_stop()
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        self.window.repeating = True
        self.window.update_controls()
        with mock.patch.object(qt6w.QFileDialog, "getSaveFileName") as dialog:
            self.window.save_file("data")
            self.window.save_file("plot")
            dialog.assert_not_called()
        self.assertFalse(self.window.save_data_button.isEnabled())
        self.window.on_stop()
        destination = pathlib.Path(self.directory.name) / "stopped.h5"
        with mock.patch.object(
            qt6w.QFileDialog,
            "getSaveFileName",
            return_value=(str(destination), ""),
        ):
            self.window.save_file("data")
        loaded = nddata_hdf5(
            "stopped.h5/sweep_002", directory=self.directory.name
        )
        self.assertEqual(loaded.get_prop("status"), "canceled")
        self.assertFalse(loaded.get_prop("complete"))
        np.testing.assert_array_equal(loaded.data, self.window.traces[-1].data)

    def test_points_and_step_update_in_both_directions(self):
        """Change the frequency step, point count, and limits to verify that
        the controls consistently describe the same sample grid.
        """
        self.enter_settings()
        self.assertEqual(self.window.spinbox_step.value(), 1e9)
        self.window.spinbox_step.setValue(5e8)
        self.assertEqual(self.window.spinbox_points.value(), 5)
        self.window.spinbox_points.setValue(101)
        self.assertEqual(self.window.spinbox_step.value(), 2e7)
        self.window.textbox2.setText("6")
        self.assertEqual(self.window.spinbox_step.value(), 1e7)

    def test_step_units_preserve_grid_and_one_hz_resolution(self):
        self.enter_settings()
        self.window.textbox2.setText("5.002000002")
        step = self.window.spinbox_step
        for unit, expected in [("kHz", 1000.001), ("MHz", 1.000001)]:
            self.window.step_unit.setCurrentText(unit)
            self.assertAlmostEqual(step.value(), expected)
            self.assertEqual(self.window.spinbox_points.value(), 3)
        step.setValue(0.500001)
        self.assertEqual(self.window.spinbox_points.value(), 5)
        self.window.textbox2.setText("5.000000002")
        step.setValue(0)
        self.assertEqual(step.value(), 0.000001)
        self.window.step_unit.setCurrentText("Hz")
        self.assertEqual(step.text(), "1")

    def test_captures_reuse_main_source_and_leave_usb_for_context_exit(self):
        """Run two captures with one source to verify that each turns RF off
        while the main context retains USB ownership.
        """
        self.window.source = self.bench.source
        self.enter_settings()
        for _ in range(2):
            self.bench.powers = iter(["-10", "-30", "-12"])
            self.window.draw_button.click()
            self.wait_until(lambda: self.window.worker is None)
            self.assertFalse(self.window.acquisition_error)
        self.bench.factories["MiniCircuitsSSG"].assert_not_called()
        self.bench.source.close.assert_not_called()
        self.assertEqual(self.bench.events.count(("rf", False)), 2)
        self.assertEqual(len(self.window.traces), 2)
        self.window.close()
        self.bench.source.close.assert_not_called()

    def test_sampling_clamps_to_device_and_point_limits(self):
        """Enter extreme frequency steps and point counts so sampling stays
        within source resolution and the sweep size limit.
        """
        self.enter_settings()
        self.window.textbox2.setText("5.000000010")
        self.window.spinbox_points.setValue(100)
        self.assertEqual(self.window.spinbox_points.value(), 11)
        self.assertEqual(self.window.spinbox_step.value(), 1)
        self.window.spinbox_points.setValue(0)
        self.assertEqual(self.window.spinbox_points.value(), 2)
        self.assertEqual(self.window.spinbox_step.value(), 10)
        self.window.spinbox_step.setValue(0.1)
        self.assertEqual(self.window.spinbox_step.value(), 1)
        self.assertEqual(self.window.spinbox_points.value(), 11)
        self.window.textbox2.setText("9")
        self.window.spinbox_step.setValue(1)
        self.assertEqual(self.window.spinbox_points.value(), 100001)
        self.assertEqual(self.window.spinbox_step.value(), 40000)

    def test_narrow_sweep_acquires_the_corrected_point_count(self):
        """Acquire a one-hertz span so the corrected point count reaches the
        worker and produces two distinct endpoints.
        """
        self.enter_settings()
        self.window.textbox2.setText("5.000000001")
        self.assertEqual(self.window.spinbox_points.value(), 2)
        self.assertEqual(self.window.spinbox_step.value(), 1)
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertFalse(self.window.acquisition_error)
        np.testing.assert_array_equal(
            self.window.data.getaxis("frequency"), [5e9, 5e9 + 1]
        )

    def test_typed_sampling_limits_are_corrected_on_finish(self):
        """Type out-of-range sampling values and finish editing so typed values
        get the same bounds as spinbox changes.
        """
        self.enter_settings()
        self.window.textbox2.setText("5.000000010")
        for control, text, expected in [
            (self.window.spinbox_step, "0.1", 1),
            (self.window.spinbox_points, "100", 11),
            (self.window.spinbox_points, "0", 2),
        ]:
            with self.subTest(text=text, control=type(control).__name__):
                control.lineEdit().setText(text)
                control.interpretText()
                self.assertEqual(control.value(), expected)

    def test_typed_points_follow_the_widgets_number_format(self):
        """Enter a localized point count so the spinbox interprets grouping
        separators and applies the sweep size limit.
        """
        self.enter_settings()
        self.window.spinbox_points.setLocale(gui.qt6c.QLocale("de_DE"))
        self.window.spinbox_points.lineEdit().setText("200.000")
        self.window.spinbox_points.interpretText()
        self.assertEqual(self.window.spinbox_points.value(), 100001)
        self.assertEqual(self.window.spinbox_step.value(), 20000)

    def test_power_rounds_to_nearest_tenth_before_acquisition(self):
        """Enter powers with extra precision to verify that the displayed and
        requested values match the source's tenth-dBm resolution.
        """
        self.enter_settings()
        for requested, expected in [
            ("-10.26", "-10.3"),
            ("-10.24", "-10.2"),
            ("0.16", "0.2"),
            ("19.99", "20.0"),
        ]:
            with self.subTest(requested=requested):
                self.window.textbox_power.setText(requested)
                self.window.textbox_power.editingFinished.emit()
                self.assertEqual(self.window.textbox_power.text(), expected)
        self.window.textbox_power.setText("-10.04")
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertIn(("power", -10.0), self.bench.events)

    def test_idle_close_does_not_connect_or_write_settings(self):
        """Close an idle window to verify that it leaves both the instruments
        and persisted settings untouched.
        """
        self.enter_settings()
        with mock.patch.object(gui.qt6c, "QSettings") as settings:
            self.window.close()
            settings.assert_not_called()
        self.assertFalse(self.window.isVisible())
        self.assertFalse(self.bench.events)

    def test_main_owns_source_context_and_propagates_cleanup_failure(self):
        """Check that the main function owns the source for the event loop and
        reports RF cleanup failures to its caller.
        """
        for fail in [False, True]:
            with self.subTest(fail=fail):
                events = []
                source = mock.MagicMock()
                source.__enter__.side_effect = lambda: (
                    events.append("enter") or source
                )
                source.__exit__.side_effect = (
                    OSError("RF-off unconfirmed")
                    if fail
                    else lambda *args: events.append("exit")
                )
                factory = self.bench.factories["MiniCircuitsSSG"]
                factory.side_effect = lambda: source
                with (
                    mock.patch.object(gui.qt6w, "QApplication") as application,
                    mock.patch.object(gui, "ReflectionWindow") as window,
                ):
                    window.return_value.worker = None
                    application.return_value.exec.side_effect = lambda: (
                        events.append("exec")
                    )
                    if fail:
                        with self.assertRaisesRegex(OSError, "RF-off"):
                            gui.main()
                    else:
                        gui.main()
                        self.assertEqual(events, ["enter", "exec", "exit"])
                    window.assert_called_once_with(source)
                    source.__exit__.assert_called_once()

    def test_main_waits_for_active_worker_before_context_cleanup(self):
        """Exit the event loop normally and with an error to verify that the
        worker stops before the USB context closes.
        """
        for fail in [False, True]:
            with self.subTest(fail=fail):
                events = []
                source = mock.MagicMock()
                source.__exit__.side_effect = lambda *args: events.append(
                    "exit"
                )
                self.bench.factories["MiniCircuitsSSG"].side_effect = lambda: (
                    source
                )
                with (
                    mock.patch.object(gui.qt6w, "QApplication") as application,
                    mock.patch.object(gui, "ReflectionWindow") as window,
                ):
                    probe = mock.Mock()
                    probe.wait.side_effect = lambda: events.append("probe")
                    window.return_value.checks = {"Gigatronics": probe}
                    worker = window.return_value.worker
                    worker.stop.side_effect = lambda: events.append("stop")
                    worker.wait.side_effect = lambda: events.append("wait")
                    if fail:
                        application.return_value.exec.side_effect = (
                            RuntimeError("event loop")
                        )
                        with self.assertRaisesRegex(
                            RuntimeError, "event loop"
                        ):
                            gui.main()
                    else:
                        gui.main()
                probe.start.assert_called_once()
                self.assertEqual(events, ["stop", "wait", "exit", "probe"])


class TestReflectionConfiguration(unittest.TestCase):
    def test_invalid_port_disables_only_its_receiver(self):
        """Skip the invalid port and identify the other receiver."""
        with (
            tempfile.TemporaryDirectory() as directory,
            contextlib.chdir(directory),
            mock.patch(
                "Instruments.mwreflect_connection.meter_identity"
            ) as meter,
            mock.patch("Instruments.gds3504_eth.GDS3504") as scope,
        ):
            path = pathlib.Path.cwd() / "active.ini"
            for invalid in ("Gigatronics", "Scope"):
                with self.subTest(invalid=invalid):
                    path.write_text(
                        "[network_params]\n"
                        "prologix_ip = meter.invalid\n"
                        "gigatronics_address = 7\n"
                        "gds_ip = scope.invalid\n"
                        + (
                            "prologix_port = bad\ngds_port = 3002\n"
                            if invalid == "Gigatronics"
                            else "gds_port = bad\n"
                        )
                    )
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    for name in module.POWER_LIMITS:
                        check = module.ReceiverCheck(name)
                        check.run()
                        if name == invalid:
                            self.assertIn(str(path), check.error)
                        else:
                            self.assertEqual(check.error, "")
            meter.assert_called_once_with("meter.invalid", 1234, 7)
            scope.assert_called_once_with("scope.invalid", 3002)

    def test_ini_connections_without_hardware_or_configuration_writes(self):
        """Load connection addresses from an INI file while blocking network
        access to verify that startup only reads the configuration.
        """
        with tempfile.TemporaryDirectory() as directory:
            with (
                contextlib.chdir(directory),
                mock.patch(
                    "socket.socket", side_effect=AssertionError("Network I/O")
                ),
            ):
                config_path = pathlib.Path("active.ini")
                for serial in ["", "None", "0012345"]:
                    with self.subTest(serial=serial):
                        contents = (
                            "[network_params]\n"
                            f"source_serial = {serial}\n"
                            "prologix_ip = 192.168.0.162\n"
                            "prologix_port = 1234\n"
                            "gigatronics_address = 7\n"
                            "[acq_params]\namplitude = 0.2\n"
                        )
                        config_path.write_text(contents)
                        module = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(module)
                        self.assertFalse(hasattr(module, "SOURCE_SERIAL"))
                        self.assertEqual(module.PROLOGIX_IP, "192.168.0.162")
                        self.assertEqual(module.PROLOGIX_PORT, 1234)
                        self.assertEqual(module.GIGATRONICS_ADDRESS, 7)
                        self.assertEqual(config_path.read_text(), contents)

    def test_missing_ini_and_invalid_integer_settings(self):
        """Try missing and invalid INI entries to verify that configuration
        loading supplies defaults or reports bad values without contacting
        instruments.
        """
        with tempfile.TemporaryDirectory() as directory:
            with (
                contextlib.chdir(directory),
                mock.patch(
                    "socket.socket", side_effect=AssertionError("Network I/O")
                ),
            ):
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self.assertFalse(hasattr(module, "SOURCE_SERIAL"))
                self.assertIsNone(module.PROLOGIX_IP)
                self.assertIsNone(module.GIGATRONICS_ADDRESS)
                self.assertEqual(module.PROLOGIX_PORT, 1234)
                self.assertFalse(pathlib.Path("active.ini").exists())
                for key in ["prologix_port", "gigatronics_address"]:
                    with self.subTest(key=key):
                        pathlib.Path("active.ini").write_text(
                            f"[network_params]\n{key} = invalid\n"
                        )
                        spec.loader.exec_module(module)
                        self.assertIsNone(module.GIGATRONICS_ADDRESS)


if __name__ == "__main__":
    unittest.main()
