"""Compare ADSL modes from known loop responses, optionally select over sampled G.hs."""
import argparse
import math

import adsl2_init
import adsl2_messages
import bitloading
import g9961
import gdmt_init
import ghs
from tools import nz_adsl as nz, nz_ghs, nz_training

# In tie order. G.dmt is an extra legacy candidate, not part of Appendix VII.
PROFILES = {'typical': ('2+', '2', 'L1'), '2007': ('2+', '2', 'L1', 'gdmt'),
            '2012': ('2+', '2', 'L2', 'gdmt'), 'legacy': ('gdmt',)}


def gdmt(loop, noise):
    """S=1, D=32/16; limit word length to RD/4 for nominal two-symbol coverage."""
    rates = []
    for direction, d, cap in [('down', 32, 15), ('up', 16, 13)]:
        bits = sum(bitloading.tone_bits(db-loop.loss_db(k*4312.5)-noise,
                                        margin_db=12, max_bits=cap)
                   for k, db in nz.spectrum('2', direction).items() if k != 64)
        best = 0
        for parity in range(2, 17, 2):
            # Single interleaved bearer, one overhead octet in framing mode 3.
            payload = min(bits//8, d*parity//4)-parity-1
            if payload <= 0:
                continue
            latency = gdmt_init.Latency(rsi=parity, depth=d)
            option = gdmt_init.option(payload, payload, latency, latency)
            if option.bits(direction) <= bits:
                best = max(best, option.kbps(direction)*1000)
        rates.append(best)
    return tuple(rates) if all(rates) else None


def estimate(loop, mode, cap, noise=-140):
    if mode == 'gdmt':
        return gdmt(loop, noise)
    pair = []
    for direction in ('down', 'up'):
        bits = nz.capacity(loop, mode, direction, noise=noise)
        nsc = 32 if direction == 'up' else 512 if mode == '2+' else 256
        options = {}
        if direction == 'down':
            limits = cap if mode == '2+' else nz_training.ADSL2_CAP
            options = dict(large=limits.large, optional_depths=limits.depths,
                           max_kbps=limits.max_kbps, s_den=limits.s_den)
        configs = (nz.framing(bits, direction, nsc, parity=r, **options) for r in range(2, 17, 2))
        rate = max((c.paths[0].net_rate() for c in configs if c), default=None)
        if rate is None:
            return None
        pair.append(rate)
    return tuple(pair)


def select(rates, offered, profile='2012', metric='total'):
    """Return None rather than selecting a one-way or unsupported mode."""
    eligible = (m for m in PROFILES[profile] if m in offered and rates.get(m))
    return max(eligible, key=lambda m: sum(rates[m]) if metric == 'total' else rates[m][0],
               default=None)


def train(selected, metres, noise=-140, *, one_bit=True):
    if len(selected.modes) != 1 or selected.modes[0] not in nz_training.PROFILES:
        raise ValueError('sampled handoff requires an ADSL2-family selection')
    field = selected.cap.encode() if selected.cap else None
    result, raw = nz_training.trial(field, metres, noise=noise, adaptive_r=True,
                                    mode=selected.modes[0], one_bit=one_bit)
    c, r = result.central, result.remote
    if not result.showtime or c.showtime_packets != r.config.packets or r.showtime_packets != c.config.packets:
        raise adsl2_init.InitError(f'{c.state}/{r.state}, measured bits {raw}, '
                                  f'packets down/up {len(r.showtime_packets)}/{len(c.showtime_packets)}')
    return tuple(tx.far[key][0].framing.paths[0].net_rate() for tx, key in ((c, 'r_params'), (r, 'c_params')))


def format_pair(pair):
    return '/'.join(f'{float(rate/1000):.1f}' for rate in pair) if pair else '-'


def attempt(choice, metres, noise, one_bit, label):
    mode, = choice.modes
    try:
        pair = train(choice, metres, noise, one_bit=one_bit)
    except (adsl2_init.InitError, adsl2_messages.MessageError) as exc:
        print(f'  {label} {mode:2} failed: {exc}')
        return None
    print(f'  {label} {mode:2} {format_pair(pair)} PPPoA 4/4')
    return pair


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('metres', nargs='+', type=int)
    p.add_argument('--noise', type=float, default=-140)
    p.add_argument('--case', choices=nz_training.CASES, default='large')
    p.add_argument('--profile', choices=PROFILES, default='2012', help='mode sets only, always 8 ms')
    p.add_argument('--metric', choices=('total', 'down'), default='total')
    p.add_argument('--ghs', action='store_true', help='exchange CLR/CL/ACK and MR/MS/ACK over PCM')
    p.add_argument('--train', action='store_true', help='run sampled initialization and packets for selected ADSL2/2+')
    p.add_argument('--compare', action='store_true', help='also test the other enabled ADSL2-family modes independently')
    p.add_argument('--retry', action='store_true', help='after failed training exclude that mode and repeat G.hs')
    p.add_argument('--no-single', action='store_true', help='exclude one-bit tones during sampled loading only')
    p.add_argument('--trace', action='store_true', help='print FCS-checked received G.hs segments')
    args = p.parse_args()
    if min(args.metres) < 1 or not math.isfinite(args.noise):
        p.error('positive metres and finite noise required')
    offer = nz_ghs.Offer(nz_ghs.MODES, nz_training.CASES[args.case])
    training = args.train or args.compare or args.retry
    handshake = args.ghs or args.trace or training
    print('26 AWG, 12 dB, 8 ms; predicted down/up kbit/s; profiles vary enabled modes only')
    print('metres', *(f'{m:>16}' for m in offer.modes), ' selected')
    for metres in args.metres:
        loop = g9961.Loop('PIC', [('section', 26, metres)])
        rates, measured = {}, {}

        def choose(peer):
            for mode in peer.modes:
                rates[mode] = estimate(loop, mode, peer.cap, args.noise)
            enabled = set(peer.modes) - measured.keys()
            return select(rates, enabled, args.profile, args.metric)

        while True:
            if handshake:
                selected, frames, samples = nz_ghs.exchange(loop, offer, choose, args.noise)
                winner = next(iter(selected.modes), None)
            else:
                winner = choose(offer)
            print(f'{metres:6}', *(f'{format_pair(rates[m]):>16}' for m in offer.modes), winner or 'none')
            if not handshake:
                break
            print(f'  PCM: {len(frames)} segments, {samples/ghs.FS:.3f} s through cleardown')
            if args.trace:
                for ms, side, frame in frames:
                    print(f'  {ms:4} ms {side} RX {len(frame):2}: {frame.hex(" ")}')
            if not training:
                break
            if winner not in nz_training.PROFILES:
                print('  no ADSL2-family handoff')
                break
            measured[winner] = attempt(selected, metres, args.noise, not args.no_single, 'handoff')
            if measured[winner] or not args.retry:
                break
        if args.compare:
            for mode in PROFILES[args.profile]:
                if mode not in nz_training.PROFILES or mode in measured:
                    continue
                choice = nz_ghs.Offer((mode,), offer.cap if mode == '2+' else None)
                measured[mode] = attempt(choice, metres, args.noise, not args.no_single, 'control')
            best = select(measured, offer.modes, args.profile, args.metric)
            print('  best sampled ADSL2-family mode:', best or 'none')


if __name__ == '__main__':
    main()
