"""Reference line interface and POTS splitters: G.992.1 A.4 and Annex E.

The bench's transceivers are digital; A.4 and Annex E specify the analogue
parts around them. This module gives reference circuits for those parts and
evaluates each requirement on them with linear circuit analysis:

- `AtuInterface`: the ATU-x high-pass input (A.4, and the ZHP loads of
  Figure E.4): DC blocking capacitors in each leg, then a transformer whose
  magnetizing inductance shunts the 100 Ω line termination.
- `Splitter`: a balanced LC low-pass ladder between the line port and the
  POTS (or PSTN) port, with the ATU-x on the line port side.

Metallic (differential) quantities use two-port chain matrices with the
two legs folded together. Longitudinal balance and capacitance to ground
use a three-terminal nodal model with each leg's own component values, so
component tolerance mismatch and stray capacitance set the result.
"""
from dataclasses import dataclass, field, replace
import cmath
import math

import g9961


# --- Two-port and nodal helpers ------------------------------------------------

def series(z):
    return (1, z, 0, 1)


def shunt(y):
    return (1, 0, y, 1)


def chain(*mats):
    out = (1, 0, 0, 1)
    for m in mats:
        out = g9961._chain(out, m)
    return out


def input_impedance(m, zl):
    a, b, c, d = m
    if zl == math.inf:
        return a / c if c else math.inf
    return (a * zl + b) / (c * zl + d)


def transfer(m, zs, zl):
    """V_load / V_source for a source impedance zs and load zl."""
    a, b, c, d = m
    if zl == math.inf:
        return 1 / (a + zs * c)
    return zl / (a * zl + b + zs * (c * zl + d))


def parallel(*zs):
    total = 0
    for z in zs:
        if z == 0:
            return 0
        if z != math.inf:
            total += 1 / z
    return 1 / total if total else math.inf


def z_c(c, w):
    return 1 / (1j * w * c) if c else math.inf


def z_l(l, w, r=0.0):
    return r + 1j * w * l


def solve(matrix, rhs):
    """Complex Gaussian elimination with partial pivoting."""
    n = len(rhs)
    m = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            if f:
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    out = [0j] * n
    for r in range(n - 1, -1, -1):
        out[r] = (m[r][n] - sum(m[r][k] * out[k] for k in range(r + 1, n))) / m[r][r]
    return out


class Network:
    """Nodal admittance network; node 0 is ground."""

    def __init__(self):
        self.branches = []          # (a, b, admittance)
        self.nodes = 1

    def node(self):
        self.nodes += 1
        return self.nodes - 1

    def add(self, a, b, z):
        if z != math.inf:
            self.branches.append((a, b, 1 / z if z else 1e12))

    def voltages(self, injections):
        """Node voltages for current injections {node: amps}."""
        n = self.nodes - 1
        y = [[0j] * n for _ in range(n)]
        for a, b, g in self.branches:
            for p, q in ((a, b), (b, a)):
                if p:
                    y[p - 1][p - 1] += g
                    if q:
                        y[p - 1][q - 1] -= g
        for i in range(n):
            y[i][i] += 1e-15        # Every node has some path; keep it solvable.
        v = solve(y, [injections.get(i + 1, 0j) for i in range(n)])
        return [0j] + v


# --- The ATU-x line interface (A.4) ---------------------------------------------

@dataclass(frozen=True)
class AtuInterface:
    """DC blocking capacitors in tip and ring, then the line transformer:
    magnetizing inductance across the 100 Ω termination. Each leg's
    capacitor carries its own tolerance; strays put a little capacitance
    from each leg to ground."""
    c_tip: float = 54e-9
    c_ring: float = 54e-9
    l_mag: float = 0.47e-3
    r_term: float = 100.0
    leakage: float = 50e9           # Capacitor insulation resistance, Ω.
    stray_tip: float = 20e-12
    stray_ring: float = 20e-12

    @property
    def c_series(self):
        return 1 / (1 / self.c_tip + 1 / self.c_ring)

    def impedance(self, f):
        """Metallic input impedance at the U interface."""
        w = 2 * math.pi * f
        z_caps = parallel(z_c(self.c_tip, w), self.leakage) + parallel(z_c(self.c_ring, w),
                                                                       self.leakage)
        return z_caps + parallel(z_l(self.l_mag, w), self.r_term)

    def dc_resistance(self):
        return 2 * self.leakage

    def two_port(self, f):
        """Shunt load across the line (for chains through the U interface)."""
        return shunt(1 / self.impedance(f))

    def attach(self, net, tip, ring, f):
        """Add this interface between line nodes tip and ring, strays to ground."""
        w = 2 * math.pi * f
        a, b = net.node(), net.node()
        net.add(tip, a, parallel(z_c(self.c_tip, w), self.leakage))
        net.add(ring, b, parallel(z_c(self.c_ring, w), self.leakage))
        net.add(a, b, parallel(z_l(self.l_mag, w), self.r_term))
        net.add(tip, 0, z_c(self.stray_tip, w))
        net.add(ring, 0, z_c(self.stray_ring, w))


