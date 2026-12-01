"""Test installation defaults and the compiled USB adapter without hardware."""

import importlib.util
import signal
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import types

import numpy as np
import pytest
import yaml


@pytest.fixture(scope="module")
def usb(tmp_path_factory):
    source = Path(__file__).resolve().parents[1]
    build = tmp_path_factory.mktemp("spincore-native")
    if not shutil.which("swig") or not shutil.which("cc"):
        pytest.skip("Native adapter tests require SWIG and a C compiler")
    (build / "spincore_config.h").write_text("#define FLINST_BOARD_INDEX 0\n")
    (build / "test.i").write_text(
        (source / "SpinCore_pp/SpinCore_pp.i").read_text()
        + "\n%inline %{\n"
        + "extern void fake_reset(void);\n"
        + "extern int fake_calls(int index);\n"
        + "extern double fake_instruction(int index, int field);\n"
        + "extern void fake_status(int value);\n"
        + "extern void fake_fail(void);\n%}\n"
    )
    subprocess.run(
        ["swig", "-python", "-DFLINST_USB",
         "-I" + str(source / "SpinCore_pp"), "-o", str(build / "wrap.c"),
         "-outdir", str(build), str(build / "test.i")], check=True,
    )
    includes = [sysconfig.get_path("include"), np.get_include(),
                str(source / "SpinAPI/src"), str(build)]
    sources = [str(build / "wrap.c"),
               str(source / "SpinCore_pp/SpinCore_pp_usb.c"),
               str(source / "tests/native/spincore_usb_fake.c")]
    output = build / ("_SpinCore_pp" + sysconfig.get_config_var("EXT_SUFFIX"))
    command = ["cc", "-shared", "-fPIC"]
    if sys.platform == "darwin":
        command += ["-undefined", "dynamic_lookup"]
    command += ["-I" + path for path in includes] + sources
    command += ["-o", str(output)]
    subprocess.run(command, cwd=build, check=True)
    package = types.ModuleType("flinst_native_test")
    package.__path__ = [str(build), str(source / "SpinCore_pp")]
    package.__spec__ = importlib.util.spec_from_file_location(
        package.__name__, source / "SpinCore_pp/__init__.py",
        submodule_search_locations=package.__path__,
    )
    sys.modules[package.__name__] = package
    module = importlib.import_module("flinst_native_test.SpinCore_pp")
    for name in ("configureTX", "configureRX", "init_ppg", "stop_ppg",
                 "runBoard", "getData", "stopBoard", "load"):
        setattr(package, name, getattr(module, name))
    package.prog_plen = importlib.import_module(
        "flinst_native_test.pulse_length_conv"
    ).prog_plen
    yield module
    module._shutdown()


@pytest.fixture(autouse=True)
def reset_usb(usb):
    usb._shutdown()
    usb.fake_reset()
    yield
    usb._shutdown()


def test_import_does_not_open_hardware(usb):
    assert usb.fake_calls(0) == usb.fake_calls(1) == 0
    assert usb._backend == "usb"
    assert not hasattr(usb, "select_board")


def test_calibration_retained_and_numeric_offset_rejected(usb):
    assert usb.adc_offset() == 42
    for _ in range(2):
        usb.configureTX(None, 14.9, np.array([0., 90., 180., 270.]), 0.2, 8)
    assert usb.fake_calls(1) == 1
    assert usb.fake_calls(2) == 1
    assert usb.fake_calls(7) == 1
    with pytest.raises(ValueError, match="adcOffset must be None"):
        usb.configureTX(42, 14.9, np.array([0.]), 0.2, 8)


def test_phase_cycles_loops_units_and_interleaved_data(usb):
    usb.configureTX(None, 14.9, np.array([0., 90., 180., 270.]), 0.2, 8)
    assert usb.configureRX(75, 8, 1, 2, 2) == pytest.approx(8 / 75)
    usb.init_ppg()
    usb.load([
        ("marker", "echo", 2),
        ("pulse_TTL", 3, "ph1", np.array([0, 2])),
        ("acquire", 8 / 75),
        ("jumpto", "echo"),
    ])
    usb.stop_ppg()
    # Each expanded phase step contains a loop and an acquisition.
    assert usb.fake_instruction(1, 0) == 0
    assert usb.fake_instruction(5, 0) == 2
    assert usb.fake_instruction(1, 4) == 1
    assert usb.fake_instruction(1, 7) == 3000
    assert usb.fake_instruction(2, 3) == 1
    assert usb.fake_instruction(2, 7) == pytest.approx(8 / 75 * 1e6)
    assert usb.fake_instruction(3, 6) == 0
    assert usb.fake_instruction(7, 6) == 4
    usb.runBoard()
    values = usb.getData(64, 8, 2, 2)
    np.testing.assert_array_equal(values[::2], np.arange(32))
    np.testing.assert_array_equal(values[1::2], -np.arange(32))
    with pytest.raises(ValueError, match="data length"):
        usb.getData(62, 8, 2, 2)


def test_sampling_grid_and_memory_limits(usb):
    helper = importlib.import_module("flinst_native_test.simple_fns")
    points, width, duration = helper.get_integer_sampling_intervals(80, 1)
    assert width == pytest.approx(75000 / (8 * 117))
    usb.configureTX(None, 14.9, np.array([0.]), 1., points)
    assert usb.configureRX(width, points, 1, 1, 1) == pytest.approx(duration)
    with pytest.raises(ValueError, match="sampling_intervals"):
        usb.configureRX(80, points, 1, 1, 1)
    with pytest.raises(ValueError, match="exceeds capacity"):
        usb.configureRX(width, points, 1, 65535, 2)
    with pytest.raises(ValueError):
        helper.get_integer_sampling_intervals(float("nan"), 1)


