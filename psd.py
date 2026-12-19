"""Transmitter PSD masks, SHOWTIME power rules and dynamic range (Annexes A and B).

- Figures A.1, A.2 and A.3: the ATU-C, reduced-NEXT ATU-C and ATU-R
  transmit PSD masks as functions of frequency.
- A.1.2.3.3 / A.2.4.3.3: the steady-state PSD of each subcarrier class
  (bi > 0; bi = 0 with gi > 0; gi = 0) and the aggregate power limits.
- A.1.2.3.4 / A.2.4.3.4: the synchronization symbol sends gi > 0 tones at
  the sync reference PSD, nominal + 10log(gsync^2), and none of the others.
- 7.13.1: clipping no more than 0.00001 % of the time.
- 7.13.2: MultiTone Power Ratio of at least 3·b + 20 dB, and 38 dB.

The bench measures at the modulator output: the samples are already the
U interface signal, sampled at 2.208 MHz. Mask segments above 1104 kHz
(the downstream stop band and every 1 MHz sliding window) lie past the
bench's Nyquist frequency and are not checked. Neither is the voiceband
+15 dBrn limit, which is measured in 600 Ω through the splitter.
"""
import math
import random

import annex_b
import dmt
import trellis
from bitloading import UNITY
from gdmt_training import (DOWN_PSD, DOWN_TONE_POWER, PILOT_LEVEL, TONE_HZ,
                           UP_PSD, UP_TONE_POWER, c_reverb_bins, pseudo_random, qam4_bins)

CLIP_LIMIT = 1e-7               # 7.13.1: 0.00001 % of the time.
GAUSS_CLIP_DB = 20 * math.log10(5.33)   # Crest factor clipped 1e-7 of the time (Gaussian).
TOLERANCE_DB = 0.01             # Bench rounding allowance on equality limits.


# Breakpoints (kHz, dBm/Hz) of Figures A.1-A.3 above the voiceband. Note 2
# of each figure: the breakpoints are exact and the slopes approximate, so
# the mask runs straight on a log-frequency scale between breakpoints.
MASKS = {
    "C": ((4, -92.5), (25.875, -36.5), (1104, -36.5), (3093, -90.0)),          # A.1
    "C-reduced-NEXT": ((4, -92.5), (80, -72.5), (138, -44.2), (1104, -36.5),   # A.2
                       (3093, -90.0)),
    "R": ((4, -92.5), (25.875, -34.5), (138, -34.5), (307, -90.0)),            # A.3
}


def mask(side, f_hz, reduced_next=False):
    """Peak PSD limit in dBm/Hz at f_hz (Figure A.1, A.2 or A.3).

    Returns None in the voiceband (0-4 kHz), which has a +15 dBrn power
    limit instead of a PSD. Figure A.2 is drawn -44.2 at 138 kHz and then
    -36.5 across the band; the step is a vertical edge.
    """
    f = f_hz / 1000
    if f <= 4:
        return None
    points = MASKS["C-reduced-NEXT" if side == "C" and reduced_next else side]
    for (f0, p0), (f1, p1) in zip(points, points[1:]):
        if f <= f1:
            if p0 == p1:
                return p0
            if side == "C" and reduced_next and f0 == 138:
                return -36.5                        # Passband after the 138 kHz edge.
            return p0 + (p1 - p0) * math.log(f / f0) / math.log(f1 / f0)
    return -90.0


