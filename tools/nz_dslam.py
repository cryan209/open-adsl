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


# In-band breakpoints only (kHz, dBm/Hz). G.993.2 (02/2019) Tables
# B.4/B.5 (B7-9) and B.6A/B.7A (B8-11). No interpolation across gaps.
US0 = ((25.875, -34.5), (138, -34.5))
DS1 = ((138, -36.5), (1104, -36.5), (1622, -46.5))
MASKS = {
    ('997', 'down'): (DS1 + ((3000, -49.6),),
                      ((5100, -52.6), (7050, -54)), ((12000, -56.5), (14000, -56.5))),
    ('997', 'up'): (US0, ((3000, -50.3), (5100, -52.6)),
                    ((7050, -54), (10125, -55.5), (12000, -55.5)),
                    ((14000, -56.5), (17664, -56.5))),
    ('998', 'down'): (DS1 + ((2208, -48), (3750, -51.2)),
                      ((5200, -52.7), (8500, -54.8)), ((12000, -56.5), (17664, -56.5))),
    ('998', 'up'): (US0, ((3750, -51.2), (5200, -52.7)),
                    ((8500, -54.8), (10000, -55.5), (12000, -55.5))),
}


def mask(plan, direction, khz):
    for band in MASKS[plan, direction]:
        for (lo, a), (hi, b) in zip(band, band[1:]):
            if lo <= khz <= hi:
                return a + (b-a) * (khz-lo) / (hi-lo)
    raise ValueError(f'{khz} kHz outside {plan} {direction} bands')


def template(mode, direction):
    """Annex B.4.1 in-band template; back off uniformly for aggregate power."""
    profile = MODES[mode]
    plan = mode.split('-')[1]
    levels = {k: mask(plan, direction, k * profile.spacing / 1000) - 3.5
              for k in adsl.tones_of(direction, profile)}
    watts = sum(g9961.dbm_to_w(level) for level in levels.values()) * profile.spacing
    limits = vdsl.vdsl2_profile(profile)
    ceiling = limits.max_down if direction == 'down' else limits.max_up
    excess = max(0, g9961.w_to_dbm(watts) - ceiling)
    return {k: level - excess for k, level in levels.items()}


def prequal(loop):
    """Compare modelled insertion loss with the two historical screens only."""
    loss = loop.loss_db(160000)
    return loss, loss <= 10.8, loss <= 15.0


def migration(old, new):
    """Illustrate removal of the 10 Mbit/s upstream limit, after framing."""
    if old.net is None or new.net is None:
        return None
    return min(old.net, 10_000_000), new.net


@dataclass
class Budget:
    psd: float                   # mean launch density across candidate tones
    bits: dict
    gross: float                 # bit/s after sync positions, before framing
    net: float = None            # selected single-bearer PMS-TC rate, if requested

    @property
    def loaded(self):
        return sum(b > 0 for b in self.bits.values())


def budget(loop, mode, direction, *, margin=6, noise=-140, neighbours=0, aggregate=False,
           nz=False, residual=1.0):
    """Equal-spectrum disturbers; residual is the surviving FEXT power fraction."""
    if not 0 <= residual <= 1:
        raise ValueError('expected 0..1 residual FEXT power')
    if direction not in ('up', 'down') or not 0 <= neighbours <= 49:
        raise ValueError('expected up/down and 0..49 neighbours')
    if not 0 <= margin <= 31 or not math.isfinite(noise):
        raise ValueError('expected 0..31 dB margin and finite noise PSD')
    if nz and aggregate:
        raise ValueError('choose either NZ templates or flat aggregate power')
    profile = MODES[mode]
    is_adsl = mode in ('gdmt', 'adsl2+')
    shaped = template(mode, direction) if nz and not is_adsl else None
    if is_adsl:
        psd = adsl.transmit_psd(direction, profile)
        rate = 4000
    else:
        if shaped:
            psd = g9961.w_to_dbm(sum(map(g9961.dbm_to_w, shaped.values())) / len(shaped))
        else:
            psd = vdsl.transmit_psd(direction, profile) if aggregate else COMMON_PSD
        rate = vdsl.data_symbol_rate(profile)
    bits = {}
    for k in adsl.tones_of(direction, profile):
        if is_adsl and direction == 'down' and k == profile.pilot:
            continue
        f = k * profile.spacing
        launch = shaped[k] if shaped else psd
        floor = noise
        if neighbours and residual:
            # Add independent noise powers, not dB levels. Coupling includes
            # the insertion loss and the statistical multi-disturber factor.
            coupling = residual * g9961.fext_coupling(neighbours, loop, f)
            floor = g9961.w_to_dbm(g9961.dbm_to_w(noise) + coupling * g9961.dbm_to_w(launch))
        bits[k] = bitloading.tone_bits(launch - loop.loss_db(f) - floor, margin_db=margin)
    return Budget(psd, bits, sum(bits.values()) * rate)


