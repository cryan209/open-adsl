"""G.992.1 Annex A and B training signals, detectors and the training-only run."""
import argparse
from collections import deque, namedtuple
from functools import lru_cache
import math

import annex_b
import dmt

FS = 2_208_000
N = 512                  # One unprefixed DMT symbol, common waveform clock.
GRID = FS / N
PILOT_BIN = 64
C_QUIET = 128
R_WAIT = 128
C_PILOT1_MAX = 4436
R_QUIET2_MAX = 8000
SEGUE = 10
R_REVERB2_DURATION = 1024    # Bench choice within the 1024-1056 of 10.5.5.
SEGUE_WAIT = 64              # Bench limit on the far SEGUE1 after our own.
SILENCE = (0.0,) * N
R_BINS = tuple(range(7, 32))   # Bench choice of usable upstream lower edge.
C_BINS = tuple(range(33, 256))  # Bench FDM choice: downstream above upstream.
C_LOW_FDM, C_LOW_OVERLAP = 33, 7   # Lowest downstream tone without / with echo cancelling.
CUTBACK_BINS = tuple(range(7, 19))  # A.3.1 measures subcarriers 7-18.
PILOT_LEVEL = 0.25            # Normalised digital units; not a physical PSD.

# Bench level calibration. Each transceiver maps its digital units to dBm
# with the nominal level of the signal it expects: an R-REVERB1 tone is
# -38 dBm/Hz (-1.65 dBm in one subcarrier), a downstream tone at PILOT_LEVEL
# is -40 dBm/Hz. A unity path gain is therefore a lossless loop.
TONE_HZ = 4312.5
UP_PSD, DOWN_PSD = -38.0, -40.0
UP_TONE_POWER = abs(complex(1, 1) / 64) ** 2 / 2
DOWN_TONE_POWER = PILOT_LEVEL ** 2 / 2

Measurements = namedtuple("Measurements", "upstream_dbm n_pcb downstream_psd")


def pseudo_random(length, taps, seed_bits):
    """Shared PRU/PRD generator: d_n = 1 for the seed, then d_n-a XOR d_n-b."""
    a, b = taps
    bits = [1] * seed_bits
    for i in range(seed_bits, length):
        bits.append(bits[i - a] ^ bits[i - b])
    return tuple(bits)


def pru():
    """Annex A A.3.5 PRU, in order of transmission."""
    return pseudo_random(64, (5, 6), 6)


def prd():
    """Section 7.11.3 / 10.4.5 PRD, in order of transmission."""
    return pseudo_random(512, (4, 9), 9)


def qam4_bins(bits, bins):
    """Table 7-13: bit pair i (after the DC/Nyquist pair) sets X_i, Y_i."""
    return {k: complex(1 - 2 * bits[2 * k], 1 - 2 * bits[2 * k + 1]) for k in bins}


def r_reverb_bins(annex="A"):
    if annex == "B":
        return qam4_bins(pseudo_random(128, (5, 6), 6), annex_b.UPSTREAM)
    return qam4_bins(pru(), R_BINS)


def c_reverb_bins(low=C_LOW_FDM, pilot=PILOT_BIN):
    """C-REVERB tones i..255 (A.1.2.3.1; i is vendor discretionary)."""
    bins = qam4_bins(prd(), range(low, 256))
    bins[pilot] = complex(1, 1)
    return bins


def synthesize(bins, scale):
    """IDFT of conjugate-symmetric bins with one uniform bench scale."""
    return dmt.synthesize(bins, scale)


def cutback_gain(n_pcb):
    """Amplitude factor for a -2*nPCB dB downstream PSD reduction."""
    return 10 ** (-n_pcb / 10)


def c_pilot(n_pcb=0, pilot=PILOT_BIN):
    level = PILOT_LEVEL * cutback_gain(n_pcb)
    return tuple(level * math.cos(math.tau * pilot * n / N) for n in range(N))


def r_reverb(annex="A"):
    return synthesize(r_reverb_bins(annex), 1 / 64)


def r_segue(annex="A"):
    """10.7.1: tone-by-tone 180 degree reversal of R-REVERB1."""
    return tuple(-x for x in r_reverb(annex))


