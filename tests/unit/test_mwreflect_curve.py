from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from pyspecdata import nddata, nddata_hdf5

from Instruments.mwreflect_curve import DetectorCalibration


class TestDetectorCalibration(unittest.TestCase):
    def setUp(self):
        grid = (
            nddata(
                np.zeros((3, 3, 3)), ["source_power", "frequency", "repeat"]
            )
            .setaxis("source_power", [-5, 5, 15])
            .set_units("source_power", "dBm")
            .setaxis("frequency", [5e9, 7e9, 9e9])
            .set_units("frequency", "Hz")
            .setaxis("repeat", [1, 2, 3])
        )
        for key, value in {
            "complete": True,
            "status": "complete",
            "rf_status": "off",
            "errors": "",
            "source_identification": {"model": "SSG", "serial": "123"},
        }.items():
            grid.set_prop(key, value)
        self.ref = grid.C.name("reference_readings").set_units("dBm")
        self.det = grid.C.name("detector_readings").set_units("mV")
        self.ref.set_prop("meter_identification", "8541C,123")
        self.ref.set_prop(
            "acq_params",
            {"rf_path": "Direct", "stage": "gigatronics_reference"},
        )
        self.det.set_prop("scope_identification", "GDS-3504,123")
        self.det.set_prop(
            "acq_params",
            {
                "rf_path": "Direct",
                "stage": "detector_voltage",
                "detector_polarity": -1,
                "channel": 1,
                "volts_per_div": 0.01,
                "offset_V": 0,
                "observation_ms": 10,
                "impedance_ohm": 1000000,
                "coupling": "DC",
                "probe_ratio": 1,
                "bandwidth_Hz": 20000000,
                "acquisition_mode": "sample",
                "invert": False,
                "detector_model": "HP 423A",
            },
        )
        mw = np.array([[1, 4, 3], [3, 12, 9], [11, 32, 33]])
        self.ref.data[:] = 10 * np.log10(mw[:, :, None])
        self.det.data[:] = -np.array([[1, 2, 3], [3, 6, 9], [7, 8, 12]])[
            :, :, None
        ]

    def test_linear_power_at_knots_and_between_frequencies(self):
        for sign in (-1, 1):
            with self.subTest(polarity=sign):
                self.det.data[:] = sign * np.abs(self.det.data)
                self.det.get_prop("acq_params")["detector_polarity"] = sign
                c = DetectorCalibration(self.ref, self.det)
                hz = np.array([5, 5, 5, 7, 6, 9]) * 1e9
                mv = sign * np.array([1, 5, 7, 7, 5, 12])
                expected = [1, 7, 11, 22, 8.5, 33]
                np.testing.assert_allclose(
                    c.power_dBm(hz, mv), 10 * np.log10(expected), atol=1e-12
                )
                self.assertAlmostEqual(
                    c.power_dBm(7e9, sign * 8), 10 * np.log10(32)
                )
                # Each adjacent frequency must cover the query voltage.
                invalid = c.power_dBm(
                    [6e9, 6e9, 4.99e9, 9.01e9, np.nan, 5e9],
                    sign * np.array([1, 8, 3, 7, 3, np.inf]),
                )
                self.assertTrue(np.isnan(invalid).all())

    def test_repeat_mean_roundoff_at_coverage_boundary(self):
        self.det.data[-1, 1] = -99.99999999999997
        curve = DetectorCalibration(self.ref, self.det)
        self.assertAlmostEqual(
            curve.power_dBm(7e9, self.det.data[-1, 1, 0]), 10 * np.log10(32)
        )
        self.assertTrue(np.isnan(curve.power_dBm(7e9, -100.000001)))

    def test_scatter_linear_averaging_and_ambiguous_repeat_ranges(self):
        self.ref.data[0, 0] = 10 * np.log10([0.1, 0.3, 0.5])
        self.det.data[0, 0] = [-0.8, -1, -1.2]
        self.det.data[0, 1] = [-1, -2, -6]
        c = DetectorCalibration(self.ref, self.det)
        self.assertAlmostEqual(c.power.data[0, 0], 0.3)
        self.assertAlmostEqual(c.power.get_error()[0, 0], 0.2)
        self.assertAlmostEqual(c.voltage.get_error()[0, 0], 0.2)
        self.assertIn("overlap", c.reason[1])
        self.assertAlmostEqual(c.power_dBm(5e9, -1), 10 * np.log10(0.3))
        self.assertTrue(np.isnan(c.power_dBm([6e9, 7e9, 8e9], -5)).all())

    def test_monotonicity_is_checked_in_requested_power_order(self):
        self.det.data[1, 0] = -1
        self.det.data[2, 1] = -4
        self.ref.data[1, 2] = self.ref.data[0, 2]
        c = DetectorCalibration(self.ref, self.det)
        self.assertIn("Detector", c.reason[0])
        self.assertIn("Detector", c.reason[1])
        self.assertIn("Reference", c.reason[2])
        with self.assertRaisesRegex(ValueError, "valid curve"):
            c.save("unusable.h5", "detector")
        self.assertTrue(np.isnan(c.coverage.data).all())

    def test_incomplete_nonfinite_or_mismatched_pair(self):
        for invalid in (
            self.det.C.set_prop("status", "canceled"),
            self.det.C.setaxis("frequency", [5e9, 6e9, 9e9]),
            self.det.C.set_prop(
                "source_identification", {"model": "SSG", "serial": "456"}
            ),
        ):
            with self.assertRaises(ValueError):
                DetectorCalibration(self.ref, invalid)
        self.det.data[0, 0, 0] = np.nan
        with self.assertRaises(ValueError):
            DetectorCalibration(self.ref, self.det)

    def test_recover_only_a_completed_prefix(self):
        failed = self.det.C.set_prop("status", "error")
        failed.set_prop("complete", False).set_prop("errors", "Timeout")
        failed.data[-1] = np.nan
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pairs.h5"
            for i, detector in enumerate((self.det, failed, self.det), 1):
                for node in (self.ref, detector):
                    node.hdf5_write(
                        f"{path.name}/regions/{i:02d}", directory=directory
                    )
                if i == 2:
                    curve = DetectorCalibration.load(path)
                    self.assertIn("error", curve.excluded_region)
                    self.assertAlmostEqual(
                        curve.power_dBm(7e9, -8), 10 * np.log10(32)
                    )
            with self.assertRaisesRegex(ValueError, "complete"):
                DetectorCalibration.load(path)
            for node in (self.ref, failed):
                node.hdf5_write("failed.h5", directory=directory)
            with self.assertRaisesRegex(ValueError, "No completed"):
                DetectorCalibration.load(path.with_name("failed.h5"))

    def test_pool_same_scale_only_at_matching_reference(self):
        regions = []
        for idx in range(2):
            ref, det = (
                node["source_power", idx : idx + 2].C
                for node in (self.ref, self.det)
            )
            if idx:
                det.data[0] -= 0.2
            regions.append(DetectorCalibration(ref, det))
        curve = DetectorCalibration.from_regions(regions).by_scale[0.01]
        np.testing.assert_allclose(curve.voltage.data[1], [3.1, 6.1, 9.1])
        self.assertAlmostEqual(curve.power_dBm(5e9, -3.1), 10 * np.log10(3))
        regions[1].raw[0].data[0, 0, 0] += 1
        with self.assertRaisesRegex(ValueError, "shared reference"):
            DetectorCalibration.from_regions(regions)

    def test_save_reload_and_reject_modified_curve(self):
        self.det.data[0, 1] = [-1, -2, -6]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "paired.h5"
            for node in (self.ref, self.det):
                node.hdf5_write(path.name, directory=directory)
            c = DetectorCalibration.load(path)
            self.assertTrue(c.file_sha256)
            self.assertFalse(c.detector_id)
            c.save(path, " ")
            self.assertFalse(DetectorCalibration.load(path).detector_id)
            c.save(path, "D-123")
            loaded = DetectorCalibration.load(path)
            self.assertEqual(loaded.detector_id, "D-123")
            self.assertEqual(loaded.reason, c.reason)
            np.testing.assert_equal(
                loaded.power_dBm([5e9, 6e9, 9e9], -5),
                c.power_dBm([5e9, 6e9, 9e9], -5),
            )
            self.assertEqual(
                loaded.raw[1].get_prop("acq_params")["impedance_ohm"], 1000000
            )
            damaged = Path(directory) / "damaged.h5"
            for name in (
                "reference_readings",
                "detector_readings",
                "power_mW",
                "voltage_mV",
                "coverage",
            ):
                node = nddata_hdf5(f"{path.name}/{name}", directory=directory)
                if name == "power_mW":
                    node.data[0, 0] *= 2
                node.hdf5_write(damaged.name, directory=directory)
            with self.assertRaisesRegex(ValueError, "disagrees"):
                DetectorCalibration.load(damaged)