def line(loop, mode, *, framed=False, margin=6, up_margin=None, residual=(1.0, 1.0), **settings):
    """Return downstream/upstream budgets. Require both paths for a bearer."""
    profile = MODES[mode]
    down_power, up_power = residual
    pair = {'down': budget(loop, mode, 'down', margin=margin, residual=down_power, **settings),
            'up': budget(loop, mode, 'up', margin=margin if up_margin is None else up_margin,
                         residual=up_power, **settings)}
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
    parser.add_argument('--up-margin', type=float, help='override upstream margin independently (dB)')
    spectra = parser.add_mutually_exclusive_group()
    spectra.add_argument('--aggregate', action='store_true', help='flat VDSL2 aggregate power ceiling')
    spectra.add_argument('--nz', action='store_true', help='B7-9/B8-11 templates, framing, 160 kHz screens and 10M cap comparison')
    parser.add_argument('--framed', action='store_true', help='also select PMS-TC framing (slower)')
    parser.add_argument('--explain', action='store_true', help='split 997 to 998 change by tone ownership')
    args = parser.parse_args()
    if args.nz:
        args.framed = True
    spectrum = 'flat aggregate ceiling' if args.aggregate else 'fixed -57 dBm/Hz'
    print('Down/up; VDSL2: ' + ('B7-9/B8-11 templates' if args.nz else spectrum) +
          f'; {args.gauge} AWG, {args.noise:g} dBm/Hz, {args.neighbours} FEXT neighbours')
    if args.up_margin is not None:
        print(f'Upstream margin fixed at {args.up_margin:g} dB; margin column is downstream')
    print('metres margin mode      loaded tones    gross Mbit/s' + ('      net Mbit/s' if args.framed else ''))
    for metres in args.metres:
        if metres <= 0:
            parser.error('expected positive loop length')
        loop = g9961.Loop('PIC', [('section', args.gauge, metres)])
        if args.nz:
            loss, before, after = prequal(loop)
            print(f'{metres} m: {loss:.2f} dB at 160 kHz; within 10.8/15 dB screens: {before}/{after}')
        for margin in args.margin:
            rows = {}
            for mode in MODES:
                try:
                    down, up = rows[mode] = line(
                        loop, mode, margin=margin, noise=args.noise, neighbours=args.neighbours,
                        aggregate=args.aggregate, nz=args.nz, framed=args.framed, up_margin=args.up_margin)
                except ValueError as exc:
                    parser.error(f'{metres} m {mode}: {exc}')
                text = (f'{metres:6} {margin:6g} {mode:9} {down.loaded:4}/{up.loaded:<4}'
                        f'    {down.gross/1e6:6.2f}/{up.gross/1e6:5.2f}')
                if args.framed:
                    text += '    ' + '/'.join(f'{r.net/1e6:6.2f}' if r.net is not None else '    --'
                                              for r in (down, up))
                print(text)
            if args.nz:
                for profile in ('8b', '17a'):
                    rates = migration(rows[profile+'-997'][1], rows[profile+'-998'][1])
                    if rates:
                        print(f'  {profile:3} upload: 997 limited to 10 vs 998 uncapped: '
                              f'{rates[0]/1e6:.2f} -> {rates[1]/1e6:.2f} Mbit/s')
            if args.explain:
                for profile in ('8b', '17a'):
                    for d, old, new in zip(('down', 'up'), rows[profile+'-997'], rows[profile+'-998']):
                        gained, lost, shared = split_delta(old, new)
                        print(f'  {profile:3} {d:4} new {gained:+6} removed {lost:+6} common {shared:+6}'
                              f' bits/symbol = {(new.gross-old.gross)/1e6:+.2f} Mbit/s')


if __name__ == '__main__':
    main()
