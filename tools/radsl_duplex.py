"""Simultaneous single-carrier RADSL packet bursts, local leakage and ADC limits.

The two ends share a real sample clock. Use powers of two for the ratio of
record lengths. Training uses isolated directions; the payloads overlap.
"""
import argparse
from dataclasses import dataclass
import math
import random

import dmt
from tools import early_qam as qam, radsl_clocks as clocks, radsl_packets as packets


@dataclass(frozen=True)
class Recording:
    path: packets.Path
    packet: bytes
    coded: bytes
    launch: list
    far: list
    fs: int
    amplitude: float


def record(path, fs, packet, taps, seed):
    # Both launch spectra use a common -40 dBm/Hz reference. Work at the
    # same ADC sample rate even though the two symbol clocks differ.
    baud = path.fs//8
    n = packets.COUNT*fs//baud
    amplitude = 10**((path.psd+40)/20)
    coded, points = packets.cap_symbols(path, taps, packets.cells(packet))
    block = [0j]*packets.COUNT
    block[packets.GUARD:packets.GUARD+len(points)] = [z*amplitude for z in points]
    bins = [0j]*n
    path.carrier.transmit(bins, fs, block)
    launch = [z.real for z in qam.ifft(bins)]
    far = qam.channel(bins, fs, path.loop, path.noise, -40, random.Random(seed))
    return Recording(path, packet, coded, launch, far, fs, amplitude)


def prepare(metres, *, rate=680000, noise=-140, seed=1, tap=0):
    if rate not in (170000, 340000, 680000):
        raise ValueError('need a supported power-of-two clock ratio')
    div = next(d for d in clocks.candidates() if d.down == rate)
    link = clocks.train(qam.copper(metres, tap), div, noise=noise, seed=seed)
    rng = random.Random(seed+4)
    def burst(path, taps, offset):
        packet = bytes(rng.randrange(256) for _ in range(1500))
        return record(path, 8*rate, packet, taps, seed+offset)
    return burst(link.down, link.down_taps, 5), burst(link.up, link.up_taps, 6)


def quantize(samples, bits, headroom):
    """Buffered RMS gain and a signed uniform ADC. No separated signal inputs."""
    if not samples or headroom <= 0 or not 2 <= bits <= 24:
        raise ValueError('invalid burst, ADC width or headroom')
    mixed = list(samples)
    peak = headroom*math.sqrt(sum(x*x for x in mixed)/len(mixed))
    limit = 1 << (bits-1)
    step = (peak or 1)/limit
    clips = 0
    for i, x in enumerate(mixed):
        code = round(x/step)
        if not -limit <= code < limit:
            clips += 1
            code = max(-limit, min(limit-1, code))
        mixed[i] = step*code
    return mixed, clips


def convert(far, echo, bits, headroom):
    """Oracle control: exact subtraction after quantization."""
    if len(far) != len(echo):
        raise ValueError('unequal burst lengths')
    adc, clips = quantize([x+e for x, e in zip(far, echo)], bits, headroom)
    return [v-e for v, e in zip(adc, echo)], clips


def receive(wanted, local, bits, isolation, *, headroom=5):
    if wanted.fs != local.fs:
        raise ValueError('ADC clocks must match')
    # The shorter downstream record repeats throughout the upstream burst.
    # Decode the middle downstream period, not an average of repetitions.
    n, m = len(wanted.far), len(local.launch)
    offset = (m//n//2)*n if m > n else 0
    gain = 10**(-isolation/20)
    echo = [gain*(local.launch[(i+offset) % m]-.35*local.launch[(i+offset-3) % m])
            for i in range(n)]
    samples, clips = convert(wanted.far, echo, bits, headroom)
    rx = wanted.path.carrier.matched(dmt.float_fft(samples), wanted.fs)
    result = packets.cap_receive(wanted.path, [z/wanted.amplitude for z in rx],
                                 wanted.coded, wanted.packet)
    return result, clips


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int)
    parser.add_argument('--baud', type=int, choices=(170, 340, 680), default=680)
    parser.add_argument('--adc', type=int, nargs='+', default=[10, 12, 16])
    parser.add_argument('--isolation', type=float, nargs='+', default=[20, 40, 60])
    parser.add_argument('--headroom', type=float, default=5)
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--tap', type=int, default=0)
    args = parser.parse_args()
    down, up = prepare(args.metres, rate=args.baud*1000, tap=args.tap, seed=args.seed)
    for bits in args.adc:
        for isolation in args.isolation:
            print(f'{bits:2} bits, {isolation:g} dB isolation:', end='')
            for label, wanted, local in (('down', down, up), ('up', up, down)):
                r, clips = receive(wanted, local, bits, isolation, headroom=args.headroom)
                print(f'  {label} {r.errors} errors, {clips} clips, intact={r.intact}', end='')
            print()
