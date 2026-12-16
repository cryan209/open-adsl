"""Symbol-spaced SHDSL lab, G.991.2 (12/2003) §§6–7 and Annex F.

One aligned activation frame programs the opposite data transmitter. The
channel has a unit main cursor, known postcursors and Gaussian noise, not
physical copper. No pulse shaping, clock recovery or duplex separation.
"""
import argparse
from dataclasses import dataclass
import math
import random

from gdmt_messages import bits_of, value_of
from shdsl_framing import Activation, Synchronous


def width(levels):
    if levels not in (16, 32):
        raise ValueError('expected 16 or 32 TC-PAM levels')
    return 3 if levels == 16 else 4


def symbol_rate(kbps, levels):
    """Symbols per second including synchronous overhead (Tables A.9/F.1)."""
    k = width(levels)
    low, high = (192, 3840) if levels == 16 else (768, 5696)
    if not isinstance(kbps, int) or kbps % 8 or not low <= kbps <= high:
        raise ValueError(f'{levels}-TCPAM needs {low}..{high} kbit/s in steps of 8')
    return (kbps + 8) * 1000 / k


def constellation(levels):
    """Tables 6-1/F.2: Gray order on groups of four, binary inside a group."""
    width(levels)
    points = [0.] * levels
    for i in range(levels):
        group, low = divmod(i, 4)
        label = ((group ^ (group >> 1)) << 2) | low
        points[label] = (2 * i + 1 - levels) / levels
    return points


def wrap(x):
    """Modulo 2 in the half-open interval [-1, 1)."""
    return (x + 1) % 2 - 1


def _branch(word, a, b):
    # X1 is bit zero. a0..a20 produce Y0, b0..b20 produce Y1 (Fig. 6-3).
    return (bin(word & a).count('1') % 2) | ((bin(word & b).count('1') % 2) << 1)


def encode(bits, levels, a, b):
    """Encode one burst, initially zero history. X2..XK bypass the encoder."""
    k = width(levels)
    if not 0 <= a < 1 << 21 or not 0 <= b < 1 << 21:
        raise ValueError('expected two unsigned 21-bit polynomials')
    if len(bits) % k or any(x not in (0, 1) for x in bits):
        raise ValueError('expected whole groups of binary input bits')
    points = constellation(levels)
    state = 0
    out = []
    for i in range(0, len(bits), k):
        state = ((state << 1) | bits[i]) & 0x1fffff
        high = value_of(bits[i+1:i+k])
        out.append(points[(high << 2) | _branch(state, a, b)])
    return out


def decode(samples, levels, a, b):
    """Soft Viterbi over X1, zero initial state and unconstrained final state.

    Parallel branches differ only in bypass bits, so slice each of the four
    cosets once per sample. Use distance modulo 2 for precoded transmission.
    Bound the lab's full-burst traceback to at most 256 states.
    """
    k = width(levels)
    memory = (a | b).bit_length() - 1
    if min(a, b) < 0 or not 0 <= memory <= 8 or (a | b) & 1 == 0:
        raise ValueError('lab decoder requires a current-bit tap and at most eight delays')
    count = 1 << memory
    branches = [_branch(word, a, b) for word in range(2 * count)]
    points = constellation(levels)
    metrics = [0.] + [math.inf] * (count - 1)
    history = []
    for sample in samples:
        if not math.isfinite(sample):
            raise ValueError('non-finite received symbol')
        choices = [min((wrap(sample - points[label]) ** 2, label >> 2)
                       for label in range(low, levels, 4)) for low in range(4)]
        costs = [math.inf] * count
        # Only the oldest history bit is lost on each transition. Save it
        # alongside the information word, in one byte per destination.
        survivors = bytearray(count)
        for word, low in enumerate(branches):
            distance, high = choices[low]
            prev, dest = word >> 1, word & (count - 1)
            cost = metrics[prev] + distance
            if cost < costs[dest]:
                costs[dest] = cost
                survivors[dest] = ((word >> memory) << k) | (high << 1) | (word & 1)
        metrics = costs
        history.append(survivors)
    state = min(range(count), key=metrics.__getitem__)
    words = []
    for survivors in reversed(history):
        survivor = survivors[state]
        words.append(survivor & ((1 << k) - 1))
        state = (((survivor >> k) << memory) | state) >> 1
    return [bit for word in reversed(words) for bit in bits_of(word, k)]


