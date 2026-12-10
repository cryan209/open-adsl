"""G.992.1 Annex A training after a G.hs R-ACK2 selection, up to C-ECT."""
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
C_REVERB1_DURATION = 512
C_PILOT2_DURATION = 3072
R_REVERB_DURATION = 4096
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


@lru_cache(maxsize=None)
def c_reverb(n_pcb=0):
    """C-REVERB1 with every tone at the C-PILOT1 per-subcarrier level."""
    return synthesize(c_reverb_bins(), PILOT_LEVEL / math.sqrt(2) * cutback_gain(n_pcb))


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


def train(selection, *, delay=774, reverse_delay=None, gain=1.0,
          reverse_gain=None, noise=0.0):
    """Run training from QUIET2 to the C-ECT and R-QUIET3 boundaries.

    Both transceivers begin at the post-cleardown bench boundary. The paths
    carry waveform samples only. The central's 512-symbol timer starts on
    measured upstream acquisition, never on an event from the remote. Each
    side then counts symbols from its own reference point (10.4).
    """
    if selection & (AnnexA.R_ACK1 | AnnexA.R_ACK2) != AnnexA.R_ACK2:
        raise ValueError("only the R-ACK2 pilot sequence is modelled")
    up = Channel(delay, gain, noise, 15)
    down = Channel(delay if reverse_delay is None else reverse_delay,
                   gain if reverse_gain is None else reverse_gain, noise, 72)
    pilot_rx, reverb_rx, c_reverb_rx = Detector("pilot"), Detector("reverb"), Detector("c-reverb")
    up_meter, down_meter = ToneMeter(CUTBACK_BINS), ToneMeter(C_BINS[::16])
    reverb = r_reverb()
    central_tx = c_pilot()
    remote_start = reverb_seen = c_reverb_seen = n_pcb = upstream_dbm = None
    remote_done = central_done = False
    trace = [(0, "C-QUIET2"), (0, "R-QUIET2"), (C_QUIET, "C-PILOT1")]
    symbol = 0
    while not (remote_done and central_done):
        remote, central = down.read(), up.read()

        # ATU-R: detect C-PILOT1, send R-REVERB1, then follow its own count.
        if remote_start is None:
            if pilot_rx.push(remote):
                trace.append((symbol, "detected C-PILOT1"))
                remote_start = symbol + R_WAIT
        elif symbol >= remote_start and not remote_done:
            if symbol == remote_start:
                trace.append((symbol, "R-REVERB1"))
            if symbol == remote_start + R_REVERB_DURATION:
                trace.append((symbol, "R-QUIET3"))
                remote_done = True
            elif c_reverb_seen is None:
                if c_reverb_rx.push(remote):
                    c_reverb_seen = symbol
                    trace.append((symbol, "detected C-REVERB1"))
            elif symbol < c_reverb_seen + C_REVERB1_DURATION // 2:
                down_meter.push(remote)  # Well inside C-REVERB1 at any delay.
        if remote_start is None and symbol >= C_QUIET + 8000:
            raise RuntimeError("R-QUIET2 timed out before C-PILOT1 detection")

        # ATU-C: acquire R-REVERB1, measure for cut-back, then count symbols.
        if reverb_seen is None and symbol >= C_QUIET:
            if reverb_rx.push(central):
                reverb_seen = symbol
                trace.append((symbol, "detected R-REVERB1"))
            elif symbol >= C_QUIET + C_PILOT1_MAX:
                raise RuntimeError("C-PILOT1 timed out before R-REVERB1 acquisition")
        elif reverb_seen is not None:
            elapsed = symbol - reverb_seen
            if elapsed < PILOT_TAIL:
                up_meter.push(central)
            elif elapsed == PILOT_TAIL:
                upstream_dbm = UP_PSD + 10 * math.log10(TONE_HZ) + 10 * math.log10(
                    sum(up_meter.powers()) / UP_TONE_POWER)
                n_pcb = power_cutback(upstream_dbm)
                trace.append((symbol, f"C-REVERB1 (nPCB={n_pcb})"))
                central_tx = c_reverb(n_pcb)
            elif elapsed == PILOT_TAIL + C_REVERB1_DURATION:
                trace.append((symbol, "C-PILOT2"))
                central_tx = c_pilot(n_pcb)
            elif elapsed == PILOT_TAIL + C_REVERB1_DURATION + C_PILOT2_DURATION:
                trace.append((symbol, "C-ECT boundary"))
                central_done = True
                central_tx = SILENCE  # The bench does not define C-ECT.

        remote_on = remote_start is not None and remote_start <= symbol and not remote_done
        up.write(reverb if remote_on else SILENCE)
        down.write(central_tx if symbol >= C_QUIET else SILENCE)
        symbol += 1

    if c_reverb_seen is None or not down_meter.blocks:
        raise RuntimeError("ATU-R did not acquire C-REVERB1 during R-REVERB1")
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
