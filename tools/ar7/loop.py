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
from cmath import exp, phase
from math import cos, log, log2, pi, sin, sqrt
from operator import mul
from random import Random

import copper
import g9961
from dmt import fir, float_fft, gauss_add, spectrum
from echo_cancel import _solve
from gdmt_training import DOWN_PSD, DOWN_TONE_POWER, UP_PSD, UP_TONE_POWER, r_reverb_bins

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
QUEUE = 2 * 544                 # Samples between the 502T's transmitter and its echo, at most.
# The echo canceller: 180 words, each two taps. Its control word holds the paths it
# serves (bits 0 and 1), a delay in transmitted samples (bits 8 to 13) and a right
# shift (bits 16 to 19). The firmware's own probe is one tap of -512, and the filter
# it then fits is the echo over 512, on every pair.
CANCELLER, CANCELLER_CONTROL = 0x02030400, 0x0203008C
CANCELLER_TAPS = 360
CANCELLER_UNIT = 1 / 512
# Assumed: how much later than the echo's 512 samples the canceller hears what was
# sent. The firmware measures it, but its filter only starts 128 samples after that,
# so the echo has to come later still. Anything from 240 to 360 gives the same fit.
CANCELLER_LATE = 320
# The central end is the bench's own, and so are these. The equaliser runs at
# 552 kS/s. The canceller's taps start a little ahead of the echo; the lowest
# tone sent leaves the echo below 138 kHz unknown, which the ridge keeps small.
UP_LAG = 128
UP_TAPS, UP_STEP = 8, 4
UP_LAST = 60                    # The estimate of the line reaches to this tone.
EQUALIZER_RIDGE, TARGET_RIDGE = 1e-4, 1e-6
CANCEL_TAPS, CANCEL_LAG, CANCEL_RIDGE = 128, LEAD + UP_LAG - 56, 1e-5
CENTRAL_SCALE = sqrt(UP_TONE_POWER / DOWN_TONE_POWER * 10 ** ((DOWN_PSD - UP_PSD) / 10))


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


