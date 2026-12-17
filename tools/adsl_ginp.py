"""One burst on a sampled ADSL2+ downstream: RS alone, interleaving or one retry.

Run python3 -m tools.adsl_ginp. Fixed type-1 ATM DTUs per G.998.4 §§7–9,
sampled upstream RRC and a reference retry interval, not a G.INP negotiation.
The interleaved control keeps the DTU layout for comparison only.
"""
import argparse
from collections import deque
from dataclasses import dataclass
import math

import aal5
import adsl2plus_link as link
import atm
import bitloading
import g9961
import gdmt_data as data
import rs
from tools import adsl_rrc as rrc


P = link.PROFILE
H, R, Q = 200, 8, 4                  # RS data, parity, words per DTU
N = H + R
CELLS = 15
SYMBOL_BYTES = Q * N // 2            # two data symbols per slot
QTX = 11                              # reference retry separation, in slots
REPORT_LAG = 6                        # receive a DTU, then 10 symbols processing
SLOTS = 34                            # inject only in the first 68 data symbols
TRACE_SLOTS = SLOTS + 1               # allow one final retry past the sync position
SLOT_MS = 2000 / P.symbol_rate        # two prefixed symbols
PACKETS, SIZE = 10, 1500
IDLE = atm.IDLE_HEADER + bytes([atm.hec(atm.IDLE_HEADER)]) + bytes([atm.IDLE_PAYLOAD])*48
EMPTY = IDLE * CELLS


class CrcFailure(ValueError):
    """Type-2 tail check failed after RS decoding and descrambling."""


def words(sid, stamp, cells, *, crc=False):
    """Type 1 or 2: no ATM payload scrambling, reset the PMS scrambler per DTU."""
    if len(cells) != CELLS * atm.CELL:
        raise ValueError('expected 15 cells')
    plain = bytes([sid, stamp]) + bytes(2 if crc else 3) + cells
    if crc:  # G.998.4 §8.1.2: trade a padding byte for the CRC, same Q and H.
        plain += bytes([data.crc8(plain)])
    scrambled = data.Scrambler()(plain)
    for i in range(0, len(scrambled), H):
        block = scrambled[i:i+H]
        yield block + rs.encode(block, R)


def recover(blocks, *, crc=False):
    if len(blocks) != Q or any(len(block) != N for block in blocks):
        raise ValueError('expected four 208-byte RS words')
    decoded = [rs.decode(block, R) for block in blocks]
    plain = data.Scrambler(descramble=True)(b''.join(b for b, _ in decoded))
    if crc and data.crc8(plain[:-1]) != plain[-1]:
        raise CrcFailure('DTU CRC mismatch')
    return plain[0], plain[4:-1] if crc else plain[5:], sum(n for _, n in decoded)


def acquire(direction, seed):
    loop = g9961.Loop('PIC', [('section', 26, 1500)])
    line = link.Line(direction, loop, 1500, -140, seed)
    reverb = link.reverb_bins(direction)
    for _ in range(link.REVERB):
        line.send(reverb, False)
    for _ in range(link.SEGUE):
        line.send({k: -v for k, v in reverb.items()}, False)
    for i in range(link.MEDLEY):
        line.send(link.medley_bins(direction, i), True)
    rx = link.Receiver(direction, line.received())
    if rx.acquire() + link.MEDLEY * P.symbol != len(line.samples):
        raise RuntimeError('lost data boundary')
    return line, rx, rx.measure_snr()


def train(seed):
    """Reuse link acquisition and MEDLEY; cap loading at seven bits per tone."""
    line, rx, snr = acquire('down', seed)
    bits = {k: bitloading.tone_bits(snr[k], max_bits=7) for k in rx.tones if k != P.pilot}
    surplus = sum(bits.values()) - 8 * SYMBOL_BYTES
    if surplus < 0:
        raise ValueError('not enough capacity for the fixed DTU layout')
    for k in sorted(bits, key=snr.get):
        drop = min(surplus, max(0, bits[k] - 2))
        bits[k] -= drop
        surplus -= drop
    if surplus:
        raise ValueError('could not fit the fixed bit allocation')
    table = tuple(bitloading.Entry(bits[k], bitloading.UNITY) if bits.get(k)
                  else bitloading.Entry() for k in range(1, P.tones))
    tx = data.QamWindowTransmitter(P, table, line.gain, line.scale, fixed={P.pilot: 1+1j})
    demap = data.QamWindowReceiver(P.size, table, rx.inverse)
    return line, tx, demap


