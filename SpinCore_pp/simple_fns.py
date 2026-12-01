def get_integer_sampling_intervals(SW_kHz, time_per_segment_ms):
    """Calculate the actual SW the SpinCore uses based on the digitization rate
    and use that value to calculate the number of points

    Parameters
    ==========
    SW_kHz: float
        Desired SW in kHz
    time_per_segment_ms: float
        Time per segment in ms

    Returns
    =======
    nPoints: float
        Number of points per transient
    actual_SW_kHz: float
        The rounded integral decimation the the SpinCore will use for the SW.
    new_time_per_segment_ms: float
        Calculated time per segment based on the integral number
        of samples from the rounded integral decimation.
        Note that a "segment" is either a transient or
        for stroboscopic acquisition (like a CPMG),
        it's a piece of the acquisition (e.g. an echo during the CPMG)
    """
    import math
    from .SpinCore_pp import _backend

    if (
        not math.isfinite(SW_kHz)
        or SW_kHz <= 0
        or not math.isfinite(time_per_segment_ms)
        or time_per_segment_ms <= 0
    ):
        raise ValueError(
            "Spectral width and acquisition time must be positive"
        )
    if _backend == "usb":
        # SpinAPI's default FIR decimates by 8 and needs at least 70 CIC
        # clocks per input sample (131 taps / 2 + 5, integer arithmetic).
        decimation = max(70, math.floor(75000 / SW_kHz / 8 + 0.5))
        if decimation > 1048575:
            raise ValueError("Spectral width exceeds SP7P decimation range")
        actual_SW_kHz = 75000 / (8 * decimation)
    else:
        actual_SW_kHz = 75e6 / round(75e6 / SW_kHz / 1e3) / 1e3
    nPoints = int(time_per_segment_ms * actual_SW_kHz + 0.5)
    if nPoints < 1:
        raise ValueError("Acquisition must contain at least one point")
    new_time_per_segment_ms = nPoints / actual_SW_kHz
    return nPoints, actual_SW_kHz, new_time_per_segment_ms
