from unittest import mock

from Instruments import gigatronics


def test_power_read_retries_a_truncated_mantissa():
    """Reject a numeric prefix and keep reading for the complete power."""
    meter = gigatronics.__new__(gigatronics)
    meter.readline = mock.Mock(side_effect=["-1.2345", "E+01", "-1.2345E+01"])

    assert meter.read_power() == -12.345
    assert meter.readline.call_count == 3


def test_power_read_returns_invalid_marker_after_repeated_bad_replies():
    """Bound the retries so incomplete replies eventually report failure."""
    meter = gigatronics.__new__(gigatronics)
    meter.readline = mock.Mock(return_value="-1.2345E+0")

    assert meter.read_power() == -999.9
    assert meter.readline.call_count == 5
