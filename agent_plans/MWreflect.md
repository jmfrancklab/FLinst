# MWreflect

MWreflect sweeps a Mini-Circuits **SSG-5N9G-RC over USB HID** and displays
Gigatronics **8541C/80401A** power in dBm over Prologix Ethernet–GPIB or
HP **423A** detector voltage in mV using a **GDS-3504** over Ethernet. The GUI follows MWtune and runs without the
instrument-control server or SpinCore's compiled extension. It does not
measure phase or calibrated S11, normalize traces, or fit Q.

## Measurement setup

MWreflect checks both receivers independently with RF off. It selects the
first available receiver, preferring Gigatronics if both are ready together.
A later response enables that receiver without changing your selection.
Acquisition stays disabled until at least one receiver responds. Reopen
MWreflect after connecting a receiver.

Open **Settings** to select a measurement device and an RF path:

| RF path | Rated band | Allowed sweep |
| --- | --- | --- |
| PE83CR006 | 4–8 GHz | 5–8 GHz |
| PE8403 | 7–12.4 GHz | 7–9 GHz |
| Direct Source Measurement -- Without circulator | Source: 5–9 GHz | 5–9 GHz |

Changing the RF path preserves the entered frequencies. An incompatible
range disables acquisition and shows the allowed limits. The worker also
checks these limits before connecting or enabling RF.

Direct Gigatronics measurements display **Source power / dBm**. Direct
measurements on either device omit the resonance marker. Only traces matching the selected measurement device and RF path
are plotted; **Save Data** still saves all retained traces, including their
RF paths and rated/allowed bands.

For **GDS-3504 + HP 423A**, enter the scope endpoint as described in the
Ethernet bench check below. Connect the HP 423A output to the selected
channel with a BNC cable. Choose the detector polarity from the physical
unit (standard negative or positive Option 003). Select the initial vertical
scale, offset, and observation time. **Re-Capture** and **Repeat** verify the
scope configuration before enabling RF, wait for settling at each frequency,
then average the centered observation window of a fresh waveform.

In **Raw voltage**, a clipped waveform is discarded. MWreflect increases
**Voltage scale** one step at a time (2, 5, 10, 20, 50 mV/div and so on)
and retries the same frequency without changing source power or frequency.
The wider scale stays in effect for the rest of that sweep. Each new sweep,
including **Repeat**, starts at the selected scale. To avoid repeated
retries, select the wider scale shown in the status line.

Clipping at 5 V/div, invalid records, and communication errors end the sweep
and retain completed points. Reduce source power or adjust **Vertical offset**
if clipping persists. **Calibrated power** uses the saved scale and stops
on the first clip. Reduce source power within calibration coverage or
repeat calibration at a larger V/div.
A settings mismatch reports the requested and measured timebase, voltage
scale, or offset. Check the indicated setting and let MWreflect configure
the scope on retry. Extra acquisition memory outside the requested time
window is normal.

The plot uses polarity-corrected mV. HDF5 stores the signed mean voltage
in mV and the selected polarity with each trace. For raw scope sweeps,
`scope_volts_per_div/sweep_NNN` records the scale used at each accepted
frequency. The acquisition settings retain the starting scale.
Source power is limited to
**+17 dBm** for the detector and **+20 dBm** for Gigatronics.

### HP 423A calibration measurements

In **Settings**, open **Calibrate Detector…** and choose
**Gigatronics reference** under **Calibration stage**. With RF off,
connect the source directly to the prepared 80401A at the cable endpoint
where the detector will be substituted. This stage uses the Prologix and
Gigatronics settings from `active.ini`. The scope can stay disconnected.

Enter start power, stop power, and power step in 0.1 dB increments.
Choose a step that reaches the stop power exactly. Both calibration stages
share the +17 dBm ceiling. **Acquire Reference** sweeps 5–9 GHz at each
power, from lowest to highest. At each frequency the worker applies sensor
frequency correction, waits the selected settling time, and triggers three
fresh readings. Use the power and frequency indices to inspect each triplet.

