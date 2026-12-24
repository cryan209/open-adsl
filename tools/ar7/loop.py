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
from math import cos, pi
from random import Random

import copper
from dmt import fir, gauss_add

FS = 2208000
TAPS = 1024
LEAD = 64                       # Samples kept ahead of the wavefront for precursors.
FRAME = 0x02010424              # Receive frame length, bytes.
TEQ = 0x02030100                # 32 words, each two Q14 taps, low half first.
TEQ_END = TEQ + 128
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


def parse_loop(text):
    """A cable as METRES or METRES/GAUGE (26 AWG if not given), or a test loop by name."""
    import g9961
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
        weight = .5 - .5 * cos(pi * min(1, max(0, (300e3 - f) / 150e3)))
        bins.append(weight * mean / network.gain(f) if weight else 0j)
    bins[-1] = 0j
    h = copper._real_ifft(bins + [z.conjugate() for z in bins[-2:0:-1]])
    return tuple(h[-TAPS // 2:] + h[:TAPS // 2])


class Upstream:
    """The pair towards the central end, its noise, and its equaliser."""

    def __init__(self, network, sigma, seed):
        self.cable = Cable(network)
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
        out = fir(self.history, heard, self.taps)
        self.history = [*self.history, *heard][1 - TAPS:]
        return out


class Receiver:
    """The 502T's converter, equaliser and frame clock."""

    def __init__(self):
        self.stages = [0, 0, 0]
        self.taps = None        # Until the first write: straight through.
        # A length written in one frame applies two frames later. With one, the
        # first prefixed window would end 29 samples into the next symbol.
        self.length = self.latched = 512
        self.history = [0] * 1024

    def program(self, writes):
        """Follow the register writes of one DSP frame."""
        for _, address, value in writes:
            if address == FRAME:
                if not 0 < value // 2 <= 1024:
                    raise ValueError(f"receive frame length {value:#x} is not modelled")
                self.length = value // 2
            elif address == PGA_12:
                self.stages[:2] = value & 15, value >> 4 & 7
            elif address == PGA_3:
                self.stages[2] = value & 15
            elif TEQ <= address < TEQ_END:
                if self.taps is None:
                    self.taps = [0] * 64
                at = (address - TEQ) // 2
                self.taps[at] = signed(value)
                self.taps[at + 1] = signed(value >> 16)

    def next_length(self):
        length, self.latched = self.latched, self.length
        return length

    def convert(self, values, training):
        """Amplify, sample to 16 bits, and in training equalise one period."""
        scale = self.gain()
        out = [max(-32768, min(32767, round(v * scale))) for v in values]
        return self.period(out) if training else tuple(out)

    def gain(self):
        return 10 ** ((OFFSET + sum(table[n] for table, n in zip(PGA, self.stages))) / 20)

    def period(self, values):
        """Take one frame of converter samples; return its last 512, equalised."""
        joined = self.history + list(values)
        self.history = joined[-1024:]
        if self.taps is None:
            return tuple(joined[-512:])
        return tuple(fir(joined[-512 - len(self.taps) + 1:-512], joined[-512:],
                         [t / UNITY for t in self.taps]))


def signed(value):
    return ((value & 0xFFFF) ^ 0x8000) - 0x8000


class Pair:
    """Both cable directions and the receive path during G.hs, and the
    receive path alone in training, where `TrainingPeer` owns the cables."""

    def __init__(self, network):
        self.network = network
        self.down, self.up = Cable(network), Cable(network)
        self.receiver = Receiver()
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
