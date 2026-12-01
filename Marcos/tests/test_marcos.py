"""Lifecycle tests with no board access."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from Marcos.marcos import Marcos, main


def response(data):
    return [128, 1, 0, 65541, data, {}]


class MarcosTests(unittest.TestCase):
    def setUp(self):
        self.board = Marcos()
        self.comms = Mock(close_server_pkt=2)
        self.board._comms = self.comms
        self.comms.command.return_value = (
            response({"are_you_real": "hardware", "halt_and_reset": True}),
            {},
        )
        self.comms.send_packet.return_value = response({})
        self.run = self.enterContext(patch("Marcos.marcos.subprocess.run"))
        self.run.return_value = subprocess.CompletedProcess(
            [], 0, "redpitaya", ""
        )
        self.connect = self.enterContext(
            patch("Marcos.marcos.socket.create_connection")
        )
        self.enterContext(patch("Marcos.marcos.time.sleep"))
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))

    def test_start_order_and_transport_options(self):
        events = []

        def run(args, **kwargs):
            self.assertFalse(kwargs["check"])
            self.assertGreater(kwargs["timeout"], 0)
            if args[0] == "ssh":
                for option in (
                    "BatchMode=yes",
                    "LogLevel=ERROR",
                    "ConnectTimeout=5",
                ):
                    self.assertIn(option, args)
                events.append(args[-1])
                code = 1 if args[-1] == "killall marcos_server" else 0
            else:
                events.append("bitstream")
                self.assertEqual(
                    args, ["./copy_bitstream.sh", self.board.ip, "rp-122"]
                )
                self.assertEqual(
                    kwargs["cwd"], self.board.pack / "marcos_extras"
                )
                wrappers = Path(kwargs["env"]["PATH"].split(":")[0])
                for name in ("ssh", "scp"):
                    script = (wrappers / name).read_text()
                    self.assertIn("LogLevel=ERROR", script)
                    self.assertIn("BatchMode=yes", script)
                code = 0
            return subprocess.CompletedProcess(args, code, "redpitaya", "")

        self.run.side_effect = run
        self.comms.command.side_effect = lambda *args: (
            events.append("confirm") or response({"are_you_real": "hardware"}),
            {},
        )
        self.board.start()
        self.assertEqual(
            events,
            [
                "uname -n",
                "killall marcos_server",
                "bitstream",
                "nohup ~/marcos_server > /tmp/marcos_server.log 2>&1 &",
                "confirm",
            ],
        )
        self.assertIn("1.0.5", self.output.getvalue())
        self.assertIsNone(self.board.sock)

    def test_bitstream_failure_never_starts_server(self):
        self.run.side_effect = [
            subprocess.CompletedProcess([], 0, "redpitaya", ""),
            subprocess.CompletedProcess([], 1, "", ""),
            subprocess.CompletedProcess([], 2, "", "load failed"),
        ]
        with self.assertRaisesRegex(RuntimeError, "load failed"):
            self.board.start()
        self.assertEqual(self.run.call_count, 3)
        self.connect.assert_not_called()

    def test_masked_transport_failure_never_starts_server(self):
        def run(args, **kwargs):
            if args[0] == "./copy_bitstream.sh":
                tmp = Path(kwargs["env"]["PATH"].split(":")[0])
                (tmp / "failed").write_text("scp")
            return subprocess.CompletedProcess(args, 0, "", "")

        self.run.side_effect = run
        with self.assertRaisesRegex(RuntimeError, "transport failed"):
            self.board.start()
        self.assertEqual(self.run.call_count, 3)

    def test_ssh_auth_failure_stops_before_kill(self):
        self.run.return_value = subprocess.CompletedProcess(
            [], 255, "", "Permission denied"
        )
        with self.assertRaisesRegex(RuntimeError, "ssh-copy-id"):
            self.board.start()
        self.assertEqual(self.run.call_count, 1)

    def test_kill_error_stops_before_bitstream(self):
        self.run.side_effect = [
            subprocess.CompletedProcess([], 0, "redpitaya", ""),
            subprocess.CompletedProcess([], 2, "", "kill failed"),
        ]
        with self.assertRaisesRegex(RuntimeError, "kill failed"):
            self.board.start()
        self.assertEqual(self.run.call_count, 2)

    def test_quit_halts_before_close_and_checks_process(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "")
        self.board.quit()
        calls = self.comms.mock_calls
        self.assertEqual(calls[0].args[0], {"halt_and_reset": 0})
        self.assertEqual(calls[1].args, ({}, 0))
        self.assertEqual(calls[1].kwargs, {"command": 2})
        self.assertEqual(calls[2][0], "send_packet")
        self.assertEqual(self.run.call_args.args[0][-1], "pgrep marcos_server")
        self.connect.return_value.close.assert_called_once()

    def test_halt_false_retries(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "")
        self.comms.command.side_effect = [
            (response({"halt_and_reset": False}), {}),
            (response({"halt_and_reset": True}), {}),
        ]
        self.board.quit()
        self.assertEqual(self.comms.command.call_count, 2)

    def test_halt_error_does_not_close_or_poweroff(self):
        self.comms.command.return_value = (
            response({}),
            {"errors": ["halt failed"]},
        )
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "")
        with self.assertRaisesRegex(
            RuntimeError, "halt could not be confirmed"
        ):
            self.board.poweroff()
        self.comms.send_packet.assert_not_called()
        self.assertFalse(
            any(c.args[0][-1] == "poweroff" for c in self.run.call_args_list)
        )

    def test_forced_stop_is_verified(self):
        with patch.object(
            self.board, "_wait_stopped", side_effect=[False, True]
        ):
            self.board.quit()
        self.assertEqual(
            self.run.call_args.args[0][-1], "killall marcos_server"
        )
        self.assertIn("forced stop", self.output.getvalue())

    def test_forced_stop_without_halt_is_not_reported_as_safe(self):
        self.connect.side_effect = TimeoutError("busy server")
        with patch.object(
            self.board, "_wait_stopped", side_effect=[False, True]
        ):
            with self.assertRaisesRegex(
                RuntimeError, "sequence may still be running"
            ):
                self.board.quit()
        self.assertNotIn("board is still on", self.output.getvalue())

    def test_already_stopped(self):
        self.connect.side_effect = ConnectionRefusedError()
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "")
        self.board.quit()
        self.comms.command.assert_not_called()
        self.assertEqual(self.run.call_count, 1)

    def test_status_only_queries(self):
        self.board.status()
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.run.call_args.args[0][-1], "uname -n")
        self.comms.command.assert_called_once_with(
            {"are_you_real": 0}, self.connect.return_value
        )
        self.comms.send_packet.assert_not_called()

    def test_status_checks_server_even_if_ssh_fails(self):
        self.run.return_value = subprocess.CompletedProcess(
            [], 255, "", "unreachable"
        )
        self.board.status()
        self.comms.command.assert_called_once()
        self.assertIn("hardware", self.output.getvalue())

    def test_status_refused_vs_timeout(self):
        for exc, text in [
            (ConnectionRefusedError(), "not running"),
            (TimeoutError(), "unavailable"),
        ]:
            with self.subTest(exc=exc):
                self.output.truncate(0)
                self.output.seek(0)
                self.connect.side_effect = exc
                self.board.status()
                self.assertIn(text, self.output.getvalue())

    def test_simulation_does_not_pass_hardware_start(self):
        self.comms.command.return_value = (
            response({"are_you_real": "simulation"}),
            {},
        )
        with self.assertRaisesRegex(RuntimeError, "Expected hardware"):
            self.board.start()

    def test_poweroff_order(self):
        events = []
        with patch.object(
            self.board, "quit", side_effect=lambda: events.append("quit")
        ):
            self.run.side_effect = lambda args, **kw: (
                events.append(args[-1])
                or subprocess.CompletedProcess(args, 0, "", "")
            )
            self.board.poweroff()
        self.assertEqual(events, ["quit", "poweroff"])
        self.assertIn(
            "Wait until the red LED stops blinking", self.output.getvalue()
        )

    def test_unknown_action(self):
        with self.assertRaisesRegex(
            ValueError, "start.*quit.*status.*poweroff"
        ):
            main("invalid")
        self.run.assert_not_called()

    def test_config_defaults_and_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("Marcos.marcos.configparser.ConfigParser.read"):
                self.assertEqual(Marcos().ip, "192.168.2.4")
            config = Path(directory) / "active.ini"
            config.write_text(
                "[network_params]\nsdr_ip=192.168.2.9\nsdr_device=rp-125\nmarcos_pack_path=~/custom\n"
            )
            original = __import__("configparser").ConfigParser.read
            with patch(
                "Marcos.marcos.configparser.ConfigParser.read",
                lambda obj, path: original(obj, config),
            ):
                board = Marcos()
                self.assertEqual(board.ip, "192.168.2.9")
                self.assertEqual(board.device, "rp-125")
                self.assertEqual(board.pack, Path("~/custom").expanduser())
                self.assertEqual(
                    Marcos(sdr_ip="192.168.2.8").ip, "192.168.2.8"
                )

    def test_context_only_closes_socket(self):
        with self.board:
            self.board._connect()
        self.connect.return_value.close.assert_called_once()
        self.run.assert_not_called()
        self.comms.command.assert_not_called()

    def test_subprocess_timeout_is_clear(self):
        self.run.side_effect = subprocess.TimeoutExpired("ssh", 15)
        with self.assertRaisesRegex(RuntimeError, "Internet Sharing"):
            self.board.start()


class ImportTests(unittest.TestCase):
    def test_cli_dispatch_without_optional_dependencies(self):
        code = """