# Figure E.4: ZHP-c (ATU-C behind an external splitter's 0.12 µF blocking
# capacitors, so 0.10 µF in the modem) and ZHP-r (27 nF in all).
ZHP_C = AtuInterface(c_tip=0.10e-6, c_ring=0.10e-6)
ZHP_R = AtuInterface(c_tip=54e-9, c_ring=54e-9)


def longitudinal_balance_db(attach, f, r_meas=50.0):
    """Figure A.4: a longitudinal source through two matched 50 Ω resistors
    to tip and ring; LBal = 20 log(e_l / e_m), e_m across the resistors' ends."""
    net = Network()
    tip, ring, src = net.node(), net.node(), net.node()
    net.add(src, tip, r_meas)
    net.add(src, ring, r_meas)
    attach(net, tip, ring, f)
    net.add(src, 0, 1e-6)           # Ideal source: 1 A into 1 µΩ is 1 µV...
    v = net.voltages({src: 1e6})    # ...so drive 1 MA for e_l = 1 V.
    e_l = v[src]
    e_m = v[tip] - v[ring]
    return 20 * math.log10(abs(e_l) / max(abs(e_m), 1e-300))


# --- POTS splitter low-pass filter (Annex E) -------------------------------------

@dataclass(frozen=True)
class Splitter:
    """Balanced LC ladder from the line port to the POTS/PSTN port.

    `sections` lists (L per leg, notch C across the inductors, shunt C
    after them[, damping resistor in series with that C]); the last shunt
    C may be 0. Inductors have `r_dc` of
    winding resistance per leg each. `blocking` puts DC blocking capacitors
    (per leg) on the xDSL port, as an external CO splitter without HPF has.
    """
    sections: tuple
    r_dc: float = 2.0
    blocking: float = 0.0
    mismatch: float = 0.01          # Leg-to-leg inductance tolerance.
    stray: float = 50e-12           # Capacitance to ground of each leg, per section.
    stray_mismatch: float = 0.1

    def lpf(self, f):
        """Metallic chain matrix, line port to POTS port."""
        w = 2 * math.pi * f
        mats = []
        for l_leg, c_notch, c_shunt, *damping in self.sections:
            z = parallel(z_l(2 * l_leg, w, 2 * self.r_dc), z_c(c_notch / 2, w) if c_notch else math.inf)
            mats.append(series(z))
            if c_shunt:
                mats.append(shunt(1 / (z_c(c_shunt, w) + (damping[0] if damping else 0.0))))
        return chain(*mats)

    def dc_resistance(self):
        return 2 * self.r_dc * len(self.sections)

    def capacitance(self):
        """Tip-to-ring capacitance at 20-30 Hz, other ports open."""
        return sum(section[2] for section in self.sections)

    def stray_to_ground(self):
        return self.stray * len(self.sections) * (1 + self.stray_mismatch)

    def attach(self, net, tip, ring, f, pots_load=None, atu=None):
        """Add the splitter at line nodes; returns its POTS port nodes."""
        w = 2 * math.pi * f
        if atu is not None:
            atu.attach(net, tip, ring, f)
        a, b = tip, ring
        for l_leg, c_notch, c_shunt, *damping in self.sections:
            na, nb = net.node(), net.node()
            k = 1 + self.mismatch / 2
            for p, q, scale in ((a, na, k), (b, nb, 1 / k)):
                net.add(p, q, parallel(z_l(l_leg * scale, w, self.r_dc),
                                       z_c(c_notch, w) if c_notch else math.inf))
            if c_shunt:
                net.add(na, nb, z_c(c_shunt, w) + (damping[0] if damping else 0.0))
            net.add(na, 0, z_c(self.stray * (1 + self.stray_mismatch), w))
            net.add(nb, 0, z_c(self.stray, w))
            a, b = na, nb
        if pots_load is not None:
            net.add(a, b, pots_load)
        return a, b


# --- Annex E.2 (North America) requirements ------------------------------------------

ZTC, ZTR = 900.0, 600.0
SHORT_LOOPS = tuple(g9961.Loop(f"{m} m 26 AWG", [("section", 26, m)] if m else [])
                    for m in (0, 152, 610, 1520))          # E.2.3.1.1 (0, 0.5, 2, 5 kft).
