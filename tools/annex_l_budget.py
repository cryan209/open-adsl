"""Illustrative ADSL2 Annex L tone budgets, not an initialization or PSD conformance test.

Run `python3 -m tools.annex_l_budget` from the repository root. See
docs/xdsl/reach-extended.md for the assumptions and G.992.3 references.
"""
import argparse
import math

import bitloading
import g9961

SPACING = 4312.5
# Table L.11: (overlapped downstream, narrow upstream).
MODES = {1: (False, False), 2: (False, True), 3: (True, False), 4: (True, True)}


def templates(mode, k):
    """Passband samples of Tables L.2/L.4/L.7/L.9 in dBm/Hz; no skirts."""
    overlap, narrow = MODES[mode]
    f = k * SPACING / 1000  # kHz; sample each interval at (low, high].
    down = up = -math.inf
    if 138 < f <= 552:
        if overlap:
            down = -40.2 + 0.0148 * (f - 138) if f <= 353.625 else -37
        else:
            down = -40 + 0.0214 * (f - 138) if f <= 276 else -37
    elif overlap and 25.875 < f <= 138:
        down = -40 if f <= 91 else -44 if f <= 99.2 else -52
    if 25.875 < f <= (60.375 if narrow else 103.5):
        up = -32.9 if narrow else -36.4
    return down, up


def budget(loop, mode, isolation_db, noise_dbm=-140, neighbours=0):
    """Gross kbit/s, assuming the same total local echo rejection at both ends.

    Neighbours are collocated downstream transmitters with the same template;
    only their NEXT into the network-end upstream receiver is modelled.
    """
    floor = g9961.dbm_to_w(noise_dbm)
    leakage = 10 ** (-isolation_db / 10)
    down = up = 0
    for k in range(7, 129):
        f = k * SPACING
        gain = abs(loop.gain(f)) ** 2
        d, u = (g9961.dbm_to_w(x) for x in templates(mode, k))
        next_w = d * g9961.next_coupling(neighbours, f)
        if d and k != 64:  # Reserve a pilot, even though ADSL2 can load it.
            snr = 10 * math.log10(d * gain / (floor + u * leakage))
            down += bitloading.tone_bits(snr, min_bits=1)
        if u:
            snr = 10 * math.log10(u * gain / (floor + d * leakage + next_w))
            up += bitloading.tone_bits(snr, min_bits=1)
    return 4 * down, 4 * up  # 4,000 data symbols/s.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metres', type=int, default=6000)
    parser.add_argument('--gauge', type=int, choices=g9961.PIC, default=26)
    parser.add_argument('--noise', type=float, default=-140, help='white noise in dBm/Hz')
    parser.add_argument('--neighbours', type=int, choices=range(50), metavar='0..49', default=0)
    args = parser.parse_args()
    if not 1 <= args.metres <= 20000 or not -250 <= args.noise <= 0:
        parser.error('experiment range: 1..20000 metres and -250..0 dBm/Hz')
    loop = g9961.Loop('straight PIC', [('section', args.gauge, args.metres)])
    print(f'{args.metres} m, {args.gauge} AWG, {args.noise:g} dBm/Hz, {args.neighbours} NEXT sources')
    print('Gross down/up kbit/s; ideal removes only local echo')
    print('Isolation', *(f'Mode {m:1d}'.rjust(12) for m in MODES))
    for db in (60, 70, 80, 90, 100, math.inf):
        row = []
        for m in MODES:
            d, u = budget(loop, m, db, args.noise, args.neighbours)
            row.append(f'{d}/{u}'.rjust(12))
        print(('ideal' if math.isinf(db) else f'{db} dB').rjust(9), *row)


if __name__ == '__main__':
    main()
