import sys
from pkgutil import resolve_name


def set_field(arg):
    """Set the XEPR field after checking the existing field limits."""
    from Instruments.XEPR_eth import xepr

    with xepr() as x:
        field = float(arg)
        print("About to set field to %f" % field)
        assert field < 3700, "are you crazy??? field is too high!"
        assert field > 3300, "are you crazy?? field is too low!"
        field = x.set_field(field)
        print("field set to ", field)


def cmd():
    """Dispatch the selected FLInst subcommand with its CLI arguments."""
    # {{{ Resolve the selected entry point at dispatch so command modules
    #     can have independent dependencies.
    cmds = {
        "NMRsignal": "Instruments.nmr_signal_gui:main",
        "MWtune": "Instruments.microwave_tuning_gui:main",
        "server": "Instruments.instrument_control_server:main",
        "quitServer": "Instruments.just_quit:main",
        "setField": f"{__name__}:set_field",
        "calcVD": "SpinCore_pp.calc_vdlist:print_tempo_vdlist",
        "MWreflect": "Instruments.microwave_reflection_gui:main",
    }
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        raise ValueError(
            "I don't know what you're talking about, the "
            "sub-commands are:\n\n\t" + "\n\t".join(cmds)
        )
    resolve_name(cmds[sys.argv[1]])(*sys.argv[2:])
    # }}}