@lru_cache(maxsize=None)
def c_reverb(n_pcb=0, low=C_LOW_FDM, pilot=PILOT_BIN):
    """C-REVERB1 with every tone at the C-PILOT1 per-subcarrier level."""
    return synthesize(c_reverb_bins(low, pilot), PILOT_LEVEL / math.sqrt(2) * cutback_gain(n_pcb))


@lru_cache(maxsize=None)
def c_segue(n_pcb=0, low=C_LOW_FDM, pilot=PILOT_BIN):
    """10.6.1: C-REVERB1 with every tone except the pilot reversed."""
    bins = {k: (z if k == pilot else -z) for k, z in c_reverb_bins(low, pilot).items()}
    return synthesize(bins, PILOT_LEVEL / math.sqrt(2) * cutback_gain(n_pcb))


def power_cutback(upstream_dbm):
    """Table A.1: nPCB from total upstream power on subcarriers 7-18."""
    if upstream_dbm < 3:
        return 0
    return min(6, math.floor(upstream_dbm - 3) + 1)


def reference(k):
    return tuple(complex(math.cos(-math.tau * k * n / N),
                         math.sin(-math.tau * k * n / N)) for n in range(N))


def coefficient(samples, refs):
    return 2 / N * sum(x * y for x, y in zip(samples, refs))


class Detector:
    """Bench acquisition at nominal clocks, tolerant of fractional-symbol delay."""
    def __init__(self, name, annex="A"):
        pilot = annex_b.PILOT if annex == "B" else PILOT_BIN
        upstream = annex_b.UPSTREAM if annex == "B" else R_BINS
        downstream = annex_b.DOWNSTREAM if annex == "B" else C_BINS
        if name == "pilot":
            bins, self.need, self.windows, self.threshold = (pilot,), 1, 4, 0.018
        elif name == "reverb":
            bins, self.need, self.windows, self.threshold = upstream[::3], 6, 3, 0.0018
        elif name == "c-reverb":
            # The pilot keeps running through C-REVERB1, so leave its bin out.
            bins, self.need, self.windows, self.threshold = downstream[::16], 6, 3, 0.006
        else:
            raise ValueError("unknown training detector")
        self.refs = [reference(k) for k in bins]
        self.run = 0
        self.power = 0.0
        self.is_pilot = name == "pilot"
        # Bins around the pilot: it must stand out of the noise near it.
        self.near = [reference(k) for k in range(pilot - 8, pilot + 9)
                     if k != pilot] if self.is_pilot else []
        self.vectors = deque(maxlen=4)

    def push(self, samples):
        if len(samples) != N:
            raise ValueError("expected one 512-sample block")
        vec = [coefficient(samples, refs) for refs in self.refs]
        if not self.is_pilot:
            # REVERB signals repeat the same unprefixed symbol. At nominal
            # clocks aligned, delayed windows rotate each tone by a fixed phase.
            self.vectors.append(vec)
            if len(self.vectors) < self.vectors.maxlen:
                return False
            averaged = [sum(tone) / 4 for tone in zip(*self.vectors)]
            coherent = sum(abs(x) ** 2 for x in averaged)
            instantaneous = sum(abs(x) ** 2 for row in self.vectors for x in row) / 4
            if coherent < 0.57 * instantaneous or not instantaneous:
                self.run = 0
                return False
            vec = averaged
        powers = [abs(value) ** 2 / 2 for value in vec]
        self.power = sum(powers)
        strong = sum(p >= self.threshold ** 2 / 2 for p in powers)
        valid = strong >= self.need
        if not self.is_pilot and max(powers) > 0.70 * self.power:
            valid = False  # A single interferer must not masquerade as REVERB.
        if self.is_pilot and valid:
            near = sum(abs(coefficient(samples, refs)) ** 2 / 2 for refs in self.near)
            if self.power < 0.48 * (self.power + near):
                valid = False  # An isolated pilot, not unrelated wideband noise.
        self.run = self.run + 1 if valid else 0
        return self.run >= self.windows


