"""G.996.1 test loops and crosstalk noise models for Annex F and G testing.

Loops are chains of two-port cable sections and open bridged taps between
100 Ω source and load (G.996.1 6.1). North American PIC cable uses the
70 °F R and L model of Table 5 with C = 51.56 nF/km; the European 0.4 mm
cable interpolates Table 7. Topologies follow Figures 9 and 10.

Noise PSDs are single-sided into 100 Ω, in W/Hz internally and dBm/Hz at
the interface (clause 7). Crosstalk counts follow Tables F.3-F.6 and the
noise columns of Tables G.1 and G.2.
"""
import bisect
import cmath
import math

# --- Cable ------------------------------------------------------------------

PIC = {  # Table 5: roc (Ω/km), ac, L0, L8 (µH/km), fm (kHz), b.
    24: (174.559, 0.05307, 617.295, 478.971, 553.76, 1.15298),
    26: (286.176, 0.14769620, 675.369, 488.952, 806.339, 0.929),
}
PIC_C = 51.56e-9            # F/km, constant with frequency; G negligible.

ETSI_04 = (  # Table 7, 0.4 mm PE: (kHz, R Ω/km, L mH/km); C = 50 nF/km.
    (0, 280.000, 0.587132), (2.5, 280.007, 0.587075), (10, 280.110, 0.586738),
    (20, 280.440, 0.586099), (30, 280.988, 0.585322), (40, 281.748, 0.584443),
    (50, 282.718, 0.583483), (100, 290.433, 0.577878), (150, 302.070, 0.571525),
    (200, 316.393, 0.564889), (250, 332.348, 0.558233), (300, 349.167, 0.551714),
    (350, 366.345, 0.545431), (400, 383.562, 0.539437), (450, 400.626, 0.533759),
    (500, 417.427, 0.528409), (550, 433.904, 0.523385), (600, 450.027, 0.518677),
    (650, 465.785, 0.514272), (700, 481.180, 0.510153), (750, 496.218, 0.506304),
    (800, 510.912, 0.502707), (850, 525.274, 0.499343), (900, 539.320, 0.496197),
    (950, 553.064, 0.493252), (1000, 566.521, 0.490494), (1050, 579.705, 0.487908),
    (1100, 592.628, 0.485481))
ETSI_04_C = 50e-9


def primary(cable, f):
    """R (Ω/km), L (H/km), C (F/km), G (S/km) at f Hz."""
    if cable in PIC:
        roc, ac, l0, l8, fm, b = PIC[cable]
        xb = (f / 1000 / fm) ** b
        return (roc ** 4 + ac * f * f) ** 0.25, (l0 + l8 * xb) / (1 + xb) * 1e-6, PIC_C, 0.0
    if cable == "0.4mm":
        k = f / 1000
        table = ETSI_04
        i = min(max(bisect.bisect(table, (k,)) - 1, 0), len(table) - 2)
        (f0, r0, l0), (f1, r1, l1) = table[i], table[i + 1]
        t = (k - f0) / (f1 - f0)
        return r0 + t * (r1 - r0), (l0 + t * (l1 - l0)) * 1e-3, ETSI_04_C, 0.0
    raise ValueError(f"unknown cable {cable!r}")


def _line(cable, metres, f):
    r, l, c, g = primary(cable, f)
    w = 2 * math.pi * f
    z, y = complex(r, w * l), complex(g, w * c)
    return cmath.sqrt(z * y) * metres / 1000, cmath.sqrt(z / y)


def _abcd(kind, cable, metres, f):
    gl, z0 = _line(cable, metres, f)
    if kind == "section":
        return (cmath.cosh(gl), z0 * cmath.sinh(gl), cmath.sinh(gl) / z0, cmath.cosh(gl))
    return (1, 0, cmath.tanh(gl) / z0, 1)        # Open bridged tap in shunt.


def _chain(p, q):
    a, b, c, d = p
    e, f, g, h = q
    return (a * e + b * g, a * f + b * h, c * e + d * g, c * f + d * h)


