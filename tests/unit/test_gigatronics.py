from unittest import mock

from Instruments import gigatronics


def test_power_read_accepts_8541c_reply_without_a_second_read():
    """Firmware 4.12 returned this power with two digits before the point."""
    meter = gigatronics.__new__(gigatronics)
    meter.readline = mock.Mock(side_effect=["-31.011E+00", "+9.0000E+40"])

    assert meter.read_power() == -31.011
    meter.readline.assert_called_once_with()


def test_power_read_retries_a_truncated_mantissa():
    """Reject a numeric prefix and keep reading for the complete power."""
    meter = gigatronics.__new__(gigatronics)
    meter.readline = mock.Mock(
        side_effect=["-1.2345", "E+01", "-31.01E+00", "-1.2345E+01"]
    )

    assert meter.read_power() == -12.345
    assert meter.readline.call_count == 4


def test_power_read_returns_invalid_marker_after_repeated_bad_replies():
    """Bound the retries so incomplete replies eventually report failure."""
    meter = gigatronics.__new__(gigatronics)
    meter.readline = mock.Mock(return_value="-1.2345E+0")

    assert meter.read_power() == -999.9
    assert meter.readline.call_count == 5
