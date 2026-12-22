# MWreflect

MWreflect sweeps a Mini-Circuits **SSG-5N9G-RC** over USB HID to locate
dips in reflected power. It runs without the instrument-control server
or SpinCore. Choose either receiver in **Settings**.

- **Gigatronics 8541C/80401A** measures power in dBm over Prologix
  Ethernet–GPIB.
- **GDS-3504 + HP 423A** measures detector voltage in mV over Ethernet.
  [Calibrate the detector](#hp-423a-calibration-measurements) to display dBm.

MWreflect does not measure phase or calibrated S11, normalize traces, or fit Q.

For a first run, [install MWreflect](#installation-without-spincore),
[configure the connections](#connections-and-usb-access), and
[prepare the bench](#bench-preparation-and-acquisition). To explore the
GUI without hardware, run the [offline preview](#offline-preview).

## Measurement setup

MWreflect checks both receivers independently with RF off. It selects the
first available receiver, preferring Gigatronics if both are ready together.
A later response enables that receiver without changing your selection.
Acquisition stays disabled until at least one receiver responds. Reopen
MWreflect after connecting a receiver.

In **Settings**, choose **Measurement device** and **RF path (Circulator)**.
The allowed sweep is the overlap between the source and the selected path.

| RF path | Rated band | Allowed sweep |
| --- | --- | --- |
| PE83CR006 | 4–8 GHz | 5–8 GHz |
| PE8403 | 7–12.4 GHz | 7–9 GHz |
| Direct Source Measurement -- Without circulator | 5–9 GHz | 5–9 GHz |

Changing the RF path preserves the entered frequencies. An incompatible
range disables acquisition and shows the allowed limits. The worker also
checks these limits before connecting or enabling RF.

Direct measurements omit the resonance marker. The plot shows only traces
for the selected receiver and RF path. **Save Data** includes all retained
traces, with their RF paths and frequency limits.

For **GDS-3504 + HP 423A**, connect the detector output by BNC to the
selected channel (CH1 by default). Use the same load for calibration and
measurement. The standard setup uses a 1 MΩ input with no external
terminator. MWreflect sets DC coupling, a 1× probe ratio, and a 20 MHz
bandwidth limit. Select the detector polarity (standard negative or
positive Option 003), starting voltage scale, offset, and observation time.

**Re-Capture** and **Repeat** verify the scope settings before enabling RF.
After settling at each frequency, MWreflect averages the centered
observation window of a fresh waveform.

In **Raw voltage**, a clipped waveform is discarded. MWreflect increases
**Voltage scale** one step at a time (2, 5, 10, 20, 50 mV/div and so on)
and retries the same frequency without changing source power or frequency.
The wider scale stays in effect for the rest of that sweep. Each new sweep,
including **Repeat**, starts at the selected scale. To avoid repeated
retries, select the wider scale shown in the status line.

Clipping at 5 V/div, invalid records, and communication errors end the sweep
and retain completed points. Reduce source power or adjust **Vertical offset**
if clipping persists. **Calibrated power** retries on a wider calibrated
scale when available. At the widest calibrated scale, clipping stops the
sweep. Reduce source power within calibration coverage or
repeat calibration at a larger V/div.

A settings mismatch reports the requested and measured timebase, voltage
scale, or offset. Check the indicated setting and let MWreflect configure
the scope on retry. Extra acquisition memory outside the requested time
window is normal.

**Raw voltage** plots polarity-corrected mV. HDF5 retains the signed mean
voltage, polarity, starting scale, and the scale used at each frequency.

The allowed source settings are **−50 to +17 dBm** for the detector and
**−50 to +20 dBm** for Gigatronics. Check the ratings of the entire RF
path before enabling output.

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

**Save Reference…** writes three HDF5 nodes.

| Node | Contents |
| --- | --- |
| `reference_readings` | dBm by source power, frequency, and repeat |
| `reference_mean` | Mean power in mW converted to dBm |
| `reference_scatter` | Sample standard deviation in mW |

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

Use the region selector to inspect readings. **Save All Pairs…** saves
one HDF5 file containing the matching reference and detector readings
for each region, including any partial data. For a single region, use
**Save Paired Data…**.

If the last region was canceled or failed, **Open Data…** and
**Load Calibration…** identify the excluded region and use only the
completed regions. **Save Calibration…** writes those curves to a new
file. Keep the original paired file to retain the partial readings.
If no region finished, repeat the detector stage using the saved reference.

Use **Close**, **Esc**, or the window close control to return to MWreflect.
During acquisition, closing requests Stop and waits for instrument cleanup.
Reopening the dialog restores the measurements held in memory.

### Review and save the detector calibration

Open **Calibrate Detector… → Review Curves…** after acquiring both stages.
To review a previous run, choose **Open Data…** and select its paired HDF5
file or a saved calibration. Select a frequency index to see the measured
reference power in mW versus polarity-corrected detector voltage in mV.
Error bars on each axis show one sample standard deviation across the three
repeats. The plot title gives the frequency in GHz.

Each usable curve must increase in both power and polarity-corrected
voltage as requested source power increases. If either mean reverses or
ties, or the measured repeat ranges of adjacent power levels overlap or
touch on either axis, the entire frequency is flagged. Its points remain
visible. The status line reports the reason and the usable frequency count.

**Save Calibration…** writes the usable regions to one file. A detector
serial number or bench label is optional. Single-scale files retain the
version 1 format. For multiple regions, MWreflect rebuilds curves from
the original triplets in each `regions/NN` group. It pools both triplets
at a shared endpoint only when the scope scale is the same.

Conversion accepts signed detector mV. At a measured frequency it
interpolates mW between neighboring voltage knots. Between frequencies it
first evaluates both bracketing curves at the same voltage, then
interpolates their mW values in frequency and converts the result to dBm.
A query outside either voltage interval, across a rejected curve, or
outside the frequency grid returns NaN.

### Display calibrated power during a scope sweep

In **Settings**, select **GDS-3504 + HP 423A** and set **Display** to
**Calibrated power**. Choose **Load Calibration…** and open either the
paired HDF5 file or a saved calibration. A Gigatronics reference alone
does not include the detector voltages needed for conversion.

Use the same physical detector. For labeled files, verify the ID and
select **Connected detector**. Unlabeled files require no name or extra
confirmation.

During **Re-Capture** and **Repeat**, MWreflect retries the same frequency
on another measured scale if the waveform clips or leaves the calibrated
voltage range. It always takes a fresh reading after a scale change.
A single-scale calibration stays on that scale. The app verifies
the scope identity and settings before enabling RF. A voltage outside
calibration coverage leaves a gap in the dBm plot. The sweep reports the
number of affected points. A reflection minimum requires a complete sweep
with valid power at every point. Direct measurements omit the marker.

**Raw voltage** displays polarity-corrected mV for retained scope traces.
**Calibrated power** displays dBm only for traces acquired with the selected
calibration and RF path.

## Installation without SpinCore

Use an activated Python 3.11 or later virtual environment. Run this
command from the repository root.

```bash
python -m pip install . --config-settings=setup-args=-Denable_spincore_pp=false
```

This Meson option skips SpinCore and C/C++ compiler detection for FLInst.
Dependencies may still require build tools. See the
[pyspecdata installation instructions][psp] if compatible wheels are
unavailable. The USB driver uses the `hidapi` package, imported as `hid`.

For an editable installation, install the build dependencies in the same
environment and use the following commands instead.

```bash
python -m pip install meson-python meson ninja numpy setuptools swig
python -m pip install -e . --no-build-isolation --config-settings=setup-args=-Denable_spincore_pp=false
```

### Offline preview

From the repository root, run the [preview](../Previews/preview_mwreflect.py)
with the project dependencies installed.

```bash
python Previews/preview_mwreflect.py
```

The preview uses simulated instruments and data. It does not verify USB,
Ethernet, RF output, or measurement accuracy.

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

Connect exactly one matching USB source. MWreflect selects it
automatically. No serial number is required in `active.ini`.

- For Gigatronics, use native 8541C GPIB mode and an address from 0 to 30.
  Use a dedicated, idle Prologix controller. Initialization sends `++ifc`
  to clear the bus interface.
- For the scope, enable **Socket Server** and set `gds_port` to the
  **Current Port** shown on the instrument.

Launch from the directory containing `active.ini`. For example, after
editing [examples/active.ini](../examples/active.ini), run the following
from the repository root.

```bash
cd examples
FLInst MWreflect
```

Startup identifies the source and verifies RF off. The GUI displays
connection settings read from `active.ini`. Restart after editing the file.
A missing or invalid setting disables only the affected receiver.

On Windows and macOS, keep the source's HID driver. On Linux, an
administrator may need to grant access. The following example for
`/etc/udev/rules.d/70-mwreflect.rules` follows
[HIDAPI's udev guidance][udev].

```text
SUBSYSTEMS=="usb", ATTRS{idVendor}=="20ce", ATTRS{idProduct}=="0012", TAG+="uaccess"
KERNEL=="hidraw*", ATTRS{idVendor}=="20ce", ATTRS{idProduct}=="0012", TAG+="uaccess"
```

Reload the rules and reconnect the USB cable. These rules grant access to
the active local desktop user. Remote sessions may require group access.
The rules have not yet been tested on a Linux bench.

## GDS-3504 Ethernet bench check

Run this identification check from the directory containing `active.ini`.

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

## Source and Gigatronics connection check

From the directory containing `active.ini`, run the diagnostic with the
Prologix controller idle.

```bash
python -m Instruments.mwreflect_connection
```

The diagnostic checks the USB source and Gigatronics meter independently.
It verifies RF off on entry and exit and queries the meter with `*IDN?`.
It does not enable RF, change frequency or power, trigger a measurement,
reset the instruments, or check the scope. Exit status 0 means both
checks and cleanup succeeded. If the source check fails, verify RF off
at the source before handling cables.

### Direct power check

With RF off, connect the [source][source] to the **80401A RF input**.
Use a 50 Ω cable and adapters rated for 5–9 GHz between the source's SMA
female and the sensor's Type-N male connectors. Connect the sensor to
input A of the 8541C. The [meter manual, Appendix B][meter] lists a CW
measurement limit of +20 dBm and a maximum input of +23 dBm for the 80401A.

Prepare and zero the sensor, then set frequency correction. For a low-power
check, select **Direct Source Measurement -- Without circulator** and
compare the reading near 6 GHz at −20 dBm with the source setting minus
cable and attenuator losses. Turn RF off before disconnecting.

## Bench preparation and acquisition

1. With RF off, connect the source to the circulator input and the resonator
   to the next port in the circulation direction. Route the reflected signal
   to the 80401A or the HP 423A. Follow the circulator's port markings and
   check the band, cable ratings, receiver limits, and intended power.
2. For Gigatronics, prepare, calibrate, and zero sensor A manually as
   described in the [8540C manual][meter]. For the HP 423A, check the
   polarity and scope settings. Reconnect the reflection path with RF off.
3. Select the receiver and RF path. Enter the frequency limits and source
   power. The defaults are 101 points and 10 ms of additional settling.
   MWreflect rounds power to 0.1 dBm and rejects out-of-range settings.
4. Edit **Points** or **Step** to update the other while keeping both
   endpoints. Switching between Hz, kHz, and MHz preserves the grid.
   **Step** shows the mean spacing. Rounding to the source's
   [1 Hz resolution][source] can make adjacent steps differ by 1 Hz.
   The minimum is 2 points and 1 Hz. The 100,001-point limit raises the
   minimum step to 40 kHz for a full 5–9 GHz sweep.
5. Choose **Re-Capture** for one sweep or **Repeat** for successive sweeps.
   MWreflect disables settings and saving during acquisition. With the
   Gigatronics, it applies the sensor frequency correction, waits for
   settling, and triggers a fresh full average with `TR2` at each point.
   With the scope, it captures a fresh waveform after settling.
6. **Stop** cancels acquisition and repetition. Closing the window also
   requests cancellation. A pending instrument call must finish or time out
   before cleanup. An error stops repetition.

MWreflect turns RF off after each sweep. On exit, it verifies RF off and
releases USB without changing the frequency or power setting. If shutdown
fails, check the terminal and verify RF off at the source. Restart MWreflect
after a USB failure. The GUI keeps the source open on the main thread for
the window's lifetime to meet [HIDAPI's macOS requirements][hid-threads].

The Prologix socket read timeout is five seconds per read. It does not
cover the initial TCP connection or the controller's `++ver` response.
A stalled receiver check can delay process exit after USB cleanup.

The last six traces retain their own frequency grids. Older traces fade,
and interrupted or failed sweeps appear dashed. The live plot draws up
to 2,000 points per trace. Exports retain every acquired point. Only a
complete reflection trace with valid data at every point can show a
minimum. An endpoint minimum is marked as unresolved. Elapsed time includes
connection setup, measurement, and cleanup.

## Saving and clearing traces

**Save Data** writes all retained traces through `nddata.hdf5_write` to
separate HDF5 nodes (`sweep_001`, `sweep_002`, and so on), oldest first.
Each node contains frequency in Hz, meter power in dBm or signed detector
voltage in mV, settings, instrument identification, UTC timestamps,
completion status, errors, and RF-off status. `source_identification`
includes the source serial number. The sensor model comes from the
configuration.

A calibrated scope sweep also has `calibrated_power/sweep_NNN` (dBm) and
`power_valid/sweep_NNN` (a Boolean mask) on the same frequency grid as the
signed voltage in `sweep_NNN`. Uncovered power values are NaN. Each sweep
records the optional detector ID and the calibration file's SHA-256 digest
in `acq_params`. Under `calibrations/<digest>`, the file includes the
paired measurements needed to reproduce the conversion. Multi-scale
sweeps also save the V/div at each point in `scope_volts_per_div/sweep_NNN`.
Sweeps using the same calibration share one copy.

Read a saved trace with `pyspecdata`.

```python
from pyspecdata import nddata_hdf5

trace = nddata_hdf5("reflection.h5/sweep_001", directory="/path/to/data")
print(trace.get_prop("status"), trace.get_units())
```

**Save Plot**, including the toolbar's Save action, exports the displayed
figure to PNG with its dark background and white labels. Both save dialogs
can be canceled. Replacing a file requires confirmation. Exports use a
temporary file so a failed write preserves the old file.

Save before closing the GUI or starting a seventh sweep if you need to
keep the oldest trace. MWreflect does not persist traces or sweep settings
automatically and never writes `active.ini`.

**Reset Screen** clears the trace history, minimum marker, progress, and
elapsed time. It leaves sweep settings and saved files unchanged.

## Hardware verification

| Platform | Checks completed |
| --- | --- |
| macOS (Apple silicon) | GUI launch, USB, meter, and scope checks |
| Windows | Installation and hardware checks pending |
| Linux | Installation, USB permissions, and hardware checks pending |

The macOS checks included source and meter identification, RF-off readback,
and a direct HP 423A waveform capture at 7 GHz on CH1 at 1 MΩ without an
external terminator. The separate scope baseline used an external 50 Ω
terminator. These checks leave absolute power accuracy and resonator
measurements unverified.

Complete the following checks on each platform before bench acceptance.

1. Record instrument models, serial numbers, firmware, RF path, and limits.
   Verify identification and RF-off readback before testing RF switching.
2. Compare a matched load with a known resonator. Increase settling time
   and check that the measured dip frequency stays stable.
3. Test **Repeat**, **Stop**, reconnection, and closing during acquisition.
   Verify RF off after each run and inspect the HDF5 and PNG exports.

[gds]: https://product.texio.co.jp/uploads/GDS-3000_pm_20240305.pdf
[psp]: https://jmfrancklab.github.io/pyspecdata/
[udev]: https://github.com/libusb/hidapi/blob/master/udev/69-hid.rules
[meter]: https://www.artisantg.com/info/Gigatonics_8540C_Series_Manual.pdf
[hid-threads]: https://github.com/libusb/hidapi/wiki/Multi%E2%80%90threading-Notes
[source]: https://www.minicircuits.com/pdfs/SSG-5N9G-RC.pdf