class Loop:
    """A test loop from the ATU-C to the ATU-R: ("section" | "tap", cable, metres)."""

    def __init__(self, name, parts):
        self.name, self.parts = name, tuple(parts)

    @property
    def length(self):
        """Working length in metres (sections only), the FEXT coupling path."""
        return sum(m for kind, _, m in self.parts if kind == "section")

    def gain(self, f, zs=100.0, zl=100.0):
        """Insertion gain: load voltage with the loop over that without it."""
        if f <= 0:
            f = 1.0
        m = (1, 0, 0, 1)
        for part in self.parts:
            m = _chain(m, _abcd(*part, f))
        a, b, c, d = m
        with_loop = zl / (a * zl + b + zs * (c * zl + d))
        return with_loop * (zs + zl) / zl

    def loss_db(self, f):
        return -20 * math.log10(abs(self.gain(f)))


def _s(cable, metres):
    return ("section", cable, metres)


def _t(cable, metres):
    return ("tap", cable, metres)


# Figure 9 (ATU-C on the left).
LOOPS = {
    "T#7": Loop("T#7", [_s(26, 4116)]),
    "T#9": Loop("T#9", [_s(26, 915), _t(26, 457), _s(26, 1829), _t(26, 457),
                        _s(26, 457), _t(26, 457)]),
    "T#13": Loop("T#13", [_s(26, 2744), _s(24, 610), _t(26, 457), _s(24, 152),
                          _t(26, 457), _s(24, 152)]),
    "C#4": Loop("C#4", [_s(26, 167), _t(26, 122), _s(26, 1905), _t(26, 244), _s(26, 244)]),
    "C#6": Loop("C#6", [_s(26, 2744)]),
    "C#7": Loop("C#7", [_s(24, 3262), _t(24, 244)]),
    "C#8": Loop("C#8", [_s(24, 3658)]),
    "Mid-C": Loop("Mid-C", [_s(26, 1829)]),
}


def etsi1(km):
    """ETSI loop #1 (Figure 10): X km of 0.4 mm PE cable; X = 0 is loop #0."""
    return Loop(f"ETSI-1 {km} km" if km else "ETSI-0", [_s("0.4mm", km * 1000)] if km else [])


# --- Crosstalk (clause 7) -----------------------------------------------------

def _sinc2(x):
    return 1.0 if x == 0 else (math.sin(math.pi * x) / (math.pi * x)) ** 2


def _xn(n):
    return 8.818e-14 * (n / 49) ** 0.6


def next_coupling(n, f):
    return _xn(n) * f ** 1.5


def fext_coupling(n, loop, f):
    """|H_FEXT|^2 = |H|^2 k l f^2 p, l in metres times p = 3.28 ft/m."""
    k = 8e-20 * (n / 49) ** 0.6
    return abs(loop.gain(f)) ** 2 * k * loop.length * 3.28 * f * f


def psd_dsl(f):
    """7.1: 80 kbaud 2B1Q basic-access DSL, 2nd-order Butterworth at 80 kHz."""
    f0, k = 80e3, 5 / 9 * 2.5 ** 2 / 135
    return k * 2 / f0 * _sinc2(f / f0) / (1 + (f / 80e3) ** 4)


def psd_hdsl(f):
    """7.2: 392 kbaud 2B1Q HDSL, 4th-order Butterworth at 196 kHz."""
    f0, k = 392e3, 5 / 9 * 2.7 ** 2 / 135
    return k * 2 / f0 * _sinc2(f / f0) / (1 + (f / 196e3) ** 8)


def psd_t1(f):
    """7.3: 1.544 Mbit/s AMI with shaping and coupling-transformer filters."""
    f0, vp, rl = 1.544e6, 3.6, 100.0
    if f <= 0:
        return 0.0
    return (vp * vp / rl * 2 / f0 * _sinc2(f / f0) * math.sin(math.pi * f / (2 * f0)) ** 2
            / (1 + (f / 3e6) ** 6) * f * f / (f * f + 40e3 ** 2))


