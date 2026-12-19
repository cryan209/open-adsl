"""G.991.1 Annex B: 64/128-CAP trellis symbols through a real sampled filter pair.

The symbol trial starts at scrambled groups. The frame trial starts at HDSL
core stripes, with a shared scrambler seed. Ideal timing, flat channel, zero
precoder feedback. No activation, timing recovery or echo cancellation.
"""
import argparse
from functools import lru_cache
import math
import random

import hdsl

# B.5.3.6 and Figure B.23: nominal baud and passband centre in Hz.
MODES = {64: (1168000/5, 138300), 128: (2320000/6, 226330)}
ALPHA = 0.15
SPS = 8

# Figure B.3a, Z5..Z0, top to bottom, left to right.
ROWS64 = ((23, 44, 41, 46,  7, 12,  9, 14),
          (18, 21, 40,  3,  2,  5,  8, 19),
          (17, 22, 63,  4,  1,  6, 31, 20),
          (16, 59, 58, 61,  0, 27, 26, 29),
          (55, 60, 57, 62, 39, 28, 25, 30),
          (50, 53, 56, 35, 34, 37, 24, 51),
          (49, 54, 47, 36, 33, 38, 15, 52),
          (48, 43, 42, 45, 32, 11, 10, 13))


@lru_cache(maxsize=2)
def constellation(size):
    """Return complex coordinates indexed by the complete systematic label."""
    if size not in MODES:
        raise ValueError('expected 64- or 128-CAP')
    points = [None]*size
    if size == 64:
        for j, row in enumerate(ROWS64):
            for i, label in enumerate(row):
                points[label] = complex(2*i-7, 7-2*j)
    else:
        # Figure B.3b is a staggered lattice. Each 4-by-2 tile has
        # these three low bits, with sign and outer-region bits above.
        for j in range(16):
            y = 2*j-15
            for i in range(8):
                x = 4*i-15 + 2*(j & 1)
                low = ((0, 6), (1, 5), (4, 2), (3, 7))[j % 4][i % 2]
                label = (64*(abs(x) > 8) + 32*(abs(y) > 8)
                         + 16*(x < 0) + 8*(y < 0) + low)
                points[label] = complex(x, y)
    return tuple(points)


def step(state, group):
    """Figure B.2: W1 W2 W3 in descending significance, I1 arrives first."""
    a, b, c = state >> 2, (state >> 1) & 1, state & 1
    i1, i2 = group & 1, (group >> 1) & 1
    t = c ^ i2
    nxt = (b << 2) | ((t ^ (i1 & b)) << 1) | (a ^ i1 ^ i2 ^ (b & t))
    return nxt, (group << 1) | b


def encode(groups, size, initial=0):
    table = constellation(size)
    if initial not in range(8):
        raise ValueError('expected three-bit state')
    state, points = initial, []
    for g in groups:
        if not 0 <= g < size//2:
            raise ValueError('input group too wide')
        state, label = step(state, g)
        points.append(table[label])
    return points, state


def decisions(samples, size, initial=0):
    """Independent nearest labels and soft Viterbi data, free end state.

    The top bits do not affect the state. Minimize once per Z2..Z0
    subset per received symbol instead of repeating parallel branches.
    """
    table = constellation(size)
    if initial not in range(8):
        raise ValueError('expected three-bit state')
    branches = [[step(s, i) for i in range(4)] for s in range(8)]
    costs = [math.inf]*8
    costs[initial] = 0.
    history, nearest = [], []
    for z in samples:
        best = [(math.inf, None)]*8
        for label, p in enumerate(table):
            distance = abs(z-p)**2
            if distance < best[label & 7][0]:
                best[label & 7] = (distance, label)
        nearest.append(min(best)[1] >> 1)
        updated = [math.inf]*8
        back = [None]*8
        for state, metric in enumerate(costs):
            for dest, subset in branches[state]:
                distance, label = best[subset]
                if metric + distance < updated[dest]:
                    updated[dest] = metric + distance
                    back[dest] = state, label >> 1
        costs = updated
        history.append(back)
    current = min(range(8), key=costs.__getitem__)
    groups = []
    for back in reversed(history):
        current, group = back[current]
        groups.append(group)
    return nearest, groups[::-1]


def root_cosine(t):
    """Unit-symbol-time root raised cosine, including removable singularities."""
    a = ALPHA
    if t == 0:
        return 1 + a*(4/math.pi-1)
    if math.isclose(abs(4*a*t), 1):
        x = math.pi/(4*a)
        return a/math.sqrt(2)*((1+2/math.pi)*math.sin(x)+(1-2/math.pi)*math.cos(x))
    return ((math.sin(math.pi*(1-a)*t) + 4*a*t*math.cos(math.pi*(1+a)*t))
            / (math.pi*t*(1-(4*a*t)**2)))


@lru_cache(maxsize=2)
def pulse(size):
    """Bench realization of the nominal B.23 spectrum, ±16 symbols."""
    rate, centre = MODES[size]
    angles = [n/SPS for n in range(-16*SPS, 16*SPS+1)]
    h = [root_cosine(t)*complex(math.cos(math.tau*centre*t/rate),
                               math.sin(math.tau*centre*t/rate)) for t in angles]
    i_norm = math.sqrt(sum(v.real**2 for v in h))
    q_norm = math.sqrt(sum(v.imag**2 for v in h))
    return tuple(complex(v.real/i_norm, v.imag/q_norm) for v in h)