LONG_LOOPS = tuple(g9961.LOOPS[n] for n in ("T#7", "T#9", "T#13", "C#4", "C#6", "C#7", "C#8"))
VOICE_HZ = tuple(range(200, 4001, 100))
ADSL_HZ = tuple(range(30000, 1104001, 6000)) + (1104000,)


def _reverse(m):
    a, b, c, d = m
    return (d, b, c, a)


def _loop(loop, f):
    m = (1, 0, 0, 1)
    for part in loop.parts:
        m = g9961._chain(m, g9961._abcd(*part, max(f, 1.0)))
    return m


def _xdsl(end, splitter, f):
    """Shunt the xDSL port puts across the line port: the ZHP, behind the
    splitter's blocking capacitors when it has them."""
    w = 2 * math.pi * f
    zhp = (ZHP_C if end == "CO" else ZHP_R).impedance(f)
    if splitter.blocking:
        zhp += 2 * z_c(splitter.blocking, w)
    return shunt(1 / zhp)


def voiceband_path(end, splitter, loop, f, with_splitter=True):
    """V(termination)/V(source) of Figures E.6 (CO) and E.7 (R)."""
    if end == "R":     # 900 Ω source, loop, splitter at U-R, 600 Ω POTS termination.
        parts = [_loop(loop, f)]
        if with_splitter:
            parts += [_xdsl(end, splitter, f), splitter.lpf(f)]
        return transfer(chain(*parts), ZTC, ZTR)
    parts = [_reverse(splitter.lpf(f)), _xdsl(end, splitter, f)] if with_splitter else []
    return transfer(chain(*parts, _loop(loop, f)), ZTC, ZTR)


def _loss(h):
    return -20 * math.log10(abs(h))


def insertion_loss_1004(end, splitter, loop):
    """E.2.3.1.2: increase at 1004 Hz due to the splitter/ZHP (Table E.1)."""
    return (_loss(voiceband_path(end, splitter, loop, 1004))
            - _loss(voiceband_path(end, splitter, loop, 1004, False)))


def attenuation_distortion(end, splitter, loop, band):
    """E.2.3.1.3: (min, max) over `band` of the splitter's change in loss
    relative to 1004 Hz (attenuation positive)."""
    ref = insertion_loss_1004(end, splitter, loop)
    values = [_loss(voiceband_path(end, splitter, loop, f))
              - _loss(voiceband_path(end, splitter, loop, f, False)) - ref
              for f in VOICE_HZ if band[0] <= f <= band[1]]
    return min(values), max(values)


def _group_delay(end, splitter, loop, f, with_splitter, df=5.0):
    p0 = cmath.phase(voiceband_path(end, splitter, loop, f - df, with_splitter))
    p1 = cmath.phase(voiceband_path(end, splitter, loop, f + df, with_splitter))
    dp = (p1 - p0 + math.pi) % (2 * math.pi) - math.pi
    return -dp / (2 * math.pi * 2 * df)


def delay_distortion_increase(end, splitter, loop, band):
    """E.2.3.1.4: increase in (max - min) envelope delay over `band`, seconds."""
    def spread(with_splitter):
        d = [_group_delay(end, splitter, loop, f, with_splitter)
             for f in VOICE_HZ if band[0] <= f <= band[1]]
        return max(d) - min(d)
    return spread(True) - spread(False)


ZNL_C = lambda w: parallel(800.0, 100.0 + z_c(50e-9, w))
ZNL_R = lambda w: parallel(1330.0, 348.0 + z_c(100e-9, w))


def port_impedance(end, splitter, loop, f, with_zhp=True):
    """Figures E.8/E.9: impedance at the PSTN (CO) or POTS (R) port, the
    line port through the loop to 600 Ω (CO) or 900 Ω + 2.16 µF (R)."""
    w = 2 * math.pi * f
    far = 600.0 if end == "CO" else 900.0 + z_c(2.16e-6, w)
    line = input_impedance(_loop(loop, f), far)
    if with_zhp:
        a, b, c, d = _xdsl(end, splitter, f)
        line = parallel(line, 1 / c)
    return input_impedance(_reverse(splitter.lpf(f)), line)


def return_loss_db(end, splitter, loop, f, with_zhp=True):
    w = 2 * math.pi * f
    z = port_impedance(end, splitter, loop, f, with_zhp)
    ref = ZNL_C(w) if end == "CO" else ZNL_R(w)
    return -20 * math.log10(abs((z - ref) / (z + ref)))


