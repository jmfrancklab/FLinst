import importlib.util
import pathlib
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "gpib_eth",
    pathlib.Path(__file__).resolve().parents[2] / "Instruments/gpib_eth.py",
)
# SINGLE_USE_EXCEPTION Used by tests after loading the module.
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class TestReflectionTransport(unittest.TestCase):
    def test_failed_connection_closes_socket(self):
        """Simulate a failed TCP connection and check that opening it releases
        the socket.
        """
        sock = mock.Mock()
        sock.connect.side_effect = OSError("unreachable")
        with mock.patch.object(driver.socket, "socket", return_value=sock):
            with self.assertRaises(ValueError):
                driver.prologix_connection("test.invalid")
        sock.close.assert_called_once()

    def test_failed_controller_identification_closes_socket(self):
        """Reject a device that fails Prologix identification and release its
        socket.
        """
        sock = mock.Mock()
        sock.recv.return_value = b"Not a controller"
        with mock.patch.object(driver.socket, "socket", return_value=sock):
            with self.assertRaises(RuntimeError):
                driver.prologix_connection("test.invalid")
        sock.close.assert_called_once()

    def setUp(self):
        self.connection = driver.prologix_connection.__new__(
            driver.prologix_connection
        )
        self.connection.socket = mock.Mock()
        self.connection.current_address = 13
        self.connection.current_eos = 0
        self.connection.requested_ip = "test.invalid"
        self.meter = driver.gpib_eth(self.connection, 13)

    def test_legacy_readline_remains_unchanged(self):
        """Check that a GPIB line request sends the controller command and
        strips the terminator so callers receive just the reply.
        """
        self.connection.socket.recv.return_value = b"-12.345\r\n"
        self.assertEqual(self.meter.readline(), "-12.345")
        self.connection.socket.recv.assert_called_once_with(1024)
        self.connection.socket.send.assert_called_once_with(b"++read 10\r")


if __name__ == "__main__":
    unittest.main()
