"""Sampled early CAP RADSL and G.993.1 single-carrier modulation experiments.

Real periodic PCM, square QAM, known clocks. PSD is one-sided, in dBm/Hz.
No packet, FEC or framing overhead. CAP profiles are experiments, not firmware.
"""
import argparse
import cmath
from dataclasses import dataclass
import math
import random

import bitloading
import dmt
import g9961
import gdmt_data

BAUD = (136000, 340000, 680000, 952000)  # tools/nokia_d50/cap4.py BAUD
# T1 Technical Report 59 (1999) Table 2: nominal frequencies in Hz.
TR59 = {85000: 85000, 136000: 318200, 170000: 340000, 340000: 435500,
        680000: 631000, 952000: 787400}
BSR = 33750


def copper(metres, tap=0):
    if metres < 0 or tap < 0:
        raise ValueError('negative cable length')
    halves = [('section', 26, metres/2)]
    return g9961.Loop('26 AWG', halves + ([('tap', 26, tap)] if tap else []) + halves)


def gray_decode(x):
    out = 0
    while x:
        out ^= x
        x >>= 1
    return out


def scale(bits):
    if bits not in (2, 4, 6, 8, 10, 12):
        raise ValueError('expected even square-QAM width in 2..12')
    return math.sqrt(2*((1 << bits)-1)/3)


def encode(words, bits, differential=False):
    """G.993.1 I.2.2.3.1, Tables I.6–7; CAP uses absolute quadrant."""
    norm = scale(bits)
    half = bits//2-1
    mask = (1 << half)-1
    q = 0
    result = []
    for word in words:
        if not 0 <= word < 1 << bits:
            raise ValueError('label too large')
        delta = (0, -1, 1, 2)[word >> (bits-2)]
        q = ((q if differential else 0)+delta) % 4
        x = 2*gray_decode((word >> half) & mask)+1
        y = 2*gray_decode(word & mask)+1
        result.append(complex(x, y)*1j**q/norm)
    return result


def decide(z, bits, previous=0):
    q = (0 if z.imag >= 0 else 3) if z.real >= 0 else (1 if z.imag >= 0 else 2)
    half = bits//2-1
    norm = scale(bits)
    p = z*norm/1j**q
    x, y = [min((1 << half)-1, max(0, int(v/2))) for v in (p.real, p.imag)]
    label = ((0, 2, 3, 1)[(q-previous) % 4] << (bits-2)) | ((x ^ (x >> 1)) << half) | (y ^ (y >> 1))
    return label, complex(2*x+1, 2*y+1)*1j**q/norm, q


def ifft(bins):
    return [z.conjugate()/len(bins) for z in dmt.float_fft([z.conjugate() for z in bins])]


@dataclass(frozen=True)
class Carrier:
    centre: int  # FFT bin, also number of carrier cycles in the recording
    count: int   # symbols in the recording
    alpha: float
    cap: bool = False

    def weights(self, n):
        m = self.count
        if not 0 < self.alpha <= 1 or m < 2 or m & (m-1):
            raise ValueError('invalid roll-off or symbol count')
        extent = math.ceil(m*(1+self.alpha)/2)
        if not extent <= self.centre <= n//2-extent:
            raise ValueError('carrier outside positive spectrum')
        for i in range(1-extent, extent):
            t = max(0., (abs(i)/m-(1-self.alpha)/2)/self.alpha)
            yield self.centre+i, i % m, math.cos(math.pi*t/2)

    def rotate(self, points, sign):
        # A fixed CAP pulse restarts the carrier phase at each symbol.
        if not self.cap:
            return points
        return [p*cmath.exp(sign*2j*math.pi*((i*self.centre) % self.count)/self.count)
                for i, p in enumerate(points)]

    def transmit(self, bins, fs, points):
        if len(points) != self.count:
            raise ValueError('wrong symbol count')
        base = dmt.float_fft(self.rotate(points, -1))
        gain = math.sqrt(fs*len(bins)/(2*self.count))
        for k, i, h in self.weights(len(bins)):
            bins[k] += base[i]*h*gain
            bins[-k] = bins[k].conjugate()

    def matched(self, bins, fs):
        base = [0j]*self.count
        gain = math.sqrt(fs*len(bins)/(2*self.count))
        for k, i, h in self.weights(len(bins)):
            base[i] += bins[k]*h/gain
        return self.rotate(ifft(base), 1)


