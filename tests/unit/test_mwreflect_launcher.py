import builtins
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest import mock


class TestCommandLauncher(unittest.TestCase):
    def setUp(self):
        self.package = types.ModuleType("Instruments")
        self.package.__path__ = []
        self.modules = {"Instruments": self.package}
        for name in [
            "instrument_control_server",
            "just_quit",
            "microwave_tuning_gui",
            "nmr_signal_gui",
            "microwave_reflection_gui",
            "XEPR_eth",
        ]:
            module = types.ModuleType("Instruments." + name)
            module.main = mock.Mock()
            setattr(self.package, name, module)
            self.modules[module.__name__] = module
        spincore = types.ModuleType("SpinCore_pp")
        spincore.calc_vdlist = types.SimpleNamespace(
            print_tempo_vdlist=mock.Mock()
        )
        self.modules["SpinCore_pp"] = spincore
        self.xepr = mock.MagicMock()
        self.modules["Instruments.XEPR_eth"].xepr = self.xepr
        patcher = mock.patch.dict(sys.modules, self.modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        path = Path(__file__).resolve().parents[2] / "Instruments/cmd.py"
        spec = importlib.util.spec_from_file_location("flinst_cmd_test", path)
        self.command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.command)

    def test_reflection_does_not_import_legacy_command_dependencies(self):
        """Start MWreflect with legacy command dependencies unavailable so the
        standalone launcher can run without them.
        """
        original_import = builtins.__import__

        def checked_import(name, *args, **kwargs):
            if name == "SpinCore_pp" or name in [
                "Instruments.instrument_control_server",
                "Instruments.just_quit",
                "Instruments.microwave_tuning_gui",
                "Instruments.nmr_signal_gui",
                "Instruments.XEPR_eth",
            ]:
                raise AssertionError(f"Unrelated import: {name}")
            return original_import(name, *args, **kwargs)

        with (
            mock.patch("builtins.__import__", side_effect=checked_import),
            mock.patch.object(sys, "argv", ["FLInst", "MWreflect"]),
        ):
            self.command.cmd()
        self.package.microwave_reflection_gui.main.assert_called_once_with()

    def test_legacy_command_names_and_argument_forwarding_are_preserved(self):
        """Invoke the legacy subcommands and check that the dispatcher still
        forwards their arguments as before.
        """
        for command, handler in [
            ("NMRsignal", self.package.nmr_signal_gui.main),
            ("MWtune", self.package.microwave_tuning_gui.main),
            ("server", self.package.instrument_control_server.main),
            ("quitServer", self.package.just_quit.main),
            (
                "calcVD",
                self.modules["SpinCore_pp"].calc_vdlist.print_tempo_vdlist,
            ),
        ]:
            with self.subTest(command=command):
                with mock.patch.object(sys, "argv", ["FLInst", command]):
                    self.command.cmd()
                handler.assert_called_once_with()
                handler.reset_mock()
                with mock.patch.object(
                    sys, "argv", ["FLInst", command, "arg"]
                ):
                    self.command.cmd()
                handler.assert_called_once_with("arg")
        self.package.microwave_reflection_gui.main.assert_not_called()

    def test_set_field_keeps_its_limits_and_context_managed_connection(self):
        """Verify that the field command retains its bounds and closes its
        connection through the context manager.
        """
        with mock.patch.object(sys, "argv", ["FLInst", "setField", "3500"]):
            self.command.cmd()
        instrument = self.xepr.return_value.__enter__.return_value
        instrument.set_field.assert_called_once_with(3500.0)
        for value in ["3300", "3700"]:
            with (
                self.subTest(value=value),
                mock.patch.object(sys, "argv", ["FLInst", "setField", value]),
                self.assertRaises(AssertionError),
            ):
                self.command.cmd()
        self.assertEqual(self.xepr.return_value.__exit__.call_count, 3)

    def test_missing_or_unknown_command_lists_old_and_new_choices(self):
        """Check that missing and unknown commands list all available choices
        so users can recover from an invalid invocation.
        """
        for arguments in [["FLInst"], ["FLInst", "unknown"]]:
            with (
                self.subTest(arguments=arguments),
                mock.patch.object(sys, "argv", arguments),
                self.assertRaises(ValueError) as error,
            ):
                self.command.cmd()
            for name in [
                "NMRsignal",
                "MWtune",
                "server",
                "quitServer",
                "setField",
                "calcVD",
                "MWreflect",
            ]:
                self.assertIn(name, str(error.exception))


if __name__ == "__main__":
    unittest.main()
