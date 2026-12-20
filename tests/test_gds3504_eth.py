import unittest
from unittest.mock import Mock, patch

import numpy as np
from Instruments.gds3504_eth import GDS3504


class TestGDS3504(unittest.TestCase):
    def setUp(self):
        self.socket = Mock()
        self.socket.fileno.return_value = 7
        self.socket.close.side_effect = lambda: setattr(
            self.socket.fileno, "return_value", -1
        )
        self.pending = bytearray()
        self.commands = []
        self.settings = {}
        self.readbacks = {}
        self.ready = "1"
        self.idn = "GW,GDS-3504,MOCK,V1.20"
        self.header = (
            b"Memory Length,3;Source,CH2;Vertical Units,V;Horizontal Units,S;"
            b"SincET Mode,Real Time;Probe,1;Vertical Scale,0.5;"
            b"Vertical Position,-1.46;Sampling Period,2e-7;Waveform Data;"
        )
        self.record = self.header + b"#16\xff\xc2\x00\x53\x00\x00\n"
        self.socket.sendall.side_effect = self.respond
        self.socket.recv.side_effect = self.receive
        self.enterContext(
            patch("socket.create_connection", return_value=self.socket)
        )

    def receive(self, count):
        fragment = self.pending[: min(count, 5)]
        del self.pending[: len(fragment)]
        return bytes(fragment)

    def respond(self, message):
        command = message.decode().rstrip("\n")
        self.commands.append(command)
        if command == "*IDN?":
            self.pending.extend(self.idn.encode() + b"\r\n")
        elif command == ":ACQ2:STAT?":
            self.pending.extend(self.ready.encode() + b"\n")
        elif command == ":ACQ2:MEM?":
            self.pending.extend(self.record)
        elif command.endswith("?"):
            self.pending.extend(
                self.readbacks.get(
                    command, self.settings[command[:-1]]
                ).encode()
                + b"\n"
            )
        elif " " in command:
            key, value = command.split()
            self.settings[key] = value

    def test_fragmented_waveform_known_codes_and_fresh_acquisitions(self):
        with GDS3504("scope.invalid", 12345, channel=2) as scope:
            self.assertEqual(scope.identification, self.idn)
            for _ in range(2):
                trace = scope.waveform()
                self.assertEqual(
                    self.commands[-5:],
                    [":STOP", ":RUN", ":ACQ2:STAT?", ":STOP", ":ACQ2:MEM?"],
                )
                np.testing.assert_allclose(trace.data, [0.22, 3.12, 1.46])
                np.testing.assert_allclose(trace.getaxis("t"), [0, 2e-7, 4e-7])
                self.assertEqual(trace.get_units(), "V")
                self.assertEqual(trace.get_units("t"), "s")
                self.assertFalse(trace.get_prop("clipped"))
        self.socket.close.assert_called_once()

    def test_configure_and_read_back_settings(self):
        with GDS3504("scope.invalid", 12345, channel=2) as scope:
            scope.configure(volts_per_div=0.02, offset_V=-0.01)
            self.assertEqual(scope.volts_per_div, 0.02)
            self.assertEqual(scope.offset_V, -0.01)
            self.assertEqual(scope.seconds_per_div, 0.001)
            for key, expected in [
                (":CHAN2:IMP", "1000000.0"),
                (":CHAN2:COUP", "DC"),
                (":CHAN2:PROB:RAT", "1"),
                (":CHAN2:BWL", "2.000E+07"),
                (":ACQ:MOD", "SAMP"),
                (":ACQ:INTER", "SINC"),
            ]:
                self.assertEqual(self.settings[key], expected)
                self.assertIn(key + "?", self.commands)
            self.readbacks[":CHAN2:IMP?"] = "50"
            with self.assertRaisesRegex(ValueError, "read '50'"):
                scope.configure()
            self.assertNotIn(":RUN", self.commands)

    def test_reject_identity_and_close_failed_session(self):
        self.idn = "GW,GDS-3254,MOCK,V1.20"
        with self.assertRaisesRegex(ValueError, "Expected a GDS-3504"):
            GDS3504("scope.invalid", 12345)
        self.socket.close.assert_called_once()

    def test_invalid_or_truncated_binary_response(self):
        original = self.record
        for data, error in [
            (self.header + b"#0", ValueError),
            (self.header + b"#6" + b"999999", ValueError),
            (original[:-3], ConnectionError),
            (original[:-1] + b"!", ValueError),
            (original.replace(b"Length,3", b"Length,4"), ValueError),
            (original.replace(b"CH2", b"CH1"), ValueError),
            (original.replace(b"2e-7", b"nan"), ValueError),
            (b"x" * 4097, ValueError),
        ]:
            with self.subTest(error=error, suffix=data[-12:]):
                self.record = data
                with GDS3504("scope.invalid", 12345, channel=2) as scope:
                    with self.assertRaises(error):
                        scope.waveform()

    def test_not_ready_times_out_before_memory_read(self):
        self.ready = "0"
        with GDS3504("scope.invalid", 12345, channel=2, timeout=0.05) as scope:
            with self.assertRaises(TimeoutError):
                scope.waveform()
        self.assertIn(":ACQ2:STAT?", self.commands)
        self.assertNotIn(":ACQ2:MEM?", self.commands)

    def test_absolute_deadline_during_fragmented_read(self):
        with GDS3504("scope.invalid", 12345, channel=2, timeout=20) as scope:
            with patch(
                "Instruments.gds3504_eth.monotonic", side_effect=range(1000)
            ):
                with self.assertRaises(TimeoutError):
                    scope.waveform()

        self.assertIn(":ACQ2:MEM?", self.commands)

    def test_full_size_record_with_newline_bytes_and_clipping(self):
        self.record = (
            self.header.replace(b"Length,3", b"Length,25000")
            + b"#550000"
            + b"\x00\x0a" * 24999
            + b"\xff\x83\r\n"
        )
        with GDS3504("scope.invalid", 12345, channel=2) as scope:
            trace = scope.waveform()
            self.assertEqual(len(trace.data), 25000)
            self.assertTrue(trace.get_prop("clipped"))
