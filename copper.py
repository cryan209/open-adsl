"""Reciprocal telephone-pair networks and simultaneous, stateful PCM transport.

Port 1 = central office (C), port 2 = remote (R). Inputs are incident voltage
waves, outputs are returning waves, all in volts with 100 ohm references.
Cable RLGC is from g9961. Lumped loads and topology transitions are experiments.
"""
from dataclasses import dataclass
from functools import lru_cache
import math
import random

import dmt
import g9961
import splitter

Z = 100.


def _nonnegative(*values):
    if any(not math.isfinite(x) or x < 0 for x in values):
        raise ValueError('expected finite nonnegative component values')


@dataclass(frozen=True)
class Cable:
    metres: float
    gauge: object = 26

    def __post_init__(self):
        _nonnegative(self.metres)
        g9961.primary(self.gauge, 0)

    def matrix(self, f):
        if not f:
            return 1, g9961.primary(self.gauge, 0)[0]*self.metres/1000, 0, 1
        return g9961._abcd('section', self.gauge, self.metres, f)


@dataclass(frozen=True)
class Series:
    """Loop resistance (ohms) and inductance (H), e.g. a joint or choke."""
    ohms: float = 0
    henries: float = 0

    def __post_init__(self):
        _nonnegative(self.ohms, self.henries)

    def matrix(self, f):
        return 1, complex(self.ohms, math.tau*f*self.henries), 0, 1


@dataclass(frozen=True)
class LowPass:
    """Differential line-to-phone path of an existing splitter design."""
    design: splitter.Splitter = splitter.E2_REMOTE

    def matrix(self, f):
        if not f:
            return splitter.series(self.design.dc_resistance())
        return self.design.lpf(f)


@dataclass(frozen=True)
class Load:
    """Parallel R and C across the pair. Default is an open circuit."""
    ohms: float = math.inf
    farads: float = 0

    def __post_init__(self):
        if not self.ohms > 0:
            raise ValueError('use a positive resistance or infinity')
        _nonnegative(self.farads)

    def admittance(self, f):
        return complex(1/self.ohms, math.tau*f*self.farads)

    def matrix(self, f):
        return 1, 0, self.admittance(f), 1


@dataclass(frozen=True)
class Branch:
    """A shunt spur, potentially branched itself, with a far-end load."""
    spur: 'Network'
    load: Load = Load()

    def matrix(self, f):
        return 1, 0, self.spur.input_y(f, self.load), 1


@dataclass(frozen=True)
class Ports:
    s11: complex
    s21: complex
    s22: complex


@dataclass(frozen=True)
class Network:
    parts: tuple

    def __post_init__(self):
        object.__setattr__(self, 'parts', tuple(self.parts))
        if not all(isinstance(p, (Cable, Series, LowPass, Load, Branch)) for p in self.parts):
            raise ValueError('expected cable, series impedance, filter, load or branch')

    @classmethod
    def from_loop(cls, loop):
        parts = []
        for kind, gauge, metres in loop.parts:
            section = Cable(metres, gauge)
            if kind == 'section':
                parts.append(section)
            elif kind == 'tap':
                parts.append(Branch(cls((section,))))
            else:
                raise ValueError('unknown G.996.1 section type')
        return cls(tuple(parts))

    @property
    def length(self):
        return sum(p.metres for p in self.parts if isinstance(p, Cable))

    def matrix(self, f):
        _nonnegative(f)
        m = (1, 0, 0, 1)
        for p in self.parts:
            m = g9961._chain(m, p.matrix(f))
        return m

    def input_y(self, f, load=Load(Z)):
        a, b, c, d = self.matrix(f)
        y = load.admittance(f)
        return (c+d*y)/(a+b*y)

    def ports(self, f):
        a, b, c, d = self.matrix(f)
        den = a+b/Z+c*Z+d
        # All supported elements are reciprocal: S12 = S21. Avoid evaluating
        # ad-bc numerically on long, high-loss cables.
        return Ports((a+b/Z-c*Z-d)/den, 2/den, (-a+b/Z-c*Z+d)/den)

    def gain(self, f, zs=Z, zl=Z):
        """g9961.Loop-compatible insertion gain, relative to a direct wire."""
        a, b, c, d = self.matrix(f)
        return (zs+zl)/(a*zl+b+zs*(c*zl+d))

    def loss_db(self, f):
        return -20*math.log10(abs(self.gain(f)))


@dataclass(frozen=True)
class Terminated:
    """One-port fixture for a disconnected remote. None is a metallic short.

    The unused R port of the test instrument sees a separate matched load.
    """
    network: Network
    load: Load = Load()

    def ports(self, f):
        a, b, c, d = self.network.matrix(f)
        if self.load is None:
            voltage, current = b, d
        else:
            y = self.load.admittance(f)
            voltage, current = a+b*y, c+d*y
        return Ports((voltage-Z*current)/(voltage+Z*current), 0j, 0j)


def home(metres, *, gauge=26, extension=15, stub=30, off_hook=False, filtered=False,
         central_filter=False):
    """Illustrative telephone and optional open extension at the remote jack."""
    phone = Load(600, 4.7e-9) if off_hook else Load(1e6, 100e-12)
    if filtered and central_filter:
        raise ValueError('choose a phone-end filter or a premises splitter')
    spur = [Cable(extension, gauge)]
    if filtered:
        spur.append(LowPass())
    wiring = [Branch(Network(spur), phone)]
    if stub:
        wiring.append(Branch(Network((Cable(stub, gauge),))))
    if central_filter:
        wiring = [Branch(Network([LowPass()]+wiring))]
    return Network([Cable(metres, gauge)]+wiring)