def _postcursors(taps):
    return [(i, v / 131072) for i, v in enumerate(taps, 1) if v]


def precode(points, taps):
    """Figure 6-4: subtract feedback from *transmitted* past symbols, then wrap."""
    coefficients = _postcursors(taps)
    sent = []
    for i, x in enumerate(points):
        feedback = sum(h * sent[i-j] for j, h in coefficients if j <= i)
        sent.append(wrap(x - feedback))
    return sent


def channel(sent, taps):
    """Synthetic symbol-spaced channel; the receiver knows its taps in this lab."""
    coefficients = _postcursors(taps)
    return [y + sum(h * sent[i-j] for j, h in coefficients if j <= i)
            for i, y in enumerate(sent)]


@dataclass(frozen=True)
class Result:
    symbols: int
    hard_errors: int
    decoded_errors: int
    payload_errors: int
    sync_errors: int
    crc_errors: int
    checked: int


def trial(kbps=2048, levels=16, frames=3, noise=.02, seed=1, sender='C', precoding=True):
    """One single-pair data burst with CRC feedback across consecutive frames."""
    symbol_rate(kbps, levels)
    if frames < 1 or noise < 0 or not math.isfinite(noise):
        raise ValueError('expected positive frame count and finite non-negative noise')
    rng = random.Random(seed)
    # Example coefficients, NOT universal SHDSL polynomials or a trained line.
    taps = (65536, -32768, 16384) + (0,) * 125
    request = Activation(taps if precoding else (0,) * 128, 0b111, 0b101)
    receiver = {'C': 'R', 'R': 'C'}[sender]
    settings = Activation.receive(request.symbols(receiver), receiver)
    tx, rx = Synchronous(sender, kbps), Synchronous(sender, kbps)
    payloads = [[rng.getrandbits(1) for _ in range(6 * kbps)] for _ in range(frames)]
    bits = [bit for payload in payloads for bit in tx.send(payload)]
    points = encode(bits, levels, settings.a, settings.b)
    sent = precode(points, settings.taps)
    samples = [x + rng.gauss(0, noise) for x in channel(sent, taps)]
    hard = sum(abs(wrap(x - p)) > 1 / levels for x, p in zip(samples, points))
    recovered = decode(samples, levels, request.a, request.b)
    decoded = sum(x != y for x, y in zip(bits, recovered))
    reports = [rx.receive(recovered[i:i+rx.size]) for i in range(0, len(bits), rx.size)]
    errors = sum(x != y for p, report in zip(payloads, reports) for x, y in zip(p, report.payload))
    return Result(len(points), hard, decoded, errors, sum(not r.sync_ok for r in reports),
                  sum(r.previous_crc_ok is False for r in reports), len(reports) - 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kbps', type=int, default=2048)
    parser.add_argument('--levels', type=int, choices=(16, 32), default=16)
    parser.add_argument('--frames', type=int, default=3)
    parser.add_argument('--noise', type=float, default=.02, help='data symbol noise standard deviation')
    parser.add_argument('--seed', type=int, default=1)
    parser.add_argument('--sender', choices=('C', 'R'), default='C')
    parser.add_argument('--no-precoder', action='store_true')
    args = parser.parse_args()
    try:
        result = trial(args.kbps, args.levels, args.frames, args.noise, args.seed,
                       args.sender, not args.no_precoder)
    except ValueError as exc:
        parser.error(str(exc))
    print(f'STU-{args.sender} {args.levels}-TCPAM, {args.kbps} kbit/s, '
          f'{symbol_rate(args.kbps, args.levels)/1000:.3f} kbaud, {result.symbols} symbols')
    print(f'Wrong nearest levels: {result.hard_errors}; Viterbi bit errors: {result.decoded_errors}; '
          f'payload bit errors: {result.payload_errors}/{6 * args.kbps * args.frames}')
    print(f'Sync errors: {result.sync_errors}; CRC-6 failures: {result.crc_errors}/{result.checked} '
          '(last frame pending)')


if __name__ == '__main__':
    main()
