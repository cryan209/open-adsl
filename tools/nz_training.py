"""Sampled ADSL2/2+ with Telecom NZ's PTC 273 constraints and 0/100 PPPoA.

Decode one supplied G.hs downstream capability field before initialization.
This is not a complete CL/CLR/MS transaction. PARAMS and data travel as DMT.
"""
import argparse
from dataclasses import dataclass
import heapq
import math

import adsl2_init as init
import adsl2_messages as msg
import bitloading
import phy
import pmstc
from tools import nz_adsl as nz, nz_pppoa as ppp


@dataclass(frozen=True)
class Capability:
    """G.992.5 Table 7-18 and G.994.1 Tables 11.44.19 through 11.44.19.5."""
    max_kbps: int
    s_den: int                  # S0 min = 1/s_den
    depths: tuple               # optional depths only
    large: bool

    def __post_init__(self):
        if not 16000 <= self.max_kbps <= 4095*8 or self.max_kbps % 8:
            raise ValueError('expected 16000..32760 kbit/s in multiples of 8')
        if not 2 <= self.s_den <= 16:
            raise ValueError('expected S0 denominator 2..16')
        if tuple(d for d in pmstc.EXTRA_D0_DOWN if d in self.depths) != self.depths:
            raise ValueError('expected unique optional depths in increasing order')

    def encode(self):
        rate = self.max_kbps // 8
        data = bytearray((rate >> 6, rate & 63, self.s_den-1, 0, 0, 32 if self.large else 0))
        for d in self.depths:
            i = pmstc.EXTRA_D0_DOWN.index(d)
            data[3+i//6] |= 1 << (i % 6)
        data[-1] |= 0x40  # End NPar(3); upstream path #0 still follows.
        return bytes(data)

    @classmethod
    def decode(cls, data):
        # G.994.1 9.2.3 permits omission of trailing all-zero payload octets.
        if not 3 <= len(data) <= 6 or any(b & 0xc0 for b in data[:-1]) or data[-1] & 0xc0 != 0x40:
            raise ValueError('expected a delimited downstream path 0 NPar(3) field')
        fields = [b & 63 for b in data] + [0] * (6-len(data))
        depths = tuple(d for i, d in enumerate(pmstc.EXTRA_D0_DOWN)
                       if fields[3+i//6] & (1 << (i % 6)))
        return cls((64*fields[0]+fields[1])*8, (fields[2] & 15)+1, depths, bool(fields[5] & 32))


CASES = {'basic': Capability(24000, 16, (), False),
         'depth': Capability(24000, 16, (224,), False),
         'large': Capability(24000, 16, (224,), True)}


def trim(table, snr, target):
    """Remove the least robust bits first; recompute the minimum loaded margin."""
    def margin(k, bits):
        return snr[k] - bitloading.GAP_DB - 10*math.log10((1 << bits)-1)

    values = [e.bits for e in table]
    heap = [(margin(k, b), k) for k, b in enumerate(values, 1) if b]
    heapq.heapify(heap)
    if not 0 < target <= sum(values):
        raise ValueError('target outside measured capacity')
    for _ in range(sum(values)-target):
        _, k = heapq.heappop(heap)
        values[k-1] -= 1
        if values[k-1]:
            heapq.heappush(heap, (margin(k, values[k-1]), k))
    entries = tuple(bitloading.Entry(b, bitloading.UNITY if b else 0) for b in values)
    order = tuple(sorted(range(1, len(entries)+1), key=lambda k: bool(values[k-1])))
    return entries, order, math.floor(10*heap[0][0])


PROFILES = {'2+': phy.G992_5_A, '2': phy.G992_3_A, 'L1': phy.G992_3_L1, 'L2': phy.G992_3_L2}
# Fixed downstream G.992.3 profile in nz_ghs.block; its wire rate unit is 4, not 8 kbit/s.
ADSL2_CAP = Capability(16000, 16, (224,), False)


def receiver_policy(mode, cap, raw, *, delay_ms=8, adaptive_r=False, guard=False):
    """Build a PARAMS policy from the selected ATM profile and decoded capability."""
    profile = PROFILES[mode]

    def choose(direction, snr, table, coded):
        if coded:
            raise ValueError('this experiment requires uncoded loading')
        bits = raw[direction] = sum(e.bits for e in table)
        options = dict(large=cap.large, optional_depths=cap.depths, s_den=cap.s_den,
                       max_kbps=cap.max_kbps) if direction == 'down' else {}
        parities = pmstc.VALID_R[1:] if adaptive_r else (16,)
        nsc = profile.tones if direction == 'down' else msg.NSC['up']
        candidates = (nz.framing(bits, direction, nsc, delay_ms=delay_ms,
                                 parity=r, guard=guard, **options) for r in parities)
        framing = max((c for c in candidates if c is not None),
                      key=lambda c: c.paths[0].net_rate(), default=None)
        if framing is None:
            return msg.Params(table, tuple(range(1, len(table)+1)), False, None, success=msg.NOT_FEASIBLE)
        entries, order, snrm = trim(table, snr, framing.bits)
        return msg.Params(entries, order, False, framing, snrm)

    return choose


def trial(field, metres=500, delay_ms=8, noise=-140, seed=1, adaptive_r=False, guard=False, *,
          mode='2+', one_bit=False):
    profile = PROFILES[mode]
    if mode != '2+' and field is not None:
        raise ValueError('ADSL2+ capability field is not valid for G.992.3')
    cap = Capability.decode(field) if mode == '2+' else ADSL2_CAP
    raw = {}
    choose = receiver_policy(mode, cap, raw, delay_ms=delay_ms, adaptive_r=adaptive_r, guard=guard)

    def endpoint(direction):
        pdus = [ppp.packet(1492, i, reverse=direction == 'up') for i in range(2)]
        psd = nz.spectrum(mode, direction)
        return init.Config(margin_db=12, up_margin_db=12, trellis=False, packets=pdus,
                           vci=100, tx_psd=psd, choose_params=choose, one_bit=one_bit)

    result = init.initialize(metres=metres, noise_psd=noise, central=endpoint('down'),
                             remote=endpoint('up'), seed=seed, profile=profile, delay=1500*profile.size//1024)
    return result, raw


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--metres', type=int, default=500)
    p.add_argument('--delay', type=int, choices=(8, 16), default=8)
    p.add_argument('--noise', type=float, default=-140)
    p.add_argument('--adaptive-r', action='store_true', help='search R=2,4,...,16 rather than fixing R=16')
    p.add_argument('--guard', action='store_true', help='allow for byte alignment and deleted dummy slots')
    group = p.add_mutually_exclusive_group()
    group.add_argument('--case', choices=CASES, nargs='+', default=list(CASES))
    group.add_argument('--field', type=bytes.fromhex, help='downstream path 0 NPar(3) in hex')
    args = p.parse_args()
    if args.metres <= 0 or not math.isfinite(args.noise):
        p.error('expected positive metres and finite noise PSD')
    fields = [(name, CASES[name].encode()) for name in args.case]
    if args.field is not None:
        try:
            Capability.decode(args.field)
        except ValueError as exc:
            p.error(str(exc))
        fields = [('custom', args.field)]
    for name, field in fields:
        print(f'{name}: {field.hex(" ")}  {args.metres} m, {args.delay} ms ceiling')
        result, raw = trial(field, args.metres, args.delay, args.noise,
                            adaptive_r=args.adaptive_r, guard=args.guard)
        if not result.showtime:
            raise SystemExit(f'no two-way SHOWTIME: {result.central.state}, {result.remote.state}; '
                             f'measured bits/symbol {raw}')
        c, r = result.central, result.remote
        for d, tx, rx, key in [('down', c, r, 'r_params'), ('up', r, c, 'c_params')]:
            params = tx.far[key][0]
            path = params.framing.paths[0]
            ok = rx.showtime_packets == tx.config.packets
            print(f'  {d:4} L {raw[d]} -> {path.l}, N={path.nfec} R={path.r} D={path.d} '
                  f'INP={float(nz.inp(path)):.2f} delay={math.ceil(path.delay_ms)} ms '
                  f'{float(path.net_rate()/1000):.2f} kbit/s; packets intact: {ok}')
            if not ok:
                raise SystemExit('packet delivery failed')


if __name__ == '__main__':
    main()
