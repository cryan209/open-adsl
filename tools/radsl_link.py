"""Transfer bytes over sampled CAP RADSL, with optional independent payload clocks."""
import argparse
from dataclasses import dataclass
from pathlib import Path
import random

import copper
import radsl
from tools import phone_line, radsl_alert as alert, radsl_packets as packets, radsl_stream as stream
from tools.radsl_flow import Endpoint
from tools.radsl_timing import Clocks, Startup

FS = 2720000
SYMBOLS = len(radsl.protect(bytes(packets.PAYLOAD)))


class LinkError(RuntimeError):
    pass


@dataclass(frozen=True)
class Transfer:
    down: bytes
    up: bytes
    baud: int
    blocks: int
    corrected: int
    retries: int
    seconds: float
    repeats: int
    duplicates: int


def _decode(path, samples, receiver, count):
    """A lost block does not discard later valid PDUs from the same burst."""
    if samples is None:
        return 0  # Timing loss: leave unacknowledged for selective retry.
    repairs = 0
    for i in range(count):
        block = samples[i*packets.COUNT:(i+1)*packets.COUNT]
        _, _, corrected, failed, pdus = packets.cap_decode(path, block, SYMBOLS)
        if not failed and len(pdus) == 1:
            receiver.accept(pdus[0])
        repairs += corrected
    return repairs


class Link:
    """Bounded duplex bursts; keep the physical line and learned filters alive."""
    def __init__(self, network, *, seed=1, noise=-140, bits=14, maximum=680000, log=None,
                 ppm=0, track=True):
        if maximum not in (340000, 680000) or not 2 <= bits <= 24:
            raise ValueError('expected 340/680 kbaud and 2..24 ADC bits')
        self.line = copper.Line(network, FS, noise=noise, seed=seed)
        self.seed, self.bits, self.maximum = seed, bits, maximum
        self.rng = random.Random(seed+4)
        self.track = track
        self.clocks = Clocks(ppm, track=track) if ppm else None
        self.log = log or (lambda text: None)
        self.baud = 0

    def _train(self, rate):
        code = {680000: 6, 340000: 5}[rate]
        mask = 0x60 if code == 6 else 0x20
        self.log(f'POLL {rate//1000}/85 kbaud')
        startup = Startup(self.line, self.clocks, self.bits) if self.clocks else None
        _, _, _, reply = alert.exchange(self.line.network, alert.Trailer(code, mask),
                                        0x60, line=startup or self.line)
        if reply.clock != code:
            raise LinkError('clock mismatch')
        if self.clocks:
            self.log(f'S0 clock down/up {self.clocks.down.rate*1e6:+.2f}/'
                     f'{self.clocks.up.rate*1e6:+.2f} ppm')
        self.log('TRAIN both directions')
        rng = random.Random(self.seed+4)
        down = phone_line.Path(self.line, rate, self.seed, startup=startup, probe=stream.probe_symbols(rng))
        up = phone_line.Path(self.line, 85000, self.seed+1, startup=startup, probe=stream.probe_symbols(rng))
        down.train()
        up.train()
        self.log('EXCHANGE precoder coefficients')
        self.taps = up.feedback(down.post), down.feedback(up.post)
        self.paths = down, up
        self.baud = rate

    def _burst(self, central, remote, tick):
        ratio = self.baud//85000
        payloads = (central.launch(tick, ratio), remote.launch(tick, 1))
        # Reuse guard probes across launches for phase tracking, not data.
        rng = random.Random(self.seed+4) if self.clocks else self.rng
        ds, us = (stream.transmit(path, taps, FS, len(group), rng, launch_only=True, payloads=group)
                  for path, taps, group in zip(self.paths, self.taps, payloads))
        (_, r), (_, c) = phone_line.exchange(self.line, ds, us, self.bits, clocks=self.clocks)
        if self.clocks and self.track:
            t = self.clocks
            self.log(f'CLOCK down/up {t.down.rate*1e6:+.2f}/{t.up.rate*1e6:+.2f} ppm, '
                     f'{t.slips:+d} samples adjusted')
        return (_decode(self.paths[0], r, remote, ratio) +
                _decode(self.paths[1], c, central, 1))

    def transfer(self, down, up=b''):
        started = self.line.at
        central, remote = Endpoint(b'D', down), Endpoint(b'U', up)
        retries = blocks = corrected = 0
        rate = self.baud or self.maximum
        while not (central.done and remote.done):
            try:
                if not self.baud:
                    self._train(rate)
                if any(side.exhausted(blocks, 2 if rate == 680000 else 3)
                       for side in (central, remote)):
                    raise LinkError('acknowledgement timeout')
            except (ValueError, LinkError) as exc:
                self.baud = 0
                if rate == 340000:
                    raise LinkError(f'no working link at 340/85 kbaud: {exc}') from exc
                retries += 1
                rate = 340000
                for side in (central, remote):
                    side.retrained()
                self.log(f'RETRY {exc}; repoll at 340/85 kbaud')
                continue
            corrected += self._burst(central, remote, blocks)
            blocks += 1
            self.log(f'DATA {len(remote.received)}/{len(down)} bytes down, '
                     f'{len(central.received)}/{len(up)} up; '
                     f'ACK {central.base}/{central.count} down, {remote.base}/{remote.count} up')
        return Transfer(bytes(remote.received), bytes(central.received), self.baud, blocks,
                        corrected, retries, (self.line.at-started)/FS,
                        central.repeats+remote.repeats, central.duplicates+remote.duplicates)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--loop', type=float, default=3000, help='metres of 26 AWG copper')
    parser.add_argument('--baud', type=int, choices=(340, 680), default=680, help='maximum downstream kbaud')
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--ppm', type=float, default=0, help='remote oscillator offset from the first poll (±100 ppm)')
    parser.add_argument('--no-track', action='store_true', help='disable payload timing correction')
    parser.add_argument('--input', type=Path, help='downstream file')
    parser.add_argument('--output', type=Path, help='write recovered downstream bytes')
    parser.add_argument('--upload', type=Path, help='simultaneous upstream file')
    parser.add_argument('--received-up', type=Path, help='write recovered upstream bytes')
    args = parser.parse_args(argv)
    outputs = [p.resolve() for p in (args.output, args.received_up) if p]
    if len(set(outputs)) != len(outputs):
        parser.error('use different output files for the two directions')
    if any(p and p.resolve() in outputs for p in (args.input, args.upload)):
        parser.error('output files must not overwrite the input files')
    try:
        down = args.input.read_bytes() if args.input else bytes(range(256))*16
        up = args.upload.read_bytes() if args.upload else b'Hello from the remote modem!'
        link = Link(copper.Network([copper.Cable(args.loop)]), seed=args.seed,
                    maximum=args.baud*1000, log=print, ppm=args.ppm, track=not args.no_track)
        result = link.transfer(down, up)
        if (result.down, result.up) != (down, up):
            raise LinkError('end-to-end byte verification failed')
        if args.output:
            args.output.write_bytes(result.down)
        if args.received_up:
            args.received_up.write_bytes(result.up)
        print(f'VERIFIED {len(result.down)} bytes down, {len(result.up)} up; {result.baud//1000}/85 kbaud, '
              f'{result.retries} fallbacks, {result.repeats} repeated PDUs, '
              f'{result.duplicates} duplicates, {result.corrected} RS repairs, {result.seconds:.3f} simulated s')
    except (LinkError, OSError, ValueError) as exc:
        parser.exit(1, f'Link failed: {exc}\n')


if __name__ == '__main__':
    main()