**Save Reference…** writes three HDF5 nodes:

| Node | Contents |
| --- | --- |
| `reference_readings` | Individual dBm readings by requested source power (dBm), frequency (Hz), and repeat (1–3) |
| `reference_mean` | Arithmetic mean of the three powers in mW, converted back to dBm |
| `reference_scatter` | Sample standard deviation of the three powers in mW |

**Stop** preserves readings acquired so far. Missing repeats and statistics
for incomplete triplets are stored as NaN. **Load Reference…** restores the
measured grid for inspection without connecting to instruments. Only a
complete saved reference enables **Acquire Detector**.

Select **Scope — HP 423A detector**. With RF off, replace the Gigatronics
sensor with the detector at the same RF cable endpoint and connect the
detector output to the scope. Click **Acquire Detector** to replay the saved
grid. The source model and serial must match. Each cell records three fresh
waveform means.

**Auto-scale by power region** is on by default. Starting scales come from
the 7 GHz HP 423A survey at zero offset with 20% headroom. The limits are
estimates for other frequencies and setups. Each interval uses the first
scale that covers its higher requested source power.

| Upper source power (dBm) | −16 | −12 | −9 | −5 | +1 | +6 | +12 | +17 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Starting scale (mV/div) | 2 | 5 | 10 | 20 | 50 | 100 | 200 | 500 |

For example, a −30 to −10 dBm grid in 5 dB steps gives three regions,
−30 to −20, −20 to −15, and −15 to −10 dBm. The scope measures each
shared endpoint independently at both scales using the same Gigatronics
reference. If a waveform clips, MWreflect widens the scale and repeats
only the current region. Completed regions remain available after **Stop**
or an error. Clipping at 5 V/div stops acquisition. Clear the checkbox to
use one region starting at the selected **Voltage scale**.

Use the region selector to inspect readings. **Save All Pairs…** creates a
new folder with one HDF5 file per acquired region, including partial data.
For one region, use **Save Paired Data…**. Each file contains the matching
reference levels and detector readings, mean, and sample SD in mV.

Use **Close**, **Esc**, or the window close control to return to MWreflect.
During acquisition, closing requests Stop and waits for instrument cleanup.
Reopening the dialog restores the measurements held in memory.

### Review and save the detector calibration

Open **Calibrate Detector… → Review Curves…** after acquiring both stages.
To review a previous run, choose **Open Data…** and select its paired HDF5
file or a saved calibration. Select a frequency index to see the measured
reference power in mW versus polarity-corrected detector voltage in mV.
Horizontal and vertical error bars show one sample SD across the three
repeats. The plot title gives the frequency in GHz.

Each usable curve must increase in both power and polarity-corrected
voltage as requested source power increases. If either mean reverses or
ties, or the measured repeat ranges of adjacent power levels overlap or
touch on either axis, the entire frequency is flagged. Its points remain
visible. The status line reports the reason and the usable frequency count.

Enter the physical HP 423A serial number or a stable bench label and click
**Save Calibration…**. The version 1 HDF5 file contains both raw stages with
their instrument and scope settings, the measured voltage and mW knots with
sample SDs, and the valid voltage interval and status at every frequency.
At least one frequency must be usable to save a calibration.

For multiple regions, select a region to review, enter the detector ID,
and click **Save Valid Regions…**. The button shows how many regions
qualify. Each qualifying region gets a separate version 1 file in a new
folder. Filenames identify the actual scale and requested power range.
Load the file covering the expected detector voltage for a live sweep.
The sweep stays on that file's scale. No curves are joined across scales.

Conversion accepts signed detector mV. At a measured frequency it
interpolates mW between neighboring voltage knots. Between frequencies it
first evaluates both bracketing curves at the same voltage, then
interpolates their mW values in frequency and converts the result to dBm.
A query outside either voltage interval, across a rejected curve, or
outside the frequency grid returns NaN.