def _band_return_loss(end, splitter, loop, lo, hi, with_zhp):
    """Power average of the reflection over a band (ERL, SRL)."""
    fs = [lo + (hi - lo) * i / 40 for i in range(41)]
    mean = sum(10 ** (-return_loss_db(end, splitter, loop, f, with_zhp) / 10) for f in fs) / len(fs)
    return -10 * math.log10(mean)


def return_losses(end, splitter, loop, with_zhp=True):
    """ERL (560-1965 Hz), SRL-L (260-500 Hz), SRL-H (2200-3400 Hz) and the
    worst single frequency from 2200 to 3400 Hz (Table E.4)."""
    return {"ERL": _band_return_loss(end, splitter, loop, 560, 1965, with_zhp),
            "SRL-L": _band_return_loss(end, splitter, loop, 260, 500, with_zhp),
            "SRL-H": _band_return_loss(end, splitter, loop, 2200, 3400, with_zhp),
            "single": min(return_loss_db(end, splitter, loop, f, with_zhp)
                          for f in range(2200, 3401, 50))}


RETURN_LOSS_LIMITS = {"CO": {"ERL": 8, "SRL-L": 5, "SRL-H": 5, "single": 2},
                      "R": {"ERL": 6, "SRL-L": 5, "SRL-H": 3, "single": 2}}


def adsl_band_attenuation(end, splitter, f):
    """E.2.4.1 (Figures E.14/E.15): 100 Ω source at the line port, the
    xDSL port loaded with the ZHP, voltage at the 900 Ω PSTN / 600 Ω POTS
    termination, with against without the filter."""
    zt = ZTC if end == "CO" else ZTR
    with_filter = transfer(chain(_xdsl(end, splitter, f), splitter.lpf(f)), 100.0, zt)
    without = transfer((1, 0, 0, 1), 100.0, zt)
    return 20 * math.log10(abs(without / with_filter))


def adsl_band_loading(end, splitter, f):
    """E.2.4.2 (Figures E.16/E.17): loss the splitter adds between a 100 Ω
    source and a 100 Ω load at the line port, PSTN/POTS terminated."""
    zt = ZTC if end == "CO" else ZTR
    w = 2 * math.pi * f
    z_split = input_impedance(splitter.lpf(f), zt)
    if splitter.blocking:
        pass                    # The blocking capacitors sit on the xDSL port.
    with_split = transfer(shunt(1 / z_split), 100.0, 100.0)
    return 20 * math.log10(abs(0.5 / with_split))


def capacitance_25hz(splitter):
    """E.2.3.3.1: tip-to-ring capacitance at the line port, other ports open."""
    if getattr(splitter, "measured", False):
        return splitter.capacitance()           # An LCR meter reading.
    w = 2 * math.pi * 25
    z = input_impedance(splitter.lpf(25), math.inf)
    return -1 / (w * z.imag)


def balance_limit_db(f):
    """E.2.3.2.1: 58 dB from 200 Hz to 1 kHz, straight (log f) to 53 dB at 3 kHz."""
    if f <= 1000:
        return 58.0
    return 58.0 - 5.0 * math.log10(f / 1000) / math.log10(3)


def splitter_balance_db(end, splitter, f):
    """Longitudinal balance at the line port, POTS/PSTN port terminated in a
    balanced ZTr/ZTc, xDSL port shorted behind blocking capacitors (CO) or
    open (R) as Figures E.10/E.11 set up."""
    if getattr(splitter, "measured", False):
        return splitter.balance_db(f)
    zt = ZTC if end == "CO" else ZTR

    def attach(net, tip, ring, freq):
        a, b = splitter.attach(net, tip, ring, freq, pots_load=zt)
        if splitter.blocking:
            w = 2 * math.pi * freq
            net.add(tip, ring, 2 * z_c(splitter.blocking, w))
    return longitudinal_balance_db(attach, f)


AD_LIMITS = {"short": ((200, 3400, -1.5, 1.5), (3400, 4000, -2.0, 2.0)),
             "long": ((200, 3400, -1.5, 0.5), (3400, 4000, -1.5, 1.0))}       # Table E.2.


