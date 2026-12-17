"""Share sampled upstream symbols between an RRC and a short ATM upload.

Run python3 -m tools.adsl_ginp_upload. Fixed experimental maps and RS geometry,
not a negotiated PMS-TC configuration. Score the same 32 upstream symbols in
all cases, even when extra downstream retries extend the trace.
"""
import argparse
from dataclasses import dataclass

import aal5
import adsl2plus_link as link
import atm
import bitloading
import gdmt_data as data
import rs
from tools import adsl_ginp as lab


FIRST = 2 * lab.REPORT_LAG
FRAMES = 32                    # data positions 12..43 inclusive
SPAN = 4                       # data symbols per upstream RS word
PARITY = 8
SIZE = 88                      # two whole cells, including the AAL5 trailer
CAP = 12


def allocation(bits, high=False, hold_rate=False):
    """Map the RRC first (§9.3), then fill all other tones up to the cap.

    bits=0 is the no-RRC baseline. Leave the middle tone to absorb any
    byte-alignment shortfall so the 12-bit maps differ only in ordering.
    """
    if bits not in (0, 2, 4, 6, 8, 12):
        raise ValueError('unsupported feedback loading')
    tones = lab.P.upstream
    count = 24 // bits if bits else 0
    reserved = tones[len(tones)-count:] if high else tones[:count]
    payload = tuple(k for k in tones if k not in reserved)
    widths = {k: bits if k in reserved else CAP for k in tones}
    widths[tones[len(tones)//2]] -= sum(widths.values()) % 8
    if hold_rate and bits not in (0, CAP):
        # Preserve the low12 upload budget by spending spare SNR on other tones.
        base, extra = divmod(272, len(payload))
        if base + bool(extra) > 15:
            raise ValueError('272 upload bits would require more than 15 bits/tone')
        widths.update({k: base + (i < extra) for i, k in enumerate(payload)})
    return reserved + payload, widths


@dataclass
class Upload:
    kbps: int
    atm_kbps: int
    packets: int
    delivered: int = 0
    errors: int = 0
    corrected: int = 0
    failed: int = 0


class Shared(lab.SampledPath):
    """One trial's upstream path. Only the low 24 decisions go to the RRC."""
    def __init__(self, bits, high=False, peak_mv=0, offset=200, seed=1, hold_rate=False):
        order, widths = allocation(bits, high, hold_rate)
        line, rx, snr = lab.acquire('up', seed + 10000)
        if any(bitloading.tone_bits(snr[k]) < width for k, width in widths.items()):
            raise ValueError('insufficient SNR for fixed upstream loading')
        table = tuple(bitloading.Entry(widths[k], bitloading.UNITY) if k in widths
                      else bitloading.Entry() for k in range(1, lab.P.tones))
        self.tx = data.QamWindowTransmitter(lab.P, table, line.gain, line.scale, order)
        self.demap = data.QamWindowReceiver(lab.P.size, table, rx.inverse, order)
        self.disturbances(line, 'up', 2, peak_mv, (32, 33), offset)
        self.prefix = 24 if bits else 0
        self.width = (sum(widths.values()) - self.prefix) // 8
        self.length = SPAN * self.width - PARITY
        capacity = self.length * (FRAMES // SPAN)
        count = capacity // (2 * atm.CELL)
        self.stats = Upload(self.width * 32, self.length * 32 // SPAN, count)
        self.packets = link.bench_packets(count, size=SIZE, seed=seed + 20000)
        cells = [h + b for pkt in self.packets for h, b in aal5.segment(pkt, link.VCI)]
        stream = b''.join(cells) + lab.IDLE * 2
        scramble = data.Scrambler()
        self.wire = bytearray()
        for start in range(0, capacity, self.length):
            block = scramble(stream[start:start+self.length])
            self.wire.extend(block + rs.encode(block, PARITY))
        self.received = bytearray()

    def symbol(self, index, sent):
        start = (index - FIRST) * self.width
        if start < 0 or (start < len(self.wire) and start != len(self.received)):
            raise ValueError('expected sequential upstream data positions')
        chunk = int.from_bytes(self.wire[start:start+self.width], 'little')
        got = super().symbol(index, (chunk << self.prefix) | sent)
        if start < len(self.wire):
            user = got >> self.prefix
            self.stats.errors += bin(user ^ chunk).count('1')
            self.received.extend(user.to_bytes(self.width, 'little'))
        return got & ((1 << self.prefix) - 1)

    def finish(self):
        if len(self.received) != len(self.wire):
            raise ValueError('incomplete upload')
        plain = bytearray()
        descramble = data.Scrambler(descramble=True)
        size = SPAN * self.width
        for start in range(0, len(self.received), size):
            block = bytes(self.received[start:start+size])
            try:
                body, repaired = rs.decode(block, PARITY)
                self.stats.corrected += repaired
            except rs.DecodeFailure:
                # Keep damaged systematic bytes, never substitute the clean source.
                body = block[:-PARITY]
                self.stats.failed += 1
            plain.extend(descramble(body))
        rx = aal5.Reassembler(link.VCI)
        next_packet = 0
        for start in range(0, len(plain) - atm.CELL + 1, atm.CELL):
            cell = plain[start:start+atm.CELL]
            if atm.hec(cell[:4]) != cell[4]:
                continue
            packet = rx.push(cell)
            if packet is not None:
                next_packet = self.packets.index(packet, next_packet) + 1
                self.stats.delivered += 1
        return self.stats


def run(downstream, bits, high=False, peak_mv=0, offset=200, seed=1, check_history=False,
        hold_rate=False):
    path = Shared(bits, high, peak_mv, offset, seed, hold_rate)
    if bits:
        result = lab.trial(downstream, retry=True, seed=seed, feedback=path,
                           check_history=check_history)
    else:
        result = None
        for index in range(FIRST, FIRST + FRAMES):
            path.symbol(index, 0)
    return path.finish(), result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mv', type=float, default=50, help='downstream impulse at symbol 20')
    parser.add_argument('--up-mv', type=float, default=0, help='upstream impulses at 32 and 33')
    parser.add_argument('--up-offset', type=int, default=200)
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--check-history', action='store_true')
    parser.add_argument('--hold-rate', action='store_true', help='target 272 coded upload bits per frame')
    args = parser.parse_args()
    try:
        down = lab.Waveform(peak_mv=args.mv, seed=args.seed)
        print('RRC map   coded kb/s  ATM kb/s  up errors  RS bad  up pkts  RRC errors  retries  down pkts')
        for bits in ((0, 12, 8, 6, 4) if args.hold_rate else (0, 12, 8, 6, 4, 2)):
            for high in ((False, True) if bits else (False,)):
                up, r = run(down, bits, high, args.up_mv, args.up_offset, args.seed,
                            args.check_history, args.hold_rate)
                name = ('high' if high else 'low') + str(bits) if bits else 'none'
                tail = (f'{r.feedback_errors:12} {r.repeats:8} {r.delivered:7}/{lab.PACKETS}'
                        if r else '           -        -          -')
                print(f'{name:8} {up.kbps:11} {up.atm_kbps:9} {up.errors:10} {up.failed:7}'
                      f' {up.delivered:5}/{up.packets} {tail}')
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
