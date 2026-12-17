"""Compare G.dmt, ADSL2+ and NZ-era 8b/17a configurations on one copper model.

python3 -m tools.nz_dslam --help. A controlled budget, not Chorus firmware or
an inference of its DLM thresholds. Rates before/after PMS-TC aren't IP rates.
"""
import argparse
from dataclasses import dataclass
import math

import adsl2plus_link as adsl
import bitloading
import g9961
import gdmt_init
import phy
import pmstc
import vdsl2_link as vdsl
import vdsl2_pmstc


MODES = {
    'gdmt': phy.G992_1_A,
    'adsl2+': phy.G992_5_A,
    '8b-997': phy.g993_2('8b', '997'),
    '8b-998': phy.g993_2('8b', '998ADE17'),
    '17a-997': phy.g993_2('17a', '997E17'),
    '17a-998': phy.g993_2('17a', '998ADE17'),
}
# The widest direction uses 2916 x 4312.5 Hz. -57 dBm/Hz keeps even this
# allocation under 14.5 dBm; this is NOT a regional PSD mask.
COMMON_PSD = -57.0


@dataclass
class Budget:
    psd: float
    bits: dict
    gross: float                 # bit/s after sync positions, before framing
    net: float = None            # selected single-bearer PMS-TC rate, if requested

    @property
    def loaded(self):
        return sum(b > 0 for b in self.bits.values())


def budget(loop, mode, direction, *, margin=6, noise=-140, neighbours=0, aggregate=False):
    """Uncoded per-tone budget. All FEXT disturbers use the same spectrum."""
    if direction not in ('up', 'down') or not 0 <= neighbours <= 49:
        raise ValueError('expected up/down and 0..49 neighbours')
    if not 0 <= margin <= 31 or not math.isfinite(noise):
        raise ValueError('expected 0..31 dB margin and finite noise PSD')
    profile = MODES[mode]
    is_adsl = mode in ('gdmt', 'adsl2+')
    if is_adsl:
        psd = adsl.transmit_psd(direction, profile)
        rate = 4000
    else:
        psd = vdsl.transmit_psd(direction, profile) if aggregate else COMMON_PSD
        rate = vdsl.data_symbol_rate(profile)
    bits = {}
    for k in adsl.tones_of(direction, profile):
        if is_adsl and direction == 'down' and k == profile.pilot:
            continue
        f = k * profile.spacing
        floor = noise
        if neighbours:
            # Add independent noise powers, not dB levels. Coupling includes
            # the insertion loss and the statistical multi-disturber factor.
            coupling = g9961.fext_coupling(neighbours, loop, f)
            floor = g9961.w_to_dbm(g9961.dbm_to_w(noise) + coupling * g9961.dbm_to_w(psd))
        bits[k] = bitloading.tone_bits(psd - loop.loss_db(f) - floor, margin_db=margin)
    return Budget(psd, bits, sum(bits.values()) * rate)


def line(loop, mode, *, framed=False, **settings):
    """Return downstream/upstream budgets. Require both paths for a bearer."""
    profile = MODES[mode]
    pair = {d: budget(loop, mode, d, **settings) for d in ('down', 'up')}
    limits = {d: sum(r.bits.values()) for d, r in pair.items()}
    if framed and all(limits.values()):
        if mode == 'gdmt':
            # Single AS0/LS0, framing mode 3, no half-S.
            option = gdmt_init.scaled(gdmt_init.option(192, 24), limits, 3)
            if option is not None:
                for d in pair:
                    pair[d].net = 1000 * option.kbps(d)
        else:
            for d, capacity in limits.items():
                try:
                    if mode == 'adsl2+':
                        nsc = profile.tones if d == 'down' else profile.upstream[-1] + 1
                        path = pmstc.choose(capacity, d, nsc, d=adsl.DEPTH[d]).paths[0]
                        pair[d].net = float(path.net_rate())
                    else:
                        path = vdsl2_pmstc.choose(capacity, profile, direction=d)
                        pair[d].net = float(path.net_rate(vdsl2_pmstc.data_symbol_rate(profile)))
                except ValueError as exc:
                    if not str(exc).startswith('no valid '):
                        raise
                    pair['down'].net = pair['up'].net = None
                    break
    return pair['down'], pair['up']


def split_delta(old, new):
    """Bits/symbol gained on new tones, lost on removed tones, and common-tone change."""
    a, b = old.bits, new.bits
    return (sum(b[k] for k in b.keys() - a.keys()),
            -sum(a[k] for k in a.keys() - b.keys()),
            sum(b[k] - a[k] for k in a.keys() & b.keys()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int, nargs='*', default=[300, 800, 1500])
    parser.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    parser.add_argument('--margin', type=float, nargs='+', default=[6], help='target margins in dB')
    parser.add_argument('--noise', type=float, default=-140, help='background dBm/Hz')
    parser.add_argument('--neighbours', type=int, default=0, help='0..49 equal-loop FEXT disturbers')
    parser.add_argument('--aggregate', action='store_true', help='use VDSL2 aggregate power ceilings instead of equal PSD')
    parser.add_argument('--framed', action='store_true', help='also select PMS-TC framing (slower)')
    parser.add_argument('--explain', action='store_true', help='split 997 to 998 change by tone ownership')
    args = parser.parse_args()
    print('Down/up; VDSL2: ' + ('flat aggregate ceiling' if args.aggregate else 'fixed -57 dBm/Hz') +
          f'; {args.gauge} AWG, {args.noise:g} dBm/Hz, {args.neighbours} FEXT neighbours')
    print('metres margin mode      loaded tones    gross Mbit/s' + ('      net Mbit/s' if args.framed else ''))
    for metres in args.metres:
        if metres <= 0:
            parser.error('expected positive loop length')
        loop = g9961.Loop('PIC', [('section', args.gauge, metres)])
        for margin in args.margin:
            rows = {}
            for mode in MODES:
                try:
                    down, up = rows[mode] = line(
                        loop, mode, margin=margin, noise=args.noise, neighbours=args.neighbours,
                        aggregate=args.aggregate, framed=args.framed)
                except ValueError as exc:
                    parser.error(f'{metres} m {mode}: {exc}')
                text = (f'{metres:6} {margin:6g} {mode:9} {down.loaded:4}/{up.loaded:<4}'
                        f'    {down.gross/1e6:6.2f}/{up.gross/1e6:5.2f}')
                if args.framed:
                    text += '    ' + '/'.join(f'{r.net/1e6:6.2f}' if r.net is not None else '    --'
                                              for r in (down, up))
                print(text)
            if args.explain:
                for profile in ('8b', '17a'):
                    for d, old, new in zip(('down', 'up'), rows[profile+'-997'], rows[profile+'-998']):
                        gained, lost, shared = split_delta(old, new)
                        print(f'  {profile:3} {d:4} new {gained:+6} removed {lost:+6} common {shared:+6}'
                              f' bits/symbol = {(new.gross-old.gross)/1e6:+.2f} Mbit/s')


if __name__ == '__main__':
    main()
