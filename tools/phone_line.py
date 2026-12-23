"""Subscriber wiring and hook changes during sampled RADSL and G.dmt traffic."""
import argparse
import math
import random
from dataclasses import dataclass

import copper
import dmt
import g9961
from tools import early_qam, radsl_packets as packets, radsl_stream as stream
from tools.radsl_duplex import quantize


class Path(packets.Path):
    """Use one continuous line clock for training, coefficient return and data."""
    def __init__(self, line, baud, seed, *, startup=None, probe=None):
        super().__init__(line.network, baud, None, seed)
        self.line = line
        self.startup, self.probe = startup, probe

    def send(self, points):
        if len(points) > packets.COUNT-2*packets.GUARD:
            raise ValueError('record too long')
        padded = [0j]*packets.COUNT
        padded[packets.GUARD:packets.GUARD+len(points)] = points
        if self.startup is not None:
            for pos in (0, packets.COUNT-packets.GUARD):
                start = pos+stream.PROBE_PAD
                padded[start:start+stream.PROBE] = self.probe
        bins = [0j]*(packets.COUNT*self.line.fs*8//self.fs)
        self.carrier.transmit(bins, self.line.fs, padded)
        launch = [z.real for z in early_qam.ifft(bins)]
        if self.startup is None:
            received = self.line.burst(launch, self.line.fs, self.psd, upstream=self.upstream)
        else:
            received = self.startup.train(launch, self.psd, self.upstream, self.carrier)
        return self.carrier.matched(dmt.float_fft(received), self.line.fs)


def duplex(on, off=None, *, seed=1, noise=-140, baud=340000, bits=14):
    """Train separately, then drive both ports, including their own reflections."""
    fs = 8*baud
    line = copper.Line(on, fs, noise=noise, seed=seed)
    down, up = Path(line, baud, seed), Path(line, 85000, seed+1)
    down.train()
    up.train()
    rng = random.Random(seed+4)
    ds = stream.transmit(down, up.feedback(down.post), fs, baud//85000, rng, launch_only=True)
    us = stream.transmit(up, down.feedback(up.post), fs, 1, rng, launch_only=True)
    for train, (clips, rx) in zip((ds, us), exchange(line, ds, us, bits, off)):
        yield clips, [packets.cap_receive(train.path, rx[i*packets.COUNT:(i+1)*packets.COUNT],
                                          coded, packet)
                      for i, (packet, coded) in enumerate(train.reference)]


def exchange(line, ds, us, bits, off=None, *, clocks=None):
    """Return matched samples at R and C from one simultaneous launch."""
    fs = line.fs
    # Both launches are relative to -40 dBm/Hz. Keep the loaded line's S11
    # and S22 in the ADC input; no synthetic hybrid or oracle subtraction.
    scale = math.sqrt(copper.Z*1e-7)
    n = len(ds.launch)
    if n != len(us.launch):
        raise ValueError('unequal duplex recording lengths')
    if off is not None:
        line.switch(line.at+line.delay+n//2, off, fade=round(fs*.0001))
    a, b = ([v*scale for v in train.launch] for train in (ds, us))
    if clocks is None:
        c, r = line.push(a+[0.]*line.delay, b+[0.]*line.delay)
        c, r = c[line.delay:], r[line.delay:]
    else:
        c, r = clocks.capture(line, a, b)
    results = []
    for train, samples in ((ds, r), (us, c)):
        adc, clips = quantize(samples, bits, 5)
        if clocks is not None:
            tracker = clocks.down if train is ds else clocks.up
            try:
                adc = (tracker.align(adc, train.carrier) if clocks.track else
                       stream.preselect(adc, train.carrier))
            except stream.ClockLoss:
                results.append((clips, None))
                continue
        matched = train.carrier.matched(dmt.float_fft(adc), fs)
        results.append((clips, [x/(scale*train.amplitude) for x in matched]))
    if clocks is not None:
        clocks.finish(n+line.delay)
    return results


@dataclass(frozen=True)
class Event:
    name: str
    sample: int
    delivery: packets.Delivery


def trial(mode, on, off, *, seed=1, noise=-140, impulse_mv=0, baud=340000):
    """One timeline per modem. Switch three milliseconds into the affected burst."""
    if mode not in ('cap', 'gdmt') or baud not in (340000, 680000):
        raise ValueError('expected cap/gdmt and a supported downstream baud rate')
    fs = 8*baud if mode == 'cap' else 2208000
    line = copper.Line(on, fs, noise=noise, seed=seed)
    packet = bytes(i % 251 for i in range(1500))
    stream = packets.cells(packet)

    def train():
        if mode == 'gdmt':
            # Optimistic control: give the FEQ the current stationary response.
            return line.network
        # Keep receiver alignment, gain and equalizer with the matching
        # transmitter taps; retuning the same Path would overwrite them.
        down, up = Path(line, baud, seed), Path(line, 85000, seed+1)
        down.train()
        up.train()
        return down, up.feedback(down.post)

    events = []
    def send(name, setting):
        start = line.at
        if mode == 'cap':
            result = packets.cap(*setting, stream, packet)
        else:
            result = packets.gdmt(setting, stream, packet, noise, seed, line=line)
            if result is None:
                raise ValueError('fixed G.dmt bearer unavailable')
        events.append(Event(name, start, result))

    def change(network):
        line.switch(line.at+round(fs*.003), network, fade=round(fs*.0001))

    initial = train()
    send('on-hook', initial)
    change(off)
    send('lift', initial)
    send('off-hook stale', initial)
    adjusted = train()
    send('off-hook updated', adjusted)
    change(on)
    send('replace', adjusted)
    send('on-hook stale', adjusted)
    send('on-hook restored', initial)
    if impulse_mv:
        # Place the impulse inside user cells, not the initial idle train.
        disturbance = g9961.impulse(2, fs, peak_mv=impulse_mv)
        time = .006 if mode == 'gdmt' else 1200/baud
        line.inject(line.at+round(time*fs), 'R', (v/1000 for v in disturbance))
        send('impulse', initial)
        send('after impulse', initial)
    return fs, events


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int, nargs='?', default=3000)
    parser.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    parser.add_argument('--extension', type=float, default=15)
    parser.add_argument('--stub', type=float, default=30)
    filters = parser.add_mutually_exclusive_group()
    filters.add_argument('--filter', action='store_true', help='E.2 reference low-pass at the handset')
    filters.add_argument('--splitter', action='store_true', help='same low-pass before both extensions')
    parser.add_argument('--baud', type=int, choices=(340, 680), default=340)
    parser.add_argument('--duplex', action='store_true', help='also run simultaneous CAP packet trains')
    parser.add_argument('--adc', type=int, default=14)
    parser.add_argument('--impulse-mv', type=float, default=0)
    parser.add_argument('--noise', type=float, default=-140)
    parser.add_argument('--seed', type=int, default=1)
    args = parser.parse_args()
    on, off = [copper.home(args.metres, gauge=args.gauge, extension=args.extension,
                           stub=args.stub, filtered=args.filter, central_filter=args.splitter,
                           off_hook=state) for state in (False, True)]
    print('frequency     on-hook  off-hook     delta (insertion loss)')
    for f in (160000, 300000, 500000, 1000000):
        a, b = on.loss_db(f), off.loss_db(f)
        print(f'{f/1000:5g} kHz   {a:8.2f} {b:9.2f} {b-a:+9.2f} dB')
    if args.duplex:
        for name, target in (('stable', None), ('lift halfway', off)):
            results = duplex(on, target, baud=args.baud*1000, bits=args.adc, seed=args.seed, noise=args.noise)
            for direction, (clips, deliveries) in zip(('down', 'up'), results):
                print(f'duplex {name} {direction}: {clips} clips, '
                      f'errors={[d.errors for d in deliveries]}, intact={[d.intact for d in deliveries]}')
    for mode in ('cap', 'gdmt'):
        print(f'{mode}:')
        try:
            fs, events = trial(mode, on, off, baud=args.baud*1000, noise=args.noise,
                               seed=args.seed, impulse_mv=args.impulse_mv)
        except ValueError as error:
            print(f'  stopped: {error}')
            continue
        for event in events:
            r = event.delivery
            print(f'{1000*event.sample/fs:8.2f} ms  {event.name:17} {r.errors:5} bit errors, '
                  f'{r.failed:2} RS failures, packet={"OK" if r.intact else "lost"}')
