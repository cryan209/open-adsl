"""An ADSL2+ (G.992.5 Annex A) PMD link on 1024-point DMT symbols.

This is a physical-layer bench, not G.992.3/5 initialization or framing.
Each direction runs a short bench training sequence and then carries
random data, with the receiver joined to the transmitter only by samples:

1. REVERB: a repeating unprefixed 4-QAM symbol. The receiver averages it
   and recovers the far symbol boundary from the phase slope across tones
   and each tone's gain. The downstream pattern is the C-REVERB PRBS of
   G.992.3 8.13.4.1.1; upstream is R-REVERB (8.13.4.2.1), the same
   PRBS as G.992.1's PRU.
2. SEGUE: the REVERB inverted. The receiver finds the reversal on its
   recovered boundary, which places the first prefixed symbol.
3. MEDLEY: prefixed 4-QAM symbols from a bench pattern both ends know. The
   receiver measures each tone's SNR and loads bits on it (bitloading.tone_bits).
4. Data: prefixed symbols with random bits, uncoded or with Wei's trellis
   code, which G.992.3 8.6.2 keeps from G.992.1. With `framed`, the bits
   come from the G.992.3 PMS-TC (pmstc.py) carrying ATM cells with AAL5
   packets on frame bearer 0, on a single latency path pmstc.choose picks.

The receiver hands its bit table to the transmitter directly, standing in
for the G.992.3 exchange messages. Tones are ordered as in G.992.1 §7.7.
G.992.3's receiver-chosen tone ordering, 1-bit tones, sync symbols,
windowing, framing and power cut-back are not modelled.

The line is a G.996.1 cable loop (g9961), an integer delay and white noise
in dBm/Hz. Transmitters send the nominal PSD (Tables A.1 and A.2), cut
flat where needed to keep within the maximum aggregate power, so a tone's
SNR is the loop gain plus the transmit PSD less the noise PSD. The
line applies the loop's gain magnitude to each tone of each symbol, as a
channel whose impulse response fits in the cyclic prefix. Phase dispersion,
which a time-domain equalizer would shorten, is left out.
"""
import argparse
from dataclasses import dataclass, field
import math
import random

import aal5
import atm
import bitloading
import dmt
import g9961
import gdmt_data
from gdmt_training import pseudo_random, qam4_bins
import phy
import pmstc
import trellis

PROFILE = phy.G992_5_A
NOMINAL_PSD = {"down": -40.0, "up": -38.0}   # NOMPSDds, NOMPSDus (Tables A.1, A.2).
MAX_POWER = {"down": 20.4, "up": 12.5}       # MAXNOMATPds, MAXNOMATPus, dBm.
DATA_SYMBOL_RATE = 4000                      # 68 data symbols per 69 (8.8.3).
REVERB, SEGUE, MEDLEY = 64, 8, 64            # Bench training lengths in symbols.
SETTLE = 8                                   # REVERB symbols the receiver lets pass first.
MEDLEY_SEED = 0x4D45444C                     # Bench MEDLEY pattern known to both ends.
LEVEL = 0.25                                 # Transmit RMS in digital units.
DEPTH = {"down": 16, "up": 8}                # Bench interleaving depths (Tables 7-9, 7-10).
VCI = 35
LEAD_IN = 8                                  # Idle cells first, so the receiver delineates.


def tones_of(direction, profile=PROFILE):
    return profile.downstream if direction == "down" else profile.upstream


def transmit_psd(direction, profile=PROFILE):
    """Flat transmit PSD in dBm/Hz: nominal, or less to meet the aggregate limit."""
    band = 10 * math.log10(len(tones_of(direction, profile)) * profile.spacing)
    return min(NOMINAL_PSD[direction], MAX_POWER[direction] - band)


def reverb_bins(direction, profile=PROFILE):
    """The REVERB 4-QAM point on each subcarrier of the direction."""
    if direction == "down":
        bits = pseudo_random(2 * profile.tones, (4, 9), 9)
        return qam4_bins(bits, profile.downstream)
    return qam4_bins(pseudo_random(64, (5, 6), 6), profile.upstream)


def medley_bins(direction, index, profile=PROFILE):
    """MEDLEY symbol `index`: 4-QAM from the bench pattern."""
    tones = tones_of(direction, profile)
    rng = random.Random(MEDLEY_SEED * 1000 + index * 2 + (direction == "up"))
    return {k: complex(rng.choice((1, -1)), rng.choice((1, -1))) for k in tones}


