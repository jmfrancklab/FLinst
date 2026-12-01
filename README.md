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

We assume you've followed the development install of pySpecData (which is required).  This gives most of the installation packages you need.

You will **also** need: ``conda install -y -c conda-forge gxx_win-64 swig`` to provide the mingw c++ compiler.

## note on SpinCore package:

This package contains a very convenient extension that wraps the SpinCore API for collecting NMR data.  Data is collected and saved using [pyspecdata](https://jmfrancklab.github.io/pyspecdata) for convenience and extensibility, and a very simple and flexible pulse programming language (based on [doi:10.1016/j.jmr.2013.07.015](http://doi.org/10.1016/j.jmr.2013.07.015) with some upgrades)

The documentation is not extensive, and unrelated files freely available from SpinCore are currently included, but feel free to contact us jmfranck [at] syr.edu

This code was primarily developed by A Beaton in the Franck lab at Syracuse University.

A manuscript describing implementation of this library in the context of Overhauser DNP is forthcoming.

## MaRCoS SDR board

The `Marcos/` package adds these commands to `FLInst`:

```sh
FLInst marcos          # reload the FPGA bitstream and start marcos_server
FLInst marcos status   # read-only SSH and MaRCoS protocol checks
FLInst marcos quit     # halt the sequencer and stop the server; leave Linux on
FLInst marcos poweroff # quit, then shut down the board's Linux
```

Run `FLInst marcos` after **every power-on**: the FPGA loses its bitstream
when power is removed. Startup stops old server instances, calls the existing
`marcos_extras/copy_bitstream.sh`, and only starts the server if loading succeeds.
The server runs detached and logs to `/tmp/marcos_server.log` on the board.
These rules follow the [MaRCoS setup guide](https://github.com/vnegnev/marcos_extras/wiki/guide_setting_marcos_up).

Prepare `~/git/marcos_pack` with its submodules and install `~/marcos_server` on
the board using the upstream setup instructions first. This command does not
install or change MaRCoS code. To install FLInst without the SpinCore extension:

```sh
pip install -e '.[marcos]' --no-build-isolation --config-settings=setup-args="-Denable_spincore_pp=false"
```

Configure root SSH key login (`ssh-copy-id root@192.168.2.4`) and verify the
board's host key with an interactive SSH connection once. FLInst never sends
passwords or prompts for them. On a lab network, secure root with a password or
key-only login. If SSH fails, check macOS Internet Sharing and
`cat /private/var/db/dhcpd_leases` for the current address.

Optionally add these settings to `active.ini` in the working directory:

```ini
[network_params]
sdr_ip = 192.168.2.4
sdr_device = rp-122
marcos_pack_path = ~/git/marcos_pack
```

These are also the defaults when the file or individual settings are absent.
They are registered in the SpinCore configuration schema, but the MaRCoS CLI
reads them without importing SpinCore. `marcos_client/local_config.py` remains
separate; configure it for the same board when running upstream experiments.

`quit` sends `halt_and_reset` before the close-server packet and checks the
remote process list. If a forced process stop is needed, it reports that fact.
A busy or broken server may not acknowledge the halt: in that case the command
reports failure and `poweroff` does not proceed. Killing the server alone does
not prove that the FPGA sequence stopped, as explained in the
[halting guide](https://github.com/vnegnev/marcos_extras/wiki/guide_halting_running_experiment).
`halt_and_reset` is not an assurance that external RF/gradient outputs are zero.
If the server is already absent, `quit` verifies that absence without starting
it, and cannot inspect FPGA state.

After `FLInst marcos poweroff`, **wait until the red LED stops blinking before
removing power**, then wait a few more seconds as the setup guide recommends.
An SSH disconnect or timeout during shutdown is reported as an unconfirmed
request rather than proof that Linux has shut down.

For Python use, `from Marcos import Marcos` exposes the same lifecycle methods.
`with Marcos() as board:` closes the client connection on exit; it does not
implicitly start, halt, or power off the board.

### Validation

The mocked tests are kept with the new package:

```sh
python -m unittest discover -s Marcos/tests -v
black --check Marcos Instruments/cmd.py Instruments/__init__.py
ruff check Marcos Instruments/cmd.py Instruments/__init__.py
```

Manual hardware acceptance sequence (run on the prepared lab setup):

```sh
FLInst marcos status
FLInst marcos
(cd ~/git/marcos_pack/marcos_client && python test_server.py)
FLInst marcos quit
FLInst marcos status
```

Expected: the upstream test reports OK with skips; the final status reports
SSH reachable and the server not running. This sequence operates the board;
mocked test results do not establish hardware acceptance.
