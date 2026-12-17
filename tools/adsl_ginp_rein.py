"""Continuous sampled ADSL2+ downstream under periodic local impulses.

Run python3 -m tools.adsl_ginp_rein. Saturated source, one packet per DTU,
perfect feedback to isolate timing, at most one retry, no post-window drain.
"""
import argparse
from dataclasses import dataclass
import math
import random

import aal5
import adsl2plus_link as link
import atm
import g9961
import rs
from tools import adsl_ginp as lab


P = lab.P
SIZE = lab.CELLS * (atm.CELL - atm.HEADER) - aal5.TRAILER


def rein_limit(hz, inp):
    """§9.5.1(3) upper bound on Nret * Qtx, for a two-data-symbol DTU."""
    if hz not in (100, 120) or inp not in range(1, 8):
        raise ValueError('expected 100 or 120 Hz and INP_min_rein of 1..7')
    quiet = P.symbol_rate / hz - inp
    sync = math.ceil(quiet / 69)
    return (math.floor(quiet) - sync) // 2 - 1


def physical(index):
    """Zero-based physical symbol of data symbol index, skipping sync."""
    return index + index // 68


class Periodic(lab.Waveform):
    """Generate only the FFT window, with pulse phase tied to the sample clock."""
    def __init__(self, hz, peak_mv, burst, phase, seed):
        if not 0 <= hz <= 2000 or not 1 <= burst <= 32 or phase < 0:
            raise ValueError('need 0..2000 Hz, 1..32 pulses and nonnegative sample phase')
        if not math.isfinite(peak_mv) or peak_mv < 0:
            raise ValueError('need a finite nonnegative peak')
        line, self.tx, self.demap = lab.train(seed)
        self.rng, self.sigma = line.rng, line.sigma
        volts = math.sqrt(100 * 1e-3 * 10**(link.transmit_psd('down') / 10) * P.spacing)
        self.wave = [v * 1e-3 * line.scale / volts
                     for v in g9961.impulse(1, P.sample_rate, peak_mv)]
        self.hz, self.phase, self.burst = hz, phase, burst

    def starts(self, end):
        """Number of burst starts in [0, end), rounding each onset down once."""
        return (max(0, end - self.phase) * self.hz + P.sample_rate - 1) // P.sample_rate

    def symbol(self, index, sent):
        start = physical(index) * P.symbol + P.window
        stop = start + P.size
        x = self.tx(sent)
        y = [x[P.window+j] + self.rng.gauss(0, self.sigma) for j in range(P.size)]
        # A train may start in a previous window or sync position. Include
        # every overlapping pulse, even if only its tail is in this FFT.
        earliest = start - (self.burst-1) * P.symbol - len(self.wave) + 1
        for event in range(self.starts(earliest), self.starts(stop)):
            offset = self.phase + event * P.sample_rate // self.hz - start
            for i in range(self.burst):
                pos = offset + i * P.symbol
                for j in range(max(0, -pos), min(len(self.wave), P.size-pos)):
                    y[pos+j] += self.wave[j]
        return self.demap(y)


@dataclass
class Result:
    frames: int
    events: int = 0
    new: int = 0
    failed: int = 0
    repeats: int = 0
    saved: int = 0
    lost: int = 0
    delivered: int = 0
    aal5_losses: int = 0
    crc_failures: int = 0
    peak_queue: int = 0
    peak_failed: int = 0
    peak_blocked: int = 0
    max_wait: int = 0
    pending: int = 0
    blocked: int = 0

    @property
    def kbps(self):
        return self.delivered * SIZE * 8 / (17 * self.frames)

    @property
    def wait_ms(self):
        return self.max_wait * 1000 / P.symbol_rate


