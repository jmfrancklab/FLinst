from importlib import import_module
import sys


def set_field(arg):
    from Instruments.XEPR_eth import xepr

    with xepr() as x:
        field = float(arg)
        print("About to set field to %f" % field)
        assert field < 3700, "are you crazy??? field is too high!"
        assert field > 3300, "are you crazy?? field is too low!"
        field = x.set_field(field)
        print("field set to ", field)


def cmd():
    cmds = {
        "NMRsignal": ("Instruments.nmr_signal_gui", "main"),
        "MWtune": ("Instruments.microwave_tuning_gui", "main"),
        "server": ("Instruments.instrument_control_server", "main"),
        "quitServer": ("Instruments.just_quit", "main"),
        "setField": (__name__, "set_field"),
        "calcVD": ("SpinCore_pp.calc_vdlist", "print_tempo_vdlist"),
        "marcos": ("Marcos.marcos", "main"),
    }
    if len(sys.argv) < 2 or sys.argv[1] not in cmds.keys():
        raise ValueError(
            "I don't know what you're talking about, the "
            "sub-commands are:\n\n\t" + "\n\t".join(cmds.keys())
        )
    module, name = cmds[sys.argv[1]]
    if sys.argv[1] != "marcos":
        from Instruments import _load_instruments

        _load_instruments()
    getattr(import_module(module), name)(*sys.argv[2:])