def channel(bins, fs, loop, noise, psd, rng):
    """Filter with full complex insertion gain, then add real white ADC noise."""
    n = len(bins)
    for k in range(1, n//2):
        if bins[k]:
            bins[k] *= loop.gain(k*fs/n)
            bins[-k] = bins[k].conjugate()
    sigma = math.sqrt(fs/2)*10**((noise-psd)/20)
    return [z.real + rng.gauss(0, sigma) for z in ifft(bins)]


def fit(rows, targets):
    """Batch supervised complex least squares with diagonal loading."""
    cols = list(zip(*rows))
    a = []
    for i, col in enumerate(cols):
        conj = [z.conjugate() for z in col]
        row = [sum(x*y for x, y in zip(conj, v)) for v in cols+[targets]]
        row[i] += 1e-8*len(rows)
        a.append(row)
    for i in range(len(a)):
        pivot = max(range(i, len(a)), key=lambda j: abs(a[j][i]))
        a[i], a[pivot] = a[pivot], a[i]
        a[i] = [v/a[i][i] for v in a[i]]
        for j, row in enumerate(a):
            if j != i:
                a[j] = [x-row[i]*y for x, y in zip(row, a[i])]
    return [row[-1] for row in a]


@dataclass(frozen=True)
class Result:
    snr: float
    errors: int
    tested: int
    lag: int


def receive(samples, words, bits, feedback=8, differential=False, *, label_map=None):
    """Train on the first half, freeze taps and use only own decisions thereafter."""
    n = len(words)
    stop = n//2
    known = encode(words[:stop], bits, differential)
    if len(samples) != n or n < 512 or not 0 <= feedback <= 16:
        raise ValueError('need >=512 symbols and 0..16 feedback taps')
    def correlation(delay):
        return abs(sum(samples[i+delay]*known[i].conjugate() for i in range(32, stop-64)))
    lag = max(range(-8, 64), key=correlation)
    gain = math.sqrt(sum(abs(z)**2 for z in samples[:stop])/stop) or 1
    rx = [v/gain for v in samples]
    def inputs(i, history):
        return rx[i+lag-4:i+lag+9] + (history[-feedback:] if feedback else [])
    rows = [inputs(i, known[i-feedback:i]) for i in range(32, stop-80)]
    taps = fit(rows, known[32:stop-80])
    history = known[-feedback:] if feedback else []
    prev = decide(known[-1], bits)[2]
    estimates, labels = [], []
    for i in range(stop, n-80):
        estimate = sum(x*w for x, w in zip(inputs(i, history), taps))
        label, point, prev = decide(estimate, bits, prev if differential else 0)
        history.append(point)
        estimates.append(estimate)
        labels.append(label)
    truth = encode(words, bits, differential)[stop:n-80]
    power = sum(abs(v)**2 for v in truth)
    error = sum(abs(x-y)**2 for x, y in zip(truth, estimates))
    if label_map is None:
        label_map = range(1 << bits)
    wrong = sum(bin(label_map[x] ^ label_map[y]).count('1') for x, y in zip(words[stop:], labels))
    return Result(10*math.log10(power/max(error, 1e-30)), wrong, len(labels)*bits, lag)


# Figure 66, top row first. Index this by the bench's geometric labels
# to measure S5 errors in the report's bit order without changing the slicer.
def s5_labels():
    rows = ((7, 6, 2, 3), (5, 4, 0, 1), (13, 12, 8, 9), (15, 14, 10, 11))
    coords = [z*scale(4) for z in encode(range(16), 4)]
    return tuple(rows[(3-round(z.imag))//2][(round(z.real)+3)//2] for z in coords)


def cap(loop, baud, bits, *, noise=-140, seed=1, feedback=8, limited=False, tr59=False):
    if baud not in (TR59 if tr59 else BAUD):
        raise ValueError('unknown CAP rate')
    fs, n, m = 8*baud, 16384, 2048
    # Illustrative downstream band, not an extracted CAP4 mask.
    centre = TR59[baud] if tr59 else 140000+.55*baud
    c = Carrier(round(centre*n/fs), m, .10, True)
    rng = random.Random(seed)
    words = [rng.randrange(1 << bits) for _ in range(m)]
    bins = [0j]*n
    c.transmit(bins, fs, encode(words, bits))
    if limited:
        # Ideal transmit filter only. Do not raise power on surviving bins.
        for k in range(1, n//2):
            if k*fs/n >= 1104000:
                bins[k] = bins[-k] = 0j
    pcm = channel(bins, fs, loop, noise, -38 if baud == 85000 else -40, rng)
    labels = s5_labels() if tr59 and bits == 4 else None
    return receive(c.matched(dmt.float_fft(pcm), fs), words, bits, feedback, label_map=labels)


def loading(loop, noise, margin, limit=15):
    return {k: bitloading.tone_bits(-40-noise-loop.loss_db(k*4312.5), margin, max_bits=limit)
            for k in range(33, 256) if k != 64}


def dmt_trial(loop, *, noise=-140, margin=6, seed=1, limit=8, difference=True):
    """FDM control. Known one-tap FEQ, finite prefix, optional first difference."""
    rng = random.Random(seed)
    widths = {k: b for k, b in loading(loop, noise, margin, limit).items() if b}
    sent = [{k: rng.randrange(1 << b) for k, b in widths.items()} for _ in range(30)]
    got = dmt_burst(loop, widths, sent, noise, rng, difference)
    wrong = sum(bin(a[k] ^ b[k]).count('1') for a, b in zip(sent[1:-1], got) for k in widths)
    return sum(widths.values())*4000, wrong, (len(sent)-2)*sum(widths.values())


def dmt_burst(loop, widths, sent, noise, rng, difference=True, *, line=None):
    """Sampled FDM burst, with one extra guard symbol at either end."""
    fs, n = 2208000, 512
    gains = {k: loop.gain(k*4312.5) for k in widths}
    impulse = ifft([loop.gain(k*4312.5) if k in widths else 0j for k in range(n)])
    start = max(range(n), key=lambda k: abs(impulse[k]))-4
    correction = {k: z*cmath.exp(2j*math.pi*k*start/n) for k, z in gains.items()}
    amplitude = n*math.sqrt(4312.5)/2  # gdmt_data uses mean point energy two
    pcm = []
    for labels in sent:
        bins = [0j]*n
        for k, label in labels.items():
            bins[k] = amplitude*gdmt_data.modulate(label, widths[k])
        bins[64] = amplitude*(1+1j)
        for k in range(1, n//2):
            bins[-k] = bins[k].conjugate()
        symbol = [z.real for z in ifft(bins)]
        pcm.extend(symbol[-32:]+symbol)
    pcm.extend([0.]*((1 << (len(pcm)-1).bit_length())-len(pcm)))
    received = (channel(dmt.float_fft(pcm), fs, loop, noise, -40, rng) if line is None
                else line.burst(pcm, fs, -40))
    if difference:
        # Suppress slow channel tails before restricting to the FFT window.
        received = [x-received[i-1] for i, x in enumerate(received)]
        for k in correction:
            correction[k] *= 1-cmath.exp(-2j*math.pi*k/n)
    for i in range(1, len(sent)-1):
        pos = i*544+32+start
        bins = dmt.float_fft(received[pos:pos+n])
        yield {k: gdmt_data.demodulate(bins[k]/(amplitude*correction[k]), b)
               for k, b in widths.items()}


def comparison(loop, *, noise=-140, margin=6, seed=1, feedback=8, limited=False, tr59=False):
    # Select on an independent 4-QAM probe, then verify the loaded trial.
    choices = []
    settings = dict(noise=noise, feedback=feedback, limited=limited, tr59=tr59)
    for rate in (tuple(r for r in TR59 if r != 85000) if tr59 else BAUD):
        probe = cap(loop, rate, 2, seed=seed, **settings)
        bits = bitloading.tone_bits(probe.snr, margin, max_bits=8) // 2 * 2
        while bits:
            data = cap(loop, rate, bits, seed=seed+1, **settings)
            if not data.errors and bitloading.tone_bits(data.snr, margin) >= bits:
                break
            bits -= 2
        choices.append((rate*bits, rate, bits, probe.snr))
    # Optimistic FDM G.dmt allocation: perfect equalization, no ISI.
    gross = 4000*sum(loading(loop, noise, margin).values())
    return choices, gross


# (s,k) profiles on the 33.75 kbaud / 16.875 kHz G.993.1 grid, not vendor presets.
PLANS = {'997': {'down': ((64, 92), (32, 360)), 'up': ((32, 240), (64, 560))},
         '998': {'down': ((64, 110), (64, 402)), 'up': ((32, 264), (64, 608))}}


def vdsl(loop, plan, direction, widths=(6, 4), noise=-140, seed=1):
    fs, n = 1024*BSR, 32768
    rng = random.Random(seed)
    bins, streams = [0j]*n, []
    if len(widths) != 2:
        raise ValueError('two carrier widths required')
    for (s, k), bits in zip(PLANS[plan][direction], widths):
        c = Carrier(k*16, s*32, .20)
        words = [rng.randrange(1 << bits) for _ in range(c.count)]
        c.transmit(bins, fs, encode(words, bits, True))
        streams.append((c, words, bits))
    rx = dmt.float_fft(channel(bins, fs, loop, noise, -60, rng))
    return [(c.count*fs/n, c.centre*fs/n, receive(c.matched(rx, fs), w, b, differential=True))
            for c, w, b in streams]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int, nargs='+')
    parser.add_argument('--tap', type=int, default=0)
    parser.add_argument('--noise', type=float, default=-140)
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--feedback', type=int, default=8)
    parser.add_argument('--tr59', action='store_true', help='use T1.TR.59 Table 2 CAP placements')
    parser.add_argument('--limited', action='store_true', help='cut CAP transmit spectrum at 1104 kHz')
    parser.add_argument('--dmt-bits', type=int, choices=range(2, 16), default=8)
    parser.add_argument('--margin', type=float, default=6)
    parser.add_argument('--vdsl', choices=PLANS)
    parser.add_argument('--no-difference', action='store_true', help='disable DMT pre-FFT first difference')
    parser.add_argument('--bits', type=int, nargs=2, default=(6, 4))
    args = parser.parse_args()
    for distance in args.metres:
        loop = copper(distance, args.tap)
        if args.vdsl:
            for direction in ('down', 'up'):
                streams = vdsl(loop, args.vdsl, direction, args.bits, args.noise, args.seed)
                for rate, fc, r in streams:
                    print(f'{distance} m {direction} {fc/1e6:.4f} MHz {rate/1000:g} kbaud: '
                          f'{r.snr:.1f} dB, {r.errors}/{r.tested} wrong bits')
            continue
        rows, gross = comparison(loop, noise=args.noise, seed=args.seed, feedback=args.feedback,
                                 margin=args.margin, limited=args.limited, tr59=args.tr59)
        detail = ' '.join(f'{r//1000}:{snr:.1f}dB/{b}b' for _, r, b, snr in rows)
        rate, errors, tested = dmt_trial(loop, noise=args.noise, margin=args.margin, seed=args.seed+1,
                                         difference=not args.no_difference, limit=args.dmt_bits)
        print(f'{distance} m {detail}  CAP {max(rows)[0]//1000} vs DMT{args.dmt_bits} {rate//1000} '
              f'({errors}/{tested} wrong), DMT15 budget {gross//1000} kbit/s')
