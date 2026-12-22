"""Frequency-dependent HP 423A calibration from paired direct measurements."""

from copy import copy
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

import h5py
import numpy as np
from pyspecdata import concat, nddata, nddata_hdf5


# SINGLE_USE_EXCEPTION Shared by the calibration dialog and curve builder.
def repeat_statistics(raw):
    """Return the mean and sample SD in mW (meter) or signed mV (scope)."""
    values = 10 ** (raw.data / 10) if raw.get_units() == "dBm" else raw.data
    return values.mean(axis=2), values.std(axis=2, ddof=1)


class DetectorCalibration:
    regions = ()
    by_scale = None

    def __init__(self, reference, detector):
        self.raw = reference, detector
        self.detector_id = ""
        self.file_sha256 = None
        freq = reference.getaxis("frequency")
        powers = reference.getaxis("source_power")
        if not (
            len(freq) >= 2
            and freq[0] == 5e9
            and freq[-1] == 9e9
            and np.all(np.diff(freq) >= 1)
            and len(powers) >= 2
            and -50 <= powers[0] < powers[-1] <= 17
            and np.all(np.diff(powers) > 0)
        ):
            raise ValueError(
                "Invalid calibration frequency or source-power grid."
            )
        for raw, stage, unit in (
            (reference, "gigatronics_reference", "dBm"),
            (detector, "detector_voltage", "mV"),
        ):
            params = raw.get_prop("acq_params")
            if not (
                params
                and params["stage"] == stage
                and params["rf_path"] == "Direct"
                and raw.get_prop("complete")
                and raw.get_prop("status") == "complete"
                and raw.get_prop("rf_status") == "off"
                and not raw.get_prop("errors")
                and list(raw.dimlabels)
                == ["source_power", "frequency", "repeat"]
                and raw.get_units() == unit
                and raw.get_units("frequency") == "Hz"
                and raw.get_units("source_power") == "dBm"
                and raw.data.shape == (len(powers), len(freq), 3)
                and np.array_equal(raw.getaxis("frequency"), freq)
                and np.array_equal(raw.getaxis("source_power"), powers)
                and np.array_equal(raw.getaxis("repeat"), [1, 2, 3])
                and np.isfinite(raw.data).all()
            ):
                raise ValueError(
                    "Both stages must be complete on the same grid."
                )
        source = reference.get_prop("source_identification")
        other = detector.get_prop("source_identification")
        if not (
            source
            and other
            and source.get("serial")
            and all(source[k] == other[k] for k in ("model", "serial"))
            and reference.get_prop("meter_identification")
            and detector.get_prop("scope_identification")
        ):
            raise ValueError(
                "Missing or mismatched instrument identification."
            )
        scope = detector.get_prop("acq_params")
        if not (
            scope.get("detector_model") == "HP 423A"
            and scope.get("channel") in (1, 2, 3, 4)
            and scope.get("impedance_ohm") == 1000000
            and scope.get("coupling") == "DC"
            and scope.get("probe_ratio") == 1
            and scope.get("bandwidth_Hz") == 20000000
            and scope.get("acquisition_mode") == "sample"
            and not scope.get("invert", True)
            and 0.002 <= scope["volts_per_div"] <= 5
            and np.isfinite(scope["offset_V"])
            and 1 <= scope["observation_ms"] <= 1000
        ):
            raise ValueError(
                "Missing or incompatible detector scope settings."
            )
        self.polarity = scope["detector_polarity"]
        if self.polarity not in (-1, 1):
            raise ValueError("Unknown detector polarity.")
        if np.isin(reference.data, [-999.9, 9e40]).any():
            raise ValueError("Reference contains an invalid meter reading.")

        # {{{ Keep knots in acquisition order, with one sample SD per axis.
        knots = []
        for raw, name, unit in (
            (reference, "power_mW", "mW"),
            (detector, "voltage_mV", "mV"),
        ):
            mean, sd = repeat_statistics(raw)
            if not np.isfinite(mean).all() or not np.isfinite(sd).all():
                raise ValueError("Invalid repeat statistics.")
            node = raw["repeat", 0].C.name(name).set_units(unit)
            node.data = mean if unit == "mW" else self.polarity * mean
            knots.append(node.set_error(sd))
        self.power, self.voltage = knots
        if np.any(self.power.data <= 0):
            raise ValueError("Reference power must be positive in mW.")
        # }}}

        # {{{ Reject an entire frequency if adjacent power levels fold back
        #     or their measured repeat ranges touch or overlap.
        self.reason = []
        signed = detector.data * self.polarity
        ambiguous = np.any(
            (signed[:-1].max(axis=2) >= signed[1:].min(axis=2))
            | (
                reference.data[:-1].max(axis=2)
                >= reference.data[1:].min(axis=2)
            ),
            axis=0,
        )
        bounds = np.full((len(freq), 2), np.nan)
        for i in range(len(freq)):
            if np.any(np.diff(self.power.data[:, i]) <= 0):
                reason = "Reference power does not increase"
            elif np.any(np.diff(self.voltage.data[:, i]) <= 0):
                reason = "Detector response does not increase with power"
            elif ambiguous[i]:
                reason = "Adjacent repeat ranges overlap or touch"
            else:
                reason = "Valid"
                bounds[i] = self.voltage.data[[0, -1], i]
            self.reason.append(reason)
        self.coverage = (
            nddata(bounds, ["frequency", "bound"])
            .setaxis("frequency", freq.copy())
            .set_units("frequency", "Hz")
            .setaxis("bound", [0, 1])
            .set_units("mV")
            .name("coverage")
        )
        self.coverage.set_prop("format_version", 1)
        self.coverage.set_prop("bound_labels", ["minimum", "maximum"])
        self.coverage.set_prop("curve_status", self.reason)
        self.coverage.set_prop("detector_polarity", self.polarity)
        # }}}

    def power_dBm(self, frequency_Hz, voltage_mV):
        """Convert signed mV to dBm. Return NaN outside measured coverage."""
        if self.regions:
            raise ValueError("Select the calibration for the measured V/div.")
        freq = self.coverage.getaxis("frequency")
        f, v = np.broadcast_arrays(frequency_Hz, voltage_mV)
        v = self.polarity * v
        result = np.full(f.shape, np.nan)
        for i, (hz, mv, hi) in enumerate(
            zip(f.flat, v.flat, np.searchsorted(freq, f).flat)
        ):
            if not freq[0] <= hz <= freq[-1] or not np.isfinite(mv):
                continue
            lo = hi if hz == freq[hi] else hi - 1
            mw = []
            # Allow roundoff from averaging the three endpoint readings.
            tol = 4 * np.finfo(float).eps * abs(mv)
            for j in range(lo, hi + 1):
                lower, upper = self.coverage.data[j]
                if not lower - tol <= mv <= upper + tol:
                    break
                mw.append(
                    np.interp(
                        mv, self.voltage.data[:, j], self.power.data[:, j]
                    )
                )
            else:
                result.flat[i] = 10 * np.log10(
                    np.interp(hz, freq[lo : hi + 1], mw)
                )
        return result[()] if result.ndim == 0 else result

    def hdf5_write(self, h5path, directory, detector_id):
        if self.regions:
            for i, region in enumerate(self.regions, 1):
                for node in region.raw:
                    node.hdf5_write(
                        f"{h5path}/regions/{i:02d}", directory=directory
                    )
            filename, _, group = h5path.partition("/")
            with h5py.File(Path(directory) / filename, "r+") as file:
                file[group or "/"].attrs["detector_id"] = detector_id
            return
        if "Valid" not in self.reason:
            raise ValueError("A valid curve is required.")
        coverage = self.coverage.C.set_prop("detector_id", detector_id)
        for node in (*self.raw, self.power, self.voltage, coverage):
            node.hdf5_write(h5path, directory=directory)

    def save(self, path, detector_id):
        path = Path(path)
        detector_id = detector_id.strip()
        with TemporaryDirectory(dir=path.parent) as directory:
            self.hdf5_write(path.name, directory, detector_id)
            (Path(directory) / path.name).replace(path)
        self.detector_id = detector_id

    @staticmethod
    def from_regions(regions):
        """Pool shared knots only at equal gain. Keep the raw triplets."""
        first = regions[0]
        result = copy(first)
        result.regions = regions
        result.by_scale = {}
        ref, det = first.raw
        settings = det.get_prop("acq_params")
        previous = None
        for region in regions:
            meter, scope = region.raw
            params = scope.get_prop("acq_params")
            scale = params["volts_per_div"]
            if not (
                meter.get_prop("source_identification")
                == ref.get_prop("source_identification")
                and meter.get_prop("meter_identification")
                == ref.get_prop("meter_identification")
                and scope.get_prop("scope_identification")
                == det.get_prop("scope_identification")
                and all(
                    params[k] == settings[k]
                    for k in (
                        "channel",
                        "offset_V",
                        "detector_polarity",
                        "observation_ms",
                    )
                )
                and np.array_equal(
                    meter.getaxis("frequency"), ref.getaxis("frequency")
                )
                and "Valid" in region.reason
            ):
                raise ValueError(
                    "Incompatible regions. Check the scope and reference."
                )
            if previous is not None:
                last = previous.raw[0]
                if not (
                    last.getaxis("source_power")[-1]
                    == meter.getaxis("source_power")[0]
                    and np.array_equal(last.data[-1], meter.data[0])
                ):
                    raise ValueError(
                        "Calibration regions need a shared reference level."
                    )
            if scale not in result.by_scale:
                result.by_scale[scale] = region
            else:
                # {{{ A clipping retry can put consecutive regions on the
                #     same scale. Pool both triplets at the shared level.
                left = result.by_scale[scale]
                if (
                    previous.raw[1].get_prop("acq_params")["volts_per_div"]
                    != scale
                ):
                    raise ValueError(
                        "Disjoint regions on the same scope scale."
                    )
                joined = copy(left)
                shared = np.concatenate(
                    (previous.raw[1].data[-1], scope.data[0]), axis=1
                )
                for key in ("power", "voltage"):
                    start = getattr(left, key)
                    end = getattr(region, key)
                    node = concat(
                        [start["source_power", :-1].C, end.C], "source_power"
                    )
                    node.set_error(
                        np.vstack((start.get_error()[:-1], end.get_error()))
                    )
                    if key == "voltage":
                        j = len(start.data) - 1
                        node.data[j] = region.polarity * shared.mean(axis=1)
                        node.get_error()[j] = shared.std(axis=1, ddof=1)
                    setattr(joined, key, node)
                joined.coverage = left.coverage.C
                joined.coverage.data[:, 1] = region.coverage.data[:, 1]
                signed = region.polarity * shared
                bad = (
                    np.isnan(region.coverage.data[:, 0])
                    | (
                        (region.polarity * previous.raw[1].data[-2]).max(
                            axis=1
                        )
                        >= signed.min(axis=1)
                    )
                    | (
                        signed.max(axis=1)
                        >= (region.polarity * scope.data[1]).min(axis=1)
                    )
                )
                joined.coverage.data[bad] = np.nan
                result.by_scale[scale] = joined
                # }}}
            previous = region
        return result

    @classmethod
    def load(cls, path, *, allow_pair=False):
        """Rebuild curves from the measured triplets before using them."""
        path = Path(path)
        with h5py.File(path, "r") as file:
            versioned = bool(
                {"power_mW", "voltage_mV", "coverage"} & file.keys()
            )
            groups = sorted(file.get("regions", {}))
            label = file.attrs.get("detector_id", "")
            if (
                not groups
                and not {"reference_readings", "detector_readings"}
                <= file.keys()
            ):
                raise ValueError(
                    "Select paired HP 423A data or a detector calibration."
                )
        regions = []
        excluded = ""
        for group in groups or [None]:
            root = f"{path.name}/regions/{group}" if group else path.name
            reference, detector = (
                nddata_hdf5(
                    f"{root}/{stage}_readings", directory=str(path.parent)
                )
                for stage in ("reference", "detector")
            )
            # {{{ Acquisition stops at the first interrupted region. Keep
            #     its raw readings in the file, outside the usable curves.
            status = detector.get_prop("status")
            if not versioned and status in ("canceled", "error"):
                if not regions:
                    raise ValueError(
                        "No completed detector region. Repeat acquisition."
                    )
                if group == groups[-1]:
                    excluded = f"Region {group} excluded ({status})."
                    break
            # }}}
            regions.append(cls(reference, detector))
        curve = cls.from_regions(regions) if len(regions) > 1 else regions[0]
        curve.excluded_region = excluded
        curve.detector_id = label
        if versioned:
            for expected in (curve.coverage, curve.power, curve.voltage):
                node = nddata_hdf5(
                    f"{path.name}/{expected.name()}",
                    directory=str(path.parent),
                )
                if not (
                    list(node.dimlabels) == list(expected.dimlabels)
                    and node.get_units() == expected.get_units()
                    and all(
                        np.array_equal(node.getaxis(k), expected.getaxis(k))
                        and node.get_units(k) == expected.get_units(k)
                        for k in expected.dimlabels
                    )
                    and np.allclose(
                        node.data,
                        expected.data,
                        rtol=1e-14,
                        atol=0,
                        equal_nan=True,
                    )
                    and (
                        node.get_error() is None
                        if expected.get_error() is None
                        else node.get_error() is not None
                        and np.allclose(
                            node.get_error(),
                            expected.get_error(),
                            rtol=1e-14,
                            atol=0,
                        )
                    )
                ):
                    raise ValueError(
                        "Stored calibration disagrees with its raw data."
                    )
                if expected is curve.coverage:
                    if (
                        node.get_prop("format_version") != 1
                        or node.get_prop("detector_polarity") != curve.polarity
                        or list(node.get_prop("curve_status")) != curve.reason
                    ):
                        raise ValueError(
                            "Unsupported or inconsistent calibration metadata."
                        )
                    curve.detector_id = node.get_prop("detector_id") or ""
        if not isinstance(curve.detector_id, str):
            raise ValueError("Invalid detector label.")
        if not allow_pair and "Valid" not in curve.reason:
            raise ValueError(
                "No valid calibration frequencies. Review the paired data."
            )
        with path.open("rb") as file:
            curve.file_sha256 = file_digest(file, "sha256").hexdigest()
        return curve
