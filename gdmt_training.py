"""G.992.1 Annex A transceiver training after a G.hs R-ACK2 selection."""
import argparse
from collections import deque, namedtuple
from functools import lru_cache
import math
import random

from ghs_negotiation import AnnexA
from ghs_pcm import simulate_negotiation

FS = 2_208_000
N = 512                  # One unprefixed DMT symbol, common waveform clock.
GRID = FS / N
PILOT_BIN = 64
C_QUIET = 128
R_WAIT = 128
PILOT_TAIL = 512
C_PILOT1_MAX = 4436
R_QUIET2_MAX = 8000
SEGUE = 10
R_REVERB2_DURATION = 1024    # Bench choice within the 1024-1056 of 10.5.5.
SEGUE_WAIT = 64              # Bench limit on the far SEGUE1 after our own.
SILENCE = (0.0,) * N
R_BINS = tuple(range(7, 32))   # Bench choice of usable upstream lower edge.
C_BINS = tuple(range(33, 256))  # Bench FDM choice: downstream above upstream.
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


def r_reverb_bins():
    return qam4_bins(pru(), R_BINS)


def c_reverb_bins():
    bins = qam4_bins(prd(), C_BINS)
    bins[PILOT_BIN] = complex(1, 1)  # Bits 129 and 130 are overwritten by {0,0}.
    return bins


def synthesize(bins, scale):
    # IDFT of conjugate-symmetric bins; apply one uniform scale for the bench.
    return tuple(scale * sum((z * complex(math.cos(math.tau * k * n / N),
                                          math.sin(math.tau * k * n / N))).real
                             for k, z in bins.items()) for n in range(N))


def cutback_gain(n_pcb):
    """Amplitude factor for a -2*nPCB dB downstream PSD reduction."""
    return 10 ** (-n_pcb / 10)


def c_pilot(n_pcb=0):
    level = PILOT_LEVEL * cutback_gain(n_pcb)
    return tuple(level * math.cos(math.tau * PILOT_BIN * n / N) for n in range(N))


def r_reverb():
    return synthesize(r_reverb_bins(), 1 / 64)


def r_segue():
    """10.7.1: tone-by-tone 180 degree reversal of R-REVERB1."""
    return tuple(-x for x in r_reverb())


@lru_cache(maxsize=None)
def c_reverb(n_pcb=0):
    """C-REVERB1 with every tone at the C-PILOT1 per-subcarrier level."""
    return synthesize(c_reverb_bins(), PILOT_LEVEL / math.sqrt(2) * cutback_gain(n_pcb))


@lru_cache(maxsize=None)
def c_segue(n_pcb=0):
    """10.6.1: C-REVERB1 with every tone except the pilot reversed."""
    bins = {k: (z if k == PILOT_BIN else -z) for k, z in c_reverb_bins().items()}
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
    def __init__(self, name):
        if name == "pilot":
            bins, self.need, self.windows, self.threshold = (PILOT_BIN,), 1, 4, 0.018
        elif name == "reverb":
            bins, self.need, self.windows, self.threshold = R_BINS[::3], 6, 3, 0.0018
        elif name == "c-reverb":
            # The pilot keeps running through C-REVERB1, so leave its bin out.
            bins, self.need, self.windows, self.threshold = C_BINS[::16], 6, 3, 0.006
        else:
            raise ValueError("unknown training detector")
        self.refs = [reference(k) for k in bins]
        self.run = 0
        self.power = 0.0
        self.is_pilot = name == "pilot"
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
        total = sum(x * x for x in samples) / N
        strong = sum(p >= self.threshold ** 2 / 2 for p in powers)
        valid = strong >= self.need
        if not self.is_pilot and max(powers) > 0.70 * self.power:
            valid = False  # A single interferer must not masquerade as REVERB.
        if self.is_pilot and self.power < 0.48 * total:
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


class Channel:
    def __init__(self, delay, gain, noise, seed):
        if delay < N:
            raise ValueError("minimum bench path delay is one block")
        self.queue = deque([0.0] * delay)
        self.rng = random.Random(seed)
        self.gain, self.noise = gain, noise

    def read(self):
        return [self.queue.popleft() for _ in range(N)]

    def write(self, samples):
        if self.noise:
            self.queue.extend(self.gain * x + self.rng.gauss(0, self.noise) for x in samples)
        else:
            self.queue.extend(self.gain * x for x in samples)


