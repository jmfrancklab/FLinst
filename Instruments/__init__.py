"""Instrument exports, loaded on first use so the CLI can run alone."""

__all__ = [
    "SerialInstrument",
    "GDS_scope",
    "AFG",
    "Bridge12",
    "instrument_control",
    "channel_property",
    "HP8672A",
    "HP6623A",
    "gigatronics",
    "prologix_connection",
    "logobj",
    "LakeShore475",
    "adjust_main_field",
    "ramp_field",
    "genesys",
    "inst_dict_property",
    "ShimDictMapping",
]


def _load_instruments():
    """Load the original instrument exports together, preserving their API."""
    from .serial_instrument import SerialInstrument
    from .gds import GDS_scope
    from .afg import AFG
    from .bridge12 import Bridge12
    from .instrument_control import instrument_control
    from .channel_property import channel_property
    from .HP8672A import HP8672A
    from .HP6623A import HP6623A
    from .gigatronics import gigatronics
    from .gpib_eth import prologix_connection
    from .logobj import logobj
    from .hall_probe import LakeShore475
    from .field_feedback import adjust_main_field, ramp_field
    from .genesys import genesys
    from .inst_dict_property import inst_dict_property
    from .shim_current_mapping import ShimDictMapping

    globals().update(
        {
            "SerialInstrument": SerialInstrument,
            "GDS_scope": GDS_scope,
            "AFG": AFG,
            "Bridge12": Bridge12,
            "instrument_control": instrument_control,
            "channel_property": channel_property,
            "HP8672A": HP8672A,
            "HP6623A": HP6623A,
            "gigatronics": gigatronics,
            "prologix_connection": prologix_connection,
            "logobj": logobj,
            "LakeShore475": LakeShore475,
            "adjust_main_field": adjust_main_field,
            "ramp_field": ramp_field,
            "genesys": genesys,
            "inst_dict_property": inst_dict_property,
            "ShimDictMapping": ShimDictMapping,
        }
    )


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    _load_instruments()
    return globals()[name]
