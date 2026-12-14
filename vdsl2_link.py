"""A G.993.2 VDSL2 physical layer on split up/down bands.

The same bench as adsl2plus_link, on a VDSL2 profile and band plan
(phy.g993_2): 17a on 998ADE17 by default, an 8192-point IDFT at
35.328 MS/s with a 640-sample cyclic extension, and downstream and upstream
each spread over several frequency-division bands. Each direction runs:

1. REVERB, a repeating unprefixed 4-QAM symbol from the bench PRBS (the
   G.992.3 C-REVERB polynomial over every subcarrier of the direction). The
   receiver finds the far symbol boundary from the phase slope across
   adjacent subcarriers, which spans all of the direction's bands, and each
   subcarrier's gain.
2. SEGUE, the REVERB inverted, which places the first prefixed symbol.
3. MEDLEY, prefixed 4-QAM symbols from a bench pattern, for per-subcarrier SNR.
4. Data: random bits on the receiver's bit table, uncoded or with the trellis
   code G.993.2 10.3.2 keeps (the G.992.3 rules). With `framed`, the bits
   come from the G.993.2 PMS-TC (vdsl2_pmstc) on one latency path, whose
   bearer channel #0 carries packets in the 64/65-octet PTM-TC (ptm_tc).

Stand-ins and omissions: G.993.2 initialization (O-/R- signals, SOC
messages), the quadrant scrambler, sync symbols, windowing, PSD masks and
UPBO are not modelled. Transmitters send a flat
PSD that spends the profile's maximum aggregate power (Table 6-1) across
the direction's subcarriers. The line is a G.996.1 PIC loop, whose R and L
model the bench extends to 17.664 MHz, with white noise in dBm/Hz; the
loop gain is applied per subcarrier, as in adsl2plus_link.
"""
import argparse
from dataclasses import dataclass, field
import math
import random

import adsl2plus_link as base
import dmt
import g9961
import gdmt_data
from gdmt_training import pseudo_random, qam4_bins
import phy
import ptm_tc
import trellis
import vdsl2_pmstc

PROFILE = phy.g993_2("17a", "998ADE17")
SUPERFRAME = 256                 # Data symbols per sync symbol (10.5).


def data_symbol_rate(profile=PROFILE):
    return profile.symbol_rate * SUPERFRAME / (SUPERFRAME + 1)


def vdsl2_profile(profile):
    return phy.G993_2_PROFILES[profile.name.split()[1]]


def transmit_psd(direction, profile=PROFILE):
    """Flat PSD in dBm/Hz with the profile's maximum aggregate power."""
    p = vdsl2_profile(profile)
    power = p.max_down if direction == "down" else p.max_up
    return power - 10 * math.log10(len(base.tones_of(direction, profile)) * profile.spacing)


def reverb_bins(direction, profile=PROFILE):
    bits = pseudo_random(2 * profile.tones, (4, 9), 9)
    return qam4_bins(bits, base.tones_of(direction, profile))


@dataclass
class Direction:
    direction: str
    boundary: int
    first: int
    expected_first: int
    snr_db: dict
    predicted_db: dict
    table: tuple
    data_bits: int
    symbols: int
    bit_errors: int
    rate: float
    framing: object = None                   # vdsl2_pmstc.Path when framed.
    report: object = None                    # vdsl2_pmstc.Report.
    ptm: object = None                       # ptm_tc.Report.
    packets: list = field(default_factory=list)
    messages: list = field(default_factory=list)   # eoc messages received.

    @property
    def loaded(self):
        return [k for k, e in enumerate(self.table, 1) if e.bits]


def bench_packets(count, seed=0):
    """Ethernet-sized packets: 64 to 1518 octets."""
    rng = random.Random(seed)
    sizes = [64, 128, 576, 1500, 1518]
    return [bytes(rng.getrandbits(8) for _ in range(rng.choice(sizes))) for _ in range(count)]


