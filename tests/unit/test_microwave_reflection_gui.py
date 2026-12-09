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
            mock.patch.object(gui, "GIGATRONICS_ADDRESS", 13),
            mock.patch.object(qt6w.QMessageBox, "warning"),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.gate = threading.Event()
        with mock.patch(
            "socket.socket", side_effect=AssertionError("Network")
        ):
            self.window = gui.ReflectionWindow(self.bench.source)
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
        self.window.textbox1.setText("5")
        self.window.textbox2.setText("7")
        self.window.textbox_power.setText("-10")
        self.window.spinbox_points.setValue(3)

    def pause_second_read(self, event):
        if event == ("read", "TR2") and self.bench.events.count(event) == 2:
            if not self.gate.wait(3):
                raise TimeoutError("Test did not release the meter")

    def test_startup_is_idle_and_connection_fields_are_not_editable(self):
        """Open the window and check that it stays idle, shows the default
        sweep settings and axes, and loads connection settings outside the
        form.
        """
        self.assertFalse(self.bench.events)
        self.assertFalse(self.window.draw_button.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())
        self.assertEqual(len(self.window.findChildren(qt6w.QLineEdit)), 6)
        # Three sweep fields and three spinbox editors; no connection entry.
        self.assertEqual(self.window.spinbox_points.value(), 101)
        self.assertEqual(self.window.spinbox_settling.value(), 10)
        self.assertEqual(self.window.axes.get_xlabel(), "Frequency / GHz")
        self.assertEqual(
            self.window.axes.get_ylabel(), "Reflected power / dBm"
        )
        self.assertEqual(self.window.axes.xaxis.label.get_color(), "white")

    def test_explicit_range_power_and_connections_are_required(self):
        """Enter valid and invalid sweep settings to verify that acquisition
        starts only with explicit limits, power, and a configured
        connection.
        """
        self.window.textbox1.setText("5")
        self.window.textbox2.setText("7")
        self.assertFalse(self.window.draw_button.isEnabled())
        self.window.textbox_power.setText("-10")
        self.assertTrue(self.window.draw_button.isEnabled())
        self.assertTrue(self.window.repeat_button.isEnabled())
        self.window.textbox2.setText("5")
        self.assertFalse(self.window.draw_button.isEnabled())
        self.enter_settings()
        with mock.patch.object(gui, "PROLOGIX_IP", None):
            self.window.update_controls()
            self.assertFalse(self.window.draw_button.isEnabled())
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
        self.assertFalse(self.window.textbox1.isEnabled())
        self.assertFalse(self.window.mpl_toolbar.isEnabled())
        self.assertFalse(self.window.canvas.isEnabled())
        self.wait_until(lambda: self.window.progress_bar.value() == 1)
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_ydata(), [-10]
        )
        self.assertEqual(self.window.minimum_text.get_text(), "")
        self.assertTrue(self.window.stop_button.isEnabled())
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_xdata(), [5, 6, 7]
        )
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_ydata(), [-10, -30, -12]
        )
        self.assertIn(
            "6 GHz, -30.000 dBm", self.window.minimum_text.get_text()
        )
        self.assertIn(
            "Complete: 3 points. RF off.", self.window.status_text.text()
        )
        self.assertTrue(self.window.draw_button.isEnabled())
        self.assertTrue(self.window.textbox1.isEnabled())
        self.assertTrue(self.window.canvas.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())
        for button in [
            self.window.save_data_button,
            self.window.save_plot_button,
        ]:
            self.assertTrue(button.isEnabled())
        save_action = next(
            action
            for action in self.window.mpl_toolbar.actions()
            if action.text() == "Save"
        )
        self.assertTrue(save_action.isEnabled())

    def test_endpoint_minimum_does_not_claim_a_resolved_resonance(self):
        """Put the lowest reading at the edge of the sweep so the display
        identifies the resonance as unresolved.
        """
        self.enter_settings()
        self.bench.powers = iter(["-40", "-20", "-10"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertIn(
            "endpoint; resonance unresolved",
            self.window.minimum_text.get_text(),
        )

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
        self.assertIn("incomplete", self.window.status_text.text())
        self.assertEqual(self.window.minimum_text.get_text(), "")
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

    def test_repeat_runs_sequentially_and_retains_six_fading_traces(self):
        """Run seven consecutive sweeps and check that each connection closes
        before the next opens and only six fading traces remain.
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
        self.assertEqual(
            self.window.last_elapsed,
            self.window.traces[-1].get_prop("elapsed_s"),
        )
        self.assertIn("Last sweep:", self.window.elapsed_text.text())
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
        self.window.textbox2.setText("9")
        self.window.spinbox_points.setValue(2)
        self.bench.powers = iter(["-15", "-25"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertIs(self.window.traces[0], first)
        np.testing.assert_array_equal(
            self.window.trace_lines[-2].get_xdata(), [5, 6, 7]
        )
        np.testing.assert_array_equal(
            self.window.trace_lines[-1].get_xdata(), [7, 9]
        )
        np.testing.assert_array_equal(self.window.axes.get_xlim(), [5, 9])
        self.assertIn(
            "9 GHz, -25.000 dBm", self.window.minimum_text.get_text()
        )
        self.assertIn("endpoint", self.window.minimum_text.get_text())

        self.window.spinbox_points.setValue(3)
        self.bench.powers = iter(["-50", "bad"])
        self.window.draw_button.click()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(len(self.window.traces), 3)
        self.assertEqual(self.window.traces[-1].get_prop("status"), "error")
        self.assertEqual(self.window.trace_lines[-1].get_linestyle(), "--")
        self.assertIn(
            "9 GHz, -25.000 dBm", self.window.minimum_text.get_text()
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
            lambda: len(self.window.traces) == 2
            and self.window.progress_bar.value() == 1
        )
        self.assertEqual(
            self.window.traces[-1].get_prop("status"), "in_progress"
        )
        self.assertIn("-31.000 dBm", self.window.minimum_text.get_text())
        self.assertIn("Last:", self.window.elapsed_text.text())
        self.window.stop_button.click()
        self.gate.set()
        self.wait_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.traces[-1].get_prop("status"), "canceled")
        self.assertEqual(len(self.window.traces[-1].data), 2)
        self.assertIn("-31.000 dBm", self.window.minimum_text.get_text())
        self.assertEqual(self.window.trace_lines[-1].get_linestyle(), "--")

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
        QTest.qWait(150)
        self.assertNotEqual(self.window.elapsed_text.text(), "Sweep: 0.0 s")
        self.assertIn("Sweep:", self.window.elapsed_text.text())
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

    def test_png_export_keeps_the_displayed_view_and_dark_background(self):
        """Save the zoomed plot and verify that PNG export keeps the displayed
        view and dark background, and preserves the old file on failure.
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
        self.assertEqual(self.window.spinbox_step.decimals(), 0)
        self.assertEqual(self.window.spinbox_step.value(), 1e9)
        self.assertNotIn(".", self.window.spinbox_step.text())
        self.window.spinbox_step.setValue(5e8)
        self.assertEqual(self.window.spinbox_points.value(), 5)
        self.window.spinbox_points.setValue(101)
        self.assertEqual(self.window.spinbox_step.value(), 2e7)
        self.window.textbox2.setText("6")
        self.assertEqual(self.window.spinbox_step.value(), 1e7)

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
                source.__enter__.side_effect = (
                    lambda: events.append("enter") or source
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
                    application.return_value.exec.side_effect = (
                        lambda: events.append("exec")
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
                self.bench.factories["MiniCircuitsSSG"].side_effect = (
                    lambda: source
                )
                with (
                    mock.patch.object(gui.qt6w, "QApplication") as application,
                    mock.patch.object(gui, "ReflectionWindow") as window,
                ):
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
                self.assertEqual(events, ["stop", "wait", "exit"])


class TestReflectionConfiguration(unittest.TestCase):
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
                        with self.assertRaises(ValueError):
                            spec.loader.exec_module(module)


if __name__ == "__main__":
    unittest.main()
