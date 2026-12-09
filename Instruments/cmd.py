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
    # {{{ Launch MWreflect before importing legacy command dependencies.
    # CODEX: NO -- this is a hacked carve-out for mwreflect NOT PERMITTED!!
    if len(sys.argv) > 1 and sys.argv[1] == "MWreflect":
        from Instruments.microwave_reflection_gui import main

        return main(*sys.argv[2:])
    # }}}
    import Instruments.instrument_control_server
    import Instruments.just_quit
    import SpinCore_pp
    import Instruments.microwave_tuning_gui
    import Instruments.nmr_signal_gui

    cmds = {
        "NMRsignal": Instruments.nmr_signal_gui.main,
        "MWtune": Instruments.microwave_tuning_gui.main,
        "server": Instruments.instrument_control_server.main,
        "quitServer": Instruments.just_quit.main,
        "setField": set_field,
        "calcVD": SpinCore_pp.calc_vdlist.print_tempo_vdlist,
    }
    if len(sys.argv) < 2 or sys.argv[1] not in cmds.keys():
        raise ValueError(
            "I don't know what you're talking about, the "
            "sub-commands are:\n\n\t" + "\n\t".join([*cmds, "MWreflect"])
        )
    elif len(sys.argv) == 2:
        cmds[sys.argv[1]]()
    elif len(sys.argv) > 2:
        cmds[sys.argv[1]](*sys.argv[2:])
