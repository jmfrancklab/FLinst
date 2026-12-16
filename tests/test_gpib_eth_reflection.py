import importlib.util
import pathlib
import unittest
from unittest import mock

path = pathlib.Path(__file__).resolve().parents[1] / "Instruments/gpib_eth.py"
spec = importlib.util.spec_from_file_location("gpib_eth", path)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class TestReflectionTransport(unittest.TestCase):
    def test_connection_timeout_and_failed_open_cleanup(self):
        sock = mock.Mock()
        sock.connect.side_effect = TimeoutError("unreachable")
        with mock.patch.object(driver.socket, "socket", return_value=sock):
            with self.assertRaises(ValueError):
                driver.prologix_connection("test.invalid", timeout=5)
        sock.settimeout.assert_called_once_with(5)
        sock.close.assert_called_once()

    def test_failed_controller_identification_closes_socket(self):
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

    def test_complete_line_never_returns_a_numeric_tcp_fragment(self):
        self.connection.socket.recv.side_effect = [
            bytes([x]) for x in b"-1.2345E+01\r\n"
        ]
        self.assertEqual(self.meter.readline(complete=True), "-1.2345E+01")
        self.connection.socket.sendall.assert_called_once_with(b"++read 10\r")

    def test_incomplete_line_disconnect_timeout_and_length_limit(self):
        for chunks, error in [
            ([b"1", b""], ConnectionError),
            ([b"1", TimeoutError()], TimeoutError),
            ([b"1"] * 1024, ValueError),
        ]:
            with self.subTest(error=error):
                self.connection.socket.recv.side_effect = chunks
                with self.assertRaises(error):
                    self.meter.readline(complete=True)

    def test_slow_fragments_cannot_extend_the_total_deadline(self):
        self.connection.socket.recv.return_value = b"1"
        with mock.patch.object(
            driver.time, "monotonic", side_effect=[0, 1, 6]
        ):
            with self.assertRaises(TimeoutError):
                self.meter.readline(complete=True)
        self.connection.socket.recv.assert_called_once_with(1)
        self.assertEqual(
            self.connection.socket.settimeout.call_args.args, (5,)
        )

    def test_legacy_readline_remains_unchanged(self):
        self.connection.socket.recv.return_value = b"-12.345\r\n"
        self.assertEqual(self.meter.readline(), "-12.345")
        self.connection.socket.recv.assert_called_once_with(1024)
        self.connection.socket.send.assert_called_once_with(b"++read 10\r")


if __name__ == "__main__":
    unittest.main()
