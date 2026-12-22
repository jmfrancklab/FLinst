# Running tests

From the repository root, run `pytest` to run `tests/unit/`.
These tests need the project's Python dependencies and pytest. They use
simulated instruments, an offscreen Qt window, and a localhost socket for the
log-transfer test.

## With instruments attached

Pass the directory for the bench setup you want to test. These tests change
instrument settings and can energize the connected loads.

### Shim supplies connected to the shim stack

Connect the shim supplies to the stack using the instrument-control
server's channel mapping, including Z0. Start the configured server on
`127.0.0.1:6002` with the stack idle and ready for the test settings.
The tests change voltage and current limits and compare live readbacks.
They request up to 15 V and 1.5 A across the suite.

```sh
pytest tests/hardware/shim_control
```

### HP6623A shim supply connected to resistor loads

Disconnect the shim stack and connect a 3.9 Ω power resistor to channel 1
and a 6.8 Ω power resistor to channel 2. Use loads and cooling sized for the
test limits of 15 V and 1.8 A. The tests talk directly to the supply over
Prologix and use voltage and current readback to check the two resistances.
Set the connection values to match the bench. To run the channel checks on
an unloaded bench supply, append `-k 'not resistance_check'`.

```sh
PROLOGIX_IP=192.168.0.162 PROLOGIX_PORT=1234 HP6623A_ADDRESS=3 \
  pytest tests/hardware/hp6623a
```

### Mini-Circuits source connected to the Gigatronics through an attenuator

Connect one SSG-5N9G-RC to the test computer by USB. With RF off, connect
its RF output through a 20 dB, 50 Ω attenuator rated for 6 GHz to the 80401A
sensor on the Gigatronics 8541C. Zero and calibrate the sensor before
connecting the RF path. Select the connected sensor and CW power with
automatic averaging on the meter. Connect the meter over Prologix and set
the address values to match the bench.

The test holds the frequency at 6 GHz and sets the source to −20, −10, and
−20 dBm in sequence. It waits two seconds at each setting and checks that
the measured power rises by 10 dB and falls by 10 dB, each within 1 dB.
The source context turns RF off on exit.

```sh
PROLOGIX_IP=192.168.0.168 PROLOGIX_PORT=1234 GIGATRONICS_ADDRESS=7 \
  pytest tests/hardware/mwreflect
```

For an identity and RF-off check before the power test, run this from the
directory containing the bench's `active.ini`.

```sh
python -m Instruments.mwreflect_connection
```
