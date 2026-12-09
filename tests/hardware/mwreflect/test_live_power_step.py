import math
import os
from time import sleep

import pytest


def test_gigatronics_follows_minicircuits_power_steps():
    """Step the source power up and back down at 6 GHz.

    Check that fresh Gigatronics readings follow both steps so a stuck
    reading or a disconnected RF path cannot pass the bench test.
    """
    from Instruments import gigatronics, prologix_connection
    from Instruments.minicircuits_ssg import MiniCircuitsSSG

    with (
        prologix_connection(
            os.environ["PROLOGIX_IP"],
            int(os.environ.get("PROLOGIX_PORT", "1234")),
        ) as controller,
        gigatronics(
            controller, int(os.environ["GIGATRONICS_ADDRESS"])
        ) as meter,
        MiniCircuitsSSG() as source,
    ):
        source.freq = 6_000_000_000
        readings_dBm = []
        for power_dBm in (-20, -10, -20):
            source.power = power_dBm
            assert source.power == pytest.approx(power_dBm, abs=0.05)
            if not readings_dBm:
                source.rf = True
            sleep(2)  # Let the free-running meter settle at the new power.
            reading_dBm = meter.read_power()
            assert math.isfinite(reading_dBm) and reading_dBm != -999.9, (
                f"Invalid meter reading at {power_dBm} dBm: {reading_dBm}"
            )
            readings_dBm.append(reading_dBm)

    low, high, low_again = readings_dBm
    assert (high - low, low_again - high) == pytest.approx((10, -10), abs=1), (
        f"Gigatronics readings in dBm for -20, -10, -20 dBm: {readings_dBm}"
    )
