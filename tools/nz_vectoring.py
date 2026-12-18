"""NZ 998ADE17: separate cancellation of FEXT from 120/30 rate limits.

A sensitivity study on a vector-capable victim, not a G.993.5 implementation.
Hold the total binder population constant and vary who can be cancelled.
"""
import argparse
import math

import g9961
from tools import nz_dslam


def residuals(neighbours, outside, suppression):
    """Surviving down/up fractions of the original aggregate FEXT power.

    Split one G.996.1 aggregate equally, not two independently scaled groups.
    'outside' lines are either uncoordinated or helped downstream only.
    """
    if not 0 <= outside <= neighbours <= 49:
        raise ValueError('expected 0 <= outside <= neighbours <= 49')
    if not math.isfinite(suppression) or suppression < 0:
        raise ValueError('expected finite non-negative suppression in dB')
    r = 10 ** (-suppression / 10) if neighbours else 1.0
    mixed = r + (1 - r) * outside / neighbours if neighbours else 1.0
    return {'off': (1.0, 1.0), 'foreign': (mixed, mixed),
            'down-help': (r, mixed), 'full': (r, r)}


def capped(pair):
    """Illustrative post-framing comparison; no renegotiation or bit redistribution."""
    return tuple(None if path.net is None else min(path.net, limit)
                 for path, limit in zip(pair, (120_000_000, 30_000_000)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', nargs='*', type=int, default=[100, 300, 800])
    parser.add_argument('--profile', choices=('8b', '17a'), default='17a')
    parser.add_argument('--neighbours', type=int, default=10, help='total other pairs')
    parser.add_argument('--outside', type=int, default=1, help='subset outside full coordination')
    parser.add_argument('--suppression', type=float, default=20, help='coordinated FEXT reduction, dB')
    args = parser.parse_args()
    try:
        cases = residuals(args.neighbours, args.outside, args.suppression)
    except ValueError as exc:
        parser.error(str(exc))
    if min(args.metres) <= 0:
        parser.error('expected positive loop lengths')
    print(f'{args.profile}/998, 26 AWG; {args.outside} of {args.neighbours} outside in mixed cases; '
          f'{args.suppression:g} dB suppression on coordinated paths')
    print('metres case       FEXT left (%)     bearer Mbit/s     if 120/30')
    for metres in args.metres:
        loop = g9961.Loop('PIC', [('section', 26, metres)])
        for name, fractions in cases.items():
            pair = nz_dslam.line(loop, args.profile + '-998', framed=True, nz=True,
                                 neighbours=args.neighbours, residual=fractions)
            text = f'{metres:6} {name:9} {100*fractions[0]:5.3g}/{100*fractions[1]:5.3g}'
            for rates in (tuple(path.net for path in pair), capped(pair)):
                text += '    ' + '/'.join('    --' if x is None else f'{x/1e6:6.2f}' for x in rates)
            print(text)


if __name__ == '__main__':
    main()
