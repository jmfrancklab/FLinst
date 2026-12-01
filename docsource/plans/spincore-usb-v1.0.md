# FLInst SpinCore USB support — v1.0

## Introduction

This living implementation plan adds USB support for the **SP7P RadioProcessor,
model TRX-I-50-75-300-AWG**, first on native Apple Silicon macOS and finally on
Windows x64. It preserves FLInst's experiment interface and existing PCI backend.
Work takes place on `spincoreUSBmac`, with small, reviewable changes following
`AGENTS.md`. Update the progress and validation record as implementation proceeds;
distinguish software checks from actual instrument verification. Plan each
batch with its file list and tests, and wait for user approval before editing
or starting the next batch. The user will commit compatibility first;
formatting and docstring updates require a separate approved batch/commit.

## Background and decisions

FLInst currently builds a SWIG extension linked to `mrispinapi64`, whose
`spmri_*` interface controls PCI hardware through WinDriver. Standard SpinAPI's
`pb_*` API supports the USB RadioProcessor, but is a different interface.
SpinCore publishes an older customer-contributed Mac USB port; its Intel binary
and OS X 10.6.6 test history do not establish Apple Silicon compatibility.

The target model has a 50 MHz reference, 75 MS/s ADC and 300 MS/s DAC. The
PulseBlaster core clock must follow the vendor API and firmware, rather than
being inferred from the model's reference-clock number. PCI numeric ADC offsets
and USB hardware offset latching are also different operations.

User decisions:

- Default to USB in `SpinCore_pp/config_params.yaml`; optionally override the
  backend at installation. Do not put installation choices in `active.ini`.
- Build only the selected backend and record the effective installed defaults.
- Do not add public `select_board()` or `close_board()` functions or selection
  calls to experiment scripts. Initialize the configured board lazily.
- Build the native USB library with FLInst. Preserve the existing repository
  structure, SWIG pulse expansion, experiment signatures and data layout.
- Initially verify hardware only on macOS. Windows USB is the final stage.
- Automatic detection, simultaneous multi-board operation, macOS PCI, Windows
  ARM and new arbitrary-waveform APIs are outside v1.0.

## 1. Installation and configuration

- Add installation defaults to `config_params.yaml`: backend `usb`, board index
  `0`. Keep them separate from registered acquisition parameters and exclude
  them from `active.ini` parsing and writing.
- Add optional Meson `spincore_backend=usb|pci`; when omitted use the YAML
  default. Build only that backend, without fallback to another transport.
- Generate effective installed configuration without changing the source YAML.
  Normal and editable builds must agree with their compiled backend.
- Changing backend requires rebuilding. Proposed PCI override:

  ```sh
  pip install -e . --no-build-isolation \
    --config-settings=setup-args="-Dspincore_backend=pci"
  ```

## 2. Shared experiment interface and USB behavior

- Preserve existing configuration, programming, acquisition, tuning and
  calibration calls; select the native implementation at build time.
- Preserve pulse tuples, units, phase-cycle/echo ordering, interleaved complex
  data and host-side scan averaging. Use the installed backend's sampling grid
  consistently for spectral width, sample counts, duration and data axes.
- Importing the package and reading configuration must not open hardware.
  Initialize only the configured board on the first hardware operation and
  validate model, firmware capabilities, phase/timing limits and memory limits.
- Keep `stopBoard()` as stop. Clean up internally on failure/disconnection and
  interpreter shutdown. Retain the connection/calibration between scans.
- Implement rectangular RF pulses, TTL, phase reset, acquisition, loops, tuning
  and ADC calibration through standard SpinAPI; share this translation between
  macOS and Windows.
- PCI retains numeric ADC correction. USB `adc_offset()` latches hardware
  correction and returns readback for inspection; USB `configureTX` accepts
  `adcOffset=None` to retain it. Reject numeric PCI corrections on USB. Document
  calibration input conditions and do not recalibrate silently during scans.
- Raise Python exceptions for failures; never exit Python, prompt on stdin or
  report partial acquisitions as successful data.

## 3. Native macOS implementation

- Adapt the published Mac USB implementation within the existing SpinAPI
  structure, retain notices and identify all altered vendor sources.
- Build natively for arm64 against Apple's USB frameworks; exclude PTS/FTDI.
- Fix compilation, selected-board initialization, transfer handling and resource
  cleanup. Use finite transfer timeouts and interruptible status polling without
  replacing Python's signal handlers.
- Remove unconditional Windows build settings from the macOS path while
  preserving the PCI build. Keep native dependencies private to the package.

## 4. Verification and macOS acceptance

Run focused tests first in `/Users/atahan/.venv`, then relevant repository
checks. Do not reinstall the local project without explicit authorization.

Software checks:

- USB defaults and PCI overrides agree with compiled/installed configuration;
  installation settings never enter `active.ini`; imports do not open hardware.
- Native arm64 build/package checks without Windows DLL or FTDI dependencies.
- Simulated native tests of timing, units, loops, phase/echo ordering, sampling,
  lengths, memory limits, calibration retention and PCI routing regressions.
- Transfer failure, short read, interruption, cleanup and reconnect behavior.

Hardware acceptance on the actual macOS-connected SP7P:

1. Record OS, architecture, identification and firmware.
2. Verify initialization, calibration, tuning and RF/TTL timing.
3. Run acquisition, phase cycling and echo workflows through existing functions.
4. Verify averaging, point counts and axes; verify pulse-amplitude calibration.
5. Exercise stop, interruption, repeated runs and unplug/reconnect recovery.

Compilation alone is not hardware compatibility. Report build, simulated-test
and hardware results separately.

## 5. Final stage: Windows USB

- Reuse the shared USB experiment implementation on Windows x64/64-bit Python.
- Build a private USB library from the existing Windows source using its USB
  transport and PCI stub; USB numbering must remain independent of PCI devices.
- Exclude PTS/FTDI linkage and retain the separate `mrispinapi64` PCI build.
- Arrange package-local native dependency loading. Require the vendor's signed
  Cypress `CYUSB` RadioProcessor driver separately; do not install kernel drivers
  automatically through FLInst.
- Test Windows build/import/native simulations, USB independence from PCI, and
  correct targeting with both device types present.
- Repeat the macOS hardware acceptance suite; compare timing, counts, ordering,
  calibration and layout, not bit-identical noisy acquisitions.
- Run PCI hardware regression when available. Label Windows hardware validation
  pending until a Windows instrument setup is available.

## Progress and validation record

- [x] v1.0 plan recorded with introduction, background and agreed scope.
- [x] Installation defaults and build selection.
- [x] Shared USB experiment implementation.
- [x] Native macOS build and software tests.
- [ ] macOS SP7P hardware acceptance.
- [ ] Windows USB source/build integration (rolled back; deferred final stage).
- [ ] Windows compilation and software test execution.
- [ ] Windows USB/PCI hardware acceptance.

### Implementation refinements

- Adapted the published Mac IOKit transport to the newer SpinAPI core already
  in the repository, rather than adding a second complete copy of SpinAPI.
  The USB experiment adapter and capability tables can be reused on Windows
  in the final stage; only macOS USB is currently enabled.
- Native USB sources compile directly into the private Python extension. This
  avoids a separate private DLL/dylib and corresponding loader configuration.
- Vendor source needed empty variadic-argument fixes, bounded POSIX formatting,
  and macOS transport handling. A guard-byte test exposed and
  verifies the fix for over-copying acquisitions shorter than one USB packet.
- Renamed the internal C `pause` symbol to avoid the POSIX name collision;
  the existing Python name remains `pause`. USB tuning returns immediately and
  is stopped with `stopBoard()` rather than prompting on stdin.
- USB enumeration is limited to VID 0403/PID C1A9 RadioProcessors. USB supports
  the configured index; the preserved legacy PCI adapter remains board 0 only
  and rejects a nonzero index at build time.
- Restored unrelated instrument imports in `save_data.py` and
  `field_control.py`. Keep the declared existing pyspecdata/python-vxi11
  runtime requirements; the shared local environment still lacks vxi11.
- Restored experiment docstrings/formatting and the existing ADC parameter
  description. The USB calibration convention remains documented here and
  in README; docstring updates are deferred to the separate style batch.
- Use a platform-library install directory: a wheel containing the native
  extension must never be tagged `py3-none-any`.

### Software verification before scope reduction

These results describe the earlier patch. The rollback validation below
records checks of the reduced macOS-only patch. In particular, full-package
import must be rechecked with its declared vxi11 dependency installed, since
the unrelated import changes have been restored.

- `python -m pytest tests/test_spincore_usb.py -q`: **15 passed** on macOS,
  including compiled C/SWIG simulations, configuration, phase cycles/echo loops,
  calibration retention, failure/reconnect, interruption, short RAM reads,
  existing `ppg.generic` scans/axes and PCI sampling/configuration regressions.
- `python -m mesonbuild.mesonmain setup /private/tmp/flinst-usb-v1-build .`
  and `compile -C /private/tmp/flinst-usb-v1-build`: native arm64 build passed.
- Wheel built with `python -m build --wheel --no-isolation
  --skip-dependency-check`; system SWIG supplies the compiler, while its Python
  distribution is absent from the shared environment. No project reinstall or
  new environment was performed. Normal isolated builds declare SWIG normally.
- Correct native wheel tag: `cp313-cp313-macosx_27_0_arm64` in this environment.
  Extracted-wheel package import and sampling helper passed without hardware.