def framed_symbols(path, profile, packets):
    """Data symbols that carry the packets through the interleaver, plus two
    OH frames so the receiver checks at least two CRCs."""
    octets = sum(len(p) + 2 for p in packets) * ptm_tc.CODEWORD / ptm_tc.FIELDS + 2 * ptm_tc.CODEWORD
    per_symbol = path.b[0] * path.m * path.l / (8 * path.nfec)
    lag = (path.d - 1) * (path.block - 1) * 8 / path.l
    oh_frames = 2 * 8 * path.perb(vdsl2_pmstc.data_symbol_rate(profile)) / path.l
    return math.ceil(octets / per_symbol + lag + oh_frames) + 2


def run_direction(direction, *, loop=None, delay=3000, noise_psd=-140.0, margin_db=6.0,
                  coded=False, symbols=4, seed=1, profile=PROFILE, framed=False, packets=(),
                  depth=8, eoc=(), tx_fcs=ptm_tc.fcs, rx_fcs=ptm_tc.fcs):
    psd = transmit_psd(direction, profile)
    line = base.Line(direction, loop, delay, noise_psd, seed, profile, psd=psd)
    reverb = reverb_bins(direction, profile)
    segue = {k: -z for k, z in reverb.items()}
    for _ in range(base.REVERB):
        line.send(reverb, False)
    for _ in range(base.SEGUE):
        line.send(segue, False)
    for i in range(base.MEDLEY):
        line.send(base.medley_bins(direction, i, profile), True)

    rx = base.Receiver(direction, line.received(extra=delay), profile, reverb=reverb)
    rx.acquire()
    snr = rx.measure_snr()
    table = base.bit_table(snr, set(rx.tones), profile.tones, margin_db=margin_db, coded=coded)
    bits = {k: e.bits for k, e in enumerate(table, 1)}
    capacity = trellis.data_bits(bits) if coded else sum(bits.values())

    rng = random.Random(seed + 7)
    path = pms_rx = ptm_rx = None
    if framed:
        path = vdsl2_pmstc.choose(capacity, profile, direction=direction, d=depth)
        ptm_tx = ptm_tc.Transmitter(checksum=tx_fcs)
        ptm_rx = ptm_tc.Receiver(checksum=rx_fcs)
        for packet in packets:
            ptm_tx.send(packet)
        pms_tx = vdsl2_pmstc.Transmitter(
            path, profile, {0: lambda n: ptm_tc.to_bearer(ptm_tx.take(n))})
        for message in eoc:
            pms_tx.overhead.send(message)
        pms_rx = vdsl2_pmstc.Receiver(
            path, profile, {0: lambda data: ptm_rx.push(ptm_tc.from_bearer(data))})
        symbols = max(symbols, framed_symbols(path, profile, packets))
        payload = [pms_tx.symbol() for _ in range(symbols)]
    else:
        payload = [rng.getrandbits(capacity) if capacity else 0 for _ in range(symbols)]
    if coded:
        for value in payload:
            line.send(trellis.encode_bits(value, table) if capacity else {}, True)
    else:
        encode = gdmt_data.QamWindowTransmitter(profile, table, line.gain, line.scale)
        for value in payload:
            line.samples.extend(encode(value))
    rx.samples = line.received(extra=delay)
    errors = 0
    decode = rx.data_decoder(table, coded)
    for i, value in enumerate(payload):
        if capacity:
            got = decode(base.MEDLEY + i)
            errors += bin(got ^ value).count("1")
            if pms_rx:
                pms_rx.symbol(got)
    predicted = {k: 20 * math.log10(max(line.gain[k], 1e-300)) + psd - noise_psd for k in rx.tones}
    n = profile.size
    return Direction(direction, rx.boundary, rx.first, delay + (base.REVERB + base.SEGUE) * n,
                     snr, predicted, table, capacity, symbols, errors,
                     capacity * data_symbol_rate(profile), path,
                     pms_rx.report if pms_rx else None, ptm_rx.report if ptm_rx else None,
                     list(ptm_rx.packets) if ptm_rx else [],
                     [m for _, _, m in pms_rx.messages] if pms_rx else [])