# Training schedules, in symbols from each side's synchronization point (10.4).
# The ATU-C counts from its R-REVERB1 acquisition timer, the ATU-R from the
# first symbol of R-REVERB1. C-ECT and R-ECT are vendor-defined: this FDM
# bench keeps only the pilot in C-ECT and sends nothing in R-ECT.
CENTRAL_SCHEDULE = ((512, "C-REVERB1", "reverb"), (1024, "C-PILOT2", "pilot"),
                    (4096, "C-ECT", "pilot"), (4608, "C-REVERB2", "reverb"),
                    (6144, "C-PILOT3", "pilot"), (6656, "C-REVERB3", "reverb"),
                    (7680, "C-SEGUE1", "segue"), (7690, "C-RATES1 boundary", None))
REMOTE_SCHEDULE = ((0, "R-REVERB1", "reverb"), (4096, "R-QUIET3", "quiet"),
                   (6144, "R-ECT", "quiet"), (6656, "R-REVERB2", "reverb"),
                   (6656 + R_REVERB2_DURATION, "R-SEGUE1", "segue"),
                   (6656 + R_REVERB2_DURATION + SEGUE, "R-REVERB3 boundary", None))


def train(selection, *, delay=774, reverse_delay=None, gain=1.0,
          reverse_gain=None, noise=0.0):
    """Run transceiver training from QUIET2 to the end of C-/R-SEGUE1.

    Both transceivers begin at the post-cleardown bench boundary. The paths
    carry waveform samples only. The central's 512-symbol timer starts on
    measured upstream acquisition, never on an event from the remote. Each
    side then follows its own schedule and detects the far SEGUE1 from the
    REVERB it has already received. All signals here have no cyclic prefix.
    """
    if selection & (AnnexA.R_ACK1 | AnnexA.R_ACK2) != AnnexA.R_ACK2:
        raise ValueError("only the R-ACK2 pilot sequence is modelled")
    up = Channel(delay, gain, noise, 15)
    down = Channel(delay if reverse_delay is None else reverse_delay,
                   gain if reverse_gain is None else reverse_gain, noise, 72)
    pilot_rx, reverb_rx, c_reverb_rx = Detector("pilot"), Detector("reverb"), Detector("c-reverb")
    up_meter, down_meter = ToneMeter(CUTBACK_BINS), ToneMeter(C_BINS[::16])
    remote_signals = {"reverb": r_reverb(), "segue": r_segue(), "quiet": SILENCE}
    central_signals = None
    remote_tx, central_tx = SILENCE, c_pilot()
    remote_start = reverb_seen = c_reverb_seen = n_pcb = upstream_dbm = None
    up_slicer = down_slicer = r_segue_seen = c_segue_seen = None
    remote_step = central_step = 0
    trace = [(0, "C-QUIET2"), (0, "R-QUIET2"), (C_QUIET, "C-PILOT1")]
    symbol = 0
    while (c_segue_seen is None or r_segue_seen is None
           or remote_step < len(REMOTE_SCHEDULE) or central_step < len(CENTRAL_SCHEDULE)):
        remote, central = down.read(), up.read()

        # ATU-R: detect C-PILOT1, then follow its own schedule from R-REVERB1.
        if remote_start is None:
            if pilot_rx.push(remote):
                trace.append((symbol, "detected C-PILOT1"))
                remote_start = symbol + R_WAIT
            elif symbol >= C_QUIET + R_QUIET2_MAX:
                raise RuntimeError("R-QUIET2 timed out before C-PILOT1 detection")
        elif symbol >= remote_start:
            r_elapsed = symbol - remote_start
            if remote_step < len(REMOTE_SCHEDULE) and r_elapsed == REMOTE_SCHEDULE[remote_step][0]:
                _, name, key = REMOTE_SCHEDULE[remote_step]
                trace.append((symbol, name))
                remote_tx = SILENCE if key is None else remote_signals[key]
                remote_step += 1
            if c_reverb_seen is None:
                if c_reverb_rx.push(remote):
                    c_reverb_seen = symbol
                    trace.append((symbol, "detected C-REVERB1"))
                elif r_elapsed >= REMOTE_SCHEDULE[1][0]:
                    raise RuntimeError("ATU-R did not acquire C-REVERB1 during R-REVERB1")
            elif symbol - c_reverb_seen < 256:
                down_meter.push(remote)  # Well inside C-REVERB1 at any delay.
            elif r_elapsed >= REMOTE_SCHEDULE[-3][0] and c_segue_seen is None:
                # From R-REVERB2 on, watch for the C-REVERB3 to C-SEGUE1 reversal.
                down_slicer = down_slicer or Slicer(C_BINS[::16], down_meter.mean())
                if down_slicer.score(remote) < -0.5:
                    c_segue_seen = symbol
                    trace.append((symbol, "detected C-SEGUE1"))
                elif r_elapsed > REMOTE_SCHEDULE[-1][0] + SEGUE_WAIT:
                    raise RuntimeError("ATU-R did not detect C-SEGUE1")

        # ATU-C: acquire R-REVERB1, measure for cut-back, then follow its schedule.
        if reverb_seen is None and symbol >= C_QUIET:
            if reverb_rx.push(central):
                reverb_seen = symbol
                trace.append((symbol, "detected R-REVERB1"))
            elif symbol >= C_QUIET + C_PILOT1_MAX:
                raise RuntimeError("C-PILOT1 timed out before R-REVERB1 acquisition")
        elif reverb_seen is not None:
            elapsed = symbol - reverb_seen
            if elapsed < CENTRAL_SCHEDULE[0][0]:
                up_meter.push(central)
            elif elapsed == CENTRAL_SCHEDULE[0][0]:
                upstream_dbm = UP_PSD + 10 * math.log10(TONE_HZ) + 10 * math.log10(
                    sum(up_meter.powers()) / UP_TONE_POWER)
                n_pcb = power_cutback(upstream_dbm)
                central_signals = {"reverb": c_reverb(n_pcb), "segue": c_segue(n_pcb),
                                   "pilot": c_pilot(n_pcb)}
            if central_step < len(CENTRAL_SCHEDULE) and elapsed == CENTRAL_SCHEDULE[central_step][0]:
                _, name, key = CENTRAL_SCHEDULE[central_step]
                trace.append((symbol, f"{name} (nPCB={n_pcb})" if central_step == 0 else name))
                central_tx = SILENCE if key is None else central_signals[key]
                central_step += 1
            if elapsed >= CENTRAL_SCHEDULE[-3][0] and r_segue_seen is None:
                # From C-REVERB3 on, watch for the R-REVERB2 to R-SEGUE1 reversal.
                up_slicer = up_slicer or Slicer(CUTBACK_BINS, up_meter.mean())
                if up_slicer.score(central) < -0.5:
                    r_segue_seen = symbol
                    trace.append((symbol, "detected R-SEGUE1"))
                elif elapsed > CENTRAL_SCHEDULE[-1][0] + SEGUE_WAIT:
                    raise RuntimeError("ATU-C did not detect R-SEGUE1")

        up.write(remote_tx)
        down.write(central_tx if symbol >= C_QUIET else SILENCE)
        symbol += 1

    mean_power = sum(down_meter.powers()) / len(down_meter.refs)
    downstream_psd = DOWN_PSD + 10 * math.log10(mean_power / DOWN_TONE_POWER)
    return sorted(trace, key=lambda e: e[0]), Measurements(upstream_dbm, n_pcb, downstream_psd)


