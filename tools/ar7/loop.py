"""A copper pair between the G.dmt peer and the 502T, with the receive path
that the firmware programs behind it.

The cable is `copper.py`'s: two linear filters at 2.208 MS/s, so a symbol
smears into the next one as it does on a real pair. What follows it is the
AR7's own: the converter, the 32-tap time-domain equaliser at 0x02030100 and
the frame length at 0x02010424. The firmware computes the taps, and moves its
symbol boundary by writing one odd frame length. The bench obeys both.
"""

from dataclasses import dataclass
from functools import lru_cache
from cmath import exp
from math import cos, log, log2, pi, sqrt
from random import Random

import copper
import g9961
from dmt import fir, float_fft, gauss_add

FS = 2208000
TAPS = 1024
LEAD = 64                       # Samples kept ahead of the wavefront for precursors.
FRAME = 0x02010424              # Receive frame length, bytes.
TEQ = 0x02030100                # 32 words, each two Q14 taps, low half first.
UNITY = 1 << 14
# Assumed. On the flat bench signals arrive at up to full scale and need 1/128.
# Here the firmware's gain control brings them down to peaks near 4600. At
# 1/128 the weakest tones would then be one count high, where rounding a fixed
# 4-point MEDLEY tone looks noise-free and draws more bits than it can carry.
# `fft_bank` also dithers, for the top tones of a 1 km line.
FFT_SCALE = 32
# dB, as the firmware counts them: holding its gain search at each step in turn
# on a lossless line moved the attenuation in R-MSG-RA by these amounts. The
# steps past 13 and 4 add nothing. The same search fixes OFFSET with FFT_SCALE:
# together they make a lossless line read 0 dB. At no gain such a line then
# peaks near 3850, just under the 4600 the firmware aims for.
PGA = (tuple(3 * min(n, 13) for n in range(16)), tuple(3 * min(n, 4) for n in range(8)),
       tuple(range(16)))
OFFSET = -16.5
PGA_12, PGA_3 = 0x02040004, 0x02040005  # Gain stages: 1 and 2 (low, high nibble), 3 (low).
# The high nibble of PGA_3 sets the analog equaliser, 0 to 5.
AEQ_STEP = 6.4                  # dB/MHz a step.
AEQ_ZERO = 300e3                # Assumed: where it neither amplifies nor attenuates.
AEQ_TAPS = 256
# The switch for the hybrid's balance network: one bit each for 1 to 4, none for 0.
HYBRID = 0x02040010
# Assumed: ohms, then ohms in parallel with nF. 0 is a plain resistor. The rest
# are standard values near the best fit to the input impedance over tones 6 to 32
# of 4 km of 26 AWG, 5 km of 24 AWG, 600 m of 26 AWG, and a pair with a tap.
BALANCE = (100, 0, 0), (120, 270, 47), (110, 240, 68), (100, 200, 33), (91, 560, 110)
FILTER = 0x02040024             # Receive high-pass: two sections of exponent, a1, a2, b0, b1, b2.
FILTER_TAPS = 256


def parse_loop(text):
    """A cable as METRES or METRES/GAUGE (26 AWG if not given), or a test loop by name."""
    if text in g9961.LOOPS:
        return copper.Network.from_loop(g9961.LOOPS[text])
    metres, _, gauge = text.partition("/")
    try:
        cable = copper.Cable(float(metres), int(gauge or 26))
    except ValueError:
        raise ValueError(f"{text!r} is neither METRES[/24 or 26] nor one of {', '.join(g9961.LOOPS)}") from None
    return copper.Network((cable,))


def noise_snr(floor):
    """`line.Noise` levels for a noise density in dBm/Hz at both ends.

    They are SNRs before any cable: C-MEDLEY goes out at -40 dBm/Hz less the
    12 dB cutback, R-MEDLEY at -38 dBm/Hz.
    """
    return -52.0 - floor, -38.0 - floor


def parse_crosstalk(text):
    """KIND:N as a (kind, count) disturber."""
    kind, _, count = text.partition(":")
    if kind not in DISTURBERS or not count.isdecimal() or not 1 <= int(count) <= 49:
        raise ValueError(f"{text!r} is not KIND:N with a kind of {', '.join(DISTURBERS)} and N from 1 to 49")
    return kind, int(count)


