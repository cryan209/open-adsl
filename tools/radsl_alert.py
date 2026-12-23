"""T1.TR.59 (1999) §5.4.2.1.5: sampled remote poll and central reply.

64-bit normal data start, predefined or negotiated dividers. The recording
includes quiet guards. No timer state machine or S1 training.
"""
import argparse
from dataclasses import dataclass
from fractions import Fraction
import random
from typing import Optional

import dmt
from tools.early_qam import Carrier, TR59, cap, channel, copper, ifft

# Tables 14 and 15, not the D50 host command numbers.
CLOCKS = ((340, 136), (680, 136), (952, 136), (1088, 136), (136, 136),
          (340, 85), (680, 85))
RATES = {'up': 85000, 'down': 340000}
CYCLES = 60
COUNT = 8192


class AlertError(ValueError):
    pass


def sequence():
    """§5.4.2.1.3.2, initial bits in printed order, map one to +A."""
    seq = [0, 0, 0, 0, 0, 1]
    while len(seq) < 63:
        seq.append(seq[-5] ^ seq[-6])
    return tuple(2*b-1 for b in seq)


PN = sequence()


@dataclass(frozen=True)
class Dividers:
    """§5.2.3.2.2 literal (nonzero) fields; no assumed 0 = maximum rule."""
    n0: int
    d0: int
    d1: int
    d2: int

    def __post_init__(self):
        if not (1 <= self.n0 <= 255 and 1 <= self.d0 <= 48 and
                1 <= self.d1 <= 255 and 2 <= self.d2 <= 31):
            raise AlertError('unrepresentable divider')
        if not (10*self.d0 < 23*self.n0 and 5*self.n0 < 16*self.d0):
            raise AlertError('N0/D0 outside oscillator range')
        if self.down > 1088000 or self.up > 136000:
            raise AlertError('clock exceeds nominal maximum')

    @property
    def down(self):
        return Fraction(34560000*self.n0, self.d0*self.d1)

    @property
    def up(self):
        return 2*self.down/self.d2

    def fields(self):
        return (128 | (self.n0 & 127), 128 | ((self.n0 >> 7) << 6) | self.d0,
                128 | (self.d1 & 127), ((self.d1 >> 7) << 6) | self.d2)

    @classmethod
    def decode(cls, raw):
        a, b, c, d = raw
        return cls((a & 127) | ((b & 64) << 1), b & 63,
                   (c & 127) | ((d & 64) << 1), d & 31)