class Line:
    """One direction of the loop: per-tone loop gain, integer delay, white noise.

    The line synthesizes each transmitted symbol from its subcarrier values,
    so it can apply the loop gain tone by tone (see the module notes). The
    receiver sees only the samples.
    """
    def __init__(self, direction, loop, delay, noise_psd, seed, profile=PROFILE, psd=None):
        tones = tones_of(direction, profile)
        psd = transmit_psd(direction, profile) if psd is None else psd
        if not 0 <= delay < SETTLE * profile.size:
            raise ValueError(f"delay must be under {SETTLE * profile.size} samples")
        self.profile = profile
        self.scale = LEVEL / math.sqrt(2 * len(tones))
        self.gain = {k: abs(loop.gain(k * profile.spacing)) if loop else 1.0 for k in tones}
        # A tone at the transmit PSD reads |scale·z|² = 2·scale² in `spectrum`;
        # white noise of variance σ² reads 4σ²/N on every tone.
        relative = 10 ** ((noise_psd - psd) / 10)
        self.sigma = math.sqrt(profile.size * self.scale ** 2 * relative / 2)
        self.samples = [0.0] * delay
        self.rng = random.Random(seed)

    def send(self, bins, prefixed):
        x = dmt.synthesize({k: z * self.gain.get(k, 0.0) for k, z in bins.items()},
                           self.scale, self.profile.size)
        self.samples.extend(dmt.with_prefix(x, self.profile) if prefixed else x)

    def received(self, extra=0):
        """Everything sent so far plus `extra` trailing samples, with noise."""
        clean = self.samples + [0.0] * extra
        return [v + self.rng.gauss(0.0, self.sigma) for v in clean]


