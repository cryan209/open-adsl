"""G.992.1 Annex B, ADSL over ISDN. Frequencies in Hz, levels in dBm/Hz."""
import math

PILOT = 96
UPSTREAM = tuple(range(33, 64))
DOWNSTREAM = tuple(range(65, 256))  # Bench FDM choice
CUTBACK = tuple(range(36, 48))       # B.3.3 permits 12 consecutive bins in 36..51
C_MSG = (75, 91)
R_MSG = (44, 49)


def power_cutback(dbm):
    """Table B.5. Use the tabulated upper bounds including the low-power rows."""
    return max(0, min(6, math.floor(dbm / 1.5) + 1))


def mask(side, frequency, code="2B1Q"):
    """Figures B.1 and B.4. None in the splitter-dependent transition band."""
    low, transition = {"2B1Q": (50, 80), "4B3T": (70, 90)}[code]
    high, peak, slope, stop = {"C": (1104, -36.5, 36, 3093),
                               "R": (276, -34.5, 48, 614)}[side]
    f = frequency / 1000
    if f <= low or f >= stop:
        return -90.0
    if f <= transition:
        return -90 + 12 * math.log2(f / low)
    if f < 138:
        return None
    if f <= high:
        return peak
    return peak - slope * math.log2(f / high)


def window_limit(side, start_hz):
    """Maximum dBm in a 1 MHz window beginning at start_hz, Figures B.1/B.4."""
    f = start_hz / 1000
    start, end, base, slope, reference = {"C": (3093, 4545, -36.5, 36, 1104),
                                          "R": (1221, 1630, -90, 48, 1221)}[side]
    if f < start:
        return None
    return -50 if f >= end else base - slope * math.log2(f / reference) + 60
