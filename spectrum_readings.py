"""G.992.1 steady-state spectrum measurements beyond the simulated DAC.

Accept analyser readings at the actual resolution bandwidth, including
sliding-window power. Do not infer out-of-band power from baseband FFT bins.
"""
import math

import annex_b
import psd
from splitter_readings import band, number


def window_limit(side, start_hz):
    """Figures A.1–A.3 and B.1/B.4 have the same 1 MHz window requirements."""
    return annex_b.window_limit(side, start_hz)


def _worst(label, samples, limit):
    margins = [(limit(f) - v, f) for f, v in samples.items() if limit(f) is not None]
    if not margins:
        raise ValueError(f"{label}: no measurements with defined limits")
    _, frequency = min(margins)
    return (f"{label} at {frequency:g} Hz", samples[frequency], None, limit(frequency))


def checks(m):
    """One steady-state transmit direction and one power cutback setting."""
    side, annex = m["side"], m["annex"]
    if side not in ("C", "R") or annex not in ("A", "B", "C"):
        raise ValueError("expected annex A/B/C and transmitter C/R")
    cutback = m.get("n_pcb", 0)
    if type(cutback) is not int or not 0 <= cutback <= (6 if side == "C" else 0):
        raise ValueError("invalid downstream power cutback")
    reduced = m.get("reduced_next", False)
    if type(reduced) is not bool or (reduced and (side != "C" or annex == "B")):
        raise ValueError("reduced NEXT applies only to Annex A/C downstream")
    if annex == "C" and side == "C" and "reduced_next" not in m:
        raise ValueError("specify reduced_next according to C-MSG1 bit 16")
    code = m.get("line_code", "2B1Q")
    if code not in ("2B1Q", "4B3T"):
        raise ValueError("invalid ISDN line code")
    rules = psd.Rules(side, cutback, reduced, annex)
    low, high = rules.band
    start, flat = (3093000, 4545000) if side == "C" else (1221000, 1630000)
    floor = 3093000 if side == "C" else (614000 if annex == "B" else 307000)
    out = []

    def peak(f):
        if annex == "B":
            value = annex_b.mask(side, f, code)
        else:
            value = -97.5 if f <= 4000 else psd.mask(side, f, reduced)
        if low <= f <= high:
            return min(value, rules.passband_peak)
        if side == "C" and high < f < floor and annex != "B":
            # A.1.2.2.2 starts at the cut-back passband edge.
            return max(-90., min(value, rules.passband_peak - 36 * math.log2(f / high)))
        return value

    def low_band(key, high):
        table = m[key]
        if not isinstance(table, dict) or not table:
            raise ValueError(f"{key}: no low-band readings")
        first = min(map(float, table))
        if first > (50000 if annex == "B" else 4000):
            raise ValueError(f"{key}: missing low-frequency stop band")
        return band(m, key, first, high)

    if annex == "B":
        edge = 80000 if code == "2B1Q" else 90000
        out.append(_worst("ISDN port PSD (dBm/Hz)", low_band("isdn_dbm_hz", edge), peak))
    else:
        out.append(("POTS band power (dBrn)", number(m["voice_dbrn"], "voice_dbrn"), None, 15))
    spectrum = low_band("peak_dbm_hz", low)
    for a, b in ((low, high), (high, floor), (floor, 11040000)):
        spectrum.update(band(m, "peak_dbm_hz", a, b))
    out.append(_worst("Line PSD (dBm/Hz)", spectrum, peak))
    windows = {}
    for a, b in ((start, flat), (flat, 11040000)):
        windows.update(band(m, "window_dbm", a, b))
    out.append(_worst("1 MHz power (dBm)", windows, lambda f: window_limit(side, f)))
    delay = band(m, "group_delay_us", low, high)
    out.extend([
        ("Passband group delay spread (µs)", max(delay.values()) - min(delay.values()), None, 50),
        ("Average used PSD (dBm/Hz)", number(m["average_dbm_hz"], "average_dbm_hz"), None, rules.nominal),
        ("Aggregate power (dBm)", number(m["aggregate_dbm"], "aggregate_dbm"), None, rules.max_aggregate),
    ])
    return out