def e2_checks(end, splitter, voice_loops=None, adsl_hz=ADSL_HZ):
    """Every E.2 requirement as (name, value, low, high); None is unbounded."""
    out = []
    groups = voice_loops or (("short", SHORT_LOOPS), ("long", LONG_LOOPS))
    for group, loops in groups:
        il_max = 1.0 if group == "short" else 0.75
        for loop in loops:
            tag = f"{group} {loop.name}"
            out.append((f"E.2.3.1.2 insertion loss {tag}", insertion_loss_1004(end, splitter, loop),
                        None, il_max))
            for lo, hi, low, high in AD_LIMITS[group]:
                a, b = attenuation_distortion(end, splitter, loop, (lo, hi))
                out.append((f"E.2.3.1.3 distortion {lo}-{hi} Hz {tag}", a, low, None))
                out.append((f"E.2.3.1.3 distortion {lo}-{hi} Hz {tag}", b, None, high))
            for (lo, hi), limit in (((600, 3200), 200e-6), ((200, 4000), 250e-6)):
                out.append((f"E.2.3.1.4 delay {lo}-{hi} Hz {tag}",
                            delay_distortion_increase(end, splitter, loop, (lo, hi)), None, limit))
    for loop in LONG_LOOPS:
        for with_zhp in (True, False):
            rl = return_losses(end, splitter, loop, with_zhp)
            for key, limit in RETURN_LOSS_LIMITS[end].items():
                out.append((f"E.2.3.1.5 {key} {loop.name}{'' if with_zhp else ' no ZHP'}",
                            rl[key], limit, None))
    out.append(("E.2.2 DC resistance", splitter.dc_resistance(), None, 25.0))
    out.append(("E.2.3.3.1 capacitance (nF)", capacitance_25hz(splitter) * 1e9, 20.0, 115.0))
    out.append(("E.2.3.3.2 capacitance to ground (nF)", splitter.stray_to_ground() * 1e9, None, 1.0))
    for f in (200, 500, 1000, 2000, 3000):
        out.append((f"E.2.3.2.1 balance {f} Hz", splitter_balance_db(end, splitter, f),
                    balance_limit_db(f), None))
    for f in adsl_hz:
        out.append((f"E.2.4.1 attenuation {f / 1000:g} kHz", adsl_band_attenuation(end, splitter, f),
                    65.0 if f <= 300e3 else 55.0, None))
        out.append((f"E.2.4.2 loading {f / 1000:g} kHz", adsl_band_loading(end, splitter, f),
                    None, 0.25))
    return out


def margin(check):
    _, value, low, high = check
    return min(value - low if low is not None else math.inf,
               high - value if high is not None else math.inf)


def worst(checks, scale=None):
    """The check with the least margin (in its own units, delays in 10 µs)."""
    def norm(c):
        m = margin(c)
        return m / 10e-6 if "delay" in c[0] else m
    return min(checks, key=norm), min(norm(c) for c in checks)


# --- Annex E.1 (Europe) requirements ----------------------------------------------

def _z_complex(r_series, r_parallel, c_parallel):
    return lambda f: r_series + parallel(r_parallel, z_c(c_parallel, 2 * math.pi * f))


E1_IMPEDANCES = {     # E.1.1: Zcomplex(1-3) and Zreal; ±0.1 % components.
    "Zcomplex(1)": _z_complex(270.0, 750.0, 150e-9),
    "Zcomplex(2)": _z_complex(320.0, 1050.0, 230e-9),
    "Zcomplex(3)": _z_complex(220.0, 820.0, 115e-9),
    "Zreal 600": lambda f: 600.0,
    "Zreal 800": lambda f: 800.0,
}


def return_loss_mask_db(f):
    """Figure E.1: 14 dB at 300 Hz rising to 18 dB at 500 Hz, flat to
    2000 Hz, falling to 14 dB at 3400 Hz (straight on log frequency)."""
    if f <= 500:
        return 14 + 4 * math.log10(max(f, 300) / 300) / math.log10(500 / 300)
    if f <= 2000:
        return 18.0
    return 18 - 4 * math.log10(min(f, 3400) / 2000) / math.log10(3400 / 2000)


def e1_path(splitter, atu, f):
    """LINE port (with the ATU on the xDSL port) to TELE port."""
    return chain(atu.two_port(f), splitter.lpf(f))


def e1_return_loss(splitter, atu, z, f, port):
    zf = z(f)
    m = e1_path(splitter, atu, f)
    zin = input_impedance(_reverse(m), zf) if port == "TELE" else input_impedance(m, zf)
    return -20 * math.log10(abs((zin - zf) / (zin + zf)))


def e1_insertion_loss(splitter, atu, z, f):
    zf = z(f)
    h = transfer(e1_path(splitter, atu, f), zf, zf)
    return 20 * math.log10(abs(0.5 / h))