@dataclass(frozen=True)
class Trailer:
    clock: int
    capabilities: int
    reply: bool = False
    reduction: int = 0
    version: int = 0
    dividers: Optional[Dividers] = None

    def __post_init__(self):
        if self.clock not in range(7) or not 0 < self.capabilities < 128:
            raise AlertError('invalid clock or capability mask')
        if not self.capabilities & (1 << self.clock):
            raise AlertError('requested clock not advertised')
        if self.reduction not in (0, 6, 12, 18) or self.version not in range(16):
            raise AlertError('invalid cutback or version')

    def octets(self):
        # §5.4.2.1.5.2.3 lists i2,i3 (not i3,i2) for the power field.
        power = (0, 8, 4, 12)[self.reduction//6]
        tail = self.dividers.fields() if self.dividers else (128, 128, 128, 0)
        flags = 0x30 if self.dividers else 0  # i12 request and i13 capability
        return bytes((128 | power | (16 if self.reply else 0), 128 | flags | self.version,
                      128 | self.clock, 128 | self.capabilities, *tail))

    def bits(self):
        data = [(octet >> i) & 1 for octet in self.octets() for i in range(8)]
        return [0]+data+[1-sum(data)%2, 1, 1]

    @classmethod
    def parse(cls, bits):
        if len(bits) != 68 or bits[0] or list(bits[-2:]) != [1, 1] or any(b not in (0, 1) for b in bits):
            raise AlertError('invalid start, stop or length')
        if sum(bits[1:66]) % 2 != 1:
            raise AlertError('bad odd parity')
        raw = bytes(sum(bits[1+j+i] << i for i in range(8)) for j in range(0, 64, 8))
        result = cls(raw[2] & 15, raw[3] & 127, bool(raw[0] & 16),
                     (0, 12, 6, 18)[(raw[0] >> 2) & 3], raw[1] & 15,
                     Dividers.decode(raw[4:]) if raw[1] & 16 else None)
        if result.octets() != raw:
            raise AlertError('unsupported fields or bad continuation')
        return result


def respond(poll, local, *, variable=False):
    if poll.reply or not 0 < local < 128:
        raise AlertError('expected poll and seven-bit local capability mask')
    shared = poll.capabilities & local
    if not shared:
        raise AlertError('no shared clock')
    # Bench policy: honour a supported preference, otherwise fastest shared DS.
    choice = poll.clock if shared & (1 << poll.clock) else max(
        (k for k in range(7) if shared & (1 << k)), key=CLOCKS.__getitem__)
    return Trailer(choice, local, reply=True, version=poll.version,
                   dividers=poll.dividers if variable else None)


def symbols(trailer):
    return [float(p*b) for b in [1]*CYCLES+trailer.bits() for p in PN]


def acquire(samples):
    """Find the repeating PN phase, then locate start by the first missing cycle.

    Require a complete preamble and trailer. Signed complex correlation uses
    the preamble as the reference so reversed polarity is harmless.
    """
    period = len(PN)
    spare = len(samples)-(CYCLES+68)*period
    if spare < 0:
        raise AlertError('short record')
    # Average the common interior of the preamble before scanning all phases.
    first = (spare+period-1)//period
    if first >= CYCLES-2:
        raise AlertError('search guard exceeds preamble')
    avg = [sum(samples[i+j*period] for j in range(first, CYCLES-1))/(CYCLES-1-first)
           for i in range(period)]
    def strength(phase):
        return abs(sum(avg[(i+phase) % period]*p for i, p in enumerate(PN)))
    phase = max(range(period), key=strength)
    energy = sum(abs(z)**2 for z in avg)
    if not energy or strength(phase)**2 < .08*period*energy:
        raise AlertError('no reliable S0 correlation')
    scores = [sum(x*p for x, p in zip(samples[i:i+period], PN))
              for i in range(phase, len(samples)-period+1, period)]
    reference = sum(scores[first:CYCLES-1])/(CYCLES-1-first)
    if not reference:
        raise AlertError('missing S0 reference')
    levels = [int((score/reference).real > .5) for score in scores]
    for j in range(len(levels)-CYCLES-68+1):
        if all(levels[j:j+CYCLES]) and levels[j+CYCLES] == 0:
            return phase+j*period, Trailer.parse(levels[j+CYCLES:j+CYCLES+68])
    raise AlertError('missing start after S0')


def transmit(trailer, loop, *, noise=-140, seed=1, offset=48, line=None):
    direction = 'down' if trailer.reply else 'up'
    rate = RATES[direction]
    carrier = Carrier(round(TR59[rate]*COUNT/rate), COUNT, .10, True)
    points = symbols(trailer)
    if not 0 <= offset <= COUNT-len(points):
        raise AlertError('invalid guard length')
    fs = 8*rate if line is None else line.fs
    bins = [0j]*(fs*COUNT//rate)
    carrier.transmit(bins, fs, [0.]*offset+points+[0.]*(COUNT-offset-len(points)))
    psd = -40 if trailer.reply else -38
    if line is None:
        pcm = channel(bins, fs, loop, noise, psd, random.Random(seed))
    else:
        pcm = line.burst([z.real for z in ifft(bins)], fs, psd, upstream=not trailer.reply)
    return acquire(carrier.matched(dmt.float_fft(pcm), fs))


def exchange(loop, poll, local, *, noise=-140, seed=1, variable=False, line=None):
    if poll.reply:
        raise AlertError('expected remote poll')
    up, received = transmit(poll, loop, noise=noise, seed=seed, line=line)
    reply = respond(received, local, variable=variable)
    down, result = transmit(reply, loop, noise=noise, seed=seed+1, line=line)
    if not result.reply or result.version != poll.version or not poll.capabilities & (1 << result.clock):
        raise AlertError('incompatible central reply')
    if result.dividers is not None and result.dividers != poll.dividers:
        raise AlertError('unexpected clock dividers')
    return up, received, down, result


def attempts(loop, local=0x60, *, seed=1, noise=-140):
    """Bench policy: try S5 on both received clocks, repoll after errors.

    Only codes 5 and 6 have Table 2 placements in both directions. This is
    not the complete Figure 60 activation procedure or a margin guarantee.
    """
    available = 0x60
    while available:
        preferred = 6 if available & 0x40 else 5
        poll = Trailer(preferred, available)
        a, received, b, reply = exchange(loop, poll, local, seed=seed, noise=noise)
        ds, us = CLOCKS[reply.clock]
        down = cap(loop, ds*1000, 4, tr59=True, seed=seed+2, noise=noise)
        up = cap(loop, us*1000, 4, tr59=True, seed=seed+3, noise=noise)
        yield a, received, b, reply, down, up
        if not (down.errors or up.errors):
            break
        available &= ~(1 << reply.clock)
        if not available & local:
            break
        seed += 4


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int, nargs='+')
    parser.add_argument('--noise', type=float, default=-140)
    parser.add_argument('--tap', type=int, default=0)
    parser.add_argument('--local', type=lambda x: int(x, 0), default=0x60)
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--probe', action='store_true', help='try S5, repoll excluding failed clocks')
    args = parser.parse_args()
    for m in args.metres:
        loop = copper(m, args.tap)
        try:
            settings = dict(noise=args.noise, seed=args.seed)
            trials = (attempts(loop, args.local, **settings) if args.probe else
                      [exchange(loop, Trailer(6, 0x60), args.local, **settings)])
            for a, poll, b, reply, *results in trials:
                ds, us = CLOCKS[reply.clock]
                print(f'{m} m: RS0 @{a} {poll.octets().hex(" ")} -> CS0 @{b} {reply.octets().hex(" ")}'
                      f' -> {ds}/{us} kbaud')
                for name, result in zip(('down', 'up'), results):
                    print(f'  {name} S5 {result.snr:.1f} dB, {result.errors}/{result.tested} wrong bits')
        except AlertError as exc:
            print(f'{m} m: {exc}')