def trial(hz=100, qtx=11, frames=10, peak_mv=50, burst=1, phase=P.window+200, seed=1,
          crc=False):
    """Measure in-order AAL5 delivery in a fixed number of 17 ms superframes."""
    if frames < 1 or qtx not in (0, 11, 12, 13, 14, 15):
        raise ValueError('need positive superframe count and Qtx=0 or 11..15')
    channel = Periodic(hz, peak_mv, burst, phase, seed)
    result = Result(frames, channel.starts(frames * 69 * P.symbol))
    source = random.Random(seed)
    receiver = aal5.Reassembler(link.VCI)
    # The queue retains all originals until the decision slot, even ACKed
    # units. Unbounded local ordinals distinguish wraps of the wire SID.
    queue = {}
    ready = {}
    release = 0
    for slot in range(frames * 34):
        due = queue.pop(slot, None)
        retry = due is not None and due[-1]
        if retry:
            seq, wire, packet, _ = due
            result.repeats += 1
            result.pending -= 1
        else:
            seq = result.new
            result.new += 1
            packet = bytes(source.getrandbits(8) for _ in range(SIZE))
            cells = b''.join(h+b for h, b in aal5.segment(packet, link.VCI))
            stamp = physical(2*slot) % 255
            wire = b''.join(lab.words(seq % 256, stamp, cells, crc=crc))
        raw, _ = channel.transmit(slot, wire)
        try:
            blocks = [raw[i:i+lab.N] for i in range(0, len(raw), lab.N)]
            sid, body, _ = lab.recover(blocks, crc=crc)
            bad = sid != seq % 256
        except lab.CrcFailure:
            result.crc_failures += 1
            bad = True
        except rs.DecodeFailure:
            bad = True
        if not retry and qtx:
            queue[slot+qtx] = (seq, wire, packet, bad)
            result.peak_queue = max(result.peak_queue, len(queue))
        if bad and not retry:
            result.failed += 1
            if qtx:
                result.pending += 1
                result.peak_failed = max(result.peak_failed, result.pending)
                continue
        if bad:
            result.lost += 1
        elif retry:
            result.saved += 1
        ready[seq] = (None if bad else body, packet, slot-qtx if retry else slot)
        while release in ready:
            cells, expected, first = ready.pop(release)
            # Count from the end of the original until in-order release.
            wait = physical(2*slot+1) - physical(2*first+1)
            result.max_wait = max(result.max_wait, wait)
            if cells is not None:
                for i in range(0, len(cells), atm.CELL):
                    decoded = receiver.push(cells[i:i+atm.CELL])
                if decoded == expected:
                    result.delivered += 1
                else:
                    # Type 1 has no DTU CRC. An RS miscorrection may pass the
                    # SID check; packet contents never inform the retry policy.
                    result.aal5_losses += 1
            release += 1
        result.peak_blocked = max(result.peak_blocked, len(ready))
    result.blocked = len(ready)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hz', type=int, nargs='+', default=[0, 100, 120, 180])
    parser.add_argument('--qtx', type=int, nargs='+', default=[0, 11, 15])
    parser.add_argument('--frames', type=int, default=10, help='17 ms superframes')
    parser.add_argument('--mv', type=float, default=50)
    parser.add_argument('--burst', type=int, default=1, help='pulses per event, one physical symbol apart')
    parser.add_argument('--phase', type=int, default=P.window+200, help='first event sample')
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--crc', action='store_true', help='type 2 DTUs with a tail CRC-8')
    parser.add_argument('--inp', type=int, choices=range(1, 8),
                        help='also evaluate the independent REIN-only bound for this INP target')
    args = parser.parse_args()
    if args.inp:
        for hz in (100, 120):
            print(f'{hz} Hz, INP_min_rein={args.inp}: Nret * Qtx <= {rein_limit(hz, args.inp)}'
                  ' (section 9.5.1 constraint 3 only; out-of-bound trials still run)')
    print(' Hz Qtx events   new  fail retry saved lost CRC AAL5err queue/wait/held  tail  max ms  AAL5 kb/s')
    for hz in args.hz:
        for qtx in args.qtx:
            try:
                r = trial(hz, qtx, args.frames, args.mv, args.burst, args.phase, args.seed, args.crc)
            except ValueError as exc:
                parser.error(str(exc))
            print(f'{hz:3} {qtx:3} {r.events:6} {r.new:5} {r.failed:5} {r.repeats:5}'
                  f' {r.saved:5} {r.lost:4} {r.crc_failures:3} {r.aal5_losses:7}'
                  f' {r.peak_queue:5}/{r.peak_failed:4}/{r.peak_blocked:4}'
                  f' {r.pending+r.blocked:5} {r.wait_ms:7.2f} {r.kbps:10.1f}')


if __name__ == '__main__':
    main()
