import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import types
import unittest
from unittest import mock
import test_minicircuits_ssg as source_tests
import test_gpib_eth_reflection as gpib_tests


class TestReflectionConnection(unittest.TestCase):
    def setUp(self):
        path = (
            Path(__file__).resolve().parents[2]
            / "Instruments/mwreflect_connection.py"
        )
        spec = importlib.util.spec_from_file_location("connection_test", path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.source = source_tests.TestMiniCircuitsSSG()
        self.source.setUp()
        self.addCleanup(self.source.doCleanups)
        self.config = types.ModuleType("Instruments.microwave_reflection_gui")
        self.config.PROLOGIX_IP = "test.invalid"
        self.config.PROLOGIX_PORT = 1234
        self.config.GIGATRONICS_ADDRESS = 13
        self.socket = mock.Mock()
        self.identity = b"GIGA-TRONICS,8541C,12345,3.00\r\n"
        self.socket.recv.side_effect = [b"Prologix 1.0\r\n", self.identity]
        for patcher in [
            mock.patch.dict(
                sys.modules,
                {
                    "Instruments": types.ModuleType("Instruments"),
                    self.config.__name__: self.config,
                    "Instruments.minicircuits_ssg": source_tests.driver,
                    "Instruments.gpib_eth": gpib_tests.driver,
                },
            ),
            mock.patch.object(
                gpib_tests.driver.socket, "socket", return_value=self.socket
            ),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.output = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))
        self.enterContext(contextlib.redirect_stderr(self.output))

    def test_identity_only_commands_and_rf_off_cleanup(self):
        """Check that the connection command identifies both devices, closes
        them with RF off, and sends no acquisition commands.
        """
        self.assertEqual(self.module.main(), 0)
        commands = [
            packet[2:].split(b"\x00", 1)[0].decode("ascii")
            for packet in self.source.usb.packets
        ]
        self.assertEqual(
            commands,
            [
                ":MN?",
                ":SN?",
                ":PWR:RF:OFF",
                ":PWR:RF?",
                ":FIRMWARE?",
                ":FREQ:MIN?",
                ":FREQ:MAX?",
                ":PWR:MIN?",
                ":PWR:MAX?",
                ":PWR:RF:OFF",
                ":PWR:RF?",
            ],
        )
        self.assertEqual(
            [call.args[0] for call in self.socket.send.call_args_list],
            [
                b"++mode 1\r",
                b"++ifc\r",
                b"++auto 0\r",
                b"++eoi 0\r",
                b"++ver\r",
                b"++addr 13\r",
                b"++eos 0\r",
                b"*IDN?\r",
                b"++read 10\r",
            ],
        )
        self.socket.close.assert_called_once()
        self.assertTrue(self.source.usb.closed)
        self.assertFalse(self.source.usb.rf)
        self.assertIn("PASS source", self.output.getvalue())
        self.assertIn("PASS meter", self.output.getvalue())

    def test_missing_configuration_opens_nothing(self):
        """Fail early when the meter address is missing so neither device is
        contacted with incomplete configuration.
        """
        self.config.PROLOGIX_IP = None
        self.assertEqual(self.module.main(), 1)
        self.source.hid.enumerate.assert_not_called()
        self.socket.connect.assert_not_called()

    def test_missing_source_still_checks_meter(self):
        """Check that a missing USB source still lets the diagnostic report
        whether the meter is reachable.
        """
        self.source.hid.enumerate.return_value = []
        self.assertEqual(self.module.main(), 1)
        self.assertIn("FAIL source", self.output.getvalue())
        self.assertIn("PASS meter", self.output.getvalue())

    def test_rf_shutdown_failure_is_not_reported_as_pass(self):
        """Simulate unconfirmed RF shutdown so the diagnostic cannot report the
        source as passing.
        """
        self.source.usb.replies[":PWR:RF?"] = "ON"
        self.assertEqual(self.module.main(), 1)
        self.assertNotIn("PASS source", self.output.getvalue())
        self.assertIn("RF shutdown is unconfirmed", self.output.getvalue())
        self.assertTrue(self.source.usb.closed)

    def test_wrong_meter_and_truncated_reply_fail_and_close(self):
        """Reject a wrong model, a measurement, or an incomplete identity and
        close the devices so unusable meter replies cannot pass.
        """
        for reply in [
            b"GIGA-TRONICS,8542C,12345,3.00\r\n",
            b"OTHER,8541C,12345,3.00\r\n",
            b"-9.999E+02\r\n",
            b"GIGA-TRONICS,8541C",
        ]:
            with self.subTest(reply=reply):
                self.socket.reset_mock()
                self.socket.recv.side_effect = (
                    [b"Prologix 1.0\r\n", reply]
                )
                self.assertEqual(self.module.main(), 1)
                self.socket.close.assert_called_once()
                self.assertTrue(self.source.usb.closed)

    def test_meter_timeout_reports_failure_and_closes(self):
        """Simulate a meter read timeout and check that the diagnostic reports
        failure and closes the connection.
        """
        self.socket.recv.side_effect = [b"Prologix 1.0\r\n", TimeoutError()]
        self.assertEqual(self.module.main(), 1)
        self.socket.close.assert_called_once()
        self.assertIn("FAIL meter", self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
