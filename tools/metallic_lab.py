"""Compare disconnected metallic tests with sampled G.dmt on the same wiring."""
import argparse
import math
from dataclasses import dataclass
from typing import Optional

import copper
import metallic
from tools import radsl_packets


CASES = ('plain', 'tap', 'joint', 'bridge', 'tip', 'ring', 'dc', 'ac')


def fixture(kind, metres=3500, gauge=26, at=None, value=None, mains=50):
    if at is None:
        at = metres/2
    if not 0 <= at <= metres or (value is not None and (value <= 0 or not math.isfinite(value))):
        raise ValueError('choose a position on the trunk and a positive finite component value')
    parts = [copper.Cable(at, gauge)]
    if kind == 'tap':
        stub = copper.Network([copper.Cable(value or 75, gauge)])
        parts.append(copper.Branch(stub))
    elif kind == 'joint':
        parts.append(metallic.Joint(tip=value or 40))
    elif kind == 'bridge':
        parts.append(copper.Load(value or 100000))
    elif kind in ('tip', 'ring'):
        parts.append(metallic.Contact(kind, value or 10000))
    elif kind == 'dc':
        parts.append(metallic.Contact('ring', value or 20000, dc=-48))
    elif kind == 'ac':
        parts.append(metallic.Contact('tip', value or 5000, ac=12, hz=mains))
    elif kind != 'plain':
        raise ValueError('unknown fixture')
    parts.append(copper.Cable(metres-at, gauge))
    return metallic.Pair(parts)


@dataclass(frozen=True)
class Snapshot:
    changed: bool
    report: metallic.Report
    delivery: radsl_packets.Delivery
    updated: Optional[radsl_packets.Delivery]


def replay(healthy, changed, states=(False, True, True, False, True, False), *, seed=1, noise=-140):
    """Parallel experiments, not a physical resistance test during showtime.

    Apply the same sequence of snapshots to a disconnected test copy and to a
    persistent PCM line. The G.dmt receiver retains its healthy channel profile.
    """
    normal, faulty = healthy.differential(), changed.differential()
    fs = 2208000
    line = copper.Line(normal, fs, noise=noise, seed=seed)
    control = copper.Line(normal, fs, noise=noise, seed=seed)
    previous = False
    results = []
    for i, state in enumerate(states):
        pair = changed if state else healthy
        report = metallic.test_pair(pair.read)
        if state != previous:
            for wire in (line, control):
                wire.switch(wire.at, faulty if state else normal, fade=round(.0001*fs))
        previous = state
        packet = bytes((i+j) % 251 for j in range(1500))
        result = radsl_packets.gdmt(normal, radsl_packets.cells(packet), packet, noise, seed, line=line)
        if result is None:
            raise ValueError('healthy line cannot carry the fixed G.dmt bearer')
        # Optimistic control: current FEQ, allocation and window supplied by
        # the simulator. Same payload, noise and elapsed samples, no training.
        updated = radsl_packets.gdmt(faulty if state else normal, radsl_packets.cells(packet),
                                     packet, noise, seed, line=control)
        if updated is None:
            # No feasible allocation. Advance the control's noise and topology
            # through the same interval so later snapshots still line up.
            quiet = [0.]*(line.at-control.at)
            control.push(quiet, quiet)
        results.append(Snapshot(state, report, result, updated))
    return results


def _ohms(value):
    return '>10G' if math.isinf(value) else f'{value:.1f}'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('metres', type=float, nargs='?', default=3500)
    p.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    p.add_argument('--at', type=float, help='distance from exchange in metres')
    p.add_argument('--case', choices=CASES, help='default: compare all')
    p.add_argument('--value', type=float, help='tap length in m, otherwise fault resistance in ohms')
    p.add_argument('--mains', type=int, default=50, choices=(50, 60))
    p.add_argument('--packets', action='store_true', help='also replay intermittent differential faults')
    args = p.parse_args()
    if args.value is not None and args.case in (None, 'plain'):
        p.error('--value requires a particular fault case')
    if not 0 < args.metres <= 10000:
        p.error('expected a trunk length in (0, 10000] m')
    print('case    loop Ω    T-R Ω    T-E Ω    R-E Ω     C nF    Lbal dB    R/C lengths m')
    healthy = fixture('plain', args.metres, args.gauge)
    for case in ((args.case,) if args.case else CASES):
        try:
            pair = fixture(case, args.metres, args.gauge, args.at, args.value, args.mains)
            report = metallic.test_pair(pair.read, mains=args.mains)
            if report.foreign:
                dc = '/'.join(f'{v:.2f}' for v in report.dc)
                ac = '/'.join(f'{abs(v):.2f}' for v in report.ac)
                print(f'{case:6}  foreign T/R: {dc} V DC, {ac} V RMS at {args.mains} Hz; active tests inhibited')
                continue
            r, c = report.distances(args.gauge)
            print(f'{case:6} {report.loop:7.2f} {_ohms(report.insulation):>8} {_ohms(report.tip):>8} '
                  f'{_ohms(report.ring):>8} {report.farads*1e9:8.2f} {report.balance:10.2f}   {r:6.0f}/{c:.0f}')
            if args.packets and case in ('joint', 'bridge', 'tap'):
                rows = replay(healthy, pair)
                print('        state:     '+ ' '.join(f'{"fault" if s.changed else "clean":>7}' for s in rows))
                print('        loop Ω:    '+ ' '.join(f'{s.report.loop:7.2f}' for s in rows))
                print('        raw errors:'+ ' '.join(f'{s.delivery.errors:7}' for s in rows))
                print('        original:  '+ ' '.join(f'{"OK" if s.delivery.intact else "lost":>7}' for s in rows))
                status = ['no rate' if s.updated is None else 'OK' if s.updated.intact else 'lost' for s in rows]
                print('        updated:   '+ ' '.join(f'{label:>7}' for label in status))
        except ValueError as exc:
            p.error(str(exc))


if __name__ == '__main__':
    main()