def e1_checks(splitter, atu, impedances=("Zcomplex(1)",)):
    """E.1 requirements for a splitter designed for the given reference
    impedances (E.1.2: each port is checked against Zcomplex(n) or Zreal(n)
    with the other port in the same; a country picks its n)."""
    out = []
    for name in impedances:
        z = E1_IMPEDANCES[name]
        for port in ("TELE", "LINE"):
            worst_rl = min((e1_return_loss(splitter, atu, z, f, port) - return_loss_mask_db(f), f)
                           for f in range(300, 3401, 50))
            out.append((f"E.1.2 return loss {port} {name} ({worst_rl[1]} Hz, above mask)",
                        worst_rl[0], 0.0, None))
        il = e1_insertion_loss(splitter, atu, z, 1000)
        out.append((f"E.1.3 insertion loss {name}", il, None,
                    1.0 if name.startswith("Zcomplex") else 0.3))
        if name.startswith("Zcomplex"):
            d = [e1_insertion_loss(splitter, atu, z, f) - il for f in range(200, 4001, 100)]
            out.append((f"E.1.4 distortion {name}", min(d), -1.0, None))
            out.append((f"E.1.4 distortion {name}", max(d), None, 1.0))
    out.append(("E.1.5 DC resistance", splitter.dc_resistance(), None, 50.0))
    measured = getattr(splitter, "measured", False)
    earth = splitter.isolation_earth_mohm if measured else math.inf   # Model: no path to earth.
    if earth is not None:
        out.append(("E.1.5 isolation branch-earth (MΩ)", earth, 10.0, None))
    out.append(("E.1.5 isolation branch-branch (MΩ)", atu.dc_resistance() / 1e6, 1.0, None))
    for f, limit in ((15, 40), (50, 46), (600, 52), (3400, 52)):
        def attach(net, tip, ring, freq):
            splitter.attach(net, tip, ring, freq, pots_load=600.0, atu=atu)
        lcl = splitter.lcl_db(f) if measured else longitudinal_balance_db(attach, f)
        out.append((f"E.1.8 LCL {f} Hz", lcl, float(limit), None))
    for f in (12000, 16000):
        out.append((f"E.1.9 pulse metering {f} Hz",
                    e1_insertion_loss(splitter, atu, lambda _: 200.0, f), None, 3.0))
    return out


E1_DESIGN_ATTENUATION = ((60000, 20.0), (138000, 35.0))  # Bench goal, not in E.1.


def e1_design_checks(splitter, atu):
    """E.1 sets no ADSL-band attenuation; the bench's European design still
    blocks the band, 20 dB from 60 kHz and 35 dB from 138 kHz (100 Ω source,
    600 Ω TELE load), while passing 12/16 kHz metering as E.1.9 requires."""
    out = []
    for f in (60000, 100000, 138000, 300000, 1104000):
        need = max(n for lo, n in E1_DESIGN_ATTENUATION if f >= lo)
        h = transfer(chain(atu.two_port(f), splitter.lpf(f)), 100.0, 600.0)
        out.append((f"bench goal: attenuation {f / 1000:g} kHz",
                    20 * math.log10(abs((600 / 700) / h)), need, None))
    return out


# --- A.4 checks ------------------------------------------------------------------------

A4_REACTANCE = {"ATU-R": (1100.0, 2000.0), "ATU-C integrated": (1100.0, 2000.0),
                "ATU-C external splitter": (500.0, 1000.0)}            # A.4.2.1, ohms at 4 kHz.
A4_TOLERANCE = 0.05             # Worst-case leg-to-leg capacitor mismatch for A.4.3.1.
A4_BALANCE_HZ = (30e3, 60e3, 138e3, 300e3, 600e3, 1104e3)


def mismatched(atu, tolerance=A4_TOLERANCE, stray=(15e-12, 25e-12)):
    """The interface with its legs at opposite tolerance limits."""
    return replace(atu, c_tip=atu.c_tip * (1 + tolerance), c_ring=atu.c_ring * (1 - tolerance),
                   stray_tip=stray[0], stray_ring=stray[1])


def a4_checks(atu, kind, splitter=None):
    """A.4 for an ATU-x line interface (and, with `splitter`, the integrated
    LPF of Figure A.5, POTS port in ZTR / PSTN port in ZTC)."""
    out = [("A.4.1 DC resistance (MΩ)", atu.dc_resistance() / 1e6, 5.0, None)]
    lo, hi = A4_REACTANCE[kind]
    x4k = -atu.impedance(4000).imag
    out.append((f"A.4.2.1 |Im Z| at 4 kHz, {kind}", x4k, lo, hi))
    xs = [-atu.impedance(f).imag for f in range(4000, 199, -100)]
    out.append(("A.4.2.1 |Im Z| rises monotonically below 4 kHz (worst step, Ω)",
                min(b - a for a, b in zip(xs, xs[1:])), 0.0, None))
    if getattr(atu, "measured", False):     # Balance as the test set read it.
        out += [(f"A.4.3.1 balance {f / 1000:g} kHz", atu.balance_db(f), 40.0, None)
                for f in A4_BALANCE_HZ]
        return out
    worst = mismatched(atu)
    zt = ZTC if kind.startswith("ATU-C") else ZTR
    for f in A4_BALANCE_HZ:
        if splitter is None:
            attach = worst.attach
        else:
            def attach(net, tip, ring, freq):
                splitter.attach(net, tip, ring, freq, pots_load=zt, atu=worst)
        out.append((f"A.4.3.1 balance {f / 1000:g} kHz", longitudinal_balance_db(attach, f), 40.0, None))
    return out