class SampledPath:
    def disturbances(self, line, direction, number, peak_mv, events, offset=200):
        if not math.isfinite(peak_mv) or peak_mv < 0:
            raise ValueError('expected a finite nonnegative peak')
        if len(events) > 2:
            raise ValueError('at most two impulses per direction')
        self.noise = [line.rng.gauss(0, line.sigma) for _ in range(2*TRACE_SLOTS*P.symbol)]
        volts = math.sqrt(100 * 1e-3 * 10**(link.transmit_psd(direction)/10) * P.spacing)
        wave = g9961.impulse(number, P.sample_rate, peak_mv)
        if not 0 <= offset <= P.size - len(wave):
            raise ValueError('impulse must fit inside one FFT window')
        for i in events:
            start = i * P.symbol + P.window + offset
            if not 0 <= i < 2*SLOTS:
                raise ValueError('impulse outside the 68-symbol data block')
            for j, v in enumerate(wave):
                self.noise[start+j] += v * 1e-3 * line.scale / volts

    def symbol(self, index, sent):
        x = self.tx(sent)
        start = index * P.symbol
        return self.demap([x[j] + self.noise[start+j] for j in range(P.window, P.window+P.size)])


class ReturnChannel(SampledPath):
    """Fixed bench maps for 24 bits, without upstream user data."""
    def __init__(self, number=2, peak_mv=0, events=(), seed=1, bits=2, offset=200):
        if bits not in (2, 4, 6, 8, 12):
            raise ValueError('choose 2, 4, 6, 8 or 12 bits per upstream tone')
        line, rx, snr = acquire('up', seed + 10000)
        tones = P.upstream[:24 // bits]
        if any(bitloading.tone_bits(snr[k]) < bits for k in tones):
            raise ValueError('insufficient SNR for return map')
        table = tuple(bitloading.Entry(bits, bitloading.UNITY) if k in tones else bitloading.Entry()
                      for k in range(1, P.tones))
        self.tx = data.QamWindowTransmitter(P, table, line.gain, line.scale)
        self.demap = data.QamWindowReceiver(P.size, table, rx.inverse)
        self.disturbances(line, 'up', number, peak_mv, events, offset)


class Waveform(SampledPath):
    """Reuse the same noise, timing and local voltage disturbance across policies."""
    def __init__(self, number=1, peak_mv=50, events=(20,), seed=1):
        line, self.tx, self.demap = train(seed)
        self.disturbances(line, 'down', number, peak_mv, events)

    def transmit(self, slot, wire):
        """QAM map -> real samples -> noise -> receiver FFT -> decisions."""
        output = bytearray()
        errors = 0
        for part in range(2):
            i = part * SYMBOL_BYTES
            sent = int.from_bytes(wire[i:i+SYMBOL_BYTES], 'little')
            got = self.symbol(2*slot + part, sent)
            errors += bin(sent ^ got).count('1')
            output.extend(got.to_bytes(SYMBOL_BYTES, 'little'))
        return output, errors


@dataclass
class Result:
    bit_errors: int = 0
    failed_attempts: int = 0
    repeats: int = 0
    recovered: int = 0
    duplicates: int = 0
    feedback_words: int = 0
    feedback_errors: int = 0
    corrected: int = 0
    erased: int = 0
    wrong: int = 0
    rejected: int = 0
    inconsistent: int = 0
    conflicts: int = 0
    false_acks: int = 0
    lost: int = 0
    delivered: int = 0
    last_slot: int = 0
    max_extra_slots: int = 0

    @property
    def elapsed_ms(self):
        # Sync consumes time but is not a data or feedback position. All
        # undisturbed release times are before it, so it adds to the wait too.
        return (self.last_slot + 1) * SLOT_MS + self.sync_ms

    @property
    def sync_ms(self):
        return SLOT_MS / 2 if self.last_slot >= SLOTS else 0.0

    @property
    def max_extra_ms(self):
        return self.max_extra_slots * SLOT_MS + self.sync_ms

    @property
    def burst_kbps(self):
        return self.delivered * SIZE * 8 / self.elapsed_ms


def report(feedback, history, result, nack_wins=False, previous=None):
    """Two reports fit before the retry decision. Silence triggers a retry.

    With 10 symbols of receiver processing and 8 of transmitter processing,
    a DTU starting at 2*n is reported at 2*n+12 and +13 for retry at +22.
    The known transmitted bits are used only for scoring, never for decoding.
    """
    if feedback is None:
        return history[-1], None
    n = len(history) - 1
    message = rrc.status(history, QTX)
    sent = rrc.encode(message)
    accepted = set()
    first = 2 * (n + REPORT_LAG)
    for index in (first, first + 1):
        got = feedback.symbol(index, sent)
        decoded = rrc.decode(got)
        result.feedback_words += 1
        result.feedback_errors += bin(sent ^ got).count('1')
        if decoded is None:
            result.erased += 1
            continue
        if decoded != message:
            result.wrong += 1
        elif got != sent:
            result.corrected += 1
        if (decoded & 31) != (n & 31):
            result.rejected += 1
        elif not rrc.consistent(previous, decoded):
            result.inconsistent += 1
        else:
            accepted.add(decoded)
    votes = {not (word & 32) for word in accepted}
    if len(votes) == 2:
        result.conflicts += 1
    # After a missing or ambiguous report, restart the history check.
    trusted = next(iter(accepted)) if len(accepted) == 1 else None
    return True in votes and not (nack_wins and False in votes), trusted


def trial(channel, depth=1, retry=False, seed=1, feedback=None, nack_wins=False,
          check_history=False):
    """Send ten queued packets. None selects ideal feedback for comparison.

    A 22-symbol spacing permits only one retry within the example 8 ms budget.
    No sequence wrap in this short trace. Only user-bearing DTUs are retried.
    """
    if depth not in (1, 16, 32) or (retry and depth != 1):
        raise ValueError('use depth 1 for retries or depth 1, 16 or 32 for controls')
    packets = link.bench_packets(PACKETS, size=SIZE, seed=seed)
    cells = [h + b for pkt in packets for h, b in aal5.segment(pkt, link.VCI)]
    count = math.ceil(len(cells) / CELLS)
    cells.extend([IDLE] * (count * CELLS - len(cells)))
    inter = data.Interleaver(N, depth)
    deinter = data.Deinterleaver(N, depth)
    result = Result()
    # Keep every original until its decision, not just those known to be bad.
    due = {}
    reports = {}
    previous = None
    history = []
    attempts = deque()
    pending = []
    ready = {}
    new = release = next_packet = 0
    rx = aal5.Reassembler(link.VCI)
    for slot in range(TRACE_SLOTS):
        if retry and slot >= REPORT_LAG:
            # The next DTU's status is not yet available at this report time.
            n = slot - REPORT_LAG
            reports[n], previous = report(feedback, history[:n+1], result, nack_wins,
                                          previous if check_history else None)
        repeat = False
        duplicate = False
        if slot in due:
            sid, blocks = due.pop(slot)
            original = slot - QTX
            repeat = not reports[original]
            if repeat:
                result.repeats += 1
                duplicate = history[original]
                result.duplicates += int(duplicate)
            elif not history[original]:
                # The receiver's hole expires: no further retry fits the budget.
                result.false_acks += 1
                result.lost += 1
                ready[sid] = EMPTY
        if not repeat:
            sid = new
            new += 1
            payload = b''.join(cells[sid*CELLS:(sid+1)*CELLS]) if sid < count else EMPTY
            blocks = tuple(words(sid, 2*slot, payload))
            if retry and sid < count:
                due[slot + QTX] = (sid, blocks)
        attempts.append((sid, repeat))
        wire = b''.join(inter.push(b) for b in blocks)
        received, errors = channel.transmit(slot, wire)
        result.bit_errors += errors
        pending.extend(deinter.push(received))
        while len(pending) >= Q:
            expected, repeated = attempts.popleft()
            group, pending = pending[:Q], pending[Q:]
            try:
                actual, body, _ = recover(group)
            except rs.DecodeFailure:
                actual = None
            history.append(actual == expected)
            if expected >= count or duplicate:
                continue
            if actual != expected:
                result.failed_attempts += 1
                if retry and not repeated:
                    continue
                result.lost += 1
                body = EMPTY
            elif repeated:
                result.recovered += 1
            ready[expected] = body
        # Release in order. A failed unit supplies idle cells, not a guessed payload.
        while release in ready:
            body = ready.pop(release)
            for j in range(0, len(body), atm.CELL):
                packet = rx.push(body[j:j+atm.CELL])
                if packet is not None:
                    # Skipped packets are possible, duplicated or reordered ones are not.
                    next_packet = packets.index(packet, next_packet) + 1
                    result.delivered += 1
            result.max_extra_slots = max(result.max_extra_slots, slot - release)
            release += 1
        if release == count:
            result.last_slot = slot
            return result
    raise RuntimeError('traffic and retries exceeded the bounded trace')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--impulse', type=int, choices=(1, 2), default=1)
    parser.add_argument('--mv', type=float, default=50, help='source table peak in mV')
    parser.add_argument('--symbols', type=int, nargs='+', default=[20], help='zero-based data symbols')
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--ideal', action='store_true', help='bypass the sampled return path')
    parser.add_argument('--up-mv', type=float, default=0, help='upstream impulse peak in mV')
    parser.add_argument('--up-bits', type=int, choices=(2, 4, 6, 8, 12), default=2,
                        help='bits per tone for the 24-bit RRC word')
    parser.add_argument('--up-impulse', type=int, choices=(1, 2), default=2)
    parser.add_argument('--up-symbols', type=int, nargs='+', default=[32, 33])
    parser.add_argument('--up-offset', type=int, default=200, help='sample offset inside upstream FFT window')
    parser.add_argument('--nack-wins', action='store_true', help='retry if the two reports disagree')
    parser.add_argument('--check-history', action='store_true', help='check consecutive RRC fields')
    args = parser.parse_args()
    try:
        if args.ideal and (args.up_mv or args.nack_wins or args.check_history):
            parser.error('--ideal cannot use upstream noise or RRC decoding policies')
        channel = Waveform(args.impulse, args.mv, args.symbols, args.seed)
        feedback = None if args.ideal else ReturnChannel(
            args.up_impulse, args.up_mv, args.up_symbols, args.seed, args.up_bits, args.up_offset)
    except ValueError as exc:
        parser.error(str(exc))
    print('policy      bit errors  failed  retried  saved  lost  packets  finish ms  max extra ms  burst kb/s')
    for name, depth, retry in [('RS', 1, False), ('D16', 16, False), ('D32', 32, False),
                               ('RTX', 1, True)]:
        r = trial(channel, depth, retry, args.seed, feedback=feedback if retry else None,
                  nack_wins=args.nack_wins, check_history=args.check_history)
        print(f'{name:7} {r.bit_errors:14} {r.failed_attempts:7} {r.repeats:8} {r.recovered:6}'
              f' {r.lost:5} {r.delivered:5}/{PACKETS} {r.elapsed_ms:10.2f}'
              f' {r.max_extra_ms:13.2f} {r.burst_kbps:11.0f}')
    if feedback is not None:
        print(f'RRC: {r.feedback_words} words, {r.feedback_errors} bit errors, '
              f'{r.corrected} corrected words, {r.erased} erased, {r.wrong} wrong, '
              f'{r.rejected} count mismatches, {r.inconsistent} history mismatches, '
              f'{r.conflicts} conflicts; '
              f'{r.duplicates} duplicate retries, {r.false_acks} false ACKs')


if __name__ == '__main__':
    main()