import sys
for name in ("SpinCore_pp", "pyspecdata", "vxi11", "PyQt5", "serial"):
    sys.modules[name] = None
from unittest.mock import patch
from Instruments.cmd import cmd
sys.argv = ["FLInst", "marcos", "status"]
with patch("Marcos.marcos.main") as main:
    cmd()
    main.assert_called_once_with("status")
"""
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class LoaderTransportTests(unittest.TestCase):
    def test_loader_failure_cannot_be_hidden_by_later_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            extras = root / "marcos_extras"
            extras.mkdir()
            loader = extras / "copy_bitstream.sh"
            loader.write_text(
                "#!/bin/sh\n"
                'scp marcos_fpga_rp-122.bit.bin "root@$1:/tmp/bit"\n'
                'ssh "root@$1" "true"\n'
            )
            loader.chmod(0o700)
            ssh = root / "real-ssh"
            ssh.write_text("#!/bin/sh\nexit 0\n")
            ssh.chmod(0o700)
            scp = root / "real-scp"
            scp.write_text("#!/bin/sh\nexit 1\n")
            scp.chmod(0o700)
            board = Marcos(marcos_pack_path=root)
            with patch(
                "Marcos.marcos.shutil.which",
                side_effect=lambda name: str(root / ("real-" + name)),
            ):
                with self.assertRaisesRegex(RuntimeError, "transport failed"):
                    board._load_bitstream()


if __name__ == "__main__":
    unittest.main()