def run(delay_samples=387, gain=1.0, noise=0.0, reverse_gain=None, reverse_delay=None):
    r, c = simulate_negotiation(delay_samples, gain, noise, reverse_gain, reverse_delay)
    if not (r.done and c.done and r.negotiation.selection == c.negotiation.selection):
        raise RuntimeError("no agreed post-cleardown handoff")
    # Start a separate 2.208 MS/s training epoch with equivalent path time.
    return train(c.negotiation.selection, delay=2 * delay_samples,
                 reverse_delay=None if reverse_delay is None else 2 * reverse_delay,
                 gain=gain, reverse_gain=reverse_gain, noise=noise)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--delay-samples", type=int, default=387, help="G.hs path samples")
    p.add_argument("--gain", type=float, default=1)
    p.add_argument("--noise", type=float, default=0)
    a = p.parse_args()
    try:
        trace, measured = run(a.delay_samples, a.gain, a.noise)
    except (ValueError, RuntimeError) as exc:
        p.exit(1, f"{exc}\n")
    print("Selected G.dmt Annex A / R-ACK2, cleardown complete")
    for symbol, state in trace:
        print(f"{symbol:4d} DMT symbols  {state}")
    print(f"Upstream power on subcarriers 7-18: {measured.upstream_dbm:.2f} dBm "
          f"(bench calibration), nPCB={measured.n_pcb}, "
          f"downstream PSD -{40 + 2 * measured.n_pcb} dBm/Hz")
    print(f"ATU-R received C-REVERB1 at {measured.downstream_psd:.2f} dBm/Hz")