- `otool -L`: IOKit, CoreFoundation and libSystem only; no FTDI or Windows DLL.
- Changed Python files pass repository Flake8 settings; `git diff --check`
  passes. Explicit PCI selection on macOS fails clearly at configuration time.
- The proposed macOS/Windows CI workflow was not run and has now been
  removed. Windows compilation and runtime behavior remain unverified.

### Deferred Windows implementation notes

The initial Windows changes were rolled back at the user's request before any
Windows compilation or hardware testing. These are reconstruction notes, not
verified support. Obtain approval for a dedicated Windows batch first.

- In `SpinCore_pp/meson.build`, reuse the USB adapter and standard SpinAPI core
  with `driver-stub.c` to avoid PCI enumeration. Add `driver-usb-windows.c` and
  `io.c`, `ddk_headers`, `setupapi`, and the `__WINDOWS__`, `WIN32`, and
  `DLL_EXPORTS` definitions. Keep `FLINST_USB_ONLY` to exclude PTS/FTDI. Compile
  into the extension directly, avoiding an extra DLL loader path.
- In `driver-usb-windows.c`, enumerate SetupAPI device paths without opening
  every device; filter RadioProcessors by VID 0403/PID C1A9, sort paths, and open
  only the configured index. Fix the count and release enumeration resources
  and the selected handle on every failure/close path.
- Connect transport errors to the shared `flinst_usb_failed` flag. Initialize
  FormatMessage buffers and release them with LocalFree. If DeviceIoControl
  fails without queuing an operation, leave the descriptor invalid.
- In `io.c`, check allocations and event creation. Check GetOverlappedResult,
  transferred byte count, NtStatus, and UsbdStatus. Cancel timed-out operations
  with CancelIoEx and drain completion before freeing buffers/events.
- Restore a Windows native-test compiler branch using `cl /LD`, Python's
  include/library directories, and `/OUT:` for the extension. Keep POSIX-only
  interruption and RAM harness checks appropriately skipped on Windows.
- Add separately reviewed Windows build/import/simulation CI with MSVC setup,
  Python 3.12, Meson, Ninja, SWIG, NumPy, PyYAML, and pytest. Import the installed
  package outside the checkout. The removed draft also had a macOS job.
- Require the vendor's signed Cypress CYUSB driver as a separate prerequisite.
  Verify with both PCI and USB present, then execute Windows hardware and PCI
  regression acceptance. The previous draft was never validated on Windows.

### Scope-reduction batch

- Restored both Windows transport files, removed Windows USB build integration
  and the new CI workflow; existing Windows PCI remains available.
- Restored `save_data.py`, `field_control.py`, the three experiment modules, and
  the existing ADC parameter description. No formatting commit was created.
- Added explicit batch planning/approval and separate-commit rules to AGENTS.md.
- Validation after rollback: **15 focused tests passed**; native arm64 Meson
  configuration/build succeeded; changed Python files passed Flake8 and
  `git diff --check` passed. Seven restored files match HEAD exactly.
- Remaining patch: **25 files** (18 modified, 7 new), down from 33. No
  project reinstall, hardware operation, or commit was performed.

### Approved docstring batch

- Updated ADC offset documentation in `ppg/generic.py`, `ppg/echo.py`,
  `ppg/IR.py`, and `config_params.yaml` for PCI numeric correction versus
  USB hardware calibration retention. No executable behavior changed.
- Recorded the edited-lines-only formatting rule in AGENTS.md; correct
  functionality takes priority while minimizing the diff. Untouched lines
  retain their existing formatting.
- Validation: Python AST comparison excluding docstrings and YAML comparison
  excluding the ADC description confirm unchanged behavior/settings.
  `git diff --check` passes. Flake8 reports the same 13 pre-existing E501
  findings on untouched lines as HEAD; no new lint findings were introduced.

### Remaining acceptance work

No physical instrument has been accessed for this implementation. All macOS
SP7P acceptance items and Windows USB/PCI hardware checks remain pending.
Do not infer RF timing, actual ADC correction, firmware compatibility, or signal
quality from the simulated tests. Hardware verification requires the instrument
and an appropriate measurement setup; existing amplitude calibration must be
checked on that setup.

## References

- [SpinAPI downloads and drivers](https://www.spincore.com/support/spinapi/)
- [RadioProcessor specifications](https://www.spincore.com/products/RadioProcessor/)
- [RadioProcessor manual](https://www.spincore.com/CD/RadioProcessor/RadioProcessor_manual.pdf)
- [Mac port notes](https://www.spincore.com/CD/Setup/OSX/spinapiosx_Readme.pdf)
- [Mac source archive](https://www.spincore.com/CD/Setup/OSX/spinapi_osx_lib0111.tar.gz)