# What N pairs of each service leave at the 502T and at the central end: G.996.1
# clause 7. The ADSL disturber downstream fills all subcarriers, 7 to 32 too.
DISTURBERS = {
    "adsl": (("adsl-up-next", "adsl-down-fext"), ("adsl-down-next", "adsl-up-fext")),
    "dsl": (("dsl-next",),) * 2,
    "hdsl": (("hdsl-next",),) * 2,
    "t1": (("t1-next",),) * 2,
}


def crosstalk_psd(disturbers, network, way):
    """Crosstalk in W/Hz, a function of Hz, at the end that receives `way`."""
    sources = [(source, n) for kind, n in disturbers for source in DISTURBERS[kind][way == "up"]]
    return g9961.Noise(sources, network, awgn_dbm=None).psd


@lru_cache(maxsize=8)
def shaping(disturbers, network, way, rate=FS):
    """Filter that turns white noise of 0 dBm/Hz into the crosstalk's spectrum.

    Below the full rate, for G.hs, it ends with the central receiver's band.
    """
    psd, size = crosstalk_psd(disturbers, network, way), 4 * TAPS
    bins = [sqrt(psd(i * rate / size) / 1e-3) * (up_band(i * rate / size) if rate < FS else 1) + 0j
            for i in range(size // 2 + 1)]
    h = copper._real_ifft(bins + bins[-2:0:-1])
    # Zero phase, so centred. The taper keeps a cut from filling the spectrum's gaps.
    return tuple(h[i] * (.5 + .5 * cos(pi * i / (TAPS // 2))) for i in range(-TAPS // 2, TAPS // 2))


class Crosstalk:
    """Coloured noise from neighbouring pairs. State carries over from block to block."""

    def __init__(self, disturbers, network, way, sigma, seed, rate=FS):
        """`sigma` is that of white noise of 0 dBm/Hz in the receiver's units, at `rate`."""
        self.taps = shaping(disturbers, network, way, rate)
        self.sigma, self.rng = sigma, Random(f"{seed}/crosstalk/{way}/{rate}")
        self.history = self.white(TAPS - 1)

    def white(self, count):
        out = gauss_add(self.rng, [0.0] * count, 1.0, self.sigma)
        return [self.rng.gauss(0, self.sigma) for _ in range(count)] if out is None else list(out)

    def add(self, values):
        white = self.white(len(values))
        noise = fir(self.history, white, self.taps)
        self.history = [*self.history, *white][1 - TAPS:]
        return [v + n for v, n in zip(values, noise)]


@dataclass(frozen=True)
class Fault:
    """A dropout, or with `floor` in dBm/Hz a noise burst, during SHOWTIME.

    `start` and `length` are in symbols (4059 a second) from the first of
    SHOWTIME. It hits the end of the cable, ahead of the receiver's noise.
    """
    start: int
    length: int
    floor: float | None = None
    way: str = "down"

    def __post_init__(self):
        if self.start < 0 or self.length < 1 or self.way not in ("down", "up", "both"):
            raise ValueError("expected START:LENGTH in symbols, and down, up or both")
        if self.floor is not None and not -160 <= self.floor <= -60:
            raise ValueError("expected a burst between -160 and -60 dBm/Hz")

    @classmethod
    def parse(cls, text, burst):
        """START:LENGTH[:WAY], or START:LENGTH:DBM_PER_HZ[:WAY] for a burst."""
        fields = text.split(":")
        if not 2 + burst <= len(fields) <= 3 + burst:
            raise ValueError(f"{text!r} is not START:LENGTH{':DBM_PER_HZ' if burst else ''}[:WAY]")
        return cls(int(fields[0]), int(fields[1]), float(fields[2]) if burst else None,
                   *fields[2 + burst:])

    def hits(self, symbol, way):
        return self.way in (way, "both") and self.start <= symbol < self.start + self.length

    def apply(self, values, sigma, seed):
        if self.floor is None:
            return [0.0] * len(values)
        rng = Random(f"{seed}/fault/{self.start}")
        return [v + rng.gauss(0, sigma) for v in values]


@lru_cache(maxsize=4)
def response(network):
    """Impulse response of the insertion gain, the same in both directions."""
    bins = copper._filters(network, FS, TAPS, LEAD)[1]
    return tuple(copper._real_ifft(bins)[:TAPS])


class Cable:
    """One direction of the pair. State carries over from block to block."""

    def __init__(self, network):
        self.taps = response(network)
        self.history = [0.0] * (TAPS - 1)

    def push(self, values):
        out = fir(self.history, values, self.taps)
        self.history = [*self.history, *values][1 - TAPS:]
        return out


def up_gain(network):
    """Mean voltage gain over the upstream tones, for automatic gain."""
    return sum(abs(network.gain(k * 4312.5)) for k in range(6, 32)) / 26


def up_band(f):
    """Edge of the central end's receive filter: open to 150 kHz, closed from 300 kHz."""
    return .5 - .5 * cos(pi * min(1, max(0, (300e3 - f) / 150e3)))


@lru_cache(maxsize=4)
def up_equalizer(network):
    """Inverse of the cable's shape over the upstream band, of mean gain one.

    It stands for the central end's own time-domain equaliser. A filter leaves
    each tone's SNR alone and takes away the smearing between symbols that
    would otherwise cap it. It reaches down to DC, as a sharp edge below tone 7
    would ring for longer than the prefix, and tapers off from 150 to 300 kHz.
    """
    size, mean = 4 * TAPS, up_gain(network)
    bins = []
    for i in range(size // 2 + 1):
        f = i * FS / size
        weight = up_band(f)
        bins.append(weight * mean / network.gain(f) if weight else 0j)
    bins[-1] = 0j
    h = copper._real_ifft(bins + [z.conjugate() for z in bins[-2:0:-1]])
    return tuple(h[-TAPS // 2:] + h[:TAPS // 2])


class Upstream:
    """The pair towards the central end, its noise, and its equaliser."""

    def __init__(self, network, sigma, seed, crosstalk=None):
        self.cable, self.crosstalk = Cable(network), crosstalk
        self.taps = up_equalizer(network)
        self.history = [0.0] * (TAPS - 1)
        self.sigma, self.rng = sigma, Random(seed)

    def push(self, values, disturb=None):
        heard = self.cable.push(values)
        if disturb:
            heard = disturb(heard)
        if self.sigma:
            noisy = gauss_add(self.rng, heard, 1.0, self.sigma)
            heard = [v + self.rng.gauss(0, self.sigma) for v in heard] if noisy is None else noisy
        if self.crosstalk:
            heard = self.crosstalk.add(heard)
        out = fir(self.history, heard, self.taps)
        self.history = [*self.history, *heard][1 - TAPS:]
        return out


@lru_cache(maxsize=8)
def analog_equalizer(setting):
    """Causal, minimum-phase filter whose gain in dB rises straight with frequency."""
    size, half = 8 * AEQ_TAPS, 4 * AEQ_TAPS
    slope = AEQ_STEP * setting / 1e6 * log(10) / 20
    # The real cepstrum, folded onto positive time, gives the minimum phase.
    cepstrum = copper._real_ifft([complex(slope * (min(i, size - i) * FS / size - AEQ_ZERO)) for i in range(size)])
    folded = [c * (1 if i in (0, half) else 2 if i < half else 0) for i, c in enumerate(cepstrum)]
    return tuple(copper._real_ifft([exp(z) for z in float_fft(folded)])[:AEQ_TAPS])


def transmit_filter(f):
    """Assumed: the 502T's transmit filter just meets G.992.1's upstream mask.

    That falls by 48 dB an octave from 138 kHz. Past 276 kHz the firmware's own
    interpolation filter closes too, and is shut from 414 kHz.
    """
    if f >= 414e3:
        return 0.0
    edge = 1.0 if f <= 276e3 else .5 + .5 * cos(pi * (f - 276e3) / 138e3)
    return edge * (1.0 if f <= 138e3 else 10 ** (-48 * log2(f / 138e3) / 20))


def echo_gain(network, hybrid, f):
    """The echo over the transmitted wave: how far the line's input is from its balance.

    Behind 100 ohms the hybrid is a bridge. Balanced by 100 ohms it would pass
    just the line's reflection.
    """
    series, shunt, farads = BALANCE[hybrid]
    balance = series + shunt / (1 + 2j * pi * f * shunt * farads * 1e-9)
    return network.ports(f).s22 + (copper.Z - balance) / (copper.Z + balance)


def echo_filter(f):
    """Assumed: a second-order analog high-pass at 138 kHz ahead of the converter.

    Without it the test loops T#9 and T#13 do not connect. A fourth-order one
    gives nearly the same rates. It is applied to the echo alone, as it would
    take 3 dB or less off the lowest downstream tones.
    """
    return 1 / sqrt(1 + (138e3 / f) ** 4)


@lru_cache(maxsize=12)
def echo_response(network, hybrid):
    """The 502T's transmitter as its receiver hears it. The delay of TAPS / 2 is arbitrary."""
    size = 4 * TAPS
    bins = [complex(echo_gain(network, hybrid, f)) * transmit_filter(f) * echo_filter(f) if f < 414e3 else 0j
            for f in (max(i * FS / size, 100.0) for i in range(size // 2 + 1))]
    bins[0] = complex(bins[0].real)
    h = copper._real_ifft(bins + [z.conjugate() for z in bins[-2:0:-1]])
    return tuple(h[i] * (.5 + .5 * cos(pi * i / (TAPS // 2))) for i in range(-TAPS // 2, TAPS // 2))


class Echo:
    """The 502T's transmitter as its own receiver hears it, in receive counts."""

    def __init__(self, network, scale):
        """`scale` takes the transmitter's units to receive counts."""
        self.network, self.hybrid = network, 0
        self.scale = 4 * scale          # Four, for the zeros put between its samples.
        self.history = [0.0] * (TAPS - 1)
        # A frame is heard in the next one. The receiver's one odd frame leaves
        # the two clocks apart for good.
        self.queue = [0.0] * 512

    def push(self, samples):
        """One frame of the transmitter's 552-kS/s samples."""
        fine = [0.0] * (4 * len(samples) or 512)
        fine[:4 * len(samples):4] = [v * self.scale for v in samples]
        self.queue += fir(self.history, fine, echo_response(self.network, self.hybrid))
        self.history = [*self.history, *fine][1 - TAPS:]

    def add(self, values):
        heard, self.queue = self.queue[:len(values)], self.queue[len(values):]
        return [v + e for v, e in zip(values, heard)] + list(values[len(heard):])


@lru_cache(maxsize=8)
def digital_filter(registers):
    """Impulse response of the receive filter, from its twelve registers."""
    h = [1.0] + [0.0] * (FILTER_TAPS - 1)
    for section in (registers[:6], registers[6:]):
        unit = 1 << section[0]
        a1, a2, b0, b1, b2 = (signed(v) / unit for v in section[1:])
        x1 = x2 = y1 = y2 = 0.0
        for i, x in enumerate(h):
            y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            x1, x2, y1, y2, h[i] = x, x1, y, y1, y
    return tuple(h)


class Channel:
    """One of the AR7's two receive paths behind the converter: an equaliser and a frame clock."""

    def __init__(self, frame, teq):
        self.frame, self.teq = frame, teq
        self.taps = None        # Until the first write: straight through.
        # A length written in one frame applies two frames later. With one, the
        # first prefixed window would end 29 samples into the next symbol.
        self.length = self.latched = 512

    def program(self, address, value):
        if address == self.frame:
            if not 0 < value // 2 <= 1024:
                raise ValueError(f"receive frame length {value:#x} is not modelled")
            self.length = value // 2
        elif self.teq <= address < self.teq + 128:
            if self.taps is None:
                self.taps = [0] * 64
            at = (address - self.teq) // 2
            self.taps[at] = signed(value)
            self.taps[at + 1] = signed(value >> 16)

    def next_length(self):
        length, self.latched = self.latched, self.length
        return length

    def period(self, samples, late=0):
        """The 512 samples that end `late` before the last one, equalised."""
        end = len(samples) - late
        if self.taps is None:
            return tuple(samples[end - 512:end])
        return tuple(fir(samples[end - 512 - len(self.taps) + 1:end - 512], samples[end - 512:end],
                         [t / UNITY for t in self.taps]))


class Receiver:
    """The 502T's analog equaliser, converter, high-pass and two receive paths."""

    def __init__(self, echo=None):
        self.echo = echo
        self.filter = [14, 0, 0, UNITY, 0, 0] * 2
        self.sampled = [0] * (FILTER_TAPS - 1)
        self.stages = [0, 0, 0]
        self.setting = 0        # Of the analog equaliser.
        self.line = [0.0] * (AEQ_TAPS - 1)
        self.main, self.second = Channel(FRAME, TEQ), Channel(FRAME + 0x400, TEQ + 0x1000)
        self.history = [0] * 2048
        self.lag = 0            # Samples that the second path's frames end behind the first's.
        self.other = ()         # The second path's samples in this frame.

    @property
    def length(self):
        return self.main.length

    def program(self, writes):
        """Follow the register writes of one DSP frame."""
        for _, address, value in writes:
            if address == PGA_12:
                self.stages[:2] = value & 15, value >> 4 & 7
            elif address == PGA_3:
                self.stages[2], self.setting = value & 15, min(value >> 4 & 15, 5)
            elif address == HYBRID:
                if value & 15 not in (0, 1, 2, 4, 8):
                    raise ValueError(f"hybrid switch {value:#x} is not modelled")
                if self.echo:
                    self.echo.hybrid = (value & 15).bit_length()
            elif FILTER <= address < FILTER + 24:
                self.filter[(address - FILTER) // 2] = value
            else:
                self.main.program(address, value)
                self.second.program(address, value)

    def next_length(self):
        length = self.main.next_length()
        self.lag += length - self.second.next_length()
        return length

    def convert(self, values, training):
        """Add the echo, equalise, amplify, sample to 16 bits and filter.

        In training return one period.
        """
        scale = self.gain()
        if self.echo:
            values = self.echo.add(values)
        if self.setting:
            shaped = fir(self.line, values, analog_equalizer(self.setting))
        else:
            shaped = values
        self.line = [*self.line, *values][1 - AEQ_TAPS:]
        counts = [max(-32768, min(32767, round(v * scale))) for v in shaped]
        taps = digital_filter(tuple(self.filter))
        out = fir(self.sampled, counts, taps) if any(taps[1:]) else counts
        self.sampled = [*self.sampled, *counts][1 - FILTER_TAPS:]
        return self.split(out, training)

    def gain(self):
        return 10 ** ((OFFSET + sum(table[n] for table, n in zip(PGA, self.stages))) / 20)

    def split(self, values, training=True):
        """Hand one frame of converter samples to both paths; return the first one's."""
        if not training:
            self.lag, self.other = 0, tuple(values)
            return self.other
        self.history = [*self.history, *values][-2048:]
        # A frame that would end in the future is taken a symbol earlier.
        self.other = self.second.period(self.history, self.lag % (544 if self.second.length == 544 else 512))
        return self.main.period(self.history)


def signed(value):
    return ((value & 0xFFFF) ^ 0x8000) - 0x8000


class Pair:
    """Both cable directions and the receive path during G.hs, and the
    receive path alone in training, where `TrainingPeer` owns the cables."""

    def __init__(self, network, scale):
        """`scale`: see Echo."""
        self.network = network
        self.down, self.up = Cable(network), Cable(network)
        self.receiver = Receiver(Echo(network, scale))
        self.last = 0

    def handshake_up(self, samples):
        """552-kS/s G.hs output as the central end hears it."""
        if not samples:
            return samples
        fine = upsample([self.last, *samples])
        self.last = samples[-1]
        return tuple(self.up.push(fine)[::4])


    def level(self, samples):
        """The central end's automatic gain: undo the loss at the middle upstream carrier."""
        gain = 10 ** (self.network.loss_db(17 * 4312.5) / 20)
        return tuple(v * gain for v in samples)


def upsample(samples):
    """Interpolate by four, up to but not including the last sample."""
    return [((4 - j) * x + j * y) / 4 for x, y in zip(samples, samples[1:]) for j in range(4)]