### Display calibrated power during a scope sweep

In **Settings**, select **GDS-3504 + HP 423A** and set **Display** to
**Calibrated power**. Choose **Load Calibration…** and open the versioned
HDF5 file saved from **Review Curves…**. Check the physical detector ID
against the displayed ID and select **Connected detector**. The panel shows
the calibration's frequency coverage and the overall range of corrected mV.
Individual frequency curves can have narrower voltage limits.

**Re-Capture** and **Repeat** use the saved channel, scale, offset, timing,
and polarity. MWreflect checks the connected scope identity and verifies
the scope settings before enabling RF. A voltage outside calibration
coverage leaves a gap in the dBm plot. The sweep continues and reports the
number of affected points. A reflection minimum requires a complete sweep
with valid power at every point. Direct measurements omit the marker.

**Raw voltage** displays polarity-corrected mV for retained scope traces.
**Calibrated power** displays dBm only for traces acquired with the selected
calibration and RF path.

## Installation without SpinCore

Use Python 3.11 or later in an activated virtual environment. From this
repository, run:

```bash
python -m pip install . --config-settings=setup-args=-Denable_spincore_pp=false
FLInst MWreflect
```

`-Denable_spincore_pp=false` is the existing Meson switch that skips SpinCore
compilation. This path also skips C/C++ compiler detection for FLInst.
The default remains `true` for existing SpinCore installations. Dependency
packages may still need build tools if pip cannot find compatible wheels;
follow the [pyspecdata installation instructions][psp] in that case.

FLInst's dependencies include PySide6, Matplotlib, pyspecdata, and
HIDAPI. They also include `python-vxi11` and, on Python 3.13+, `standard-xdrlib`
because the existing `Instruments` package exports other instrument classes.
MWreflect acquisition does not use VXI-11. Install **hidapi**, whose import
name is `hid`; do not substitute the differently packaged `hid` project.

For an editable development installation, install the build dependencies
into that same environment first:

```bash
python -m pip install meson-python meson ninja numpy setuptools swig
python -m pip install -e . --no-build-isolation --config-settings=setup-args=-Denable_spincore_pp=false
```

Without launcher integration, the checkout can also open the GUI directly:

```bash
python Instruments/microwave_reflection_gui.py
```

Acquisition still requires the installed package and its dependencies. As in
MWtune, `main()` opens the USB source in a `with` block and passes it to the
window. Startup identifies the source and
confirms RF off; frequency and power are only set for an explicit sweep.
A connected source is required to launch. Startup checks receiver identities
and closes the connections. A sweep reopens the selected receiver.

## Connections and USB access

Edit `[network_params]` in `active.ini` in the directory from which you
launch the application. Replace the example addresses below with the current
addresses on your bench. Only the receiver you plan to use needs an entry.

```ini
[network_params]
prologix_ip = 192.168.0.168
prologix_port = 1234
gigatronics_address = 7
gds_ip = 192.168.0.195
gds_port = 3002
```

The source is always selected automatically. Connect exactly one matching
USB source; zero or multiple sources cause an error. No source serial
setting is needed; any old `source_serial` entry is ignored.
The GPIB address must be 0–30.
The GUI displays these values but cannot edit them. Settings are read at
startup; restart after editing, with no reinstall needed.
A missing or invalid connection setting disables its receiver.
Reading this file does not import SpinCore or connect to instruments.

After setting the bench addresses in `examples/active.ini`, launch from the
repository's examples directory:

```bash
cd examples
FLInst MWreflect
```

Use the meter's native 8541C GPIB mode, not an HP emulation mode.