def test_transfer_failure_closes_and_can_reopen(usb):
    usb.adc_offset()
    usb.fake_fail()
    with pytest.raises(RuntimeError, match="transfer failed"):
        usb.adc_offset()
    assert usb.fake_calls(3) == 1
    assert usb.adc_offset() == 42
    assert usb.fake_calls(1) == 2


def test_tuning_returns_and_can_be_stopped(usb):
    usb.tune(14.9)
    assert usb.fake_calls(6) == 1
    assert usb.fake_instruction(0, 1) == 1
    assert usb.fake_instruction(0, 7) == 4000
    assert usb.fake_instruction(1, 7) == 5e6
    usb.stopBoard()
    assert usb.fake_calls(4) == 1


def test_configuration_excludes_installation_settings(usb, tmp_path):
    config_module = importlib.import_module(
        "flinst_native_test.config_parser_fn"
    )
    config = config_module.configuration(str(tmp_path / "active.ini"))
    assert config["adc_offset"] is None
    assert "_installation" not in config.registered_params
    config.write()
    assert "_installation" not in (tmp_path / "active.ini").read_text()
    with pytest.raises(KeyError):
        config["backend"]


@pytest.mark.parametrize("backend", ["default", "pci", "usb"])
def test_build_config_override_preserves_source(usb, tmp_path, backend):
    source = Path(__file__).resolve().parents[1] / "SpinCore_pp"
    original = (source / "config_params.yaml").read_bytes()
    output = tmp_path / "config_params.yaml"
    subprocess.run([
        sys.executable, str(source / "build_config.py"),
        str(source / "config_params.yaml"), str(output), backend,
    ], check=True)
    assert yaml.safe_load(output.read_text())["_installation"] == {
        "backend": "usb" if backend == "default" else backend,
        "board_index": 0,
    }
    assert (source / "config_params.yaml").read_bytes() == original


def test_running_board_cannot_be_reconfigured(usb):
    usb.adc_offset()
    usb.fake_status(4)
    with pytest.raises(RuntimeError, match="Stop the USB board"):
        usb.configureTX(None, 14.9, np.array([0.]), 1., 8)
    usb.stopBoard()
    usb.configureTX(None, 14.9, np.array([0.]), 1., 8)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX interval timer")
def test_acquisition_interrupt_releases_board(usb):
    usb.configureTX(None, 14.9, np.array([0.]), 1., 8)
    usb.init_ppg()
    usb.load([("delay", 10)])
    usb.stop_ppg()
    usb.fake_status(4)

    def interrupt(signum, frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGALRM, interrupt)
    signal.setitimer(signal.ITIMER_REAL, 0.02)
    try:
        with pytest.raises(KeyboardInterrupt):
            usb.runBoard()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert usb.fake_calls(3) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX C harness")
def test_short_native_ram_reads_preserve_guard_bytes(usb, tmp_path):
    source = Path(__file__).resolve().parents[1]
    subprocess.run([
        "cc", "-I" + str(source / "SpinAPI/src"),
        str(source / "tests/native/spincore_usb_ram.c"),
        str(source / "SpinAPI/src/usb.c"), "-o", str(tmp_path / "ram_test"),
    ], check=True)
    subprocess.run([str(tmp_path / "ram_test")], check=True)


def test_existing_generic_experiment_shape_and_averaging(usb, tmp_path):
    import pyspecdata.datadir

    # Keep the dependency's atexit configuration write inside test artifacts.
    pyspecdata.datadir.pyspec_config.config_location = str(
        tmp_path / "pyspecdata.ini"
    )
    generic = importlib.import_module("flinst_native_test.ppg.generic").generic
    data = generic(
        ppg_list=[("pulse", 3, "ph1", np.array([0, 2])),
                  ("acquire", 8 / 75)],
        nScans=2, indirect_idx=0, indirect_len=1, adcOffset=None,
        carrierFreq_MHz=14.9, nPoints=8, time_per_segment_ms=8 / 75,
        SW_kHz=75, amplitude=0.2,
    )
    assert data.dimlabels == ["indirect", "nScans", "t"]
    assert data.data.shape == (1, 2, 16)
    np.testing.assert_allclose(data.getaxis("t"), np.arange(16) / 75000)
    np.testing.assert_array_equal(data.data[0, 0], data.data[0, 1])
    assert usb.fake_calls(1) == 1
    assert usb.fake_calls(6) == 2


def test_pci_sampling_and_required_numeric_calibration_preserved(
    usb, monkeypatch, tmp_path
):
    helper = importlib.import_module("flinst_native_test.simple_fns")
    monkeypatch.setattr(usb, "_backend", "pci")
    points, width, duration = helper.get_integer_sampling_intervals(80, 1)
    assert width == pytest.approx(75000 / round(75000 / 80))
    assert duration == points / width
    config_module = importlib.import_module(
        "flinst_native_test.config_parser_fn"
    )
    monkeypatch.setitem(
        config_module.configuration.installation_defaults, "backend", "pci"
    )
    config = config_module.configuration(str(tmp_path / "active.ini"))
    with pytest.raises(KeyError):
        config["adc_offset"]
    config["adc_offset"] = 42
    assert config["adc_offset"] == 42
