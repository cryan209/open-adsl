"""Simultaneous CAP packet trains with clock slip and learned local echo.

Both ADCs see a continuous finite recording. Repeated guard probes provide
an experimental clock ruler, not a T1.TR.59 timing protocol.
"""
import argparse
from dataclasses import dataclass
from functools import lru_cache
import math
import random
from typing import Optional

import dmt
import echo_cancel
from tools import early_qam as qam, radsl_clocks as clocks, radsl_packets as packets
from tools.radsl_duplex import quantize

BLOCK = 4096
PROBE = 96
PROBE_PAD = (packets.GUARD-PROBE)//2
PHASES = 1024
TAPS = range(-7, 9)


@lru_cache(maxsize=PHASES)
def weights(phase):
    x = phase/PHASES
    return tuple(math.prod((x-j)/(i-j) for j in TAPS if j != i) for i in TAPS)


def resample(samples, step, *, offset=0., periodic=True):
    """Read at offset+n*step. Guarded bursts can use zero rather than wrap."""
    if step == 1 and not offset:
        return list(samples)
    n = len(samples)
    out = []
    for i in range(n):
        start, phase = divmod(round((offset+i*step)*PHASES), PHASES)
        if not phase:
            out.append(samples[start % n] if periodic or 0 <= start < n else 0.)
        elif 7 <= start < n-8:
            out.append(sum(map(float.__mul__, weights(phase), samples[start-7:start+9])))
        elif periodic:
            out.append(sum(w*samples[(start+j) % n] for j, w in zip(TAPS, weights(phase))))
        else:
            out.append(sum(w*samples[start+j] for j, w in zip(TAPS, weights(phase)) if 0 <= start+j < n))
    return out


class ClockLoss(ValueError):
    pass


def estimate(samples, sps):
    """Measure displacement of identical probes bracketing a recording.

    At most ±100 ppm. Refine the correlation peak in fractional samples,
    interpolating only the local correlation function, not a second record.
    """
    span = len(samples)-packets.GUARD*sps
    radius = math.ceil(span*.0001)+1
    begin, end = 32*sps, 96*sps
    if span <= end or radius+8 >= begin:
        raise ValueError('invalid probe geometry')
    return displacement(samples[begin:end], samples, begin+span, radius)/span


def displacement(ref, samples, position, radius):
    """Subsample timing difference of a received probe from a reference."""
    corr = {}
    for k in range(-radius-8, radius+9):
        j = position+k
        corr[k] = sum(a*b for a, b in zip(ref, samples[j:j+len(ref)]))
    peak = max(range(-radius, radius+1), key=corr.get)
    second = samples[position+peak:position+peak+len(ref)]
    energy = math.sqrt(sum(x*x for x in ref)*sum(x*x for x in second))
    if not energy or corr[peak] < .6*energy:
        raise ClockLoss('clock probes do not correlate')
    def score(offset):
        i, phase = divmod(offset, PHASES)
        return sum(w*corr[i+j] for j, w in zip(TAPS, weights(phase)))
    pos = peak*PHASES
    for stride in (256, 64, 16, 4, 1):
        pos = max(range(pos-2*stride, pos+2*stride+1, stride), key=score)
    return pos/PHASES


@dataclass
class Train:
    path: packets.Path
    carrier: qam.Carrier
    amplitude: float
    reference: list
    launch: list
    far: list


def probe_symbols(rng):
    return qam.encode([rng.randrange(16) for _ in range(PROBE)], 4)