def run(*, profile=PROFILE, metres=500, gauge=26, noise_psd=-140.0, delay=3000, margin_db=6.0,
        coded=False, symbols=4, seed=1, framed=False, packets=None):
    loop = g9961.Loop(f"{gauge} AWG {metres} m", [("section", gauge, metres)]) if metres else None
    packets = packets or {}
    return {d: run_direction(d, loop=loop, delay=delay, noise_psd=noise_psd, margin_db=margin_db,
                             coded=coded, symbols=symbols, seed=seed + (d == "up"), profile=profile,
                             framed=framed, packets=packets.get(d, ()))
            for d in ("down", "up")}


def bands(tones):
    """Contiguous runs of subcarriers as (first, last)."""
    runs = []
    for k in tones:
        if runs and runs[-1][1] == k - 1:
            runs[-1][1] = k
        else:
            runs.append([k, k])
    return [tuple(r) for r in runs]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", choices=sorted(phy.G993_2_PROFILES), default="17a")
    ap.add_argument("--plan", choices=sorted(phy.BAND_PLANS), default="998ADE17")
    ap.add_argument("--no-us0", action="store_true", help="leave out upstream band US0")
    ap.add_argument("--metres", type=float, default=500, help="PIC loop length (0: no loop)")
    ap.add_argument("--gauge", type=int, choices=sorted(g9961.PIC), default=26)
    ap.add_argument("--noise", type=float, default=-140.0, help="white noise PSD, dBm/Hz")
    ap.add_argument("--margin", type=float, default=6.0, help="SNR margin, dB")
    ap.add_argument("--trellis", action="store_true")
    ap.add_argument("--symbols", type=int, default=4, help="data symbols per direction")
    ap.add_argument("--framed", type=int, metavar="PACKETS", default=0,
                    help="carry this many Ethernet-sized packets each way through PMS-TC and PTM-TC")
    a = ap.parse_args()
    profile = phy.g993_2(a.profile, a.plan, us0=not a.no_us0)
    print(f"{profile.name}: {profile.size}-point IDFT, {profile.prefix}-sample cyclic extension, "
          f"{profile.sample_rate / 1e6:g} MS/s, {profile.symbol_rate:g} symbols/s")
    packets = {"down": bench_packets(a.framed, seed=1), "up": bench_packets(a.framed, seed=2)}
    results = run(profile=profile, metres=a.metres, gauge=a.gauge, noise_psd=a.noise,
                  margin_db=a.margin, coded=a.trellis, symbols=a.symbols,
                  framed=bool(a.framed), packets=packets)
    for d in results.values():
        loaded = d.loaded
        print(f"{d.direction:>4}: bands {bands(base.tones_of(d.direction, profile))}, "
              f"PSD {transmit_psd(d.direction, profile):.1f} dBm/Hz")
        print(f"      first symbol at {d.first} (expected {d.expected_first}), {len(loaded)} loaded "
              f"in {bands(loaded)}, {d.data_bits} bits/symbol, {d.rate / 1e6:.2f} Mbit/s, "
              f"{d.bit_errors} bit errors in {d.symbols} symbols")
        if d.framing:
            fs = vdsl2_pmstc.data_symbol_rate(profile)
            path, r = d.framing, d.report
            good = sum(p == q for p, q in zip(d.packets, packets[d.direction]))
            print(f"      PMS-TC {path}: NFEC {path.nfec}, net {float(path.net_rate(fs)) / 1e6:.2f} "
                  f"Mbit/s, msg {float(path.msg_rate(fs)) / 1000:.1f} kbit/s, "
                  f"PER {float(path.per_ms(fs)):.2f} ms")
            print(f"      {r.codewords} codewords, {r.corrected} octets corrected, "
                  f"{r.uncorrectable} uncorrectable, {r.crc_errors}/{r.crc_checked} CRC errors; "
                  f"PTM {d.ptm.codewords} codewords, {d.ptm.crc_errors} TC-CRC errors; "
                  f"{good}/{len(packets[d.direction])} packets delivered")


if __name__ == "__main__":
    main()
