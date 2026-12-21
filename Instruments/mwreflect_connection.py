"""Check MWreflect instrument identities with RF off and no acquisition."""

import traceback


def meter_identity(ip, port, address):
    from Instruments.gpib_eth import prologix_connection, gpib_eth

    # {{{ Query identity only. The Gigatronics constructor also selects
    #     free-running measurements and dBm, so use its transport here.
    #     Existing Prologix setup includes interface clear (++ifc).
    with prologix_connection(ip, port, timeout=5) as controller:
        with gpib_eth(controller, address) as meter:
            meter.write("*IDN?")
            identity = meter.readline(complete=True)
            fields = [x.strip().upper() for x in identity.split(",")]
            if (
                len(fields) != 4
                or fields[0] not in ["GIGA-TRONICS", "GIGATRONICS"]
                or fields[1] != "8541C"
            ):
                raise ValueError(f"Expected Gigatronics 8541C: {identity!r}")
    # }}}
    return identity


def main():
    """Report source and meter identity and return a process exit status."""
    # {{{ Reuse the GUI's active.ini configuration without creating a window.
    from Instruments.microwave_reflection_gui import (
        PROLOGIX_IP,
        PROLOGIX_PORT,
        GIGATRONICS_ADDRESS,
    )

    if (
        not isinstance(PROLOGIX_IP, str)
        or not PROLOGIX_IP.strip()
        or type(PROLOGIX_PORT) is not int
        or not 1 <= PROLOGIX_PORT <= 65535
        or type(GIGATRONICS_ADDRESS) is not int
        or not 0 <= GIGATRONICS_ADDRESS <= 30
    ):
        print("FAIL: Configure [network_params] in active.ini.")
        return 1
    # }}}

    failed = False
    try:
        from Instruments.minicircuits_ssg import MiniCircuitsSSG

        with MiniCircuitsSSG() as source:
            identity = (
                f"{source.model}, serial {source.serial_number}, "
                f"firmware {source.firmware}"
            )
        print(f"PASS source: {identity}; RF off verified, USB closed.")
    except Exception as error:
        failed = True
        print("FAIL source: RF-off is not confirmed by this test.")
        traceback.print_exception(error)

    try:
        from Instruments.gpib_eth import prologix_connection, gpib_eth

        # {{{ Query identity only. The Gigatronics constructor also selects
        #     free-running measurements and dBm, so use its transport here.
        #     Existing Prologix setup includes interface clear (++ifc).
        with prologix_connection(PROLOGIX_IP, PROLOGIX_PORT) as controller:
            with gpib_eth(controller, GIGATRONICS_ADDRESS) as meter:
                meter.write("*IDN?")
                identity = meter.readline()
                fields = [x.strip().upper() for x in identity.split(",")]
                if (
                    len(fields) != 4
                    or fields[0] not in ["GIGA-TRONICS", "GIGATRONICS"]
                    or fields[1] != "8541C"
                ):
                    raise ValueError(
                        f"Expected Gigatronics 8541C: {identity!r}"
                    )
        # }}}
        print(f"PASS meter: {identity}; connection closed.")
    except Exception as error:
        failed = True
        print("FAIL meter connection/identification.")
        traceback.print_exception(error)
    print("No RF-on command or power measurement was requested.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