class ToneMeter:
    """Coherent per-tone averaging of a periodic training signal.

    The repeating symbol has no cyclic prefix and both ends use nominal
    clocks, so each tone keeps a fixed phase from block to block and noise
    averages out of the complex mean.
    """
    def __init__(self, bins):
        self.refs = [reference(k) for k in bins]
        self.sums = [0j] * len(bins)
        self.blocks = 0

    def push(self, samples):
        for i, refs in enumerate(self.refs):
            self.sums[i] += coefficient(samples, refs)
        self.blocks += 1

    def powers(self):
        return [abs(s / self.blocks) ** 2 / 2 for s in self.sums]

    def mean(self):
        return [s / self.blocks for s in self.sums]


class Slicer:
    """Classify one block as REVERB (+1), SEGUE (-1) or neither (near 0).

    The reference is the received REVERB tone vector, so it already holds
    the path gain, sign and fractional delay. A block straddling a
    REVERB/SEGUE edge scores between the two.
    """
    def __init__(self, bins, reference_vector):
        self.refs = [reference(k) for k in bins]
        self.ref = reference_vector
        self.norm = sum(abs(r) ** 2 for r in reference_vector)
        if not self.norm:
            raise ValueError("empty REVERB reference")

    def score(self, samples):
        return sum((coefficient(samples, refs) * r.conjugate()).real
                   for refs, r in zip(self.refs, self.ref)) / self.norm


def train(selection, *, delay=774, reverse_delay=None, gain=1.0,
          reverse_gain=None, noise=0.0, clock_ppm=0.0):
    """Run transceiver training from QUIET2 to the end of C-/R-SEGUE1.

    Both transceivers begin at the post-cleardown bench boundary. The paths
    carry waveform samples only. The central's 512-symbol timer starts on
    measured upstream acquisition, never on an event from the remote. Each
    side then follows its own schedule and detects the far SEGUE1 from the
    REVERB it has already received. All signals here have no cyclic prefix.
    Returns the trace in 512-sample symbols and the cut-back measurements.
    """
    from gdmt_init import Profile, initialize
    result = initialize(selection, delay=delay, reverse_delay=reverse_delay, gain=gain,
                        reverse_gain=reverse_gain, noise=noise, until="training",
                        profile=Profile(clock_ppm=clock_ppm))
    return training_trace(result)


def training_trace(result):
    names = {"C-RATES1": "C-RATES1 boundary", "R-REVERB3": "R-REVERB3 boundary"}
    trace = [(sample // N, names.get(name, name)) for sample, name in result.trace
             if not name.startswith("aligned")]
    return trace, result.measurements


def run(delay_samples=387, gain=1.0, noise=0.0, reverse_gain=None, reverse_delay=None,
        *, clock_ppm=0.0):
    from gdmt_init import Profile, run as initialize_from_ghs
    result = initialize_from_ghs(delay_samples, gain, noise, reverse_gain, reverse_delay,
                                 profile=Profile(clock_ppm=clock_ppm), until="training")
    return training_trace(result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--delay-samples", type=int, default=387, help="G.hs path samples")
    p.add_argument("--gain", type=float, default=1)
    p.add_argument("--noise", type=float, default=0)
    p.add_argument("--clock-ppm", type=float, default=0.0,
                   help="ATU-R sample-clock offset relative to ATU-C (±100 ppm)")
    a = p.parse_args()
    try:
        trace, measured = run(a.delay_samples, a.gain, a.noise, clock_ppm=a.clock_ppm)
    except (ValueError, RuntimeError) as exc:
        p.exit(1, f"{exc}\n")
    print("Selected G.dmt Annex A / R-ACK2, cleardown complete")
    for symbol, state in trace:
        print(f"{symbol:4d} DMT symbols  {state}")
    print(f"Upstream power on subcarriers 7-18: {measured.upstream_dbm:.2f} dBm "
          f"(bench calibration), nPCB={measured.n_pcb}, "
          f"downstream PSD -{40 + 2 * measured.n_pcb} dBm/Hz")
    print(f"ATU-R received C-REVERB1 at {measured.downstream_psd:.2f} dBm/Hz")
