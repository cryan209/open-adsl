"""Downstream AAL5 over trained, precoded CAP vs a sampled G.dmt control."""
import argparse
from dataclasses import dataclass
import math
import random
from typing import Optional

import aal5
import atm
import dmt
import gdmt_data
import radsl
from tools import early_qam as qam, radsl_alert as alert

COUNT = 4096
GUARD = 128
PAYLOAD = 3072
REVERSE = bytes(int(f'{i:08b}'[::-1], 2) for i in range(256))


def cells(packet):
    source = atm.CellSource(lead_in=10)
    for header, payload in aal5.segment(packet, 35):
        source.submit(header, payload)
    return source.take(PAYLOAD)


def packets(stream):
    result = []
    sink = aal5.Reassembler(35)
    def receive(cell):
        pdu = sink.push(cell)
        if pdu is not None:
            result.append(pdu)
    decoder = atm.Delineator()
    decoder.on_cell = receive
    decoder.push(stream)
    return result


class Path:
    """One clock and one direction. Independent periodic records, shared filter."""
    def __init__(self, loop, baud, noise, seed, *, centre=None):
        self.loop, self.fs, self.noise = loop, 8*baud, noise
        self.rng = random.Random(seed)
        # A variable downstream clock can also be 85 kbaud; only the
        # predefined 85 kHz carrier is upstream.
        self.upstream = baud == 85000 and centre in (None, 85000)
        self.psd = -38 if self.upstream else -40
        if centre is None:
            centre = qam.TR59[baud]
        self.carrier = qam.Carrier(round(centre*COUNT/baud), COUNT, .1, True)

    def send(self, points):
        if len(points) > COUNT-2*GUARD:
            raise ValueError('record too long')
        bins = [0j]*(8*COUNT)
        padded = [0j]*GUARD+points+[0j]*(COUNT-GUARD-len(points))
        self.carrier.transmit(bins, self.fs, padded)
        pcm = qam.channel(bins, self.fs, self.loop, self.noise, self.psd, self.rng)
        return self.carrier.matched(dmt.float_fft(pcm), self.fs)

    def train(self):
        # Arbitrary S5 known to both ends. Train once; never fit on packet data.
        rng = random.Random(59)
        known = qam.encode([rng.randrange(16) for _ in range(1536)], 4)
        samples = self.send(known)
        window = range(32, len(known)-32)
        def correlation(d):
            return abs(sum(samples[GUARD+i+d]*known[i].conjugate() for i in window))
        self.start = GUARD+max(range(-8, 64), key=correlation)
        self.gain = math.sqrt(sum(abs(samples[self.start+i])**2 for i in window)/len(window)) or 1.
        rows = [self.features(samples, i)+known[i-radsl.TAPS:i][::-1] for i in window]
        self.linear = qam.fit([row[:-radsl.TAPS] for row in rows], known[32:-32])
        taps = qam.fit(rows, known[32:-32])
        self.ffe = taps[:-radsl.TAPS]
        # FFE output + DFE * past = target; postcursors have opposite sign.
        self.post = tuple(-c for c in taps[-radsl.TAPS:])

    def features(self, samples, i):
        j = self.start+i
        return [z/self.gain for z in samples[j-4:j+9]]

    def equalize(self, samples, count, *, linear=False):
        weights = self.linear if linear else self.ffe
        for i in range(count):
            yield sum(x*c for x, c in zip(self.features(samples, i), weights))

    def feedback(self, taps):
        """Carry the other direction's coefficients in 2-CAP using decision feedback."""
        points = radsl.exchange_points(radsl.coefficient_frame(taps))
        rx = self.send(points)
        history = [0j]*radsl.TAPS
        decisions = []
        for y in self.equalize(rx, len(points)):
            z = y-sum(a*b for a, b in zip(history, self.post))
            point = radsl.A if z.real+z.imag > 0 else -radsl.A
            decisions.append(point)
            history = [point]+history[:-1]
        return radsl.coefficients(radsl.exchange_bytes(decisions))


@dataclass(frozen=True)
class Delivery:
    errors: int
    corrected: int
    failed: int
    intact: bool
    before_rs: Optional[bool] = None


def cap_symbols(path, taps, stream, mode='thp'):
    coded = radsl.scramble(radsl.protect(stream), upstream=path.upstream)
    points = [radsl.POINTS[b] for b in coded]
    if mode == 'thp':
        points = list(radsl.precode(points, taps))
    elif mode not in ('dfe', 'ffe'):
        raise ValueError('expected thp, dfe or ffe')
    return coded, points


def cap(path, taps, stream, packet, mode='thp'):
    coded, points = cap_symbols(path, taps, stream, mode)
    return cap_receive(path, path.send(points), coded, packet, mode)