def _adsl(f, k, f0, low_pass, alpha_lp, alpha_hp):
    lpf = low_pass ** alpha_lp / (f ** alpha_lp + low_pass ** alpha_lp)
    hpf = (f ** alpha_hp + 4000.0 ** alpha_hp) / (f ** alpha_hp + 25875.0 ** alpha_hp)
    return k * 2 / f0 * _sinc2(f / f0) * lpf * hpf


def psd_adsl_down(f):
    """7.4: G.992.1 downstream disturber, all subcarriers."""
    return _adsl(f, 0.1104, 2.208e6, 1.104e6, 36 / (10 * math.log10(2)),
                 57.5 / (10 * math.log10(25875 / 4000)))


def psd_adsl_up(f):
    """7.5: G.992.1 upstream disturber."""
    return _adsl(f, 0.02185, 276e3, 138e3, 24 / (10 * math.log10(181.125 / 138)),
                 59.5 / (10 * math.log10(25875 / 4000)))


def _log_interp(points, f):
    """dBm/Hz between (kHz, dBm/Hz) breakpoints, straight on log frequency."""
    k = max(f / 1000, points[0][0])
    for (f0, p0), (f1, p1) in zip(points, points[1:]):
        if k <= f1:
            return p0 + (p1 - p0) * math.log10(k / f0) / math.log10(f1 / f0)
    return points[-1][1]


ETSI_A = ((1, -100), (79.5, -100), (795, -140), (1500, -140))           # Table 22.
ETSI_A_TONES = (99, 207, 333, 387, 531, 603, 711, 801, 909, 981)         # Table 23, kHz.
ETSI_A_TONE_DBM = -70.0
ETSI_B = ((1, -80), (10, -100), (300, -100), (711, -115), (1500, -115))  # Table 24.


def euro_k_dbm(f):
    """7.8: -94 dBm/Hz from 135 to 260 kHz, +7 dB/decade below, -75 above, floor -140."""
    k = max(f, 1.0) / 1000
    if k < 135:
        shape = -94 - 7 * math.log10(135 / k)
    elif k <= 260:
        shape = -94.0
    else:
        shape = -94 - 75 * math.log10(k / 260)
    return max(-140.0, shape)


def w_to_dbm(w):
    return 10 * math.log10(w / 1e-3) if w > 0 else -math.inf


def dbm_to_w(dbm):
    return 1e-3 * 10 ** (dbm / 10)


AWGN_DBM = -140.0
HDSL_DSL_CALIBRATION_DB = -1.3   # 5.1.2.1: 100 Ω terminations instead of 135 Ω.
T1_ADJACENT_DB = -15.5           # 7.3: adjacent binder and non-collocation.


class Noise:
    """Composite noise at one receiver: crosstalk sources summed with AWGN.

    Each source is (kind, n): kind is one of "dsl-next", "hdsl-next",
    "t1-next", "adsl-down-next", "adsl-up-next", "adsl-down-fext",
    "adsl-up-fext", "etsi-a", "etsi-b", "euro-k"; n is the disturber count
    (ignored by the ETSI models). FEXT needs the loop.
    """

    def __init__(self, sources=(), loop=None, awgn_dbm=AWGN_DBM, level_db=0.0):
        self.sources, self.loop, self.awgn_dbm = tuple(sources), loop, awgn_dbm
        self.scale = 10 ** (level_db / 10)      # Whole composite, e.g. -4 dB in F.2.2.

    @property
    def tones(self):
        """Discrete interferers (Hz, W)."""
        if any(kind == "etsi-a" for kind, _ in self.sources):
            return tuple((k * 1000, dbm_to_w(ETSI_A_TONE_DBM) * self.scale) for k in ETSI_A_TONES)
        return ()

    def psd(self, f):
        """Continuous PSD in W/Hz at f Hz (tones excluded)."""
        total = dbm_to_w(self.awgn_dbm) if self.awgn_dbm is not None else 0.0
        cal = 10 ** (HDSL_DSL_CALIBRATION_DB / 10)
        for kind, n in self.sources:
            if kind == "dsl-next":
                total += psd_dsl(f) * next_coupling(n, f) * cal
            elif kind == "hdsl-next":
                total += psd_hdsl(f) * next_coupling(n, f) * cal
            elif kind == "t1-next":
                total += psd_t1(f) * next_coupling(n, f) * 10 ** (T1_ADJACENT_DB / 10)
            elif kind == "adsl-down-next":
                total += psd_adsl_down(f) * next_coupling(n, f)
            elif kind == "adsl-up-next":
                total += psd_adsl_up(f) * next_coupling(n, f)
            elif kind == "adsl-down-fext":
                total += psd_adsl_down(f) * fext_coupling(n, self.loop, f)
            elif kind == "adsl-up-fext":
                total += psd_adsl_up(f) * fext_coupling(n, self.loop, f)
            elif kind == "etsi-a":
                total += dbm_to_w(_log_interp(ETSI_A, f))
            elif kind == "etsi-b":
                total += dbm_to_w(_log_interp(ETSI_B, f))
            elif kind == "euro-k":
                total += dbm_to_w(euro_k_dbm(f))
            else:
                raise ValueError(f"unknown noise source {kind!r}")
        return total * self.scale