def modulate(points, size):
    """Sum two real FIR outputs; no running carrier oscillator."""
    taps = pulse(size)
    out = [0.] * ((len(points)-1)*SPS+len(taps)) if points else []
    for n, z in enumerate(points):
        start = n*SPS
        for i, h in enumerate(taps):
            out[start+i] += z.real*h.real + z.imag*h.imag
    return out


def matched(wave, size):
    """Correlate with the transmit filter pair at known symbol timing."""
    taps = pulse(size)
    return [sum(wave[start+i]*h for i, h in enumerate(taps))
            for start in range(0, len(wave)-len(taps)+1, SPS)]


def locked(bits, sender='LTU', seed=1):
    """Figure B.6: feedback is inverted XOR, independent of input data."""
    if sender not in ('LTU', 'NTU') or not 0 <= seed < 0x7fffff:
        raise ValueError('expected LTU/NTU and a non-locking 23-bit seed')
    tap = 5 if sender == 'LTU' else 18
    state = seed
    for bit in bits:
        mask = ((state >> 22) ^ (state >> (tap-1))) & 1
        yield bit ^ mask
        state = ((state << 1) | (mask ^ 1)) & 0x7fffff


# Figures B.7/B.8 say double Barker. Adopt the Table 6 sign sequence
# twice as a bench convention; use externally supplied frame alignment.
SYNC = [1, 1, 1, 0, 0, 1, 0]*2


def frame_trial(size, stripes, *, sender='LTU', stuff=None):
    """One physical line, continuous trellis and FIR across all frames.

    Supply a whole number of symbols; never pad at an HDSL frame boundary.
    Stuff counts (0, 1 or 2 pairs) are given to the receiver too.
    """
    if size not in MODES or not stripes:
        raise ValueError('expected 64/128-CAP and at least one stripe')
    if stuff is None:
        stuff = [1]*len(stripes)
    if len(stuff) != len(stripes) or any(n not in (0, 1, 2) for n in stuff):
        raise ValueError('expected one stuffing pair count per frame')
    pairs = 2 if size == 64 else 1
    tx, rx = hdsl.Line(pairs, sender), hdsl.Line(pairs, sender)
    bits = []
    for payload, count in zip(stripes, stuff):
        bits.extend(SYNC + tx.pack(payload) + [1, 1]*count)
    width = size.bit_length()-2
    if len(bits) % width:
        raise ValueError('incomplete last symbol: supply more consecutive frames')
    stream = list(locked(bits, sender))
    groups = [sum(stream[i+j] << j for j in range(width)) for i in range(0, len(bits), width)]
    symbols, _ = encode(groups, size)
    _, recovered = decisions(matched(modulate(symbols, size), size), size)
    received = list(locked(((g >> j) & 1 for g in recovered for j in range(width)), sender))
    frames = []
    pos = 0
    for count in stuff:
        if received[pos:pos+14] != SYNC:
            raise ValueError('CAP frame sync mismatch')
        end = pos + 2*rx.short
        frames.append(rx.unpack(received[pos+14:end], stuffed=bool(count)))
        pos = end + 2*count
    return len(symbols), frames


def trial(size, count=2000, snr=18, seed=1):
    """Set nominal Es/N0 in dB using unit-energy coordinate filters."""
    table = constellation(size)
    rng = random.Random(seed)
    groups = [rng.randrange(size//2) for _ in range(count)]
    points, _ = encode(groups, size)
    energy = sum(abs(z)**2 for z in table)/size
    sigma = math.sqrt(energy/(2*10**(snr/10)))
    samples = [x+rng.gauss(0, sigma) for x in modulate(points, size)]
    hard, soft = decisions(matched(samples, size), size)
    return tuple(sum(bin(x ^ y).count('1') for x, y in zip(groups, detected))
                 for detected in (hard, soft))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snr', nargs='+', type=float, default=[18, 21, 24])
    parser.add_argument('--symbols', type=int, default=2000)
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--frames', action='store_true', help='clean five-frame waveform per physical line')
    args = parser.parse_args()
    if args.symbols < 1 or not all(math.isfinite(x) for x in args.snr):
        parser.error('positive symbol count and finite Es/N0 required')
    for size, (rate, centre) in MODES.items():
        print(f'{size}-CAP: {rate/1000:.3f} kbaud, centre {centre/1000:g} kHz')
        if args.frames:
            rng = random.Random(args.seed)
            cores = [bytes(rng.randrange(256) for _ in range(hdsl.CORE)) for _ in range(5)]
            pairs = 2 if size == 64 else 1
            lines = []
            for stripes in zip(*(hdsl.split(core, pairs) for core in cores)):
                count, frames = frame_trial(size, stripes)
                lines.append(frames)
            intact = sum(hdsl.join([f.payload for f in row]) == core for row, core in zip(zip(*lines), cores))
            checks = sum(f.previous_ok is True for line in lines for f in line)
            print(f'  {count} symbols/line, {intact}/5 cores intact, {checks}/{4*pairs} delayed CRCs OK')
            continue
        for snr in args.snr:
            hard, soft = trial(size, args.symbols, snr, args.seed)
            print(f'  {snr:g} dB Es/N0, {args.symbols*(size.bit_length()-2)} bits: '
                  f'nearest {hard}, Viterbi {soft} wrong bits')
