import importlib.util
import pathlib
import sys
import unittest
from unittest import mock

# {{{ Load only this driver; tests never open real instruments or the server.
spec = importlib.util.spec_from_file_location(
    "minicircuits_ssg",
    pathlib.Path(__file__).resolve().parents[2]
    / "Instruments"
    / "minicircuits_ssg.py",
)
# SINGLE_USE_EXCEPTION Used by tests after loading the module.
driver = importlib.util.module_from_spec(spec)
with mock.patch.dict(sys.modules, {"hid": mock.Mock()}):
    spec.loader.exec_module(driver)
# }}}


class USBDevice:
    """SSG report fixture with injectable transport and instrument faults."""

    def __init__(self):
        self.replies = {
            ":MN?": "MN=SSG-5N9G-RC",
            ":SN?": "SN=12345",
            ":FIRMWARE?": "C3",
            ":FREQ:MIN?": "5000.00 MHz",
            ":FREQ:MAX?": "9000.00 MHz",
            ":PWR:MIN?": "-50.0",
            ":PWR:MAX?": "20.0",
            ":FREQ?": "6500.125001",
            ":PWR?": "-10.2",
        }
        self.packets = []
        self.read_args = []
        self.raw_reply = None
        self.rf = True
        self.closed = False

    def open_path(self, path):
        self.path = path
        self.closed = False

    def write(self, packet):
        self.packets.append(packet)
        self.command = packet[2:].split(b"\x00", 1)[0].decode("ascii")
        if self.command in [":PWR:RF:ON", ":PWR:RF:OFF"]:
            if self.replies.get(self.command, "1") == "1":
                self.rf = self.command.endswith("ON")
        return len(packet)

    def read(self, count, timeout_ms):
        self.read_args.append((count, timeout_ms))
        if self.raw_reply is not None:
            return self.raw_reply
        if self.command == ":PWR:RF?" and self.command not in self.replies:
            text = "ON" if self.rf else "OFF"
        else:
            text = self.replies.get(self.command, "1")
        return (b"\x2a" + text.encode("ascii") + b"\x00").ljust(64, b"\x00")

    def close(self):
        self.closed = True