class Rules:
    """The per-direction constants of A.1.2.3 (ATU-C) or A.2.4.3 (ATU-R)."""

    def __init__(self, side, n_pcb=0, reduced_next=False, annex="A"):
        self.annex = annex
        self.side, self.reduced_next = side, reduced_next
        self.n_pcb = n_pcb if side == "C" else 0
        down = side == "C"
        self.nominal = (DOWN_PSD if down else UP_PSD) - 2 * self.n_pcb   # dBm/Hz
        self.tone_dbm = self.nominal + 10 * math.log10(TONE_HZ)          # -3.65 / -1.65
        self.max_aggregate = (20.4 if down else 12.5) - 2 * self.n_pcb
        self.passband_peak = self.nominal + 3.5      # A.1.2.1 / A.2.4.1 ripple.
        self.band = (25.875e3, 1104e3) if down else (25.875e3, 138e3)
        if annex == "B":
            self.max_aggregate = (19.9 if down else 13.3) - 2 * self.n_pcb
            self.band = (138e3, 1104e3 if down else 276e3)
        self.ref_psd = DOWN_PSD if down else UP_PSD
        self.ref_power = DOWN_TONE_POWER if down else UP_TONE_POWER

    def dbm_hz(self, power):
        """PSD of one subcarrier carrying `power` (mean of x^2) in bench units."""
        if power <= 0:
            return -math.inf
        return self.ref_psd + 10 * math.log10(power / self.ref_power)

    def limit(self, k):
        f = k * TONE_HZ
        m = annex_b.mask(self.side, f) if self.annex == "B" else mask(self.side, f, self.reduced_next)
        if m is None:
            return None
        if self.band[0] <= f <= self.band[1]:
            m = min(m, self.passband_peak)
        return m


def gsync(table):
    """A.1.2.3.4: square root of mean gi² over the used subcarriers."""
    loaded = [e.gain for e in table if e.bits]
    return math.sqrt(sum(g*g for g in loaded) / len(loaded)) / UNITY if loaded else 1.0


def sync_bins(side, table, g_sync, annex="A"):
    """Sync symbol: the REVERB pattern on gi > 0 tones at the sync reference
    level (gsync), nothing on gi = 0 tones (A.1.2.3.4, A.2.4.3.4)."""
    pilot = annex_b.PILOT if annex == "B" else 64
    if side == "C":
        reverb = c_reverb_bins(1, pilot)
    else:
        # The negotiated table decides which tones are used, independently
        # of the bench's narrower training band.
        end = 64 if annex == "B" else 32
        reverb = qam4_bins(pseudo_random(2 * end, (5, 6), 6), range(1, end))
    return {k: z * g_sync for k, z in reverb.items() if table[k - 1].gain}