def transmit(path, taps, fs, count, rng, *, launch_only=False, payloads=None):
    """Pulse shape the entire direction in one transform, no waveform repeats."""
    carrier = qam.Carrier(path.carrier.centre*count, packets.COUNT*count, .10, True)
    amplitude = 10**((path.psd+40)/20)
    probe = probe_symbols(rng)
    points = [0j]*carrier.count
    references = []
    if payloads is not None and (len(payloads) != count or any(len(p) > 1500 for p in payloads)):
        raise ValueError('expected one PDU of at most 1500 bytes per block')
    for index in range(count):
        packet = (bytes(rng.randrange(256) for _ in range(1500)) if payloads is None
                  else payloads[index])
        coded, data = packets.cap_symbols(path, taps, packets.cells(packet))
        references.append((packet, coded))
        start = index*packets.COUNT+packets.GUARD
        points[start:start+len(data)] = data
        for pos in (index*packets.COUNT, (index+1)*packets.COUNT-packets.GUARD):
            points[pos+PROBE_PAD:pos+PROBE_PAD+PROBE] = probe
    bins = [0j]*(carrier.count*fs*8//path.fs)
    carrier.transmit(bins, fs, [z*amplitude for z in points])
    launch = [z.real for z in qam.ifft(bins)]
    far = [] if launch_only else qam.channel(bins, fs, path.loop, path.noise, -40, rng)
    return Train(path, carrier, amplitude, references, launch, far)


def cancel(adc, launch, mode):
    """Fit from buffered mixed samples and local DAC history only."""
    if len(adc) != len(launch) or mode not in ('adaptive', 'frozen', 'off'):
        raise ValueError('invalid echo inputs')
    if mode == 'off':
        return list(adc)
    history = echo_cancel.Hybrid()
    fir = echo_cancel.Canceller(length=6, ridge=1e-8)
    history.record(0, launch[-5:])
    out = []
    for start in range(0, len(adc), BLOCK):
        local = launch[start:start+BLOCK]
        history.record(start+5, local)
        mixed = adc[start:start+BLOCK]
        if not fir.trained or mode == 'adaptive':
            fir.fit(history, start+5, mixed)
        out.extend(fir.cancel(history, start+5, mixed))
    return out


@dataclass(frozen=True)
class Result:
    ppm: Optional[float]
    suppression: float
    clips: int
    deliveries: tuple


def preselect(samples, carrier):
    """Ideal digital band filter for timing only, retaining 5% guard each side."""
    bins = dmt.float_fft(samples)
    lo = carrier.centre-math.ceil(.6*carrier.count)
    hi = carrier.centre+math.ceil(.6*carrier.count)
    n = len(bins)
    for i in range(n):
        if not lo <= min(i, n-i) <= hi:
            bins[i] = 0j
    return [z.real for z in qam.ifft(bins)]


def receive(wanted, local, fs, step, *, bits=14, isolation=20, mode='adaptive',
            track=True, change=True, filtered=False):
    n = len(wanted.far)
    if n != len(local.launch):
        raise ValueError('different recording durations')
    gain = 10**(-isolation/20)
    x = local.launch
    echo = [gain*(z+(.25 if change and i >= n//2 else -.35)*x[i-3])
            for i, z in enumerate(x)]
    far = resample(wanted.far, step)
    adc, clips = quantize([a+b for a, b in zip(far, echo)], bits, 5)
    cleaned = cancel(adc, x, mode)
    # Echo truth and far-only signal are for scoring, never fed to the fit.
    residual = sum((a-b)**2 for a, b in zip(cleaned, far))
    rejection = 10*math.log10(sum(e*e for e in echo)/max(1e-30, residual))
    timing = preselect(cleaned, wanted.carrier) if track and filtered else cleaned
    try:
        correction = estimate(timing, n//wanted.carrier.count) if track else 0.
    except ClockLoss:
        return Result(None, rejection, clips, ())
    aligned = resample(cleaned, 1+correction)
    rx = wanted.carrier.matched(dmt.float_fft(aligned), fs)
    rx = [z/wanted.amplitude for z in rx]
    deliveries = tuple(packets.cap_receive(wanted.path, rx[i*packets.COUNT:(i+1)*packets.COUNT],
                                           coded, packet)
                       for i, (packet, coded) in enumerate(wanted.reference))
    return Result(correction*1e6, rejection, clips, deliveries)


def prepare(metres, *, rate=340000, frames=1, seed=1, noise=-140, tap=0):
    if rate not in (170000, 340000, 680000) or frames not in (1, 2, 4):
        raise ValueError('expected 170/340/680 kbaud and 1/2/4 upstream blocks')
    div = next(d for d in clocks.candidates() if d.down == rate)
    link = clocks.train(qam.copper(metres, tap), div, seed=seed, noise=noise)
    rng = random.Random(seed+4)
    fs = 8*rate
    down = transmit(link.down, link.down_taps, fs, frames*rate//clocks.UP, rng)
    up = transmit(link.up, link.up_taps, fs, frames, rng)
    return fs, down, up


def run(record, ppm=40, **options):
    if not -100 <= ppm <= 100:
        raise ValueError('relative clock error must be within 100 ppm')
    fs, down, up = record
    ratio = 1+ppm/1e6
    return (receive(down, up, fs, 1/ratio, **options),
            receive(up, down, fs, ratio, **options))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int)
    parser.add_argument('--baud', type=int, choices=(170, 340, 680), default=340)
    parser.add_argument('--frames', type=int, choices=(1, 2, 4), default=1)
    parser.add_argument('--ppm', type=float, default=40)
    parser.add_argument('--adc', type=int, default=14)
    parser.add_argument('--isolation', type=float, default=20)
    parser.add_argument('--stable', action='store_true', help='keep hybrid fixed')
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--compare', action='store_true')
    args = parser.parse_args()
    record = prepare(args.metres, rate=args.baud*1000, frames=args.frames, seed=args.seed)
    cases = [('adaptive', True, False)]
    if args.compare:
        cases += [('adaptive', False, False), ('frozen', True, False),
                  ('off', True, False), ('off', True, True)]
    for mode, track, filtered in cases:
        print(f'{mode}, tracking={track}, timing filter={filtered}')
        try:
            results = run(record, args.ppm, bits=args.adc, isolation=args.isolation,
                          mode=mode, track=track, change=not args.stable, filtered=filtered)
        except ValueError as exc:
            print(' ', exc)
            continue
        for direction, result in zip(('down', 'up'), results):
            rows = result.deliveries
            if result.ppm is None:
                print(f'  {direction}: clock loss, {result.suppression:.1f} dB rejection, {result.clips} clips')
                continue
            print(f'  {direction}: {result.ppm:+.2f} ppm, {result.suppression:.1f} dB rejection, '
                  f'{result.clips} clips, {sum(d.errors for d in rows)} errors, '
                  f'{sum(d.intact for d in rows)}/{len(rows)} packets')