def cap_decode(path, rx, count, mode='thp'):
    """Return demodulated bytes and recovered PDUs without a payload reference."""
    history = [0j]*radsl.TAPS
    labels = bytearray()
    for y in path.equalize(rx, count, linear=mode == 'ffe'):
        if mode == 'thp':
            y = radsl.wrap(y)
        if mode == 'dfe':
            y -= sum(a*b for a, b in zip(history, path.post))
        label = radsl.decide(y)
        labels.append(label)
        history = [radsl.POINTS[label]]+history[:-1]
    wire = radsl.scramble(labels, upstream=path.upstream)
    data, corrected, failed = radsl.recover(wire)
    return labels, wire, corrected, failed, packets(data)


def cap_receive(path, rx, coded, packet, mode='thp'):
    labels, wire, corrected, failed, pdus = cap_decode(path, rx, len(coded), mode)
    errors = sum(bin(a ^ b).count('1') for a, b in zip(coded, labels))
    raw, _, _ = radsl.recover(wire, repair=False)
    return Delivery(errors, corrected, failed, pdus == [packet], packets(raw) == [packet])


def gdmt(loop, stream, packet, noise, seed, *, line=None, exclude=()):
    """Fixed 1536 kbit/s ATM bearer; optionally avoid impaired data tones."""
    config = gdmt_data.framing(3, (0,), (48,), 1, 0, 4, 4)
    widths = {k: b for k, b in qam.loading(loop, noise, 6, 8).items() if b and k not in exclude}
    excess = sum(widths.values())-8*config.bytes
    if excess < 0:
        return None
    while excess:
        k = max(widths, key=widths.get)
        cut = 1 if widths[k] > 2 else 2
        if cut > excess:
            return None
        widths[k] -= cut
        if not widths[k]:
            del widths[k]
        excess -= cut
    widths = {k: widths[k] for k in gdmt_data.tone_order(widths)}
    tx, rx = gdmt_data.Framer(config), gdmt_data.Deframer(config)
    sent = []
    for i in range(68):
        payload = stream[i*48:i*48+48].ljust(48, b'\xff')
        word = int.from_bytes(tx.push(interleaved=payload.translate(REVERSE)), 'little')
        labels = {}
        for k, b in widths.items():
            labels[k] = word & ((1 << b)-1)
            word >>= b
        sent.append(labels)
    got = qam.dmt_burst(loop, widths, [sent[0]]+sent+[sent[-1]], noise, random.Random(seed), line=line)
    out = bytearray()
    errors = 0
    for original, labels in zip(sent, got):
        word = 0
        for k in reversed(widths):
            word = (word << widths[k]) | labels[k]
            errors += bin(labels[k] ^ original[k]).count('1')
        for report in rx.push(word.to_bytes(config.bytes, 'little')):
            out.extend(report.bearer.translate(REVERSE))
    return Delivery(errors, rx.count('corrected'), rx.count('uncorrectable'), packets(out) == [packet])


def trial(metres, *, baud=680, noise=-140, tap=0, seed=1, retry=False):
    loop = qam.copper(metres, tap)
    packet = bytes(i % 251 for i in range(1500))
    stream = cells(packet)
    choice = alert.CLOCKS.index((baud, 85))
    mask = 0x20 if retry and baud == 340 else 0x60
    _, _, _, reply = alert.exchange(loop, alert.Trailer(choice, mask), 0x60, noise=noise, seed=seed)
    ds, us = alert.CLOCKS[reply.clock]
    down = Path(loop, ds*1000, noise, seed+2)
    up = Path(loop, us*1000, noise, seed+3)
    down.train()
    up.train()
    taps = up.feedback(down.post)
    results = {}
    for mode in ('ffe', 'dfe', 'thp'):
        down.rng.seed(seed+4)  # identical ADC noise in each control
        results[mode] = cap(down, taps, stream, packet, mode)
    results['gdmt'] = gdmt(loop, stream, packet, noise, seed+4)
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int, nargs='+')
    parser.add_argument('--baud', type=int, choices=(340, 680), default=680, help='downstream kbaud')
    parser.add_argument('--retry', action='store_true', help='repoll at 340 kbaud after failed THP packet')
    parser.add_argument('--tap', type=int, default=0)
    parser.add_argument('--noise', type=float, default=-140)
    parser.add_argument('--seed', type=int, default=1)
    args = parser.parse_args()
    for m in args.metres:
        rates = (680, 340) if args.retry and args.baud == 680 else (args.baud,)
        for attempt, rate in enumerate(rates):
            print(f'{m} m, {rate}/85 kbaud, 1500-byte AAL5 on 0/35')
            try:
                rows = trial(m, baud=rate, noise=args.noise, tap=args.tap, seed=args.seed+5*attempt,
                             retry=bool(attempt))
            except ValueError as exc:
                print('  stopped:', exc)
                break
            for mode, r in rows.items():
                if r is None:
                    print(f'  {mode}: fixed bearer unavailable')
                else:
                    control = '' if r.before_rs is None else f', bypass={r.before_rs}'
                    print(f'  {mode:4} {r.errors:5} raw bit errors, {r.corrected:3} RS repairs, '
                          f'{r.failed:2} failed words, intact={r.intact}{control}')
            if rows['thp'].intact:
                break