def _real_ifft(bins):
    return [x.real/len(bins) for x in dmt.float_fft([z.conjugate() for z in bins])]


@lru_cache(maxsize=12)
def _filters(network, fs, taps, delay):
    """Sample S parameters, shift the IFFT to allow precursor and truncate.

    Linear convolution uses a separate zero-padded transform. The delay is
    bookkeeping latency, common to all three paths, not extra cable length.
    """
    n = 4*taps
    ports = [network.ports(k*fs/n) for k in range(n//2+1)]
    out = []
    # Ordinary voltage-wave ports are reciprocal. A common-input to
    # differential-output block may have distinct cross-end transfers.
    attrs = ('s11', 's21', 's22')
    if hasattr(ports[0], 's12'):
        attrs += ('s12',)
    for attr in attrs:
        half = [complex(getattr(p, attr)) for p in ports]
        half[-1] = half[-1].real
        h = _real_ifft(half+[z.conjugate() for z in half[-2:0:-1]])
        impulse = h[-delay:]+h[:taps-delay] if delay else h[:taps]
        # A hard cut leaks long voice-band LC ringing into the much weaker
        # DSL passband. Taper the precursor and final half, not the main lobe.
        tail = (taps-delay)//2
        for i in range(tail):
            impulse[-1-i] *= .5-.5*math.cos(math.pi*i/tail)
        for i in range(delay//2):
            impulse[i] *= .5-.5*math.cos(math.pi*i/(delay//2))
        out.append(dmt.float_fft(impulse+[0.]*taps))
    return tuple(out)


class Line:
    """Overlap-save 2-port. Schedule changes and interference in output samples.

    Switches mix the outputs of two stationary filters sharing all input
    history. They are quasi-static, not a circuit solver for switching transients.
    """
    def __init__(self, network, fs, *, taps=1024, delay=64, noise=None, seed=1):
        if not math.isfinite(fs) or fs <= 0 or taps < 16 or taps & (taps-1) or not 0 <= delay < taps:
            raise ValueError('expected positive clock, power-of-two taps and delay in range')
        if noise is not None and not math.isfinite(noise):
            raise ValueError('expected finite noise density in dBm/Hz')
        self.network, self.fs, self.taps, self.delay = network, fs, taps, delay
        self.sigma = 0 if noise is None else math.sqrt(Z*fs/2*10**((noise-30)/10))
        self.rng = (random.Random(seed), random.Random(seed+1))
        self.at = 0
        self.history = ([0.]*taps, [0.]*taps)
        self.changes = []
        self.interference = []

    def switch(self, at, network, *, fade=0):
        if not isinstance(at, int) or not isinstance(fade, int) or at < self.at or fade < 0:
            raise ValueError('expected a future sample and nonnegative fade length')
        if self.changes and at < self.changes[-1][0]+max(1, self.changes[-1][2]):
            raise ValueError('schedule switches in order without overlapping fades')
        self.changes.append((at, network, fade))

    def inject(self, at, end, volts):
        """Add receiver-local interference at C or R, after the cable."""
        if end not in ('C', 'R') or not isinstance(at, int) or at < self.at:
            raise ValueError('expected a future sample at C or R')
        self.interference.append((at, int(end == 'R'), tuple(volts)))

    def _block(self, c, r):
        size = len(c)
        n = self.taps
        tx = [h+list(x) for h, x in zip(self.history, (c, r))]
        self.history = tuple(x[-n:] for x in tx)
        a, b = [dmt.float_fft(x+[0.]*(n-size)) for x in tx]

        def response(network):
            left, through, right, *reverse = _filters(network, self.fs, n, self.delay)
            back = reverse[0] if reverse else through
            return [_real_ifft([x*u+y*v for x, y, u, v in zip(a, b, p, q)])[n:n+size]
                    for p, q in ((left, back), (through, right))]

        out = response(self.network)
        while self.changes and self.changes[0][0] < self.at+size:
            start, network, fade = self.changes[0]
            new = response(network)
            for i in range(max(0, start-self.at), size):
                weight = min(1., (self.at+i-start+1)/fade) if fade else 1.
                for old, target in zip(out, new):
                    old[i] += weight*(target[i]-old[i])
            if start+fade > self.at+size:
                break
            self.network = network
            self.changes.pop(0)
        if self.sigma:
            for x, rng in zip(out, self.rng):
                for i in range(size):
                    x[i] += rng.gauss(0, self.sigma)
        for start, end, volts in self.interference:
            for i in range(max(self.at, start), min(self.at+size, start+len(volts))):
                out[end][i-self.at] += volts[i-start]
        self.at += size
        self.interference = [e for e in self.interference if e[0]+len(e[2]) > self.at]
        return out

    def burst(self, samples, fs, psd, *, upstream=False):
        """Half-duplex modem adapter: unit PSD to volts, omit FIR latency.

        Advances both ports through the record and delay guard. Noise, if
        configured, belongs to this line rather than the calling modem.
        """
        if fs != self.fs:
            raise ValueError('modem and line clocks must match')
        scale = math.sqrt(Z*10**((psd-30)/10))
        launch = [x*scale for x in samples]+[0.]*self.delay
        quiet = [0.]*len(launch)
        if upstream:
            received, _ = self.push(quiet, launch)
        else:
            _, received = self.push(launch, quiet)
        return [x/scale for x in received[self.delay:]]

    def push(self, central, remote):
        """Clock equal-length real voltage arrays; return (C receive, R receive)."""
        if len(central) != len(remote):
            raise ValueError('both ports must advance the same number of samples')
        c, r = [], []
        for i in range(0, len(central), self.taps):
            a, b = self._block(central[i:i+self.taps], remote[i:i+self.taps])
            c.extend(a)
            r.extend(b)
        return c, r
