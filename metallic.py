"""Simulated low-frequency tip/ring/earth tests on disconnected telephone pairs.

The instrument sees terminal voltages only. DC and low-frequency pi sections
share differential cable constants with copper.py. Earth capacitances, source
impedances and instrument settings are bench assumptions, not operator limits.
"""
from dataclasses import dataclass
import math
from typing import Optional

import copper
import g9961
import splitter


@dataclass(frozen=True)
class Joint:
    tip: float = 0
    ring: float = 0

    def __post_init__(self):
        copper._nonnegative(self.tip, self.ring)


@dataclass(frozen=True)
class Contact:
    """Resistive contact to earth or a foreign source. AC is an RMS phasor."""
    leg: str
    ohms: float
    dc: float = 0
    ac: complex = 0j
    hz: float = 50

    def __post_init__(self):
        if self.leg not in ('tip', 'ring') or self.ohms <= 0 or self.hz <= 0:
            raise ValueError('expected tip/ring, positive resistance and frequency')
        copper._nonnegative(self.ohms, self.hz, abs(self.dc), abs(self.ac))


class Pair:
    """Metallic fixture. A branch has its own cable nodes, not just extra C."""
    def __init__(self, parts, *, earth_cap=40e-9):
        self.parts = tuple(parts)
        copper._nonnegative(earth_cap)
        self.earth_cap = earth_cap  # F/km per conductor, equal on both legs

    def differential(self):
        """Project series resistance onto a floating metallic loop for DSL."""
        parts = []
        for p in self.parts:
            if isinstance(p, Contact):
                raise ValueError('earth and foreign sources require a common-mode DSL model')
            if isinstance(p, Joint):
                p = copper.Series(p.tip+p.ring)
            parts.append(p)
        return copper.Network(parts)

    def read(self, hz, drive, source, *, strap=False):
        """Return tip/ring phasors with each drive behind `source` ohms.

        The optional remote relay connects a calibrated 1 ohm termination.
        This is a parallel nodal simulation, not a measurement on live wiring.
        """
        if len(drive) != 2:
            raise ValueError('expected a tip and ring drive')
        if not 0 <= hz <= 4000 or not 0 < source < math.inf:
            raise ValueError('expected 0..4000 Hz and finite positive source resistance')
        w = math.tau*hz
        net = splitter.Network()
        start = net.node(), net.node()
        injections = {}

        def feed(node, volts, r):
            net.add(node, 0, r)
            injections[node] = injections.get(node, 0)+volts/r

        def cap(a, b, farads):
            if w and farads:
                net.add(a, b, 1/(1j*w*farads))

        def series(nodes, impedances):
            ends = []
            for i, z in zip(nodes, impedances):
                j = net.node() if z else i
                if z:
                    net.add(i, j, z)
                ends.append(j)
            return tuple(ends)

        def build(nodes, parts):
            for part in parts:
                if isinstance(part, copper.Cable):
                    r, l, c, _ = g9961.primary(part.gauge, hz)
                    # Equal leg-to-earth capacitors contribute half their
                    # individual value under balanced differential drive.
                    mutual = c-self.earth_cap/2
                    if mutual < 0:
                        raise ValueError('earth capacitance exceeds differential budget')
                    count = max(1, math.ceil(part.metres/125)) if hz else 1
                    km = part.metres/1000/count
                    z = complex(r, w*l)*km/2
                    for _ in range(count):
                        end = series(nodes, (z, z))
                        for a, b in (nodes, end):
                            cap(a, b, mutual*km/2)
                            cap(a, 0, self.earth_cap*km/2)
                            cap(b, 0, self.earth_cap*km/2)
                        nodes = end
                elif isinstance(part, copper.Branch):
                    build(nodes, part.spur.parts+(part.load,))
                elif isinstance(part, copper.LowPass):
                    design = part.design
                    for leg, notch, shunt, *damping in design.sections:
                        z = complex(2*design.r_dc, w*2*leg)
                        z /= 1+1j*w*notch*z/2
                        nodes = series(nodes, (z/2, z/2))
                        if w and shunt:
                            net.add(*nodes, (damping[0] if damping else 0)+1/(1j*w*shunt))
                elif isinstance(part, copper.Load):
                    net.add(*nodes, part.ohms)
                    cap(*nodes, part.farads)
                elif isinstance(part, Joint):
                    nodes = series(nodes, (part.tip, part.ring))
                elif isinstance(part, copper.Series):
                    nodes = series(nodes, (complex(part.ohms, w*part.henries)/2,)*2)
                elif isinstance(part, Contact):
                    volts = part.dc if not hz else (part.ac if hz == part.hz else 0)
                    feed(nodes[int(part.leg == 'ring')], volts, part.ohms)
                else:
                    raise ValueError(f'unsupported metallic component: {part!r}')
            return nodes

        for node, volts in zip(start, drive):
            feed(node, volts, source)
        end = build(start, self.parts)
        if strap:
            net.add(*end, STRAP)
        voltages = net.voltages(injections)
        return tuple(voltages[i] for i in start)


STRAP = 1.


def admittance(read, hz=0, *, strap=False):
    """Infer Y=I V^-1 from two independent incremental voltage experiments."""
    source = 1000.
    idle = read(hz, (0, 0), source, strap=strap)

    def column(drive):
        measured = read(hz, drive, source, strap=strap)
        return tuple(v-v0 for v, v0 in zip(measured, idle))

    a, c = column((1, 0))
    b, d = column((0, 1))
    det = a*d-b*c
    # I = (identity - V)/source, so Y = (V^-1 - identity)/source.
    return ((d/det-1)/source, -b/det/source, -c/det/source, (a/det-1)/source)


def _metallic(y):
    a, b, c, d = y
    return (a-b-c+d)/4


def _resistance(y):
    return 1/y.real if y.real > 1e-10 else math.inf


@dataclass(frozen=True)
class Report:
    dc: tuple
    ac: tuple
    loop: Optional[float] = None
    insulation: Optional[float] = None
    tip: Optional[float] = None
    ring: Optional[float] = None
    farads: Optional[float] = None
    balance: Optional[float] = None

    @property
    def foreign(self):
        return self.loop is None

    def distances(self, gauge):
        if self.foreign:
            raise ValueError('passive measurements inhibited')
        r, _, c, _ = g9961.primary(gauge, 0)
        return self.loop*1000/r, self.farads*1000/c


def test_pair(read, *, mains=50):
    """Probe a simulation callback; no access to its topology or cable gauge."""
    dc = tuple(x.real for x in read(0, (0, 0), 10e6))
    ac = read(mains, (0, 0), 10e6)
    # Illustrative interlock, not a safety threshold for physical equipment.
    if any(abs(v) > .5 for pair in (dc, ac) for v in (*pair, pair[0]-pair[1])):
        return Report(dc, ac)
    a, b, c, d = admittance(read)
    loop = _resistance(_metallic(admittance(read, strap=True)))-STRAP
    capacitance = _metallic(admittance(read, 25)).imag/(math.tau*25)
    # Equal 1 V common-mode drives through matched 50 ohm arms. Subtract
    # the undriven reading so external sources are not counted as conversion.
    idle = read(1000, (0, 0), 50)
    t, r = read(1000, (1, 1), 50)
    balance = -20*math.log10(max(1e-8, abs((t-idle[0])-(r-idle[1]))))
    return Report(dc, ac, loop, _resistance(-(b+c)/2), _resistance(a+b),
                  _resistance(c+d), capacitance, balance)