# --- Reference designs -------------------------------------------------------------------
# Component values found by a random search over the requirements above
# (nominal values; the margins are thin, so these are reference models, not
# production designs).

E2_REMOTE = Splitter(sections=((13.7e-3, 0.0, 49.5e-9), (4.41e-3, 4.62e-9, 56.5e-9), (1.19e-3, 0.0, 0.0)))
# The CO splitter was searched over ±2 % tolerance corners. Every build
# within ±1 % meets E.2, and about 90 % within ±2 %. Long-loop insertion
# loss (winding resistance) and long-loop gain (which that resistance
# damps) pull against each other.
E2_CO = Splitter(sections=((13.7e-3, 0.0, 12.85e-9, 13.9), (5.46e-3, 4.74e-9, 70.5e-9, 54.5),
                           (0.560e-3, 0.0, 0.0)), blocking=0.12e-6)
# E.1 (Zcomplex(1), with the ATU-R of Figure E.4 on the xDSL port): two
# elliptic sections notch near 160 and 60 kHz to block the band while
# passing 12/16 kHz metering.
E1_SPLITTER = Splitter(sections=((0.925e-3, 1.05e-9, 6.72e-9), (0.760e-3, 9.43e-9, 2.42e-9),
                                 (0.0499e-3, 0.0, 0.0)))


def perturbed(splitter, tolerance, rng):
    """The splitter with each component value off by up to ±tolerance."""
    sections = tuple(tuple(v * (1 + rng.uniform(-tolerance, tolerance)) if v else v for v in sec)
                     for sec in splitter.sections)
    return replace(splitter, sections=sections)


def tolerance_yield(splitter, checks, tolerance=0.02, samples=40, seed=1):
    """Fraction of `samples` random builds, components within ±tolerance,
    that meet every check returned by `checks(splitter)`."""
    import random
    rng = random.Random(seed)
    ok = sum(all(margin(c) >= 0 for c in checks(perturbed(splitter, tolerance, rng)))
             for _ in range(samples))
    return ok / samples


# --- E.2.1.7 maintenance test signatures (Figure E.5) -----------------------------
# Optional. If fitted, a signature sits across tip and ring on the POTS/PSTN
# side of the low-pass filter, where metallic loop test systems find it.
# Voltages are tip-to-ring as E.2.2 signs them: ring relative to tip, 0 to
# -60 V in normal working.

@dataclass(frozen=True)
class Signature:
    """Figure E.5 signature: zener clamp, series resistor, optional series C.

    CO: 1N4007, 36 V zener and 110 kΩ. The 1N4007 blocks normal battery;
    the branch conducts once ring is about 37 V positive of tip.
    Remote: 0.47 µF, back-to-back 6.8 V zeners and 33 kΩ. The capacitor
    blocks DC; AC beyond about ±7.5 V conducts.
    """
    end: str
    zener: float
    resistance: float
    capacitance: float = 0.0        # Series C; 0 means DC coupled.
    forward: float = 0.6            # Silicon junction drop at sub-mA current.

    @property
    def threshold(self):
        """Clamp voltage: zener plus the forward-biased junction."""
        return self.zener + self.forward

    def branch(self, u):
        """Current through the clamp and resistor with `u` volts across them."""
        excess = abs(u) - self.threshold
        if excess <= 0 or (self.end == "CO" and u < 0):
            return 0.0
        return math.copysign(excess / self.resistance, u)

    def dc_current(self, v):
        return 0.0 if self.capacitance else self.branch(v)

    def peak_current(self, amplitude, f, dc=0.0, cycles=10, steps=2000):
        """Steady-state peak |current| for dc + amplitude·sin(2πft)."""
        dt = 1 / (f * steps)
        vc = peak = 0.0
        for n in range(cycles * steps):
            v = dc + amplitude * math.sin(2 * math.pi * n / steps)
            i = self.branch(v - vc)
            if self.capacitance:
                vc += i * dt / self.capacitance
            if n >= (cycles - 1) * steps:
                peak = max(peak, abs(i))
        return peak


