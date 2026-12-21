import importlib.util
import pathlib
import sys
import threading
import time
import types
import unittest
from unittest import mock
import numpy as np
import PySide6.QtCore as qt6c
from pyspecdata import nddata
from Instruments import gigatronics
from Instruments.mwreflect_curve import DetectorCalibration

spec = importlib.util.spec_from_file_location(
    "reflection_worker",
    pathlib.Path(__file__).resolve().parents[2]
    / "Instruments/microwave_reflection_worker.py",
)
# SINGLE_USE_EXCEPTION Used by tests after loading the module.
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class TestReflectionWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt6c.QCoreApplication.instance() or qt6c.QCoreApplication([])

    def setUp(self):
        self.events = []
        self.threads = []
        self.failures = {}
        self.hook = None
        self.powers = iter(["-10.0", "-30.0", "-12.0"])
        self.status = "000"
        self.identification = "GIGA-TRONICS,8541C,12345,3.00"
        self.source = mock.Mock(
            model="SSG-5N9G-RC", serial_number="123", firmware="C3"
        )
        self.source.get_power.return_value = -10.0
        self.source.set_power.side_effect = lambda x: self.record("power", x)
        self.source.set_freq.side_effect = self.set_frequency
        self.source.get_freq.side_effect = lambda: self.frequency
        self.source.set_rf.side_effect = lambda x: self.record("rf", x)
        for name in ["freq", "power", "rf"]:
            setattr(
                type(self.source),
                name,
                property(
                    lambda source, name=name: getattr(source, "get_" + name)(),
                    lambda source, value, name=name: getattr(
                        source, "set_" + name
                    )(value),
                ),
            )
        self.source.close.side_effect = lambda: self.record("source.close")
        self.connection = mock.Mock()
        self.connection.close.side_effect = lambda: self.record("tcp.close")
        self.meter = mock.Mock()
        self.meter.write.side_effect = self.write_meter
        self.meter.readline.side_effect = self.read_meter
        self.meter.read_power.side_effect = lambda: float(self.read_meter())
        self.meter.close.side_effect = lambda: self.record("meter.close")
        self.factories = {
            "MiniCircuitsSSG": mock.Mock(side_effect=self.open_source),
            "prologix_connection": mock.Mock(side_effect=self.open_connection),
            "gigatronics": mock.Mock(side_effect=self.open_meter),
        }
        replacements = {}
        for filename, name in [
            ("minicircuits_ssg", "MiniCircuitsSSG"),
            ("gpib_eth", "prologix_connection"),
            ("gigatronics", "gigatronics"),
        ]:
            replacement = types.ModuleType("Instruments." + filename)
            setattr(replacement, name, self.factories[name])
            replacements[replacement.__name__] = replacement
        patcher = mock.patch.dict(sys.modules, replacements)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, *event):
        self.events.append(event)
        self.threads.append(threading.get_ident())
        if self.hook is not None:
            self.hook(event)
        if event in self.failures:
            raise self.failures[event]

    def open_source(self):
        self.record("source.open")
        return self.source

    def open_connection(self, *args, **kwargs):
        self.record("tcp.open")
        return self.connection

    def open_meter(self, *args):
        self.record("meter.open")
        return self.meter

    def set_frequency(self, value):
        self.record("frequency", value)
        self.frequency = value

    def write_meter(self, command):
        self.record("write", command)
        self.command = command

    def read_meter(self):
        self.record("read", self.command)
        if self.command == "*IDN?":
            return self.identification
        if self.command == "*ESR?":
            return self.status
        self.assertEqual(self.command, "TR2")
        return next(self.powers)

    def make_worker(self, **kwargs):
        settings = dict(
            start_Hz=5e9,
            stop_Hz=7e9,
            power_dBm=-10,
            rf_path="PE83CR006",
            source=self.source,
            prologix_ip="test.invalid",
            gpib_address=13,
            points=3,
            settling_ms=0,
        )
        settings.update(kwargs)
        self.worker = module.ReflectionWorker(**settings)
        self.results = []
        self.errors = []
        self.progress = []
        self.worker.result.connect(
            self.results.append, qt6c.Qt.DirectConnection
        )
        self.worker.failed.connect(
            self.errors.append, qt6c.Qt.DirectConnection
        )
        self.worker.progress.connect(
            lambda batch, count: self.progress.append((batch, count)),
            qt6c.Qt.DirectConnection,
        )
        return self.worker

    def run_worker(self, **kwargs):
        self.make_worker(**kwargs).start()
        self.assertTrue(self.worker.wait(5000))
        self.assertEqual(len(self.results), 1)
        return self.results[0]

    def test_rf_shutdown_failure_uses_driver_cleanup(self):
        """Force RF shutdown to fail and check that driver cleanup still runs
        and the trace flags RF as unconfirmed.
        """
        self.failures[("rf", False)] = OSError("RF-off unconfirmed")
        data = self.run_worker()
        self.assertEqual(data.get_prop("status"), "error")
        self.assertEqual(data.get_prop("rf_status"), "unconfirmed")
        self.assertIn("RF-off unconfirmed", self.errors[0])
        self.source.close.assert_called_once_with()
        self.assertEqual(self.events[-2:], [("meter.close",), ("tcp.close",)])

    def test_order_association_units_metadata_and_thread_ownership(self):
        """Check that the worker matches each reading to its frequency, records
        units and metadata, and keeps instrument access off the GUI thread.
        """
        data = self.run_worker()
        self.assertFalse(self.errors)
        self.assertIsInstance(data, nddata)
        np.testing.assert_array_equal(
            data.getaxis("frequency"), [5e9, 6e9, 7e9]
        )
        np.testing.assert_array_equal(data.data, [-10, -30, -12])
        self.assertEqual(data.get_units("frequency"), "Hz")
        self.assertEqual(data.get_units(), "dBm")
        self.assertEqual(data.get_prop("status"), "complete")
        self.assertTrue(data.get_prop("complete"))
        self.assertEqual(data.get_prop("rf_status"), "off")
        self.assertEqual(data.get_prop("acq_params")["points"], 3)
        self.assertEqual(
            data.get_prop("meter_identification"), self.identification
        )
        self.assertEqual(
            data.get_prop("source_identification")["serial"], "123"
        )
        self.assertGreaterEqual(data.get_prop("elapsed_s"), 0)
        self.assertTrue(data.get_prop("started_utc").endswith("+00:00"))
        self.assertEqual(len(set(self.threads)), 1)
        self.assertNotEqual(self.threads[0], threading.get_ident())
        self.factories["prologix_connection"].assert_called_once_with(
            "test.invalid", 1234
        )
        for index, frequency in enumerate([5e9, 6e9, 7e9]):
            offset = self.events.index(("frequency", frequency))
            expected = [
                ("frequency", frequency),
                ("write", f"AE FR {frequency:.0f} HZ"),
            ]
            if index == 0:
                expected += [("rf", True)]
            expected += [
                ("write", "TR2"),
                ("read", "TR2"),
                ("write", "*ESR?"),
                ("read", "*ESR?"),
            ]
            self.assertEqual(
                self.events[offset : offset + len(expected)], expected
            )
        self.assertEqual(
            self.events[-3:],
            [("rf", False), ("meter.close",), ("tcp.close",)],
        )
        self.assertEqual(self.progress[-1][1], 3)
        np.testing.assert_array_equal(
            np.concatenate([batch.data for batch, _ in self.progress]),
            data.data,
        )
        self.progress[0][0].data[0] = 100
        self.assertEqual(data.data[0], -10)

    def test_progress_batches_publish_each_point_once(self):
        """Send each point once so live progress can scale to large sweeps."""
        self.powers = iter(range(300))
        with mock.patch.object(module, "monotonic", return_value=0):
            data = self.run_worker(points=300)
        self.assertFalse(self.errors)
        self.assertEqual([count for _, count in self.progress], [1, 300])
        np.testing.assert_array_equal(
            np.concatenate([batch.data for batch, _ in self.progress]),
            data.data,
        )
        np.testing.assert_array_equal(
            np.concatenate(
                [batch.getaxis("frequency") for batch, _ in self.progress]
            ),
            data.getaxis("frequency"),
        )

    def test_8541c_setup_does_not_send_unsupported_display_channel_command(
        self,
    ):
        """Verify that setup selects sensor A without using the display command
        that the 8541C rejects.
        """

        def reject_display_channel(event):
            if event == ("write", "CH 1 EN"):
                self.status = "160"

        self.hook = reject_display_channel
        data = self.run_worker()
        self.assertFalse(self.errors)
        self.assertTrue(data.get_prop("complete"))
        self.assertIn(("write", "AP"), self.events)
        self.assertNotIn(("write", "CH 1 EN"), self.events)

    def test_setup_error_names_rejected_command_and_keeps_rf_off(self):
        """Simulate a rejected setup command so the failure names the command
        and the sweep stops before enabling RF.
        """

        def reject_cw(event):
            if event == ("write", "CW A"):
                self.status = "160"

        self.hook = reject_cw
        data = self.run_worker()
        self.assertIn("CW A", self.errors[0])
        self.assertNotIn(("write", "LG"), self.events)
        self.assertNotIn(("rf", True), self.events)
        self.assertEqual(data.get_prop("rf_status"), "off")

    def test_cancel_before_start_opens_nothing(self):
        """Cancel before starting and verify that an abandoned sweep never
        opens the meter or controller.
        """
        self.make_worker().stop()
        self.worker.start()
        self.assertTrue(self.worker.wait(5000))
        self.assertFalse(self.events)
        self.assertEqual(self.results[0].get_prop("status"), "canceled")
        self.assertEqual(len(self.results[0].data), 0)

    def test_cancel_after_one_point_retains_only_that_point(self):
        """Cancel after the first point and verify that the partial trace
        contains only the acquired data.
        """
        self.make_worker()
        self.worker.progress.connect(
            lambda *_: self.worker.stop(), qt6c.Qt.DirectConnection
        )
        self.worker.start()
        self.assertTrue(self.worker.wait(5000))
        data = self.results[0]
        np.testing.assert_array_equal(data.data, [-10])
        self.assertFalse(data.get_prop("complete"))
        self.assertEqual(data.get_prop("status"), "canceled")
        self.assertEqual(data.get_prop("rf_status"), "off")
        self.assertNotIn(("frequency", 6e9), self.events)

    def test_settling_is_interruptible_without_blocking_qt(self):
        """Cancel during a long settling delay to verify that Stop responds
        promptly and prevents the next trigger.
        """
        entered = threading.Event()
        self.hook = lambda event: (
            entered.set() if event == ("rf", True) else None
        )
        self.make_worker(settling_ms=10000).start()
        self.assertTrue(entered.wait(2))
        timer = qt6c.QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(self.worker.stop)
        timer.start(10)
        start = time.monotonic()
        while self.worker.isRunning() and time.monotonic() - start < 2:
            self.app.processEvents()
            time.sleep(0.001)
        self.worker.stop()
        self.assertTrue(self.worker.wait(2000))
        self.assertLess(time.monotonic() - start, 1)
        self.assertNotIn(("write", "TR2"), self.events)
        self.assertEqual(self.results[0].get_prop("rf_status"), "off")

    def test_meter_retries_do_not_retrigger_or_advance_frequency(self):
        """Exercise the shared driver with a timeout and a partial reply."""
        meter = gigatronics.__new__(gigatronics)
        meter.write = self.write_meter
        meter.readline = self.read_meter
        meter.close = self.meter.close
        self.factories["gigatronics"].side_effect = None
        self.factories["gigatronics"].return_value = meter
        self.powers = iter(
            ["-1.0000", "-1.0000E+01", "-3.0000E+01", "-1.2000E+01"]
        )

        def timeout(event):
            if event == ("read", "TR2") and self.events.count(event) == 1:
                raise TimeoutError("First read timed out")

        self.hook = timeout
        data = self.run_worker()
        self.assertFalse(self.errors)
        np.testing.assert_array_equal(data.data, [-10, -30, -12])
        self.assertEqual(self.events.count(("write", "TR2")), 3)
        self.assertEqual(self.events.count(("read", "TR2")), 5)
        self.connection.socket.sendall.assert_not_called()

    def test_invalid_meter_reading_stops_sweep(self):
        """Keep valid points when the next meter reading is unusable."""
        for value in [-999.9, 9e40, np.nan, np.inf, -np.inf]:
            with self.subTest(value=value):
                self.powers = iter([-10, value, -12])
                data = self.run_worker()
                np.testing.assert_array_equal(data.data, [-10])
                self.assertEqual(data.get_prop("status"), "error")
                self.assertEqual(data.get_prop("rf_status"), "off")
                self.assertTrue(self.errors)

    def test_each_trigger_waits_for_the_requested_settling(self):
        """Measure the delay before each trigger so the meter never samples
        before the requested settling time.
        """
        times = []

        def timestamp(event):
            if event == ("rf", True) or (
                event[0] == "write" and event[1].startswith("AE FR")
            ):
                times.append(time.monotonic())
            if event == ("write", "TR2"):
                self.assertGreaterEqual(time.monotonic() - times[-1], 0.02)

        self.hook = timestamp
        data = self.run_worker(settling_ms=20)
        self.assertFalse(self.errors)
        self.assertEqual(data.get_prop("status"), "complete")

    def test_readback_mismatch_prevents_rf_enable(self):
        """Simulate invalid source frequency readback and check that RF stays
        off when the requested frequency cannot be verified.
        """
        for value in [np.nan, np.inf, 6e9]:
            with self.subTest(value=value):
                self.events.clear()
                self.source.get_freq.side_effect = None
                self.source.get_freq.return_value = value
                self.run_worker()
                self.assertTrue(self.errors)
                self.assertNotIn(("rf", True), self.events)

    def test_cancel_during_a_read_keeps_the_completed_point(self):
        """Cancel while the meter is reading to verify that the completed point
        survives and the next frequency is skipped.
        """
        self.hook = lambda event: (
            self.worker.stop() if event == ("read", "TR2") else None
        )
        data = self.run_worker()
        np.testing.assert_array_equal(data.data, [-10])
        self.assertEqual(data.get_prop("status"), "canceled")
        self.assertNotIn(("frequency", 6e9), self.events)

    def test_measurement_error_rejects_an_otherwise_numeric_reading(self):
        """Return a numeric reading with a meter error and verify that the
        trace excludes the unreliable point.
        """

        def error_on_read(event):
            if event == ("read", "TR2"):
                self.status = "008"

        self.hook = error_on_read
        data = self.run_worker()
        self.assertEqual(len(data.data), 0)
        self.assertIn("error status 8", self.errors[0])

    def test_bad_status_or_identity_never_enables_rf(self):
        """Reject malformed status, meter error flags, and the wrong meter
        model before they can enable RF.
        """
        for status in ["032", "016", "abc", "256", "0"]:
            with self.subTest(status=status):
                self.events.clear()
                self.status = status
                self.run_worker()
                self.assertTrue(self.errors)
                self.assertNotIn(("rf", True), self.events)
        self.status = "000"
        self.identification = "GIGA-TRONICS,8542C,12345,3.00"
        self.events.clear()
        self.run_worker()
        self.assertNotIn(("rf", True), self.events)

    def test_failures_and_cleanup_notes_reach_the_caller(self):
        """Fail both a reading and cleanup so the caller can see every error
        and the controller still closes.
        """
        self.failures[("read", "TR2")] = TimeoutError("meter timeout")
        self.failures[("rf", False)] = RuntimeError("RF unconfirmed")
        self.failures[("meter.close",)] = OSError("meter cleanup")
        data = self.run_worker()
        self.assertEqual(data.get_prop("rf_status"), "unconfirmed")
        self.assertEqual(data.get_prop("status"), "error")
        for message in ["meter timeout", "RF unconfirmed", "meter cleanup"]:
            self.assertIn(message, self.errors[0])
        self.assertEqual(self.events[-1], ("tcp.close",))

    def test_open_failure_closes_previously_opened_instruments(self):
        """Fail the controller connection and check that the already-open
        source is left with RF off.
        """
        self.failures[("tcp.open",)] = TimeoutError("controller timeout")
        data = self.run_worker()
        self.assertEqual(self.events[-1], ("rf", False))
        self.assertEqual(data.get_prop("rf_status"), "off")
        self.assertNotIn(("rf", True), self.events)

    def test_source_settings_failure_preserves_partial_trace(self):
        """Fail a source setting mid-sweep and check that the operator can
        still recover the points already measured.
        """
        self.failures[("frequency", 6e9)] = OSError("USB disconnected")
        data = self.run_worker()
        np.testing.assert_array_equal(data.data, [-10])
        self.assertIn("USB disconnected", self.errors[0])

    def test_source_cleanup_failure_after_all_points_is_still_an_error(self):
        """Fail RF shutdown after the last point and verify that a full trace
        still reports the shutdown error.
        """
        self.failures[("rf", False)] = RuntimeError("RF unconfirmed")
        data = self.run_worker()
        self.assertEqual(len(data.data), 3)
        self.assertTrue(data.get_prop("complete"))
        self.assertEqual(data.get_prop("status"), "error")
        self.assertEqual(data.get_prop("rf_status"), "unconfirmed")

    def test_invalid_settings_open_nothing(self):
        """Reject invalid sweep and connection settings before any instrument
        is opened.
        """
        for settings in [
            {"start_Hz": 0},
            {"stop_Hz": 5e9},
            {"power_dBm": np.nan},
            {"points": 1},
            {"points": 3.5},
            {"settling_ms": np.inf},
            {"prologix_ip": None},
            {"gpib_address": 31},
            {"prologix_port": 0},
            {"stop_Hz": 5e9 + 1},
        ]:
            with (
                self.subTest(settings=settings),
                self.assertRaises(ValueError),
            ):
                self.make_worker(**settings)
        self.assertFalse(self.events)

    def test_rf_path_limits_are_checked_before_instrument_io(self):
        for rf_path, lower, upper in [
            ("PE83CR006", 5e9, 8e9),
            ("PE8403", 7e9, 9e9),
            ("Direct", 5e9, 9e9),
        ]:
            with self.subTest(rf_path=rf_path):
                worker = self.make_worker(
                    rf_path=rf_path, start_Hz=lower, stop_Hz=upper
                )
                self.assertEqual(worker.settings["allowed_start_Hz"], lower)
                self.assertEqual(worker.settings["allowed_stop_Hz"], upper)
                for start, stop in [(lower - 1, upper), (lower, upper + 1)]:
                    with self.assertRaisesRegex(ValueError, "limits"):
                        self.make_worker(
                            rf_path=rf_path, start_Hz=start, stop_Hz=stop
                        )
        for rf_path in [None, "unknown"]:
            with self.assertRaisesRegex(ValueError, "Select a circulator"):
                self.make_worker(rf_path=rf_path)
        self.assertFalse(self.events)

    def test_scope_limit_and_missing_endpoint_open_nothing(self):
        for power in [17.1, 20, np.nan]:
            with self.assertRaisesRegex(ValueError, r"\+17 dBm"):
                self.make_worker(measurement="Scope", power_dBm=power)
        with self.assertRaisesRegex(ValueError, "gds_port"):
            self.make_worker(measurement="Scope", power_dBm=17)
        with self.assertRaisesRegex(ValueError, "measurement device"):
            self.make_worker(measurement="unknown")
        self.assertFalse(self.events)

    def scope_fixture(self):
        scope = mock.Mock(identification="GW,GDS-3504,MOCK,1.20")
        self.enterContext(
            mock.patch("Instruments.gds3504_eth.GDS3504", return_value=scope)
        )

        def configure(scale, offset, timebase):
            scope.volts_per_div = scale
            scope.offset_V = offset
            self.record("configure", scale, offset, timebase)

        scope.configure.side_effect = configure
        scope.close.side_effect = lambda: self.record("scope.close")

        def waveform():
            self.record("capture", self.frequency)
            volts = float(next(self.powers)) / 1000
            data = nddata(np.array([volts - 0.001, volts + 0.001]), "t")
            data.set_prop(
                "clipped",
                abs(volts + scope.offset_V) >= 5 * scope.volts_per_div,
            )
            data.set_prop(
                "waveform_header",
                {
                    "Sampling Period": 0.005,
                    "Horizontal Scale": 0.001,
                    "Vertical Scale": scope.volts_per_div,
                    "Vertical Position": scope.offset_V,
                },
            )
            return data

        scope.waveform.side_effect = waveform
        return scope

    def test_scope_waveform_order_and_signed_means(self):
        scope = self.scope_fixture()
        data = self.run_worker(
            measurement="Scope",
            gds_ip="mock",
            gds_port=1234,
            prologix_ip=None,
            gpib_address=None,
            channel=3,
        )
        self.assertFalse(self.errors)
        np.testing.assert_allclose(data.data, [-10, -30, -12])
        self.assertEqual(data.get_units(), "mV")
        self.assertEqual(
            data.get_prop("scope_identification"), scope.identification
        )
        self.assertEqual(
            self.events,
            [
                ("configure", 0.01, 0, 0.001),
                ("power", -10),
                ("frequency", 5e9),
                ("rf", True),
                ("capture", 5e9),
                ("frequency", 6e9),
                ("capture", 6e9),
                ("frequency", 7e9),
                ("capture", 7e9),
                ("rf", False),
                ("scope.close",),
            ],
        )

    def test_scope_widens_only_at_the_clipped_frequency(self):
        scope = self.scope_fixture()
        self.powers = iter([-10, -200, -180, -170, -12])
        data = self.run_worker(
            measurement="Scope", gds_ip="mock", gds_port=3002, offset_V=0.01
        )
        self.assertFalse(self.errors)
        np.testing.assert_allclose(data.data, [-10, -170, -12])
        np.testing.assert_allclose(
            np.concatenate([b.data for b, _ in self.progress]), data.data
        )
        np.testing.assert_allclose(
            data.get_prop("scope_volts_per_div"), [0.01, 0.05, 0.05]
        )
        self.assertEqual(
            self.progress[-1][0].get_prop("active_volts_per_div"), 0.05
        )
        self.assertEqual(
            [e[1] for e in self.events if e[0] == "capture"],
            [5e9, 6e9, 6e9, 6e9, 7e9],
        )
        scope.configure.assert_called_once_with(0.01, 0.01, 0.001)
        self.assertEqual(self.source.set_freq.call_count, 3)
        self.source.set_power.assert_called_once_with(-10)
        self.assertEqual(
            self.source.set_rf.call_args_list,
            [mock.call(True), mock.call(False)],
        )

    def test_scope_stops_at_maximum_scale(self):
        scope = self.scope_fixture()
        self.powers = iter([-1] + [30000] * len(module.SCOPE_SCALES))
        data = self.run_worker(
            measurement="Scope",
            gds_ip="mock",
            gds_port=3002,
            volts_per_div=0.002,
        )
        self.assertIn("clipped at 6 GHz (5 V/div)", self.errors[0])
        self.assertIn("Reduce source power", self.errors[0])
        self.assertEqual(
            scope.waveform.call_count, 1 + len(module.SCOPE_SCALES)
        )
        np.testing.assert_allclose(data.data, [-1])
        np.testing.assert_array_equal(
            data.get_prop("scope_volts_per_div"), [0.002]
        )
        self.assertEqual(data.get_prop("rf_status"), "off")

    def test_paired_calibration_and_calibrated_progress(self):
        """Match signed voltages and calibrated powers across batches."""
        scope = self.scope_fixture()
        scope.channel = 1
        self.source.get_power.side_effect = lambda: (
            self.source.set_power.call_args.args[0]
        )
        raw = []
        for values in ([-10] * 9 + [0] * 9, [-1] * 9 + [-3] * 9):
            self.powers = iter(values)
            worker = module.CalibrationWorker(
                self.source,
                -10,
                0,
                10,
                reference=raw[0] if raw else None,
                points=3,
                settling_ms=0,
                prologix_ip="test.invalid",
                gpib_address=13,
                gds_ip="mock",
                gds_port=3002,
            )
            counts = []
            worker.readings.connect(counts.append, qt6c.Qt.DirectConnection)
            worker.result.connect(raw.append, qt6c.Qt.DirectConnection)
            worker.start()
            self.assertTrue(worker.wait(5000))
            self.assertEqual(counts, list(range(1, 19)))
            np.testing.assert_allclose(
                raw[-1].data, np.reshape(values, (2, 3, 3))
            )
            self.assertEqual(raw[-1].get_prop("rf_status"), "off")
        self.assertEqual(self.events.count(("write", "TR2")), 18)
        self.assertEqual(scope.waveform.call_count, 18)
        self.assertEqual(
            [event[1] for event in self.events if event[0] == "power"],
            [-10, 0, -10, 0],
        )
        curve = DetectorCalibration(*raw)
        curve.detector_id = "HP-test"
        curve.file_sha256 = "test-digest"
        self.powers = iter([-1, -0.5, -3])
        with mock.patch.object(module, "monotonic", return_value=0):
            data = self.run_worker(
                measurement="Scope",
                gds_ip="mock",
                gds_port=3002,
                curve=curve,
                detector_id=curve.detector_id,
            )
        self.assertFalse(self.errors)
        self.assertEqual([count for _, count in self.progress], [1, 3])
        np.testing.assert_allclose(data.data, [-1, -0.5, -3])
        self.assertEqual(data.get_prop("invalid_points"), 1)
        power = data.get_prop("power_dBm")
        np.testing.assert_allclose(power, [-10, np.nan, 0], atol=1e-12)
        np.testing.assert_array_equal(
            np.concatenate(
                [b.get_prop("power_dBm") for b, _ in self.progress]
            ),
            power,
        )

        self.powers = iter([-100])
        data = self.run_worker(
            measurement="Scope",
            gds_ip="mock",
            gds_port=3002,
            curve=curve,
            detector_id=curve.detector_id,
        )
        self.assertIn("clipped at 5 GHz", self.errors[0])
        self.assertIn("recalibrate", self.errors[0])
        self.assertEqual(scope.volts_per_div, 0.01)
        self.assertEqual(data.get_prop("rf_status"), "off")

    def test_detector_stop_during_ranging_and_maximum_scale(self):
        scope = self.scope_fixture()
        reference = mock.Mock()
        reference.get_prop.side_effect = {
            "source_identification": {"model": "SSG-5N9G-RC", "serial": "123"},
            "status": "complete",
        }.get
        reference.getaxis.side_effect = {
            "frequency": [5e9, 9e9],
            "source_power": [-10, 0],
        }.get
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                self.events.clear()
                self.powers = iter([-1, -30000, -30000])
                worker = module.CalibrationWorker(
                    self.source,
                    -10,
                    0,
                    10,
                    reference=reference,
                    points=2,
                    settling_ms=0,
                    gds_ip="mock",
                    gds_port=3002,
                    volts_per_div=2,
                )
                self.hook = lambda event: (
                    worker.stop()
                    if cancel
                    and event[0] == "capture"
                    and scope.volts_per_div == 5
                    else None
                )
                results = []
                worker.result.connect(results.append, qt6c.Qt.DirectConnection)
                worker.start()
                self.assertTrue(worker.wait(5000))
                data = results[0]
                self.assertEqual(data.get_prop("rf_status"), "off")
                self.assertEqual(
                    data.get_prop("status"), "canceled" if cancel else "error"
                )
                self.assertEqual(
                    data.get_prop("acq_params")["volts_per_div"], 2
                )
                self.assertEqual(np.isfinite(data.data).sum(), 1)
                if not cancel:
                    self.assertIn(
                        "Maximum scale reached", data.get_prop("errors")
                    )

    def test_extended_scope_memory_averages_requested_window(self):
        scope = self.scope_fixture()
        trace = nddata(np.full(25000, 0.03), "t")
        trace.data[2500:-2500] = -0.002
        trace.set_prop(
            "waveform_header",
            {
                "Sampling Period": 5e-7,
                "Horizontal Scale": 0.001,
                "Vertical Scale": 0.01,
                "Vertical Position": 0,
            },
        )
        scope.waveform.side_effect = None
        scope.waveform.return_value = trace
        data = self.run_worker(
            measurement="Scope", gds_ip="mock", gds_port=1234
        )
        self.assertFalse(self.errors)
        np.testing.assert_allclose(data.data, [-2, -2, -2])

    def test_scope_partial_on_failure_or_cancel(self):
        scope = self.scope_fixture()
        args = dict(measurement="Scope", gds_ip="mock", gds_port=1234)
        read = scope.waveform.side_effect
        for case in [
            "cancel on clip",
            "stale retry",
            "bad duration",
            "Horizontal Scale",
            "Vertical Scale",
            "Vertical Position",
            "nonfinite",
            "timeout",
            "cancel",
        ]:
            with self.subTest(case=case):
                self.powers = iter(["-8", "-10", "-20"])

                def capture():
                    if case == "timeout" and self.frequency == 6e9:
                        raise TimeoutError("scope timeout")
                    trace = read()
                    if self.frequency == 6e9:
                        if case == "cancel on clip":
                            trace.set_prop("clipped", True)
                            self.worker.stop()
                        elif case == "stale retry":
                            trace.set_prop("clipped", True)
                            trace.get_prop("waveform_header")[
                                "Vertical Scale"
                            ] = 0.01
                        elif case == "bad duration":
                            trace.get_prop("waveform_header")[
                                "Sampling Period"
                            ] = 1
                        elif case == "nonfinite":
                            trace.data[0] = np.nan
                        elif case == "cancel":
                            self.worker.stop()
                        else:
                            trace.get_prop("waveform_header")[case] = 0.02
                    return trace

                scope.waveform.side_effect = capture
                data = self.run_worker(**args)
                self.assertEqual(data.get_prop("rf_status"), "off")
                self.assertEqual(
                    self.events[-2:], [("rf", False), ("scope.close",)]
                )
                self.assertEqual(
                    data.get_prop("status"),
                    "canceled" if case.startswith("cancel") else "error",
                )
                self.assertEqual(len(data.data), 2 if case == "cancel" else 1)
                if case in (
                    "Horizontal Scale",
                    "Vertical Scale",
                    "Vertical Position",
                ):
                    self.assertIn(f"{case} at 6 GHz", self.errors[0])
                    self.assertIn("scope reported 0.02", self.errors[0])
                    self.assertIn("Retry", self.errors[0])
                elif case == "stale retry":
                    self.assertIn("Vertical Scale at 6 GHz", self.errors[0])
                    self.assertIn("requested 0.02", self.errors[0])
                elif case == "cancel on clip":
                    self.assertEqual(scope.volts_per_div, 0.01)
        self.events.clear()
        scope.configure.side_effect = ValueError("wrong input impedance")
        data = self.run_worker(**args)
        self.assertNotIn(("rf", True), self.events)
        self.assertEqual(data.get_prop("status"), "error")
        self.assertIn("impedance", self.errors[0])

    def test_direct_measurement_records_source_power_and_path(self):
        data = self.run_worker(rf_path="Direct", stop_Hz=9e9)
        self.assertEqual(data.name(), "source_power")
        self.assertEqual(data.get_prop("acq_params")["rf_path"], "Direct")
        self.assertEqual(data.get_prop("acq_params")["rated_stop_Hz"], 9e9)
        self.assertEqual(data.get_prop("status"), "complete")
        np.testing.assert_array_equal(
            data.getaxis("frequency"), [5e9, 7e9, 9e9]
        )


if __name__ == "__main__":
    unittest.main()