def integrate(psd, lo, hi, steps=20000):
    """Power in W of a W/Hz function from lo to hi Hz (midpoint rule)."""
    df = (hi - lo) / steps
    return sum(psd(lo + (i + 0.5) * df) for i in range(steps)) * df


# --- Impulse noise (clause 8) -------------------------------------------------

IMPULSE_STEP = 160e-9        # Tables 35 and 36: amplitudes in mV every 160 ns.
IMPULSE_1 = (
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0.959, -0.4795, -1.2787, -1.1188, -1.4385, -1.5984, -2.2377,
    -1.4385, 7.6721, 6.7131, -16.6229, -12.9467, 18.7008, 9.5902, -13.5861, -5.2746,
    -6.3934, -1.918, 23.0164, 3.9959, -23.4959, -3.1967, 4.3156, -3.0369, 10.709, 2.2377,
    -12.9467, 3.1967, 1.918, -9.9098, 5.5943, 5.9139, -6.7131, 2.3975, 1.2787, -8.4713,
    2.5574, 2.8771, -6.0738, 2.2377, 1.7582, -6.3934, 1.7582, 2.2377, -4.9549, 2.2377,
    1.7582, -5.5943, 1.4385, 2.3975, -3.6762, 1.4385, 0.4795, -5.7541, -0.4795, 0.3197,
    -3.3566, 2.3975, 2.3975, -3.1967, 0.7992, 0.6393, -3.5164, 1.1188, 1.7582, -2.3975,
    1.2787, 0.959, -3.3566, 0, 0.1598, -3.0369, 1.1188, 1.5984, -2.0779, 0.1598, 0.3197,
    -2.5574, 0.1598, 0.1598, -2.0779, 0.6393, 0.959, -1.7582, -0.1598, -0.6393, -3.0369,
    -0.3197, 0.4795, -1.4385, 0.4795, 0.1598, -1.7582, 0.1598, 0.4795, -1.2787, 0.7992,
    1.2787, -0.7992, 0, -0.3197, -2.2377, -1.1188, -0.7992, -1.5984, 0.1598, 0.4795, -0.959,
    0, -0.3197, -1.5984, 0, 0.4795, -0.7992, 0.4795, 0.7992, -0.959, -0.959, -0.4795,
    -0.6393, 0.4795, 1.1188, 0, 0, 0, 0, 0, 0, 0, 0, 0)
