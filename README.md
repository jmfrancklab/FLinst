# Franck Lab Instrumentation (FLinst)

This repository provides a package (Instruments) that represents USB and GPIB-connected instruments as file-like objects and allows the collection of data in [pyspecdata](http://jmfrancklab.github.io/pyspecdata) nddata format.  Additionally, some code for jupyter-format notebooks using these classes is included.

The documentation is not extensive, but feel free to contact us jmfranck [at] syr.edu.  A manuscript describing the implementation of this package in the context of Overhauser DNP (enhanced Nuclear Magnetic Resonance) is forthcoming.

Currently supported instruments include:

* Instek oscilloscope
* Instek frequency generator
* HP Microwave Frequency source
* Gigatronics power meter
* SpinCore pulse programming board

## Note on installation

The SpinCore backend defaults to USB in the `_installation` section of
`SpinCore_pp/config_params.yaml`. These settings are build defaults, not
acquisition parameters, and are not written to `active.ini`. The installed
configuration records the backend actually compiled. Changing it requires a
rebuild; there is no public board-selection function or automatic PCI fallback.

The USB build currently targets the SP7P TRX-I-50-75-300-AWG on macOS and
requires Xcode Command Line Tools. Windows USB implementation is deferred.
The native USB code is compiled into the Python extension, without a separate
FTDI/PTS dependency. All physical instrument checks
remain pending; native arm64 builds and simulated acquisitions are verified.

For a Windows PCI installation, retain the existing MRI SpinAPI library/toolchain
and select the backend explicitly:

```sh
pip install -e . --no-build-isolation \
  --config-settings=setup-args="-Dspincore_backend=pci"
```

USB board index defaults to `0` within the RadioProcessor USB enumeration.
The legacy PCI adapter retains its existing board `0` behavior. Imports do not
open hardware; the first hardware command initializes the configured board.

USB ADC calibration differs from PCI: prepare a zero-signal input as specified
by the board manual, call `SpinCore_pp.adc_offset()` to latch the correction,
then pass `adcOffset=None` to existing experiment calls. Its returned readback
is diagnostic, not a numeric correction to save in `active.ini`. An absent
`adc_offset` acquisition setting defaults to `None` on USB; an existing numeric
PCI setting must be removed when migrating to USB. USB `tune()` starts the
existing pulsed tuning pattern and returns; call `stopBoard()` to stop it.

Use `get_integer_sampling_intervals()` before acquisition. The USB backend uses
the vendor's default FIR-enabled sampling grid and checks the actual board's
limits. Pulse-amplitude calibration must be verified on the USB setup.

See the [v1.0 implementation plan and validation record](docsource/plans/spincore-usb-v1.0.md).

## note on SpinCore package:

This package contains a very convenient extension that wraps the SpinCore API for collecting NMR data.  Data is collected and saved using [pyspecdata](https://jmfrancklab.github.io/pyspecdata) for convenience and extensibility, and a very simple and flexible pulse programming language (based on [doi:10.1016/j.jmr.2013.07.015](http://doi.org/10.1016/j.jmr.2013.07.015) with some upgrades)

The documentation is not extensive, and unrelated files freely available from SpinCore are currently included, but feel free to contact us jmfranck [at] syr.edu

This code was primarily developed by A Beaton in the Franck lab at Syracuse University.

A manuscript describing implementation of this library in the context of Overhauser DNP is forthcoming.