On Windows and macOS, use the HIDAPI package and the source's USB connection.
Do not replace the source's HID driver with a different USB transport.
On Linux, an administrator may need to grant device access. Following
[HIDAPI's udev guidance][udev], an example
`/etc/udev/rules.d/70-mwreflect.rules` for this source is:

```text
SUBSYSTEMS=="usb", ATTRS{idVendor}=="20ce", ATTRS{idProduct}=="0012", TAG+="uaccess"
KERNEL=="hidraw*", ATTRS{idVendor}=="20ce", ATTRS{idProduct}=="0012", TAG+="uaccess"
```

Reload the rules and reconnect the USB cable. These rules grant access to
the active local desktop user; remote sessions may need the administrator's
group-based permissions. The rules have not yet been tested on a Linux bench.

## GDS-3504 Ethernet bench check

Enable the scope's Socket Server and enter its IP and Current Port as
`gds_ip` and `gds_port` in `[network_params]` of `active.ini`.
From that directory, use the standalone driver to check identification:

```python
from configparser import ConfigParser
from Instruments.gds3504_eth import GDS3504

config = ConfigParser()
config.read("active.ini")
net = config["network_params"]
with GDS3504(net["gds_ip"], net.getint("gds_port")) as scope:
    print(scope.identification)
```

For a voltage check, connect a known DC level to CH1. In the same
`with` block, call `scope.configure()` for 1 MΩ, DC coupling, 10 mV/div
and 1 ms/div, then `trace = scope.waveform()`. Compare
`trace.data.mean()` in volts with the applied level. Check zero and both
polarities within the display range, then repeat with a nonzero
`scope.offset_V`. Check `trace.get_prop("clipped")` before using the mean.
Waveform decoding follows the [GDS-3000 programming manual, pp. 26–27][gds].

[gds]: https://product.texio.co.jp/uploads/GDS-3000_pm_20240305.pdf

## Connection-only check

From the same directory containing `active.ini`, run:

```bash
python -m Instruments.mwreflect_connection
```

The diagnostic imports the GUI module for its INI settings but creates no
window. It reports each instrument separately and exits with status 0 only
when both checks and cleanup succeed; failures return 1. It uses USB
identification and limit queries and verifies source RF off on entry and
exit. It never enables RF, sets frequency/power, or acquires power. The
meter receives only `*IDN?`, using the existing GPIB transport directly to
avoid the Gigatronics constructor's free-run/unit setup. Prologix setup
includes `++ifc` (bus interface clear); use a dedicated idle controller.
No instrument reset, calibration, or zero command is sent.

This confirms source and meter communication, not sensor health or RF
delivery. A failed source check cannot establish that its output is off.
Connection settings remain editable only in `active.ini`, outside the GUI.
The macOS connection-only hardware result is recorded below.

For a separate low-power CW bench check, connect the source RF output to
the **80401A RF input**, with the sensor connected to the 8541C. The sensor
covers 10 MHz–18 GHz, measures CW through +20 dBm, and lists +23 dBm as
maximum input, not a measurement target ([manual, Appendix B][meter]).
The [source][source] has SMA female and the sensor Type-N male connectors:
use a 50-ohm cable/adapter assembly rated for 5–9 GHz. Connect with RF off;
prepare/zero/calibrate the sensor and set frequency correction. Start at
6 GHz and -20 dBm CW, then compare the reading with the source setting
minus cable/attenuator loss. Turn RF off before disconnecting. This is a
transmitted-power check; it does not measure reflection dips.

The GUI retains its stricter +20 dBm upper limit, so it also rejects all
settings above the requested +22 dBm ceiling. This software limit does not
protect against an externally enabled source or a different RF setup.

[source]: https://www.minicircuits.com/pdfs/SSG-5N9G-RC.pdf

## Bench preparation and acquisition

1. With source RF off, connect the source to the circulator's input, the
   resonator to the next port in its circulation direction, and the reflected
   output to the 80401A. Follow the circulator's actual port markings.
2. Confirm the circulator's usable band, cable/attenuator ratings, sensor
   limits, and a suitable source power for this setup. The selected RF path
   restricts the frequency range; the -50 to +20 dBm source range does not
   establish a safe bench power. Check the complete path before RF tests.
3. Prepare, calibrate, and zero the sensor manually according to the
   [8540C manual][meter] and the sensor instructions. Reconnect the reflection
   path with RF off. MWreflect does not perform calibration or zeroing.
4. Select the RF path, then enter frequency limits and source power. The
   editable starting defaults are 101 points and 10 ms additional settling.
   Each frequency is rounded to the source's [1 Hz resolution][source].
   **Step**, beside **Points**, shows mean spacing in Hz, kHz, or MHz.
   Changing units preserves the grid. Editing the step or point count updates
   the other, preserving both endpoints. Values are clamped to at least
   1 Hz and 2 points; the 100001-point limit can require a larger minimum
   step (for example, 40000 Hz across 5–9 GHz). Individual rounded spacings
   may differ by 1 Hz. Source power is rounded to the nearest 0.1 dBm when
   editing finishes and before capture; out-of-range power is rejected.
5. Choose **Re-Capture** for one sweep or **Repeat** for successive sweeps.
   The worker sets frequency, updates sensor frequency correction, waits,
   triggers a fresh full average with `TR2`, and reads the reflected power.
   Settings and saving are disabled while acquiring or repeating.
6. **Stop** ends repetition and requests cancellation. A pending instrument
   call must finish or time out before cleanup. Closing the window does the
   same and waits for cleanup. Leaving `main()`'s `with` block disables RF,
   verifies readback, and releases the existing USB connection. No new
   connection, frequency/power setting, or configuration write is made on
   exit. A shutdown error propagates to the terminal; unconfirmed RF off must
   be checked at the source. This switches RF off, not the unit's power.

Sweeps use the source supplied by `main()` through its `freq` (Hz), `power`
(dBm), and `rf` (boolean) properties, and turn RF off after each sweep.
Each sweep owns its meter/controller connections. A failed USB session is
closed with a best-effort RF-off command; restart MWreflect to reconnect
after a USB failure. Prologix initialization uses the existing controller setup,
including interface clear (`++ifc`); use a dedicated controller during a run.
The worker selects sensor A, CW/log power, automatic averaging, and disables
relative power and offsets. The Gigatronics driver checks the standard
reply format and repeats the read on an incomplete or invalid reply.
The worker checks the meter's error status and stops when a reading fails.
It never restarts automatically after an error.

The last six traces, including a partial sweep, remain in memory with their
own frequency grids. During acquisition the display receives batches of new
points and draws up to 2000 points per trace. Finished and interrupted
sweeps retain all measured points. Older traces fade and interrupted or
failed traces are dashed.
Only the latest complete trace has a minimum marker. An endpoint minimum
is explicitly marked as unresolved. Displayed sweep time includes connection
setup, measurement, and cleanup; the additional settling setting alone does
not determine refresh speed. The worker uses the controller's configured
GPIB read timeout and the existing Prologix socket read timeout of 5 seconds
per read. This limit does not cover the initial TCP connection or the
controller's `++ver` response. A stalled Prologix check can delay process
exit after the window closes and USB cleanup finishes.

## Saving and preferences

**Save Data** exports all retained traces through `nddata.hdf5_write` into
separate nodes `sweep_001`, `sweep_002`, and so on, oldest first. Each node has
its frequency axis in Hz, meter power in dBm or signed scope voltage in mV,
settings, instrument
identification, UTC timestamps, completion status, errors, and RF-off status.
The automatically selected source serial is stored in
`source_identification`. The sensor model is a
configured value, not a queried sensor identification.

A calibrated scope sweep also has `calibrated_power/sweep_NNN` (dBm) and
`power_valid/sweep_NNN` (a Boolean mask) on the same frequency grid as the
signed voltage in `sweep_NNN`. Uncovered power values are NaN. Each sweep
records the confirmed detector ID and the calibration file's SHA-256 digest
in `acq_params`. Under `calibrations/<digest>`, the file includes the
paired measurements, derived curves, and coverage needed to reproduce the
conversion. Sweeps using the same calibration share one copy.

Example readback:

```python
from pyspecdata import nddata_hdf5

trace = nddata_hdf5("reflection.h5/sweep_001", directory="/path/to/data")
print(trace.get_prop("status"), trace.get_units())
```

**Save Plot**, including the toolbar's Save action, exports the displayed
figure to PNG with its dark background and white labels. Both save dialogs
can be canceled; replacing a file requires confirmation. Exports are written
to a temporary file before replacement so a failed write preserves the old
file. Save while idle to keep the trace collection and plot consistent.

Sweep settings are entered for each launch. MWreflect no longer reads or
writes Qt preferences, and never writes `active.ini` on exit. Trace history
is not persisted automatically; save before closing or before old traces
leave the six-trace history.

**Reset Screen** clears all retained traces and the minimum marker, then
resets progress and elapsed time. Save Data first if you want to keep these
traces. Sweep settings and files already saved are unchanged. The button is
disabled during acquisition or repetition, and when there are no traces.

## Acceptance record — 2026-12-08

| Platform | Installation / GUI | USB / bench measurements |
| --- | --- | --- |
| macOS Apple Silicon | Wheel and installed CLI verified with native Cocoa and offscreen Qt | Source and 8541C identification passed; source limits and RF-off cleanup verified. RF-on and measurements pending. |
| Windows | Not run; environment unavailable | Not run |
| Linux | Not run; environment unavailable | Not run |

The macOS wheel built with SpinCore disabled and deliberately invalid C/C++
compiler paths. Before the main-owned source refactor, its installed CLI
opened and closed with server and SpinCore imports blocked and network/USB
startup access forbidden. `pip check` passed.
The verification environment used Python 3.13, PySide6 6.12.1,
Matplotlib 3.11.2, pyspecdata 0.9.45.19, and HIDAPI 0.16.0.
All 72 focused tests passed there with controlled instrument substitutes.
This verifies software behavior, not measurement accuracy or hardware support.

The subsequent macOS connection-only test passed on 2026-12-08 using the
installed package in `/Users/atahan/.venv`. The source identified as
SSG-5N9G-RC, serial `12508130020`, firmware `2 112 6EA2`. Its USB serial
descriptor was empty; SCPI supplied the serial. Its bare frequency-limit
responses were `5000.000000` and `9000.000000` MHz. The driver now accepts
these observed formats while still rejecting conflicting nonempty serials.
The updated regression suite passed 84 tests and 103 subtests.

Prologix responded at `192.168.0.168:1234` with version `01.06.06.00`;
the previous `.162` address did not respond. At GPIB address 7, the meter
identified as `GIGA-TRONICS,8541C,1833743,4.12`. Source RF-off and cleanup
passed. No RF-on, frequency/power setting, or power measurement was sent.

An RF-off setup check subsequently isolated ESR 160 (power-on plus command
error) to `CH 1 EN`. This 8541C firmware 4.12 also rejected `CH1EN`, with
ESR 032 and entry error 91. MWreflect now uses `AP` for sensor A without
the unsupported display-channel command. `TR0`, `AP`, `CW A`, `LG`, `RL0`,
`AE OF0`, `AE FA`, and `AE FR 6000000000 HZ` each returned ESR 000 on the
bench. Setup errors now identify the last command and stop before RF-on.
This check did not trigger a reading or enable RF; a full sweep remains
pending.

The macOS second-capture `trace trap` was reproduced in `hid.enumerate()`
with the native Cocoa GUI, real USB source, and substitute meter data.
RF-on and source frequency/power writes were blocked in this diagnostic.
HIDAPI was first imported inside a short-lived worker. The initial fix
imported `hid` on the main thread before capture. The current main-owned
source initializes HIDAPI on that same thread at startup, following
HIDAPI's [macOS threading requirements][hid-threads].
The corrected GUI completed five consecutive 101-point diagnostic cycles
with real USB identity/RF-off cleanup and substitute readings. The same test
failed on cycle two before the fix. The regression suite passed 88 tests
and 103 subtests. Full RF sweeps remain a separate acceptance step.

The MWtune-style lifecycle refactor passed three native macOS launches and
exits with the source owned by `main()`'s `with` block. Each launch/exit
confirmed RF off without frequency or power writes. Five consecutive
worker sweeps reused that USB handle with substitute meter data and RF-on,
frequency, and power writes blocked; final context cleanup released USB.
Controlled tests passed 92 tests and 113 subtests, including bidirectional
point/step updates, 1 Hz clamping, 0.1 dBm rounding, cleanup failures, and
waiting for an active worker before context exit. Black, configured Flake8,
and diff whitespace checks passed. Windows/Linux hardware checks remain
pending, as do actual RF measurements on the revised acquisition path.

For each OS, finish acceptance by recording the instrument serials, versions,
USB identification and RF-off settings readback, and the verified bench band
and power. Then separately verify RF switching with the setup ready, compare
a matched load and a known resonator, and increase settling time to check
that the measured dip position is stable. Exercise Stop, repeat, reconnect,
and close during acquisition, and inspect exported HDF5/PNG files. These
remaining RF measurement acceptance steps are pending on all three platforms.

### GDS-3504 terminated CH1 check on macOS, 2026-12-18

The scope identified as `GW,GDS-3504,EM193198,V1.20` at
`192.168.0.195:3002`. CH1 had an external 50 Ω BNC terminator. The driver
verified 1 MΩ, DC coupling, 1×, 20 MHz bandwidth, 10 mV/div, zero offset,
and 1 ms/div. The bandwidth command needed NR3 notation (`2.000E+07`).
Each fresh, unclipped record contained 25,000 samples spaced 0.5 µs apart.
The scope average was queried on CH1 after stopping each acquisition.

| Capture | Downloaded mean (mV) | Scope average (mV) | Sample noise, SD (mV) |
| --- | ---: | ---: | ---: |
| 1 | +0.800352 | +0.800 | 0.01475 |
| 2 | +0.799680 | +0.799 | 0.01716 |
| 3 | +0.797792 | +0.797 | 0.03111 |

Known-voltage scale, sign, and nonzero-offset checks remain pending.

The installed `FLInst MWreflect` launcher also passed a macOS offscreen
startup check with the USB source and scope connected and the Gigatronics
disconnected. The GUI selected the scope and disabled the meter. The
calibration dialog selected the detector stage and kept acquisition disabled
without a saved reference. The USB source reported RF off at startup and
shutdown. The check issued no frequency or power settings and took no data.

### Direct HP 423A check on macOS, 2026-12-18

The SSG-5N9G-RC drove the HP 423A directly. Its BNC output went to CH1
at 1 MΩ with the external terminator removed. The source read back 7 GHz
and −50 dBm before RF was enabled. At 2 mV/div and 1 ms/div, each state
yielded three unclipped 25,000-sample records:

| RF state | Mean signed CH1 voltage (mV) |
| --- | ---: |
| Off before | +3.51753 |
| On | +3.73420 |
| Off after | +3.59401 |

The on interval, including switching, lasted 1.42 s. RF-off readback and
source cleanup succeeded. The on mean exceeded the average of the two off
means by 178 µV. The off means differed by 76 µV. This single cycle leaves
repeatability, detector polarity, and delivered RF power unverified.

[psp]: https://jmfrancklab.github.io/pyspecdata/
[udev]: https://github.com/libusb/hidapi/blob/master/udev/69-hid.rules
[meter]: https://www.artisantg.com/info/Gigatonics_8540C_Series_Manual.pdf
[hid-threads]: https://github.com/libusb/hidapi/wiki/Multi%E2%80%90threading-Notes

[source]: https://www.minicircuits.com/pdfs/SSG-5N9G-RC.pdf
