"""T1.TR.59 variable-clock packet search at exactly 85 kbaud upstream.

Each trial includes sampled polls, S5 training, two coefficient transfers and
independent upstream/downstream ATM bursts. Directions are not simultaneous.
"""
import argparse
from dataclasses import dataclass
import random

from tools import early_qam, radsl_alert, radsl_packets

UP = 85000
FIXED = (680000, 340000)


def clocks():
    """One exact literal divider tuple per distinct downstream frequency.

    With Ru fixed, Rd=Ru*D2/2. Therefore N0=Ru*D2*D0*D1/69120000;
    reject a nonzero remainder rather than rounding an oscillator setting.
    """
    for d2 in range(31, 1, -1):
        rate = UP*d2//2
        if rate > 1088000:
            continue
        for d0 in range(1, 49):
            for d1 in range(1, 256):
                n0, remainder = divmod(rate*d0*d1, 34560000)
                if remainder or not 1 <= n0 <= 255 or not 10*d0 < 23*n0 or not 5*n0 < 16*d0:
                    continue
                yield radsl_alert.Dividers(n0, d0, d1, d2)
                break
            else:
                continue
            break


def centre(rate):
    # Table 2 overrides. The other placements extend the slope through
    # 340/680/952 kbaud, not a rule stated in the report.
    if rate != UP and rate in early_qam.TR59:
        return early_qam.TR59[rate]
    return 240000+rate*23/40


def candidates():
    """Bench FDM envelope for the full 10%-rolloff pulse, not a PSD test."""
    for div in clocks():
        rate = int(div.down)
        half = 11*rate//20
        if 138000 <= centre(rate)-half and centre(rate)+half <= 1104000:
            yield div


@dataclass
class Link:
    down: radsl_packets.Path
    up: radsl_packets.Path
    down_taps: tuple
    up_taps: tuple

    def packets(self, seed):
        rng = random.Random(seed)
        def send(path, taps):
            packet = bytes(rng.randrange(256) for _ in range(1500))
            return radsl_packets.cap(path, taps, radsl_packets.cells(packet), packet)
        return send(self.down, self.down_taps), send(self.up, self.up_taps)


def train(loop, div, *, seed=1, noise=-140):
    if div.up != UP or div.down.denominator != 1:
        raise ValueError('this bench requires 85 kbaud upstream and integral downstream Hz')
    # Keep a real Table 14 fallback. Negotiate it directly for a baseline
    # rate; for any other clock, both parties must confirm the dividers.
    rate = int(div.down)
    variable = rate not in FIXED
    poll = radsl_alert.Trailer(5 if rate == 340000 else 6, 0x60,
                              dividers=div if variable else None)
    _, _, _, reply = radsl_alert.exchange(loop, poll, 0x60, seed=seed, noise=noise, variable=True)
    if reply.dividers != poll.dividers or reply.clock != poll.clock:
        raise radsl_alert.AlertError('clock not confirmed')
    if reply.dividers:
        ds, us = int(reply.dividers.down), int(reply.dividers.up)
    else:
        ds, us = (k*1000 for k in radsl_alert.CLOCKS[reply.clock])
    down = radsl_packets.Path(loop, ds, noise, seed+2, centre=centre(ds))
    up = radsl_packets.Path(loop, us, noise, seed+3)
    down.train()
    up.train()
    return Link(down, up, up.feedback(down.post), down.feedback(up.post))


def passes(pair):
    return all(p.intact and not p.failed for p in pair)


@dataclass(frozen=True)
class Trial:
    rate: int
    bursts: tuple
    failure: str = ''

    @property
    def accepted(self):
        return bool(self.bursts) and all(passes(pair) for pair in self.bursts)


def sweep(loop, *, seed=1, noise=-140, verify=1, exhaustive=False):
    """Descending search; stop only after both variable and fixed winners are known."""
    if verify < 1:
        raise ValueError('at least one fresh verification burst required')
    for div in candidates():
        rate = int(div.down)
        try:
            link = train(loop, div, seed=seed, noise=noise)
        except ValueError as exc:
            yield Trial(rate, (), str(exc))
            continue
        bursts = []
        for i in range(verify+1):
            pair = link.packets(seed+4+i)
            bursts.append(pair)
            if not passes(pair):
                break
        result = Trial(rate, tuple(bursts))
        yield result
        if not exhaustive and result.accepted and rate in FIXED:
            break


def winners(rows):
    rates = [row.rate for row in rows if row.accepted]
    return max((r for r in rates if r in FIXED), default=0), max(rates, default=0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', nargs='*', type=int)
    parser.add_argument('--tap', default=0, type=int)
    parser.add_argument('--seed', default=1, type=int)
    parser.add_argument('--noise', default=-140, type=float)
    parser.add_argument('--verify', default=1, type=int)
    parser.add_argument('--all', action='store_true', help='also test slower settings after fixed success')
    args = parser.parse_args()
    if args.verify < 1:
        parser.error('verify must be positive')
    if not args.metres:
        for div in candidates():
            print(f'{float(div.down)/1000:6g} kbaud, {centre(int(div.down))/1000:g} kHz, '
                  f'{div.n0}/{div.d0}/{div.d1}/{div.d2}, fields {bytes(div.fields()).hex(" ")}')
    for m in args.metres:
        print(f'{m} m, {args.tap} m tap, DS/US raw bit errors per packet:')
        rows = list(sweep(early_qam.copper(m, args.tap), seed=args.seed, noise=args.noise,
                          verify=args.verify, exhaustive=args.all))
        for row in rows:
            text = row.failure or ' '.join(f'{d.errors}/{u.errors}' for d, u in row.bursts)
            print(f'  {row.rate/1000:6g} kbaud: {text}  {"pass" if row.accepted else "fail"}')
        fixed, best = winners(rows)
        print(f'  fixed {fixed/1000:g}, best {best/1000:g} kbaud, '
              f'RS input {fixed*8*64/68000:g} -> {best*8*64/68000:g} kbit/s')