@lru_cache(maxsize=1)
def up_filter():
    """The central end's receive filter: `up_band` in linear phase, UP_LAG samples late."""
    size = 4 * TAPS
    bins = [complex(up_band(i * FS / size)) for i in range(size // 2 + 1)]
    h = copper._real_ifft(bins + bins[-2:0:-1])
    return tuple(h[i] * (.5 + .5 * cos(pi * i / UP_LAG)) for i in range(-UP_LAG, UP_LAG))


def central_filter(f):
    """Assumed: the central end's transmit high-pass, a seventh-order Butterworth at 145 kHz.

    It just meets G.992.1's mask for reduced NEXT (Figure A.2): 5 dB down at
    138 kHz and 36 dB at 80 kHz.
    """
    x = -145e3j / f
    out = 1 + 0j
    for i in range(7):
        out /= 1 - x * exp(-1j * pi * (2 * i + 8) / 14)
    return out


@lru_cache(maxsize=4)
def central_echo(network):
    """The central end's transmitter as its receiver hears it, LEAD samples late.

    It has one balance network, the 502T's hybrid 1, which suits long lines.
    """
    size = 4 * TAPS
    bins = []
    for i in range(size // 2 + 1):
        f = max(i * FS / size, 100.0)
        edge = 1 if f < 1e6 else .5 + .5 * cos(pi * (f - 1e6) / (FS / 2 - 1e6))
        bins.append(mismatch(network.ports(f).s11, 1, f) * central_filter(f) * edge
                    * exp(-2j * pi * i * LEAD / size))
    bins[0], bins[-1] = complex(bins[0].real), complex(bins[-1].real)
    return tuple(copper._real_ifft(bins + [z.conjugate() for z in bins[-2:0:-1]])[:TAPS])


def toeplitz_fit(diagonals, target):
    """Solve a symmetric Toeplitz system, given by its first row."""
    n = len(target)
    return _solve([[diagonals[abs(i - j)] for j in range(n)] for i in range(n)], target)


def extend(heard, last):
    """Carry a channel estimate past its tones: from 1 up to `last`.

    Outside them the logarithm of its gain and its phase follow a + b sqrt(f) + c f, as on a plain cable, from the nearest tone measured.
    """
    tones, log_gain, angle = sorted(heard), [], []
    for k in tones:
        log_gain.append(log(abs(heard[k])))
        turn = phase(heard[k])
        angle.append(turn + 2 * pi * round((angle[-1] - turn) / (2 * pi)) if angle else turn)
    basis = [(1.0, sqrt(k / 32), k / 32) for k in tones]
    gram = [[sum(row[i] * row[j] for row in basis) for j in range(3)] for i in range(3)]
    gain, turn = (_solve(gram, [sum(row[i] * v for row, v in zip(basis, values)) for i in range(3)])
                  for values in (log_gain, angle))

    def model(k):
        row = 1.0, sqrt(k / 32), k / 32
        return exp(complex(sum(map(mul, gain, row)), sum(map(mul, turn, row))))
    out = dict(heard)
    for k in range(1, last + 1):
        if k not in out:
            edge = tones[0] if k < tones[0] else tones[-1]
            out[k] = model(k) * heard[edge] / model(edge)
    return out


def predicted(response, taps, noise):
    """Upstream capacity in bits with these taps, for an estimated channel.

    What the combined impulse response leaves outside the prefix disturbs the
    symbols, the more the further away it is.
    """
    size, spread = 512 // UP_STEP, 32 // UP_STEP + 1
    filtered = [sum(w * exp(-2j * pi * k * i / size) for i, w in enumerate(taps)) for k in range(size // 2)]
    bins = [response.get(k, 0j) * z for k, z in enumerate(filtered)] + [0j]
    h = copper._real_ifft(bins + [z.conjugate() for z in bins[-2:0:-1]])
    at = max(range(size), key=lambda d: sum(h[(d + i) % size] ** 2 for i in range(spread)))
    tail = [0.0] * size
    for i in range(spread, size):
        tail[(at + i) % size] = h[(at + i) % size] * sqrt(2 * min(i - spread + 1, size - i) / size)
    lost = float_fft(tail)
    return sum(log2(1 + abs(bins[k]) ** 2 / (abs(lost[k]) ** 2 + noise[k] * abs(filtered[k]) ** 2) / 10)
               for k in r_reverb_bins())


def train_equalizer(blocks):
    """Time-domain equaliser from blocks of R-REVERB1: UP_TAPS taps, UP_STEP samples apart.

    It shortens the line's response to the length of the cyclic prefix. For
    each delay, the taps and the short response they aim for are the pair with
    the least squared error. The delay is the one that promises most bits.
    """
    spectra = [spectrum(block) for block in blocks]
    sent, heard, noise = r_reverb_bins(), {}, {}
    for k in range(1, 256 // UP_STEP):
        mean = sum(s[k] for s in spectra) / len(spectra)
        noise[k] = sum(abs(s[k] - mean) ** 2 for s in spectra) / (len(spectra) - 1) / 2
        if k in sent:
            heard[k] = mean / sent[k]
    heard = extend(heard, UP_LAST)
    gain = sum(abs(heard[k]) for k in sent) / len(sent)
    size, spread = 512 // UP_STEP, 32 // UP_STEP + 1
    turns = [exp(2j * pi * i / size) for i in range(size)]
    power = {k: noise[k] + abs(heard.get(k, 0)) ** 2 + EQUALIZER_RIDGE * gain ** 2 for k in noise}
    row = [sum(p * turns[k * i % size].real for k, p in power.items()) for i in range(UP_TAPS)]
    inverse = [toeplitz_fit(row, [float(i == j) for j in range(UP_TAPS)]) for i in range(UP_TAPS)]
    # Correlation of what is heard with what was sent, by delay.
    cross = [sum((z * turns[k * i % size]).real for k, z in heard.items()) for i in range(size)]
    flat = [sum(turns[k * i % size].real for k in heard) for i in range(spread)]
    best = None
    start = max(range(size), key=lambda i: abs(cross[i]))
    for delay in range(start - spread, start + UP_TAPS):
        links = [[cross[(delay + j - i) % size] for i in range(UP_TAPS)] for j in range(spread)]
        fits = [[sum(map(mul, line, link)) for line in inverse] for link in links]
        error = [[flat[abs(i - j)] - sum(map(mul, links[i], fits[j])) for j in range(spread)] for i in range(spread)]
        for i in range(spread):
            error[i][i] += TARGET_RIDGE * flat[0]
        goal = [1.0] * spread                   # The least eigenvector, by inverse iteration.
        for _ in range(8):
            goal = _solve(error, goal)
            goal = [v / max(map(abs, goal)) for v in goal]
        taps = [sum(g * fit[i] for g, fit in zip(goal, fits)) for i in range(UP_TAPS)]
        bits = predicted(heard, taps, noise)
        if best is None or bits > best[0]:
            best = bits, taps
    taps = best[1]
    level = sum(abs(heard[k] * sum(w * turns[-k * i % size] for i, w in enumerate(taps))) for k in sent) / len(sent)
    out = [0.0] * (UP_TAPS * UP_STEP)
    out[::UP_STEP] = [w * gain / level for w in taps]
    return tuple(out)


# The 502T steers its sample clock with a signed 9-bit value, here the low byte and the
# top bit. PPM_PER_STEP is assumed; its sign is the one with which the firmware's loop settles.
CLOCK_LOW, CLOCK_HIGH = 0x0204000A, 0x0204000B
PPM_PER_STEP = -0.5
CLOCK_RANGE = 128           # What the firmware can make up for, in ppm.


def steering(cpu):
    """What the firmware last wrote to its clock, in ppm."""
    value = cpu.last_mmio_write(CLOCK_LOW) & 0xFF | (cpu.last_mmio_write(CLOCK_HIGH) & 1) << 8
    return ((value ^ 256) - 256) * PPM_PER_STEP


class Clock:
    """The 502T's sample clock, counted in the central end's samples.

    `at` is how much later than the central end's nearest sample the 502T takes
    its own. A whole sample of drift makes one frame a sample longer or shorter
    at the central end: `slip`.
    """

    def __init__(self):
        self.at = self.end = 0.0
        self.slip = 0

    def run(self, count, ppm):
        """Pass `count` samples of the 502T, `ppm` faster than the central end."""
        self.at = self.end - self.slip
        self.end = self.at - count * ppm * 1e-6
        self.slip = (self.end > 1) - (self.end < -1)


class Resampler:
    """Band-limited interpolation at a place that drifts by less than a sample per block."""

    def __init__(self, half):
        self.half = half
        self.held = [0.0] * (half + 1)

    def missing(self, count):
        """How many samples have to come before `count` can be taken."""
        return max(0, count + 2 * self.half + 2 - len(self.held))

    def take(self, count, start, end, used):
        """`count` samples, the first `start` late and the next block's `end`; then drop `used`."""
        half, held = self.half, self.held
        first = half + 1        # The sample at place 0.
        ahead = held[first - half:first + half], held[first + half:first + half + count]
        a, b = (fir(*ahead, sinc_taps(half, place)) for place in (start, end))
        self.held = held[used:]
        return [x + (y - x) * k / count for k, (x, y) in enumerate(zip(a, b))]


@lru_cache(maxsize=8)
def sinc_taps(half, late):
    """Taps for the value `late` samples after the one in the middle."""
    top = sin(pi * late) / pi
    if abs(top) < 1e-12:
        return tuple(float(j == -round(late)) for j in range(-half, half + 1))
    return tuple(w * (-top if j & 1 else top) / (j + late) for j, w in zip(range(-half, half + 1), kaiser(half)))


@lru_cache(maxsize=4)
def kaiser(half):
    """A Kaiser window with side lobes 80 dB down."""
    return tuple(bessel(8 * sqrt(1 - (j / (half + 1)) ** 2)) / bessel(8) for j in range(-half, half + 1))


def bessel(x):
    """Modified Bessel function of the first kind, order zero."""
    total = term = 1.0
    n = 0
    while term > 1e-12 * total:
        n += 1
        term *= (x / 2 / n) ** 2
        total += term
    return total


class Upstream:
    """The pair towards the central end, and that end's receive path.

    The central end hears its own transmitter too. It filters what arrives,
    takes away its own estimate of the echo, and equalises. Both the estimate
    and the equaliser have to be trained; until then they do nothing.
    """

    def __init__(self, network, sigma, seed, crosstalk=None):
        self.cable, self.crosstalk = Cable(network), crosstalk
        self.sigma, self.rng = sigma, Random(seed)
        self.echo, self.filter = central_echo(network), up_filter()
        self.canceller = self.taps = None
        # What it sends, in upstream units. The delay of one block is arbitrary:
        # the 502T's one odd frame leaves the two ways apart for good.
        self.queue = [0.0] * 512
        self.sent, self.noisy, self.raw = ([0.0] * (TAPS - 1) for _ in range(3))
        self.quiet = None       # Sums over blocks with only echo: sent, heard.

    def transmit(self, samples):
        """The central end's own samples, in the downstream peer's units."""
        self.queue += [v * CENTRAL_SCALE for v in samples]

    def push(self, values, disturb=None):
        count = len(values)
        heard = self.cable.push(values)
        if disturb:
            heard = disturb(heard)
        if self.sigma:
            noisy = gauss_add(self.rng, heard, 1.0, self.sigma)
            heard = [v + self.rng.gauss(0, self.sigma) for v in heard] if noisy is None else noisy
        if self.crosstalk:
            heard = self.crosstalk.add(heard)
        sent, self.queue = self.queue[:count], self.queue[count:]
        sent += [0.0] * (count - len(sent))
        heard = [v + e for v, e in zip(heard, fir(self.sent, sent, self.echo))]
        out = fir(self.noisy[1 - len(self.filter):], heard, self.filter)
        self.noisy = [*self.noisy, *heard][1 - TAPS:]
        before = [*self.sent, *sent]
        self.sent = before[1 - TAPS:]
        late = before[:-CANCEL_LAG]      # As late as the start of the echo.
        if self.quiet and count == 512:
            for total, block in zip(self.quiet, (late[-512:], out)):
                total[:] = [a + b for a, b in zip(total, block)]
        if self.canceller:
            estimate = fir(late[1 - count - CANCEL_TAPS:-count], late[-count:], self.canceller)
            out = [v - e for v, e in zip(out, estimate)]
        raw = [*self.raw, *out]
        self.raw = raw[1 - TAPS:]
        return fir(raw[1 - count - len(self.taps):-count], out, self.taps) if self.taps else out

    def listen(self):
        """Start to learn the echo: the 502T is silent, and this end sends REVERB."""
        self.quiet = [0.0] * 512, [0.0] * 512

    def learn(self):
        """Fit the canceller to what was heard since."""
        sent, heard = map(spectrum, self.quiet)
        self.quiet = None
        row, target = [0.0] * CANCEL_TAPS, [0.0] * CANCEL_TAPS
        for k in range(1, 256):
            power, cross = abs(sent[k]) ** 2, heard[k] * sent[k].conjugate()
            for i in range(CANCEL_TAPS):
                turn = 2 * pi * k * i / 512
                row[i] += power * cos(turn)
                target[i] += cross.real * cos(turn) - cross.imag * sin(turn)
        row[0] *= 1 + CANCEL_RIDGE
        self.canceller = tuple(toeplitz_fit(row, target))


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
    return mismatch(network.ports(f).s22, hybrid, f)


def mismatch(reflection, hybrid, f):
    series, shunt, farads = BALANCE[hybrid]
    balance = series + shunt / (1 + 2j * pi * f * shunt * farads * 1e-9)
    return reflection + (copper.Z - balance) / (copper.Z + balance)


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
        self.sent = [0.0] * 512         # What was sent, on the same clock.
        self.sending = ()               # Of that, what went with the last frame heard.

    def push(self, samples):
        """One frame of the transmitter's 552-kS/s samples."""
        fine = [0.0] * (4 * len(samples) or 512)
        fine[:4 * len(samples):4] = samples
        self.sent += fine
        fine = [v * self.scale for v in fine]
        self.queue += fir(self.history, fine, echo_response(self.network, self.hybrid))
        self.history = [*self.history, *fine][1 - TAPS:]
        # Both directions share a clock, but between two connections the firmware sends
        # longer frames than it receives for a while. What two frames cannot hold is lost.
        self.queue, self.sent = self.queue[-QUEUE:], self.sent[-QUEUE:]

    def add(self, values):
        heard, self.queue = self.queue[:len(values)], self.queue[len(values):]
        self.sending, self.sent = self.sent[:len(values)], self.sent[len(values):]
        self.sending += [0.0] * (len(values) - len(self.sending))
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

    def period(self, samples, late=0, size=512):
        """The `size` samples that end `late` before the last one, equalised."""
        end = len(samples) - late
        start = end - size
        if self.taps is None:
            return tuple(samples[start:end])
        return tuple(fir(samples[start - len(self.taps) + 1:start], samples[start:end],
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
        self.canceller = [0] * CANCELLER_TAPS
        self.cancels = self.delay = self.shift = 0
        self.sent = [0.0] * 2048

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
            elif address == CANCELLER_CONTROL:
                self.cancels, self.delay, self.shift = value & 3, value >> 8 & 63, value >> 16 & 15
            elif CANCELLER <= address < CANCELLER + 2 * CANCELLER_TAPS:
                self.load_canceller([signed(value), signed(value >> 16)], (address - CANCELLER) // 2)
            else:
                self.main.program(address, value)
                self.second.program(address, value)

    def load_canceller(self, taps, at=0):
        self.canceller[at:at + len(taps)] = taps

    def cancelled(self, path, values, late=0):
        """One path's window with the echo canceller's estimate taken out, after the equaliser."""
        if not self.cancels & path or not any(self.canceller):
            return values
        end = len(self.sent) - late - CANCELLER_LATE - 4 * self.delay
        start = end - len(values)
        unit = CANCELLER_UNIT / (1 << self.shift)
        estimate = fir(self.sent[start - CANCELLER_TAPS + 1:start], self.sent[start:end],
                       [t * unit for t in self.canceller])
        return tuple(v - e for v, e in zip(values, estimate))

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
            self.sent = [*self.sent, *self.echo.sending][-2048:]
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
        size = 544 if self.second.length == 544 else 512
        late = self.lag % size
        # With its prefix: the firmware trains this path's equaliser on what
        # differs between the prefix and the end of the symbol.
        self.other = self.cancelled(2, self.second.period(self.history, late, size), late)
        return self.cancelled(1, self.main.period(self.history))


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
        self.clock, self.sampler = Clock(), Resampler(128)
        # The cable's samples wait one symbol, so that the 502T's clock can gain on them.
        self.sampler.held += [0.0] * 512

    def handshake_down(self, samples, ppm):
        """G.hs as it reaches the 502T, whose clock is `ppm` faster in this frame."""
        self.sampler.held += self.down.push(samples)
        self.clock.run(len(samples), ppm)
        return tuple(self.sampler.take(len(samples), self.clock.at, self.clock.end, len(samples) + self.clock.slip))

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
