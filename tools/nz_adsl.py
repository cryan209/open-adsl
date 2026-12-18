"""Telecom NZ PTC 273 (2012) section 4: controlled ADSL2-family budgets.

The reference DSLAM profile is documented; loading and framing choices are
ours. No inference of automode selection, installed plant or retail rates.
"""
import argparse
from functools import lru_cache
import math

import bitloading
import g9961
import pmstc
from tools import annex_l_budget as annex

MODES = ('2+', '2', 'L1', 'L2')  # L1 is a pre-change comparison, not enabled in 2012.
MAX_KBPS = {'down': 24000, 'up': 1200}
MAX_DBM = {'down': 20.4, 'up': 12.0}


def spectrum(mode, direction):
    """Passband-only launch levels, with a common backoff for the ATP limit."""
    if mode not in MODES or direction not in MAX_DBM:
        raise ValueError('unknown mode or direction')
    down = direction == 'down'
    if mode.startswith('L'):
        levels = {k: annex.templates(int(mode[1]), k)[0 if down else 1] for k in range(7, 129)}
        levels = {k: v for k, v in levels.items() if math.isfinite(v)}
    else:
        tones = range(33, 512 if mode == '2+' else 256) if down else range(7, 32)
        levels = dict.fromkeys(tones, -40 if down else -38)
    watts = annex.SPACING * sum(map(g9961.dbm_to_w, levels.values()))
    backoff = max(0, g9961.w_to_dbm(watts) - MAX_DBM[direction])
    return {k: db - backoff for k, db in levels.items()}


def capacity(loop, mode, direction, margin=12, noise=-140):
    """Whole bits per data symbol with a fixed downstream pilot and white noise."""
    return sum(bitloading.tone_bits(db - loop.loss_db(k * annex.SPACING) - noise,
                                    margin_db=margin, min_bits=1)
               for k, db in spectrum(mode, direction).items()
               if direction != 'down' or k != 64)


def inp(path):
    """G.992.3 Table 7-7, no erasure decoding."""
    return path.s * path.d * path.r / (2 * path.nfec)


def burst_safe(l, n, r, d):
    """Sufficient two-symbol bound for the bench's single-path interleaver.

    The first and (R/2+1)th damaged bytes of one word are R/2 * D
    slots apart before deleting any dummy slots. At most ceil(span/(N+1))
    disappear for even N at power-of-two depth. Include partial end bytes.
    """
    span = (r//2)*d
    if not n % 2 and not d & (d-1):
        span -= (span+n)//(n+1)
    return 2*l + 8 - math.gcd(l, 8) <= 8*span


@lru_cache(maxsize=512)
def framing(bits, direction, nsc, extended=True, large=False, delay_ms=8, *,
            optional_depths=pmstc.EXTRA_D0_DOWN, s_den=16, max_kbps=None, parity=16,
            guard=False):
    """Find a witness, not a global optimum. M=1, R=parity, SEQ=22.

    For each depth and codeword size try the largest L allowed by the
    tone budget and INP. Choose the largest T meeting the period ceiling,
    trimming L for the net cap and recomputing T if necessary.
    """
    if delay_ms not in (8, 16):
        raise ValueError('PTC 273 delay must be 8 or 16 ms')
    ceiling = MAX_KBPS[direction]
    if max_kbps is not None:
        ceiling = min(ceiling, max_kbps)
    if ceiling < 32 or not 2 <= s_den <= 16:
        raise ValueError('invalid rate ceiling or minimum S denominator')
    if parity not in pmstc.VALID_R or not parity:
        raise ValueError('expected an even number of parity octets in 2..16')
    r, seq = parity, 22
    down = direction == 'down'
    memory = 16002 if down else 1778
    if large and down and nsc == 512:
        memory = 24000
    depths = pmstc.VALID_D
    if down and extended:
        depths += tuple(d for d in pmstc.EXTRA_D0_DOWN if d in optional_depths)
    best, rate = None, 0
    for d in depths:
        # INP = 4RD/L >= 2; delay = ceil(2ND/L). RS words stop at 255.
        limit = min(bits, 2*r*d, 15*(nsc-1))
        max_n = min(255, delay_ms*limit//(2*d))
        if d > 1:
            max_n = min(max_n, 1 + memory//(d-1))
        for n in range(max_n, r+1, -1):
            if d not in pmstc.VALID_D and math.gcd(d, n) != 1:
                continue
            if 4000 * limit * (n-r) <= rate * n:
                break  # even without overhead, smaller words cannot improve this depth
            l = min(limit, 8*n*s_den) if down else limit
            while True:
                while guard and l > 0 and not burst_safe(l, n, r, d):
                    l -= 1
                t = min(64, 20*l//(2*n*seq))
                if t == 0:
                    break
                cap = ceiling*t*n // (4*(t*(n-r)-1))
                if l <= cap:
                    break
                l = cap
            if not t or 2*n*d > delay_ms*l or 2*n*t*seq < 15*l:
                continue
            path = pmstc.Path(b=(n-r-1,), m=1, t=t, r=r, d=d, l=l)
            config = pmstc.Config((path,), 0, seq-6)
            if (path.net_rate() >= 32000 and path.net_rate() > rate and
                    not config.problems(direction, nsc, msg_min=6000, interleaver_24k=large)):
                best, rate = config, path.net_rate()
    return best


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('metres', type=int, nargs='*', default=[500, 3000, 5000, 6000])
    p.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    p.add_argument('--margin', type=int, default=12, help='dB; only 12 matches PTC 273')
    p.add_argument('--noise', type=float, default=-140, help='white noise dBm/Hz')
    p.add_argument('--delay', type=int, choices=(8, 16), default=8,
                   help='maximum interleaving delay: 8 ms (2012) or 16 ms (2007); spectra unchanged')
    choices = p.add_mutually_exclusive_group()
    choices.add_argument('--basic-depths', action='store_true', help='omit optional downstream depths above 64')
    choices.add_argument('--large', action='store_true', help='allow optional 24000-byte ADSL2+ interleaver')
    args = p.parse_args()
    if min(args.metres) <= 0 or not 0 <= args.margin <= 31 or not math.isfinite(args.noise):
        p.error('expected positive metres, margin 0..31 and finite noise')
    print(f'{args.gauge} AWG, {args.margin} dB target, {args.noise:g} dBm/Hz; '
          f'{args.delay} ms ceiling, fixed spectra; L1 (2007), L2 (2012)')
    print('metres mode dir   gross  net kbit/s    L   N   D   T    ms   INP')
    for metres in args.metres:
        loop = g9961.Loop('PIC', [('section', args.gauge, metres)])
        for mode in MODES:
            for direction in ('down', 'up'):
                bits = capacity(loop, mode, direction, args.margin, args.noise)
                nsc = (512 if mode == '2+' else 256) if direction == 'down' else 32
                config = framing(bits, direction, nsc, not args.basic_depths, args.large, args.delay)
                text = f'{metres:6} {mode:4} {direction:4} {4*bits:6}'
                if config:
                    a = config.paths[0]
                    text += (f' {float(a.net_rate()/1000):10.2f}  {a.l:4} {a.nfec:3} {a.d:3} {a.t:3}'
                             f' {math.ceil(a.delay_ms):5} {float(inp(a)):5.2f}')
                else:
                    text += '   no witness'
                print(text)


if __name__ == '__main__':
    main()