class Receiver:
    """Acquires the far transmitter from samples alone and decodes its data."""

    def __init__(self, direction, samples, profile=PROFILE, reverb=None):
        self.direction, self.samples, self.profile = direction, samples, profile
        self.tones = tones_of(direction, profile)
        self.reverb = reverb_bins(direction, profile) if reverb is None else reverb

    def block(self, start):
        return self.samples[start:start + self.profile.size]

    def acquire(self):
        """Symbol boundary, per-tone gain and the first prefixed symbol."""
        n = self.profile.size
        start = SETTLE * n
        blocks = [dmt.spectrum(self.block(start + i * n)) for i in range(REVERB - 2 * SETTLE)]
        mean = [sum(b[k] for b in blocks) / len(blocks) for k in range(n // 2)]
        q = {k: mean[k] / self.reverb[k] for k in self.tones}
        lag = sum(q[k + 1] * q[k].conjugate() for k in self.tones if k + 1 in q)
        boundary = round(-math.atan2(lag.imag, lag.real) * n / (2 * math.pi)) % n
        self.gain = {k: q[k] * dmt.rotation(k, boundary, n) for k in self.tones}
        # Template of one REVERB block on the boundary grid, to find SEGUE.
        reference = {k: self.gain[k] * self.reverb[k] for k in self.tones}
        template = dmt.synthesize(reference, 1.0, n)
        energy = sum(v * v for v in template)
        position = start + boundary
        while position + n <= len(self.samples):
            score = sum(a * b for a, b in zip(self.block(position), template)) / energy
            if score < -0.5:
                break
            position += n
        else:
            raise RuntimeError("no SEGUE found")
        self.boundary = boundary
        self.first = position + SEGUE * n            # First prefixed symbol.
        p = self.profile
        self.inverse = {k: 1 / (g * dmt.rotation(k, p.window - p.prefix, n))
                        for k, g in self.gain.items()}
        return self.first

    def data_window(self, index):
        p = self.profile
        start = self.first + index * p.symbol + p.window
        return self.block(start)

    def equalized(self, index):
        """Equalized subcarriers of prefixed symbol `index` after SEGUE."""
        coefficients = dmt.spectrum(self.data_window(index))
        return {k: coefficients[k] * self.inverse[k] for k in self.tones}

    def data_decoder(self, table, coded):
        if coded:
            return lambda index: trellis.decode_bits(self.equalized(index), table)
        receiver = gdmt_data.QamWindowReceiver(self.profile.size, table, self.inverse)
        return lambda index: receiver(self.data_window(index))

    def measure_snr(self):
        """Per-tone SNR in dB over the MEDLEY symbols."""
        errors = {k: 0.0 for k in self.tones}
        for i in range(MEDLEY):
            sent = medley_bins(self.direction, i, self.profile)
            for k, z in self.equalized(i).items():
                errors[k] += abs(z - sent[k]) ** 2
        return {k: 10 * math.log10(2 * MEDLEY / max(e, 1e-30)) for k, e in errors.items()}


def bit_table(snr_db, tones, top, *, margin_db=6.0, coded=False, pilot=None):
    """B&G entries for subcarriers 1..top-1 at fixed (MEDLEY) power."""
    gap = bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if coded else 0.0)
    rows = []
    for k in range(1, top):
        if k == pilot or k not in tones:
            rows.append(bitloading.Entry())
            continue
        b = bitloading.tone_bits(snr_db[k], margin_db, gap)
        rows.append(bitloading.Entry(b, bitloading.UNITY if b else 0))
    return tuple(rows)


@dataclass
class Direction:
    direction: str
    delay: int
    boundary: int
    first: int
    expected_first: int
    snr_db: dict
    predicted_db: dict
    table: tuple
    data_bits: int
    symbols: int
    bit_errors: int
    framing: object = None                   # pmstc.Config when framed.
    report: object = None                    # pmstc.PathReport of path 0.
    packets: list = field(default_factory=list)   # AAL5 packets delivered.
    cells: int = 0                           # User cells delineated.

    @property
    def loaded(self):
        return [k for k, e in enumerate(self.table, 1) if e.bits]

    @property
    def rate(self):
        """PMD data rate in bit/s before framing overhead."""
        return self.data_bits * DATA_SYMBOL_RATE


def bench_packets(count, size=1500, seed=0):
    rng = random.Random(seed)
    return [bytes(rng.getrandbits(8) for _ in range(size)) for _ in range(count)]


def framed_symbols(config, packets):
    """Symbols that carry the packets through the interleaver, plus two
    overhead periods so the receiver checks at least one CRC."""
    path = config.paths[0]
    cells = LEAD_IN + sum(-(-(len(p) + 8) // 48) for p in packets)
    octets = 53 * cells * path.l / (path.net_rate() / 4000)    # Line octets per cell octet.
    octets += path.d * path.nfec + 2 * path.nfec
    return math.ceil(8 * octets / path.l + 2 * 4 * config.period_ms(0)) + 2


def run_direction(direction, *, loop=None, delay=1500, noise_psd=-140.0, margin_db=6.0,
                  coded=False, symbols=8, seed=1, profile=PROFILE, framed=False, packets=(),
                  depth=None):
    line = Line(direction, loop, delay, noise_psd, seed, profile)
    reverb = reverb_bins(direction, profile)
    segue = {k: -z for k, z in reverb.items()}
    for _ in range(REVERB):
        line.send(reverb, False)
    for _ in range(SEGUE):
        line.send(segue, False)
    for i in range(MEDLEY):
        line.send(medley_bins(direction, i, profile), True)

    # Training: the receiver sees only what has arrived so far.
    rx = Receiver(direction, line.received(extra=delay), profile)
    rx.acquire()
    snr = rx.measure_snr()
    pilot = profile.pilot if direction == "down" else None
    table = bit_table(snr, set(rx.tones), profile.tones, margin_db=margin_db, coded=coded,
                      pilot=pilot)
    bits = {k: e.bits for k, e in enumerate(table, 1)}
    capacity = trellis.data_bits(bits) if coded else sum(bits.values())

    # Data, on the table the receiver chose.
    rng = random.Random(seed + 7)
    config = pms_rx = delineator = None
    delivered = []
    if framed:
        nsc = profile.tones if direction == "down" else profile.upstream[-1] + 1
        config = pmstc.choose(capacity, direction, nsc, d=depth or DEPTH[direction])
        cells = atm.CellSource(lead_in=LEAD_IN)
        for packet in packets:
            for head, body in aal5.segment(packet, VCI):
                cells.submit(head, body)
        pms_tx = pmstc.Transmitter(config, {0: cells.take})
        delineator = atm.Delineator()
        reassembler = aal5.Reassembler(VCI)

        def on_cell(cell):
            packet = reassembler.push(cell)
            if packet is not None:
                delivered.append(packet)
        delineator.on_cell = on_cell
        pms_rx = pmstc.Receiver(config, {0: delineator.push})
        symbols = max(symbols, framed_symbols(config, packets))
        payload = [pms_tx.symbol() for _ in range(symbols)]
    else:
        payload = [rng.getrandbits(capacity) if capacity else 0 for _ in range(symbols)]
    fixed = {pilot: complex(1, 1)} if pilot is not None else {}
    if coded:
        for value in payload:
            points = trellis.encode_bits(value, table) if capacity else {}
            points.update(fixed)
            line.send(points, True)
    else:
        encode = gdmt_data.QamWindowTransmitter(profile, table, line.gain, line.scale, fixed=fixed)
        for value in payload:
            line.samples.extend(encode(value))
    rx.samples = line.received(extra=delay)
    errors = 0
    decode = rx.data_decoder(table, coded)
    for i, value in enumerate(payload):
        if not capacity:
            continue
        got = decode(MEDLEY + i)
        errors += bin(got ^ value).count("1")
        if pms_rx:
            pms_rx.symbol(got)
    psd = transmit_psd(direction, profile)
    predicted = {k: 20 * math.log10(max(line.gain[k], 1e-300)) + psd - noise_psd
                 for k in rx.tones}
    n = profile.size
    return Direction(direction, delay, rx.boundary, rx.first, delay + (REVERB + SEGUE) * n,
                     snr, predicted, table, capacity, symbols, errors, config,
                     pms_rx.reports[0] if pms_rx else None, delivered,
                     delineator.user_cells if delineator else 0)


def run(*, metres=1000, gauge=26, noise_psd=-140.0, delay=1500, margin_db=6.0, coded=False,
        symbols=8, seed=1, framed=False, packets=None):
    loop = g9961.Loop(f"{gauge} AWG {metres} m", [("section", gauge, metres)]) if metres else None
    packets = packets or {}
    return {d: run_direction(d, loop=loop, delay=delay, noise_psd=noise_psd, margin_db=margin_db,
                             coded=coded, symbols=symbols, seed=seed + (d == "up"), framed=framed,
                             packets=packets.get(d, ()))
            for d in ("down", "up")}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--metres", type=float, default=1000, help="PIC loop length (0: no loop)")
    ap.add_argument("--gauge", type=int, choices=sorted(g9961.PIC), default=26)
    ap.add_argument("--noise", type=float, default=-140.0, help="white noise PSD, dBm/Hz")
    ap.add_argument("--delay", type=int, default=1500, help="line delay in samples")
    ap.add_argument("--margin", type=float, default=6.0, help="SNR margin, dB")
    ap.add_argument("--trellis", action="store_true", help="use Wei's trellis code")
    ap.add_argument("--symbols", type=int, default=8, help="data symbols per direction")
    ap.add_argument("--framed", type=int, metavar="PACKETS", default=0,
                    help="carry this many 1500-byte AAL5 packets each way through the PMS-TC")
    a = ap.parse_args()
    print(f"{PROFILE.name}: {PROFILE.size}-point IDFT, {PROFILE.prefix}-sample prefix, "
          f"{PROFILE.sample_rate / 1e6:g} MS/s")
    packets = {"down": bench_packets(a.framed, seed=1), "up": bench_packets(a.framed, seed=2)}
    results = run(metres=a.metres, gauge=a.gauge, noise_psd=a.noise, delay=a.delay,
                  margin_db=a.margin, coded=a.trellis, symbols=a.symbols,
                  framed=bool(a.framed), packets=packets)
    for d in results.values():
        loaded = d.loaded
        span = f"tones {loaded[0]}-{loaded[-1]}" if loaded else "no tones"
        print(f"{d.direction:>4}: first symbol at {d.first} (expected {d.expected_first}), "
              f"{len(loaded)} loaded, {span}, {d.data_bits} bits/symbol, "
              f"{d.rate / 1e6:.3f} Mbit/s, {d.bit_errors} bit errors in {d.symbols} symbols")
        if d.framing:
            path, r = d.framing.paths[0], d.report
            good = sum(p == q for p, q in zip(d.packets, packets[d.direction]))
            print(f"      PMS-TC {path}, MSGC {d.framing.msgc}: net {float(path.net_rate()) / 1e6:.3f} "
                  f"Mbit/s; {r.codewords} codewords, {r.corrected} octets corrected, "
                  f"{r.uncorrectable} uncorrectable, {r.crc_errors} CRC errors; "
                  f"{good}/{len(packets[d.direction])} packets delivered")


if __name__ == "__main__":
    main()
