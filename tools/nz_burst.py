"""Check two fully inverted DMT data symbols at every interleaver alignment.

Reuses the 31-bit downstream budget observed in the NZ 5.5 km sampled trial.
The injections here are digital, after demapping, not an analogue waveform.
"""
from collections import Counter
import math
import random

import pmstc
from tools import nz_adsl as nz


def period(path):
    """Whole symbols until the start bit repeats modulo the transmitted word."""
    return 8*path.nfec // math.gcd(8*path.nfec, path.l)


def words(path, start):
    """Label every affected wire octet by its original RS word, independently of RX."""
    n, d = path.nfec, path.d
    pad = int(n % 2 == 0 and d & (d-1) == 0)
    width = n + pad
    inv = pow(d, -1, width)
    for byte in range(start*path.l//8, ((start+2)*path.l+7)//8):
        block, pos = divmod(byte, n)
        slot = block*width + pos + pad
        # Wire slot = word * width + original byte index * depth.
        index = slot*inv % width
        yield (slot - index*d)//width


def sweep(guard):
    """One trial per alignment, with the same clean transmitted prefix each time."""
    config = nz.framing(31, 'down', 512, parity=2, guard=guard)
    path = config.paths[0]
    rng = random.Random(3)
    sent = bytearray()

    def source(n):
        data = bytes(rng.getrandbits(8) for _ in range(n))
        sent.extend(data)
        return data

    tx = pmstc.Transmitter(config, {0: source})
    starts = range(40, 40+period(path))
    clean = [tx.symbol() for _ in range(starts.stop+100)]
    mask = (1 << path.l)-1
    outcomes = Counter()
    for start in starts:
        damaged = Counter(words(path, start))
        overloaded = sum(v > path.r//2 for v in damaged.values())
        got = bytearray()
        rx = pmstc.Receiver(config, {0: got.extend})
        for i in range(start+100):
            rx.symbol(clean[i] ^ (mask if start <= i < start+2 else 0))
        if not got:
            raise RuntimeError('no bearer data')
        report = rx.reports[0]
        outcomes[overloaded, report.uncorrectable, got == sent[:len(got)]] += 1
    return path, outcomes


def main():
    for guard in (False, True):
        path, results = sweep(guard)
        print(f'guard={guard}, L={path.l}, N={path.nfec}, R={path.r}, D={path.d}, '
              f'INP={float(nz.inp(path)):.2f}, {float(path.net_rate()/1000):.2f} kbit/s')
        print('words beyond radius / RS failures / bearer intact / alignments')
        for (over, failures, intact), count in sorted(results.items()):
            print(f'{over:19} {failures:13} {str(intact):>15} {count:12}')


if __name__ == '__main__':
    main()