SIGNATURES = {"CO": Signature("CO", 36.0, 110e3),
              "R": Signature("R", 6.8, 33e3, 0.47e-6)}
SIGNATURE_TOLERANCE = {"zener": 0.10, "resistance": 0.01, "capacitance": 0.10}   # Figure E.5.
FORWARD_RANGE = (0.45, 0.75)        # Bench choice: a junction at 1 µA to 5 mA.
LEAKAGE_UA = 1.0                    # Bench choice: meter floor, ≥ 60 MΩ at 60 V.


def signature_corners(end):
    """Every combination of Figure E.5 tolerance extremes and junction drop."""
    nominal = SIGNATURES[end]
    for z in (-1, 1):
        for r in (-1, 1):
            for c in ((-1, 1) if nominal.capacitance else (0,)):
                for vf in FORWARD_RANGE:
                    t = SIGNATURE_TOLERANCE
                    yield replace(nominal, zener=nominal.zener * (1 + z * t["zener"]),
                                  resistance=nominal.resistance * (1 + r * t["resistance"]),
                                  capacitance=nominal.capacitance * (1 + c * t["capacitance"]),
                                  forward=vf)


def signature_bounds(end, current):
    """(lowest, highest) of `current(signature)` over the tolerance corners.

    Current rises with lower zener, resistance and junction drop and with
    higher capacitance, so the corners bound the whole tolerance box.
    """
    values = [current(s) for s in signature_corners(end)]
    return min(values), max(values)


def four_tone_peak(dbm=-9.0, ohms=ZTC):
    """Peak of the E.2.3.1.6 4-tone set: four equal tones in phase."""
    rms = math.sqrt(10 ** (dbm / 10) / 1000 * ohms)
    return 4 * (rms / 2) * math.sqrt(2)


ADSL_LINE_PEAK = math.sqrt(10 ** (20.4 / 10) / 1000 * 100) * 5.33  # 20.4 dBm in 100 Ω, 1e-7 crest.


def signature_checks(end, splitter):
    """E.2.1.7 on the reference signature: it stays off in normal working.

    The voiceband checks of E.2 treat the splitter as linear. That holds
    while no normal signal reaches the clamp threshold.
    """
    lowest = min(s.threshold for s in signature_corners(end))
    leak = max(signature_bounds(end, lambda s: s.dc_current(v))[1] for v in range(0, -61, -1))
    residue = ADSL_LINE_PEAK * 10 ** (-min(adsl_band_attenuation(end, splitter, f)
                                           for f in ADSL_HZ) / 20)
    from splitter_readings import below
    return [("E.2.1.7 current at 0 to -60 V normal battery (µA)", leak * 1e6, None, 0.0),
            ("E.2.1.7 4-tone peak at -9 dBm into 900 Ω (V)", four_tone_peak(), None, below(lowest)),
            ("E.2.1.7 3.0 V p-p balance test, metallic peak (V)", 1.5, None, below(lowest)),
            ("E.2.1.7 ADSL residue at the POTS port (V)", residue, None, below(lowest))]


def signature_reading_checks(m):
    """E.2.1.7 on a built signature from metallic test readings.

    `dc_ua` maps tip-to-ring volts to µA. A remote signature also needs
    `ac_peak_ua`, peak volts to peak µA at `ac_hz`. Each reading must lie
    within the Figure E.5 tolerance bounds, give or take LEAKAGE_UA.
    """
    import splitter_readings as readings
    end = m["end"]
    if end not in SIGNATURES:
        raise ValueError("E.2.1.7 end must be CO or R")
    tables = [("dc_ua", "DC", lambda v: lambda s: s.dc_current(v))]
    if end == "R":
        hz = readings.number(m["ac_hz"], "ac_hz")
        if hz <= 0:
            raise ValueError("ac_hz must be positive")
        tables.append(("ac_peak_ua", f"{hz:g} Hz peak",
                       lambda v: lambda s: s.peak_current(abs(v), hz)))
    checks, shown = [], False
    for key, label, test in tables:
        table = m[key]
        if not isinstance(table, dict) or not table:
            raise ValueError(f"{key}: expected a volts-to-µA object")
        for name, reading in table.items():
            v = float(name)
            if not math.isfinite(v):
                raise ValueError(f"{key}: invalid voltage {name}")
            low, high = signature_bounds(end, test(v))
            low, high = low * 1e6 - LEAKAGE_UA, high * 1e6 + LEAKAGE_UA
            shown |= low > 0
            checks.append((f"E.2.1.7 {label} at {v:g} V (µA)", readings.number(reading, key),
                           low, high))
    if not shown:
        raise ValueError("no reading drives the signature into conduction")
    return checks