IMPULSE_2 = (
    0, 0, 0, 0, 0, 0, 0, 0, 0, -0.6404, 0.9606, 0.1601, -5.4433, -12.3276, -12.1675, 0,
    5.2832, 0.1601, -20.8128, -45.3078, -46.7487, -28.9778, -13.4483, 0.6404, 0.9606,
    -14.4089, -13.7685, -9.4458, -17.4507, -2.5616, 26.5763, 16.1699, -17.7709, -17.1305,
    13.6084, 27.0566, 18.0911, 14.2488, 5.6034, -8.165, 12.4877, 37.3029, 9.6059, -18.8916,
    5.1231, 22.2537, 1.1207, -0.9606, 20.4926, 14.2488, 0.6404, 15.5295, 18.8916, -3.8424,
    -3.0419, 11.6872, -0.3202, -7.5246, 13.4483, 18.4113, -0.4803, -3.0419, 9.766, 11.2069,
    4.0025, 0.6404, 0.6404, 1.7611, 3.3621, 5.6034, 7.8448, 2.5616, -4.6428, 0.6404,
    10.7266, 8.3251, 1.9212, 3.6823, 4.3227, 0.3202, 2.7217, 7.2044, 3.202, -2.7217,
    -1.4409, 1.2808, 1.4409, 0.8005, 0.1601, 0, 1.1207, 1.1207, 0.6404, 1.1207, 0.6404,
    -1.1207, -0.8005, 0.1601, -1.2808, -1.4409, 0.6404, 0.6404, -0.4803, -0.3202, -0.9606,
    -2.8818, -2.5616, -0.8005, -0.4803, -0.8005, -0.4803, -0.9606, -1.1207, -0.6404,
    -0.4803, -0.9606, -1.4409, -1.601, -1.2808, -0.9606, -0.9606, -1.2808, -1.1207, -1.1207,
    -1.4409, -1.4409, -1.4409, -2.0813, -2.4015, -1.9212, -1.4409, -1.1207, -1.2808,
    -1.9212, -2.2414, -2.2414, -2.5616, -3.0419, -3.0419, -2.5616, -1.2808, -0.1601,
    -0.6404, -2.5616, -3.202, -3.0419, -2.5616, -2.0813, -1.4409, -1.601, -1.9212, -1.9212,
    -2.0813, -2.4015, -2.5616, -2.5616, -1.9212, -1.601, -1.601, -1.9212, -1.9212, -2.0813,
    -2.2414, -2.5616, -2.7217, -2.2414, -1.2808, -1.2808, -2.2414, -3.0419, -2.8818,
    -2.5616, -2.2414, -1.9212, -1.9212, -2.2414, -2.5616, -2.7217, -2.5616, -2.4015,
    -2.2414, -2.0813, -1.7611, -1.601, -1.7611, -2.2414, -3.0419, -3.202, -2.7217, -1.9212,
    -1.2808, -0.9606, -1.1207, -2.0813, -2.8818, -3.0419, -2.7217, -2.7217, -2.0813,
    -1.4409, -0.8005, -0.9606, -1.601, -2.4015, -2.5616, -2.8818, -2.7217, -1.9212, -1.1207,
    -0.9606, -1.1207, -1.4409, -1.7611, -2.4015, -2.5616, -2.2414, -1.7611, -1.7611,
    -1.4409, -0.9606, -0.8005, -0.9606, -1.601, -2.2414, -2.4015, -2.2414, -1.9212, -1.4409,
    -0.4803, 0, -0.6404, -1.601, -1.7611, -1.601, -1.9212, -1.9212, -1.4409, -0.4803, 0, 0,
    -0.6404, -1.601, -2.4015, -1.9212, -0.9606, -0.4803, -0.1601, -0.1601, 0, -0.8005,
    -1.2808, -1.601, -1.601, -1.4409, -0.4803, 0.4803, 0.4803, -0.4803, -0.9606, -1.1207,
    -1.4409, -1.2808, -0.1601, 0.3202, 0, -0.4803, -0.4803, -0.4803, -0.6404, -0.4803,
    -0.1601, 0, 0, -0.1601, -0.1601, -0.4803, -0.6404, -0.3202, 0.1601, 0.4803, 0.3202,
    -0.1601, -0.3202, -0.4803, -0.6404, -0.4803, 0.1601, 0.6404, 0.6404, 0.4803, 0, -0.6404,
    -0.6404, -0.4803, -0.1601, 0.4803, 0.6404, 0.4803, 0.6404, 0.4803, -0.1601, -0.9606,
    -0.9606, -0.1601, 0.6404, 0.8005, 0.8005, 0.4803, 0.1601, -0.1601, -0.3202, -0.1601, 0,
    0.1601, 0.6404, 0.8005, 0.6404, 0.4803, 0, -0.4803, -0.4803, 0.1601, 0.8005, 0.8005,
    0.6404, 0.1601, 0.4803, 0.4803, 0.3202, -0.3202, -0.4803, 0, 0.6404, 1.1207, 1.2808,
    0.6404, 0.1601, -0.1601, 0, 0, 0.1601, 0.3202, 0.8005, 1.2808, 1.2808, 0.9606, 0.1601,
    -0.8005, -0.9606, -0.1601, 0.8005, 1.4409, 1.601, 1.2808, 0.6404, 0, -0.4803, -0.6404,
    0, 0.8005, 1.4409, 1.601, 1.2808, 0.6404, 0, -0.4803, -0.1601, 0.1601, 0.9606, 1.4409,
    1.601, 1.1207, 0.3202, -0.4803, -0.4803, 0.1601, 0.8005, 1.1207, 1.1207, 0.9606, 0.6404,
    0.1601, 0, 0.1601, 0.6404, 1.1207, 0.9606, 0.6404, 0.6404, 0.6404, 0.3202, 0, 0.4803,
    1.1207, 1.1207, 0.6404, 0.1601, 0, 0.1601, 0.8005, 0.9606, 0.6404, 0.4803, 0.6404,
    0.6404, 0.4803, 0.3202, 0.1601, 0.3202, 0.4803, 0.9606, 1.2808, 0.9606, 0.1601, -0.1601,
    0, 0.4803, 0.8005, 0.6404, 0.4803, 0.8005, 0.8005, 0.4803, 0.1601, 0, 0, 0.1601, 0.3202,
    0.6404, 0.9606, 0.8005, 0.3202, 0.1601, 0, 0.1601, 0.1601, 0.1601, 0.1601, 0.6404,
    1.1207, 0.9606, 0.4803, 0, -0.3202, -0.3202, 0, 0.1601, 0.6404, 0.9606, 0.8005, 0.6404,
    0, -0.8005, -0.8005, 0, 0.4803, 0.6404, 0.6404, 0.8005, 0.6404, 0, -0.9606, -1.1207,
    -0.4803, 0.4803, 1.1207, 1.1207, 0.6404, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
IMPULSES = {1: IMPULSE_1, 2: IMPULSE_2}


def impulse(number, fs, peak_mv=None, taps=24):
    """Test impulse `number` in mV sampled at `fs`, band-limited to fs/2 by a
    Hann-windowed sinc, and scaled to `peak_mv` (the table's own peak by default)."""
    table = IMPULSES[number]
    step = 1 / fs
    duration = len(table) * IMPULSE_STEP
    out = []
    for n in range(int(duration * fs) + 2 * taps):
        t = (n - taps) * step
        acc = 0.0
        for i, v in enumerate(table):
            x = (t - i * IMPULSE_STEP) / step
            if v and abs(x) < taps:
                acc += v * IMPULSE_STEP / step * _sinc(x) * (0.5 + 0.5 * math.cos(math.pi * x / taps))
        out.append(acc)
    while out and abs(out[-1]) < 1e-6:
        out.pop()
    while out and abs(out[0]) < 1e-6:
        out.pop(0)
    if peak_mv is not None:
        scale = peak_mv / max(abs(v) for v in table)
        out = [scale * v for v in out]
    return out


def _sinc(x):
    return 1.0 if x == 0 else math.sin(math.pi * x) / (math.pi * x)


def errored_second_probability(ue1, ue2):
    """5.1.3.2: E = 0.0037 P(u > ue1) + 0.0208 P(u > ue2), ue in mV; E < 0.14 %."""
    def tail(ue):
        if ue < 5:
            return 1.0
        return 25 / ue ** 2 if ue <= 40 else 0.625 / ue
    return 0.0037 * tail(ue1) + 0.0208 * tail(ue2)


ES_LIMIT = 0.0014