class TestMiniCircuitsSSG(unittest.TestCase):
    def setUp(self):
        self.usb = USBDevice()
        self.hid = mock.Mock()
        self.hid.enumerate.return_value = [
            {"path": b"source-a", "serial_number": "12345"}
        ]
        self.hid.device.return_value = self.usb
        patcher = mock.patch.object(driver, "hid", self.hid)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_identity_report_framing_and_rf_off_lifecycle(self):
        """Check USB report framing and source identification, and verify that
        opening and closing leave RF off.
        """
        with driver.MiniCircuitsSSG(timeout_ms=250) as source:
            self.assertEqual(source.model, "SSG-5N9G-RC")
            self.assertEqual(source.serial_number, "12345")
            self.assertEqual(source.firmware, "C3")
            self.assertFalse(source.rf)
            self.assertEqual(
                self.usb.packets[0], b"\x00\x2a:MN?" + b"\x00" * 59
            )
            self.assertTrue(all(len(p) == 65 for p in self.usb.packets))
            self.assertTrue(all(a == (64, 250) for a in self.usb.read_args))
            source.rf = True
            self.assertTrue(source.rf)
        self.assertFalse(self.usb.rf)
        self.assertTrue(self.usb.closed)
        self.assertIsNone(source.connection)
        source.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            source.freq
        self.hid.enumerate.assert_called_once_with(0x20CE, 0x0012)

    def test_multiple_devices_are_rejected(self):
        """Present two matching USB devices and verify that the driver refuses
        to choose an RF source by accident.
        """
        self.hid.enumerate.return_value.append(
            {"path": b"source-b", "serial_number": "54321"}
        )
        with self.assertRaisesRegex(ValueError, "exactly one"):
            driver.MiniCircuitsSSG()
        self.hid.device.assert_not_called()

    def test_missing_device_does_not_open_anything(self):
        """Simulate an absent source and check that the driver reports it
        without opening a USB handle.
        """
        self.hid.enumerate.return_value = []
        with self.assertRaises(OSError):
            driver.MiniCircuitsSSG()
        self.hid.device.assert_not_called()

    def test_invalid_timeouts_do_not_enumerate(self):
        """Reject unsupported USB timeout settings before contacting the
        source.
        """
        for value in [0, -1, True, 1.5, 2**31]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                driver.MiniCircuitsSSG(timeout_ms=value)
        self.hid.enumerate.assert_not_called()

    def test_wrong_identity_closes_without_setting_rf(self):
        """Return the wrong model and verify that the driver releases its
        handle without sending RF commands to another device.
        """
        for command, value in [
            (":MN?", "MN=SSG-6001RC"),
            (":SN?", "SN=54321"),
        ]:
            with self.subTest(command=command):
                original = self.usb.replies[command]
                self.usb.replies[command] = value
                self.usb.packets.clear()
                with self.assertRaises(ValueError):
                    driver.MiniCircuitsSSG()
                self.assertTrue(self.usb.closed)
                self.assertFalse(any(b":PWR" in p for p in self.usb.packets))
                self.usb.replies[command] = original

    def test_unprefixed_identity_and_frequency_units(self):
        """Accept an unprefixed model reply and check frequency unit conversion
        so the driver handles both reply formats.
        """
        self.usb.replies.update(
            {
                ":MN?": "SSG-5N9G-RC",
                ":SN?": "12345",
                ":FREQ:MIN?": "5.5 GHz",
                ":FREQ:MAX?": "8500000 kHz",
                ":PWR:MIN?": "-40",
                ":PWR:MAX?": "15",
            }
        )
        with driver.MiniCircuitsSSG() as source:
            self.assertEqual(source.frequency_limits, (5.5e9, 8.5e9))
            self.assertEqual(source.power_limits, (-40, 15))
            with self.assertRaises(ValueError):
                source.freq = 5e9
            with self.assertRaises(ValueError):
                source.power = 20

    def test_empty_usb_serial_uses_scpi_identity_and_disables_rf(self):
        """Use the SCPI serial when USB supplies none, and verify that the
        identified source starts with RF off.
        """
        for usb_serial in ["", None]:
            with self.subTest(usb_serial=usb_serial):
                self.hid.enumerate.return_value[0][
                    "serial_number"
                ] = usb_serial
                self.usb.replies[":SN?"] = "SN=12508130020"
                with driver.MiniCircuitsSSG() as source:
                    self.assertEqual(source.serial_number, "12508130020")
                    self.assertFalse(source.rf)
                self.assertTrue(self.usb.closed)

    def test_empty_scpi_serial_is_rejected_even_without_usb_serial(self):
        """Reject a blank SCPI serial when USB supplies none so the driver
        cannot accept an unidentified source.
        """
        self.hid.enumerate.return_value[0]["serial_number"] = ""
        self.usb.replies[":SN?"] = "SN="
        with self.assertRaisesRegex(ValueError, "empty SCPI serial"):
            driver.MiniCircuitsSSG()
        self.assertTrue(self.usb.closed)
        self.assertFalse(any(b":PWR" in p for p in self.usb.packets))

    def test_bare_frequency_limits_are_in_mhz(self):
        """Check that bare frequency limits mean MHz so unitless replies
        constrain the sweep correctly.
        """
        self.usb.replies[":FREQ:MIN?"] = "5000.000000"
        self.usb.replies[":FREQ:MAX?"] = "9000.000000"
        with driver.MiniCircuitsSSG() as source:
            self.assertEqual(source.frequency_limits, (5e9, 9e9))
        self.assertFalse(self.usb.rf)

    def test_reported_limits_cannot_expand_guaranteed_range(self):
        """Report instrument limits beyond the guaranteed range and check that
        they cannot widen the allowed settings.
        """
        self.usb.replies.update(
            {
                ":FREQ:MIN?": "4000000000 Hz",
                ":FREQ:MAX?": "10 GHz",
                ":PWR:MIN?": "-55",
                ":PWR:MAX?": "23",
            }
        )
        with driver.MiniCircuitsSSG() as source:
            self.assertEqual(source.frequency_limits, (5e9, 9e9))
            self.assertEqual(source.power_limits, (-50, 20))

    def test_invalid_limits_close_with_rf_off(self):
        """Reject invalid instrument limits and verify that initialization
        releases the handle with RF off.
        """
        for command, value in [
            (":FREQ:MIN?", "nan MHz"),
            (":FREQ:MIN?", "10 GHz"),
            (":FREQ:MIN?", "5000 MHz invalid"),
            (":PWR:MAX?", "inf"),
            (":PWR:MAX?", "-60"),
        ]:
            with self.subTest(command=command, value=value):
                original = self.usb.replies[command]
                self.usb.replies[command] = value
                with self.assertRaises(ValueError):
                    driver.MiniCircuitsSSG()
                self.assertTrue(self.usb.closed)
                self.assertFalse(self.usb.rf)
                self.usb.replies[command] = original

    def test_frequency_power_units_and_acknowledgments(self):
        """Check the frequency and power commands, units, and acknowledgments
        so requested settings reach the source as intended.
        """
        with driver.MiniCircuitsSSG() as source:
            for acknowledgment in ["1", "Frequency Set"]:
                self.usb.replies[":FREQ:6500125001Hz"] = acknowledgment
                source.freq = 6500125001
                self.assertEqual(
                    self.usb.packets[-1],
                    b"\x00\x2a:FREQ:6500125001Hz" + b"\x00" * 45,
                )
            self.assertEqual(source.freq, 6500125001)
            source.power = -10.2
            self.assertIn(b":PWR:-10.2\x00", self.usb.packets[-1])
            self.assertEqual(source.power, -10.2)
            for value in [5e9, 9e9]:
                source.freq = value
            for value in [-50, 20]:
                source.power = value

    def test_invalid_settings_are_rejected_before_writing(self):
        """Reject invalid frequency and power settings before writing them to
        the source.
        """
        with driver.MiniCircuitsSSG() as source:
            count = len(self.usb.packets)
            for value in [
                5e9 - 1,
                9e9 + 1,
                6e9 + 0.5,
                float("nan"),
                float("inf"),
            ]:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    source.freq = value
            for value in [-51, 21, float("nan"), float("inf")]:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    source.power = value
            for value in ["OFF", 1, None]:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    source.rf = value
            self.assertEqual(len(self.usb.packets), count)

    def test_command_rejection_is_not_silently_accepted(self):
        """Simulate a rejected command so the driver cannot mistake a device
        error for a successful setting.
        """
        with driver.MiniCircuitsSSG() as source:
            self.usb.replies[":PWR:-10"] = "0"
            with self.assertRaisesRegex(RuntimeError, "rejected"):
                source.power = -10
            self.usb.replies[":FREQ:6000000000Hz"] = "ERROR"
            with self.assertRaisesRegex(RuntimeError, "rejected"):
                source.freq = 6e9

    def test_bad_readbacks_are_rejected(self):
        """Reject malformed frequency and power readbacks so the caller cannot
        use unreliable settings.
        """
        with driver.MiniCircuitsSSG() as source:
            for command, attribute in [
                (":FREQ?", "freq"),
                (":PWR?", "power"),
            ]:
                for value in ["nan", "inf", "ERROR"]:
                    with self.subTest(command=command, value=value):
                        self.usb.replies[command] = value
                        with self.assertRaises(ValueError):
                            getattr(source, attribute)
            self.usb.replies[":PWR:RF?"] = "UNKNOWN"
            with self.assertRaises(ValueError):
                source.rf
            self.usb.replies.pop(":PWR:RF?")

    def test_rf_state_must_agree_with_the_command(self):
        """Contradict an RF command in readback so the driver reports that the
        requested state could not be verified.
        """
        with driver.MiniCircuitsSSG() as source:
            self.usb.replies[":PWR:RF?"] = "OFF"
            with self.assertRaisesRegex(RuntimeError, "did not match"):
                source.rf = True

    def test_invalid_commands_do_not_write_or_poison_the_session(self):
        """Reject invalid command text locally and verify that the USB session
        remains usable afterward.
        """
        with driver.MiniCircuitsSSG() as source:
            count = len(self.usb.packets)
            for command in ["", "A" * 64, ":MN?\n", ":MN?\x00", "\u00e9"]:
                with (
                    self.subTest(command=command),
                    self.assertRaises(ValueError),
                ):
                    source.respond(command)
            self.assertEqual(len(self.usb.packets), count)
            self.assertEqual(source.power, -10.2)

    def test_bad_packets_and_timeouts_invalidate_the_session(self):
        """Feed malformed reports and timeouts to verify that a failed exchange
        invalidates the session and further commands are refused.
        """
        for reply in [
            b"",
            b"\x2a1\x00",
            b"\x29" + b"\x00" * 63,
            b"\x2a" + b"1" * 63,
            b"\x2a\xff" + b"\x00" * 62,
            b"\x2a" + b"\x00" * 63,
            b"\x2a1\x011" + b"\x00" * 60,
        ]:
            with self.subTest(reply=reply):
                self.usb.raw_reply = None
                source = driver.MiniCircuitsSSG(timeout_ms=123)
                self.usb.raw_reply = reply
                with self.assertRaises((OSError, ValueError)):
                    source.power
                self.assertEqual(self.usb.read_args[-1], (64, 123))
                count = len(self.usb.packets)
                self.usb.raw_reply = None
                with self.assertRaisesRegex(RuntimeError, "reconnect"):
                    source.power
                self.assertEqual(len(self.usb.packets), count)
                with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
                    source.close()
                self.assertIn(b":PWR:RF:OFF", self.usb.packets[-1])
                self.assertTrue(self.usb.closed)

    def test_short_writes_are_errors_without_reading(self):
        """Simulate a short USB write and verify that it raises before reading
        a reply to a command that was only partly sent.
        """
        source = driver.MiniCircuitsSSG()
        read_count = len(self.usb.read_args)
        with mock.patch.object(self.usb, "write", return_value=64):
            with self.assertRaisesRegex(OSError, "Incomplete"):
                source.power
            self.assertEqual(len(self.usb.read_args), read_count)
        with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
            source.close()
        self.assertTrue(self.usb.closed)

    def test_open_failure_closes_the_handle(self):
        """Simulate a USB open error and verify that the unused device handle
        is closed.
        """
        with mock.patch.object(
            self.usb, "open_path", side_effect=OSError("USB")
        ):
            with self.assertRaisesRegex(OSError, "USB"):
                driver.MiniCircuitsSSG()
        self.assertTrue(self.usb.closed)

    def test_disconnect_preserves_error_and_reports_cleanup_failure(self):
        """Disconnect USB and check that cleanup trouble is reported alongside
        the original transport error.
        """
        with self.assertRaisesRegex(OSError, "disconnected") as caught:
            with driver.MiniCircuitsSSG() as source:
                with mock.patch.object(
                    self.usb, "read", side_effect=OSError("disconnected")
                ):
                    source.power
        self.assertTrue(self.usb.closed)
        self.assertIn("unconfirmed", caught.exception.__notes__[0])

    def test_body_exception_is_preserved_when_rf_off_fails(self):
        """Fail RF shutdown during another exception so the original failure
        still reaches the caller with the cleanup details.
        """
        with self.assertRaisesRegex(ValueError, "measurement") as caught:
            with driver.MiniCircuitsSSG():
                self.usb.replies[":PWR:RF:OFF"] = "0"
                raise ValueError("measurement failed")
        self.assertTrue(self.usb.closed)
        self.assertIn("cleanup also failed", caught.exception.__notes__[0])

    def test_failed_shutdown_raises_without_a_body_exception(self):
        """Fail RF shutdown on an otherwise successful exit and check that the
        caller is told RF could still be on.
        """
        with self.assertRaisesRegex(RuntimeError, "shutdown is unconfirmed"):
            with driver.MiniCircuitsSSG():
                self.usb.replies[":PWR:RF:OFF"] = "0"
        self.assertTrue(self.usb.closed)

    def test_initialization_timeout_preserves_cleanup_failure(self):
        """Time out during initialization and fail shutdown so the raised error
        preserves both problems.
        """
        original_read = self.usb.read

        def read(count, timeout_ms):
            if self.usb.command == ":FIRMWARE?":
                return b""
            return original_read(count, timeout_ms)

        with mock.patch.object(self.usb, "read", side_effect=read):
            with self.assertRaises(TimeoutError) as caught:
                driver.MiniCircuitsSSG()
        self.assertTrue(self.usb.closed)
        self.assertIn("unconfirmed", caught.exception.__notes__[0])


if __name__ == "__main__":
    unittest.main()