class TransmitMonitor:
    """Per-subcarrier power of the SHOWTIME data and sync symbols one ATU sends,
    and how often its samples reach a clip level."""

    def __init__(self, side, scale, n_pcb=0, clip_db=None, reduced_next=False, annex="A"):
        self.rules = Rules(side, n_pcb, reduced_next, annex)
        self.scale = scale
        self.data = {}
        self.data_symbols = 0
        self.sync = {}
        self.sync_symbols = 0
        self.table = None
        self.native_tx = None
        self.g_sync = None
        self._past_violations = {}
        self.clip_db = clip_db
        self.samples = self.clipped = 0
        self.square_sum = 0.0
        self.peak = 0.0

    def clip_level(self, table):
        """Clip amplitude for clip_db above the nominal data-symbol rms."""
        if self.clip_db is None:
            return None
        power = sum((self.scale * e.gain / UNITY) ** 2 for e in table if e.gain)
        return 10 ** (self.clip_db / 20) * math.sqrt(power)

    def _start_data(self, table):
        if self.table is not table and self.table != table:
            if self.table is not None:
                self._past_violations.update(dict.fromkeys(self._allocation_report()["violations"]))
            self.table = table
            self.data, self.sync = {}, {}
            self.native_tx = None
            self.data_symbols = self.sync_symbols = 0
        self.data_symbols += 1

    def data_symbol(self, bins, table, samples):
        self._start_data(table)
        return self._observe(bins, samples, self.data)

    def coded_symbol(self, frame, table, pilot):
        """Fast unclipped path; the caller checks native and clock availability."""
        self._start_data(table)
        if self.native_tx is None:
            self.native_tx = trellis.WaveformTransmitter(table, self.scale, pilot)
        samples = self.native_tx(frame)
        peak, squares = self.native_tx.stats
        self.peak = max(self.peak, peak)
        self.square_sum += squares
        self.samples += len(samples)
        return samples

    def sync_symbol(self, bins, samples):
        self.sync_symbols += 1
        return self._observe(bins, samples, self.sync)

    def _observe(self, bins, samples, power):
        level = self.clip_level(self.table) if self.table else None
        clipped = sum(abs(x) > level for x in samples) if level is not None else 0
        if clipped:
            samples = clip(samples, level)
            # A clipped waveform also carries distortion in unassigned bins.
            amplitudes = enumerate(dmt.analyse(samples[-dmt.N:])[1:dmt.N // 2], 1)
        else:
            amplitudes = ((k, self.scale * z) for k, z in bins.items())
        for k, z in amplitudes:
            power[k] = power.get(k, 0.0) + abs(z) ** 2 / 2
        if samples:
            self.peak = max(self.peak, abs(min(samples)), abs(max(samples)))
        self.square_sum += sum(x * x for x in samples)
        self.clipped += clipped
        self.samples += len(samples)
        return samples

    def psd(self, which="data"):
        acc, n = (self.data, self.data_symbols) if which == "data" else (self.sync, self.sync_symbols)
        if which == "data" and self.native_tx is not None:
            acc = dict(acc)
            for k in self.native_tx.loaded:
                acc[k] = acc.get(k, 0.0) + self.native_tx.power[k]
        return {k: self.rules.dbm_hz(p / n) for k, p in acc.items()} if n else {}

    def _allocation_report(self):
        r, table = self.rules, self.table
        data = self.psd("data")
        sync = self.psd("sync")
        dbm = lambda psds: (10 * math.log10(sum(10 ** ((p + 10 * math.log10(TONE_HZ)) / 10)
                                                for p in psds if p > -math.inf))
                            if any(p > -math.inf for p in psds) else -math.inf)
        loaded = [k for k, e in enumerate(table, 1) if e.bits]
        monitored = [k for k, e in enumerate(table, 1) if not e.bits and e.gain]
        silent = [k for k, e in enumerate(table, 1) if not e.gain]
        lowest = min(loaded) if loaded else 0
        reference = r.nominal + 20 * math.log10(self.g_sync or 1.0)
        violations = []

        def over(k, value, limit, rule):
            if value > limit + TOLERANCE_DB:
                violations.append(f"{rule}: tone {k} at {value:.2f} dBm/Hz > {limit:.2f}")

        for k in range(1, 256):                       # Figures A.1-A.3 and ripple.
            limit = r.limit(k)
            if limit is not None:
                over(k, data.get(k, -math.inf), limit, "mask")
                over(k, sync.get(k, -math.inf), limit, "mask (sync)")
        aggregate_a = dbm([data.get(k, -math.inf) for k in loaded])
        if loaded and aggregate_a > r.tone_dbm + 10 * math.log10(len(loaded)) + 0.7:
            violations.append(f"(a) bi>0 aggregate {aggregate_a:.2f} dBm")
        for k in monitored:                           # (b): REVERB1 level + 20log(gi).
            over(k, data.get(k, -math.inf), r.nominal + 20 * math.log10(table[k - 1].gain / UNITY),
                 "(b)")
        aggregate_b = dbm([data.get(k, -math.inf) for k in monitored])
        if monitored and aggregate_b > r.tone_dbm + 10 * math.log10(len(monitored)) + TOLERANCE_DB:
            violations.append(f"(b) bi=0 gi>0 aggregate {aggregate_b:.2f} dBm")
        for k in silent:                              # (c), for data and sync symbols.
            for name, psds in (("(c)", data), ("(c) sync", sync)):
                value = psds.get(k, -math.inf)
                if k < lowest and value > reference - 10:
                    violations.append(f"{name}: tone {k} not 10 dB below sync reference")
                elif k > lowest and value >= reference:
                    violations.append(f"{name}: tone {k} not below sync reference")
        if self.sync_symbols:
            for k, entry in enumerate(table, 1):
                actual = sync.get(k, -math.inf)
                if entry.gain and abs(actual - reference) > 0.06:
                    violations.append(f"sync: tone {k} at {actual:.2f}, reference {reference:.2f}")
        band = [k for k in range(1, 256) if r.band[0] <= k * TONE_HZ <= r.band[1]]
        aggregate = dbm([data.get(k, -math.inf) for k in band])
        if aggregate > r.max_aggregate + TOLERANCE_DB:
            violations.append(f"aggregate {aggregate:.2f} dBm > {r.max_aggregate}")
        return {
            "aggregate_dbm": round(aggregate, 2),
            "loaded_dbm": round(aggregate_a, 2),
            "nominal_psd": r.nominal,
            "sync_reference": round(reference, 2),
            "max_psd": round(max((v for v in data.values()), default=-math.inf), 2),
            "violations": violations,
        }

    def report(self):
        """Report the current allocation's PSD, plus violations and clipping across SHOWTIME."""
        if self.table is None:
            return {}
        out = self._allocation_report()
        violations = list(dict.fromkeys((*self._past_violations, *out["violations"])))
        rms = math.sqrt(self.square_sum / self.samples) if self.samples else 0.0
        clip_rate = self.clipped / self.samples if self.samples else 0.0
        if clip_rate > CLIP_LIMIT:
            violations.append(f"7.13.1: clipped {clip_rate:.2e} of samples")
        return {**out, "crest_db": round(20 * math.log10(self.peak / rms), 2) if rms else None,
                "clip_db": self.clip_db, "clip_rate": clip_rate, "violations": violations}


def clip(samples, level):
    return tuple(max(-level, min(level, x)) for x in samples)


def quantize(samples, level, bits):
    """A bits-wide D/A converter whose full scale is ±level: clip, then
    round to the nearest of 2**bits evenly spaced levels."""
    step = 2 * level / 2 ** bits
    top = 2 ** (bits - 1) - 1
    return tuple((max(-top - 1, min(top, math.floor(x / step))) + 0.5) * step for x in samples)


def mtpr(side, table, scale=None, clip_db=None, tones=None, seed=1, dac_bits=None):
    """7.13.2 MTPR test (Figure 7-21) on the transmitter's modulator.

    A comb of all used subcarriers, at their gi levels with random 4-QAM
    phases and no cyclic prefix (a repetitive signal), with one tone
    suppressed at a time. MTPR compares the power in a bin with its tone
    present to the power in that bin with its tone suppressed. With clip_db
    the samples are clipped at that many dB above the full comb's rms, as a D/A
    converter with too little headroom would; with dac_bits as well, the
    samples are quantized by a converter of that width with full scale at the
    clip level, adding its quantization noise to the floor. Returns
    {tone: (mtpr_db, required_db)}; required is max(3·b + 20, 38).
    """
    if scale is None:
        scale = 1 / 64 if side == "R" else PILOT_LEVEL / math.sqrt(2)
    rng = random.Random(seed)
    used = [k for k, e in enumerate(table, 1) if e.bits]
    comb = {k: complex(rng.choice((1, -1)), rng.choice((1, -1))) * table[k - 1].gain / UNITY
            for k in used}
    selected = used if tones is None else tuple(tones)
    if any(k not in comb for k in selected):
        raise ValueError("MTPR probes require loaded tones")
    full = dmt.synthesize(comb, scale)
    level = None
    if clip_db is not None:
        rms = math.sqrt(sum(x * x for x in full) / len(full))
        level = 10 ** (clip_db / 20) * rms
    elif dac_bits is not None:
        raise ValueError("a DAC model needs clip_db for its full scale")

    def convert(samples):
        if level is None:
            return samples
        return quantize(samples, level, dac_bits) if dac_bits else clip(samples, level)
    full = convert(full)
    reference = dmt.analyse(full)       # Figure 7-21's analyser, not the modem.
    out = {}
    for k in selected:
        bins = {i: z for i, z in comb.items() if i != k}
        samples = convert(dmt.synthesize(bins, scale))
        spectrum = dmt.analyse(samples)
        tone = abs(reference[k]) ** 2
        hole = abs(spectrum[k]) ** 2
        ratio = 10 * math.log10(tone / hole) if hole > tone * 1e-30 else 300.0
        out[k] = (round(ratio, 1), max(3 * table[k - 1].bits + 20, 38))
    return out
