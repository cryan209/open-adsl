"""Distributed common/differential copper model with one asymmetric fault.

Vd = Vtip - Vring, Id = (Itip - Iring)/2; Vc = (Vtip + Vring)/2,
Ic = Itip + Iring. Both ends have 50 ohms per conductor to earth, hence
100 ohms differential and 25 ohms common. Input levels are incident waves.
"""
import cmath
from dataclasses import dataclass
import math

import copper
import g9961
import metallic


@dataclass(frozen=True)
class Conversion:
    """Rows are differential receivers, columns common-mode sources C, R."""
    s11: complex
    s21: complex
    s22: complex
    s12: complex


def _common(section, earth_cap, f):
    # With no mutual inductance assumed, both wires carry half of Ic.
    r, l, _, _ = g9961.primary(section.gauge, f)
    z = complex(r, math.tau*f*l)/4
    y = 2j*math.tau*f*earth_cap
    if not y:
        return 1, z*section.metres/1000, 0, 1
    theta = cmath.sqrt(z*y)*section.metres/1000
    z0 = cmath.sqrt(z/y)
    a, s = cmath.cosh(theta), cmath.sinh(theta)
    return a, z0*s, s/z0, a


def _arm(matrix, load):
    # Looking out from the discontinuity towards a terminated cable end:
    # driving impedance and voltage transfer to the end. Each arm is uniform.
    a, b, c, d = matrix
    return (a*load+b)/(c*load+d), 1/(a+b/load)


@dataclass(frozen=True)
class Circuit:
    left: copper.Cable
    fault: object
    right: copper.Cable
    earth_cap: float = 40e-9

    def __post_init__(self):
        if not isinstance(self.fault, (metallic.Joint, metallic.Contact)):
            raise ValueError('expected one series joint or earth contact')
        if isinstance(self.fault, metallic.Contact) and (self.fault.dc or self.fault.ac):
            raise ValueError('foreign sources are not passive terminations')
        for cable in (self.left, self.right):
            if not 0 <= self.earth_cap <= 2*g9961.primary(cable.gauge, 0)[2]:
                raise ValueError('earth capacitance outside differential budget')

    def meter(self):
        return metallic.Pair((self.left, self.fault, self.right), earth_cap=self.earth_cap)

    def _solve(self, f):
        copper._nonnegative(f)
        left, right = self.left.matrix(f), self.right.matrix(f)
        dl, pl = _arm(left, 100)
        dr, pr = _arm(right, 100)
        cl, ql = _arm(_common(self.left, self.earth_cap, f), 25)
        cr, qr = _arm(_common(self.right, self.earth_cap, f), 25)
        # Open-circuit Thevenin voltage at the joint for 1 V incident at
        # the respective end: twice the incident wave behind the port load.
        ul, ur = 2*ql*cl/25, 2*qr*cr/25
        if isinstance(self.fault, metallic.Joint):
            total = self.fault.tip+self.fault.ring
            coupling = (self.fault.tip-self.fault.ring)/2
            common = cl+cr+total/4
            series = total-coupling**2/common
            discontinuity = (1, series, 0, 1)
            # The two modes are coupled series loops. Solve for Id, then
            # observe the voltage across each terminated arm (opposite signs).
            k = coupling/(common*(dl+dr+series))
            cross = Conversion(pl*dl*k*ul, -pr*dr*k*ul, pr*dr*k*ur, -pl*dl*k*ur)
        else:
            g = 1/self.fault.ohms
            coupling = g/2 if self.fault.leg == 'tip' else -g/2
            common = 1/cl+1/cr+g
            shunt = g/4-coupling**2/common
            discontinuity = (1, 0, shunt, 1)
            # Here the modes share a shunt node. Both ends see the same
            # polarity; common drives enter as Norton currents.
            k = -coupling/(common*(1/dl+1/dr+shunt))
            cross = Conversion(pl*k*ul/cl, pr*k*ul/cl, pr*k*ur/cr, pl*k*ur/cr)
        a, b, c, d = g9961._chain(g9961._chain(left, discontinuity), right)
        den = a+b/100+c*100+d
        data = copper.Ports((a+b/100-c*100-d)/den, 2/den, (-a+b/100-c*100+d)/den)
        return data, cross

    def ports(self, f):
        return self._solve(f)[0]

    def conversion(self, f):
        return self._solve(f)[1]

    def gain(self, f):
        return self.ports(f).s21

    def loss_db(self, f):
        return -20*math.log10(abs(self.gain(f)))


@dataclass(frozen=True)
class _Cross:
    circuit: Circuit

    def ports(self, f):
        return self.circuit.conversion(f)


class Line(copper.Line):
    """Same clock and histories for differential traffic and equal-leg pickup."""
    def __init__(self, circuit, fs, *, taps=1024, delay=64, noise=None, seed=1):
        super().__init__(circuit, fs, taps=taps, delay=delay, noise=noise, seed=seed)
        self.cross = copper.Line(_Cross(circuit), fs, taps=taps, delay=delay)

    def switch(self, at, network, *, fade=0):
        super().switch(at, network, fade=fade)
        self.cross.switch(at, _Cross(network), fade=fade)

    def push(self, central, remote, *, common_c=None, common_r=None):
        n = len(central)
        if any(x is not None and len(x) != n for x in (remote, common_c, common_r)):
            raise ValueError('all signals must advance on the same clock')
        a, b = super().push(central, remote)
        c, d = self.cross.push([0.]*n if common_c is None else common_c,
                               [0.]*n if common_r is None else common_r)
        return [x+y for x, y in zip(a, c)], [x+y for x, y in zip(b, d)]
