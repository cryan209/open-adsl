"""Straight-pair ADSL budgets, optionally followed by an ADSL2+ packet trial.

Run python3 -m tools.loop_reach --help from the repository root.
"""
import argparse
import math

import adsl2_init
import adsl2plus_link as link
import bitloading
import g9961
import ghs
import ghs_pcm
import phy


def gross(loop, noise, profile):
    """Uncoded split-band kbit/s, 6 dB margin. No acquisition or framing."""
    rates = []
    for direction in ('down', 'up'):
        psd = link.transmit_psd(direction, profile)
        bits = sum(bitloading.tone_bits(psd - loop.loss_db(k * profile.spacing) - noise)
                   for k in link.tones_of(direction, profile)
                   if direction != 'down' or k != profile.pilot)
        rates.append(4 * bits)
    return tuple(rates)


def handshake(loop, noise, seed=1):
    """Independent A43 G.dmt negotiation with ideal fixed gain per direction.

    G.994.1 (1999) Table 1 maximum power per carrier. Apply the complex
    response to each steady tone, not the transients at phase reversals.
    """
    r = ghs_pcm.Modem('r', ghs_pcm.DEFAULT_CAPABILITIES)
    c = ghs_pcm.Modem('c', ghs_pcm.DEFAULT_CAPABILITIES)
    elapsed = exchange(loop, noise, seed, r, c)
    return bool(elapsed and r.mode and r.mode == c.mode and r.negotiation.selection == c.negotiation.selection)


def exchange(loop, noise, seed, r, c, seconds=5):
    """Run supplied A43 modems over the same tone paths; return elapsed samples or None."""
    def path(modem, side, dbm, rng_seed):
        peaks = [math.sqrt(2 * g9961.dbm_to_w(dbm)) * loop.gain(f) for f in ghs.tones(side)]
        scale = sum(map(abs, peaks))  # Fixed AGC, common to signal and noise.
        tones = zip(ghs.CARRIERS[side], peaks)
        block = [0.] * ghs_pcm.BLOCK
        for k, z in tones:
            for i in range(len(block)):
                phase = math.tau * k * i / len(block)
                block[i] += (z.real * math.cos(phase) - z.imag * math.sin(phase)) / scale
        modem.tx.positive = tuple(block)
        modem.tx.negative = tuple(-v for v in block)
        sigma = math.sqrt(g9961.dbm_to_w(noise) * ghs.FS / 2) / scale
        return ghs_pcm.Pair(ghs_pcm.BLOCK, 1, sigma, rng_seed)

    up = path(r, 'r', -1.65, seed)
    down = path(c, 'c', -3.65, seed + 1)
    for elapsed in ghs_pcm._nominal_exchange(r, c, up, down, True, seconds * ghs.FS):
        if r.done and c.done:
            return elapsed
    return None


def trial(metres, gauge, noise, seed):
    """Match adsl2_init.py --packets 1; require recovered bytes in both directions."""
    c = adsl2_init.Config(depth=8, packets=link.bench_packets(1, seed=1))
    r = adsl2_init.Config(depth=16, packets=link.bench_packets(1, seed=2))
    try:
        s = adsl2_init.initialize(metres=metres, gauge=gauge, noise_psd=noise,
                                  central=c, remote=r, seed=seed)
    except adsl2_init.InitError as exc:
        return f'initialization failed: {exc}'
    if not s.showtime:
        return f'no showtime: {s.central.state}, {s.remote.state}'
    if (list(s.central.showtime_packets) != list(r.packets) or
            list(s.remote.showtime_packets) != list(c.packets)):
        return 'showtime, packet check failed'
    # Each receiver chose the framing for its incoming direction.
    down = s.remote.far['down_params'][0].framing.paths[0]
    up = s.central.far['up_params'][0].framing.paths[0]
    return f'{round(down.net_rate() / 1000)}/{round(up.net_rate() / 1000)} packets OK'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metres', type=int, nargs='+', help='one or more cable lengths')
    parser.add_argument('--gauge', type=int, choices=g9961.PIC, default=26)
    parser.add_argument('--noise', type=float, default=-140, help='white noise in dBm/Hz')
    parser.add_argument('--ghs', action='store_true', help='independent G.dmt A43 negotiation')
    parser.add_argument('--train', action='store_true', help='run slower ADSL2+ initialization')
    parser.add_argument('--seed', type=int, default=1, help='initialization noise seed')
    args = parser.parse_args()
    if not -250 <= args.noise <= 0 or not all(1 <= m <= 20000 for m in args.metres):
        parser.error('experiment range: 1..20000 metres, -250..0 dBm/Hz')
    print(f'{args.gauge} AWG, {args.noise:g} dBm/Hz, down/up kbit/s')
    print('metres   G.dmt gross   ADSL2+ gross' + ('   G.hs' if args.ghs else '')
          + ('   ADSL2+ net trial' if args.train else ''))
    for m in args.metres:
        loop = g9961.Loop('PIC', [('section', args.gauge, m)])
        row = []
        for profile in (phy.G992_1_A, phy.G992_5_A):
            d, u = gross(loop, args.noise, profile)
            row.append(f'{d}/{u}'.rjust(13))
        if args.ghs:
            row.append('   OK' if handshake(loop, args.noise, args.seed) else ' fail')
        if args.train:
            row.append(trial(m, args.gauge, args.noise, args.seed))
        print(f'{m:6d}', *row, flush=True)


if __name__ == '__main__':
    main()
