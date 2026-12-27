"""G.992.1 Annex A/B initialization from G.hs cleardown to SHOWTIME (§§10.4-10.9).

The ATU-C and ATU-R are independent state machines joined only by sampled
waveforms. Each has a transmitter that emits one DMT symbol at a time and a
receiver that consumes its own input stream at its own framing: 512-sample
blocks before the cyclic prefix, then prefixed 544-sample symbols aligned to
the far transmitter's symbol boundary, which it recovers from the REVERB
phase slope and the SEGUE1 reversal. Neither side reads the other's state.
"""
from array import array
import argparse
import cmath
import ctypes
from collections import deque
from dataclasses import dataclass, field, replace
from functools import lru_cache
import math
import random

import annex_b
import aal5
import atm
import bitloading
import clock_recovery
import dmt
import echo_cancel
import gdmt_data
import maintenance
import phy
import psd
import stm
import trellis
from lifecycle import TRAIN_TRIES
from dmt import CP, N, SYMBOL, WINDOW, rotation, spectrum, synthesize, with_prefix
from gdmt_messages import (C_MSG1, C_MSG2, C_MSG_CARRIERS, C_MSG_RA, FAIL, PREFIX,
                           R_MSG1, R_MSG2, R_MSG_CARRIERS, R_MSG_RA, Latency, MessageError,
                           NO_SELECTION, RateOption, bits_of, bits_to_bytes, bytes_to_bits,
                           check_crc, decode_c_rates, decode_r_rates1, encode_c_rates,
                           encode_r_rates1, half_db, parse_pattern, prefixed, select_pattern,
                           value_of, with_crc)
from gdmt_training import (C_BINS, C_LOW_FDM, C_LOW_OVERLAP, C_PILOT1_MAX, C_QUIET, CUTBACK_BINS, FS, R_QUIET2_MAX,
                           R_REVERB2_DURATION, R_WAIT, DOWN_PSD, DOWN_TONE_POWER, PILOT_BIN,
                           PILOT_LEVEL, R_BINS, SEGUE, SEGUE_WAIT, SILENCE, TONE_HZ, UP_PSD,
                           UP_TONE_POWER, Detector, Measurements, c_pilot, c_reverb,
                           c_reverb_bins, c_segue, cutback_gain, power_cutback, prd, pru,
                           qam4_bins, r_reverb, r_reverb_bins, r_segue)
from ghs_negotiation import AnnexA

C_PILOT1A_MAX = 4000         # 10.4.3
MEDLEY = 16384               # 10.6.6, 10.7.8
R_REVERB3_MAX = 4000         # 10.7.2
C_REVERB4_MAX = 6000         # 10.8.1
REVERB_WAIT_MAX = 4000       # C-REVERB-RA, C-REVERB5, R-REVERB-RA/5/6
SHOWTIME_WATCH = 4000        # Bench limit on R-SEGUE5 after C-SEGUE3.
MEDLEY_WINDOW = 512          # Bench: MEDLEY symbols each receiver averages.
IN_BAND_SNR = 10.0           # Bench: unloaded tones above this keep unity gain.
UP_MAX_POWER = 12.5          # A.3.2, dBm
DOWN_MAX_POWER = 20.3        # A.3.3, dBm before power cut-back
QUIET_CP = (0.0,) * SYMBOL
EC_MARGIN, EC_BLOCKS = 64, 8    # Echo canceller training window inside C-ECT / R-ECT.
BENCH_VENDOR_ID = b"\xff\xffOADS\x00\x01"   # Not a registered G.994.1 vendor ID.

C_SCHEDULE = ((512, "C-REVERB1", "reverb"), (1024, "C-PILOT2", "pilot"),
              (4096, "C-ECT", "pilot"), (4608, "C-REVERB2", "reverb"),
              (6144, "C-PILOT3", "pilot"), (6656, "C-REVERB3", "reverb"),
              (7680, "C-SEGUE1", "segue"), (7690, None, None))
R_SCHEDULE = ((0, "R-REVERB1", "reverb"), (4096, "R-QUIET3", "quiet"),
              (6144, "R-ECT", "quiet"), (6656, "R-REVERB2", "reverb"),
              (6656 + R_REVERB2_DURATION, "R-SEGUE1", "segue"),
              (6656 + R_REVERB2_DURATION + SEGUE, None, None))


class InitReset(RuntimeError):
    """Initialization fell back to C-SILENT1 or R-SILENT0 (10.1.4)."""


# --- Bench configuration -----------------------------------------------------

def remote_registers(down, up, attenuation, margin):
    """Table 9-3 register bank for the selected pair of rate options."""
    config = []
    for i in range(7):
        config += [down.bf[i], down.bi[i]]
    config.append(0)
    for i in range(7, 10):
        config += [up.bf[i], up.bi[i]]
    config.append(0)
    for latency in (down.down, up.up):
        config += [latency.rsf, latency.rsi, latency.s, latency.depth]
    return {
        0: BENCH_VENDOR_ID, 1: b"\x00", 2: b"OPEN-ADSL-BENCH".ljust(32, b" "),
        3: b"\x00", 4: bytes(4), 5: bytes(4),
        6: bytes([min(127, half_db(attenuation, 7))]),
        7: bytes([max(-128, min(127, round(2 * margin))) & 0xFF]),
        8: bytes(min(255, v) for v in config)}


def option(as0, ls0, down=Latency(rsi=16, depth=32), up=Latency(rsi=8, depth=8), fast=False):
    """A single-latency option: AS0 downstream and LS0 upstream.

    Both go in the interleaved buffer, or the fast buffer with fast=True
    (then RSF comes from `down` and `up`).
    """
    rows = [0] * 10
    rows[0], rows[7] = as0, ls0
    if fast:
        return RateOption(bf=tuple(rows), down=down, up=up)
    return RateOption(bi=tuple(rows), down=down, up=up)


def dual(as0, as1, ls0, ls1, down=Latency(rsf=4, rsi=16, depth=32),
         up=Latency(rsf=2, rsi=8, depth=8)):
    """A dual-latency option: AS0 and LS0 fast, AS1 and LS1 interleaved."""
    bf, bi = [0] * 10, [0] * 10
    bf[0], bi[1], bf[7], bi[8] = as0, as1, ls0, ls1
    return RateOption(bf=tuple(bf), bi=tuple(bi), down=down, up=up)


def scaled(template, budgets, mode, half=False):
    """Option with the template's channel split and latency in `budgets` bits.

    `budgets` maps direction to data bits per symbol. Parity is trimmed to
    at most a quarter of a small symbol. S is halved while an S-frame RS
    codeword would exceed 255 bytes; past that, with `half`, downstream
    AS0 uses S = 1/2 (7.6.4). Returns None if nothing fits.
    """
    rows = {"bf": list(template.bf), "bi": list(template.bi)}
    latencies = {}
    for direction in ("down", "up"):
        latency = getattr(template, direction)
        cap = 2 * (int(budgets[direction] // 8) // 8)
        latencies[direction] = Latency(min(latency.rsf, cap), min(latency.rsi, cap),
                                       latency.s, latency.depth)
    for direction, span in (("down", range(0, 7)), ("up", range(7, 10))):
        total = int(budgets[direction] // 8)
        c_channel = 4 if direction == "down" else 7      # LS0: 255 is the 16 kbit/s C-channel.
        cells = [(name, i) for name in ("bf", "bi") for i in span
                 if rows[name][i] and not (i == c_channel and rows[name][i] == 255)]
        weights = [rows[name][i] for name, i in cells]
        for payload in range(min(total, 2 * 511), len(cells) - 1, -1):
            # Largest-remainder split of `payload` bytes, at least 1 per channel.
            shares = [max(1, payload * w // sum(weights)) for w in weights]
            order = sorted(range(len(cells)), key=lambda j: -(payload * weights[j] % sum(weights)))
            for j in order[:max(0, payload - sum(shares))]:
                shares[j] += 1
            for (name, i), share in zip(cells, shares):
                rows[name][i] = share
            trial = _fit_s(rows, latencies, direction, mode, half and direction == "down")
            if trial and trial.bits(direction, mode) <= budgets[direction]:
                break
        else:
            return None
    return RateOption(tuple(rows["bf"]), tuple(rows["bi"]), latencies["down"], latencies["up"])


def _fit_s(rows, latencies, direction, mode, half=False):
    """Option for `rows` with the largest S <= the template's that frames.

    With `half`, S = 1/2 is the last resort, with RSI rounded up to even.
    """
    latency = latencies[direction]
    tries = []
    s = max(1, latency.s)
    while s >= 1:
        tries.append((s, latency.rsi))
        s //= 2
    if half:
        tries.append((0, latency.rsi + latency.rsi % 2))
    for s, rsi in tries:
        latencies[direction] = Latency(latency.rsf, min(63, rsi), s, latency.depth)
        try:
            trial = RateOption(tuple(rows["bf"]), tuple(rows["bi"]), latencies["down"],
                               latencies["up"])
            trial.framing(direction, mode)
            return trial
        except ValueError:
            continue
    latencies[direction] = latency
    return None


@dataclass(frozen=True)
class Profile:
    """Bench policy for the choices G.992.1 leaves to each transceiver."""
    c_rates1: tuple = (option(192, 24), option(128, 16), option(64, 8), option(32, 4))
    down_margin: int = 6          # C-MSG1 / C-MSG-RA bits 47-44.
    up_margin: int = 6            # ATU-C's own upstream target.
    min_margin: int = 0           # C-MSG-RA steady-state minimum.
    max_margin: int = 31          # C-MSG-RA maximum.
    n_down_max: int = 15          # C-MSG1 bits 3-0.
    n_up_max: int = 15            # R-MSG1 bits 3-0.
    c_framing: int = 3            # C-MSG1 bits 10-9: ATU-C framing structure.
    r_framing: int = 3            # R-MSG1 bits 10-9; the lower of the two is used.
    c_trellis: bool = True        # C-MSG1 bit 17.
    r_trellis: bool = True        # R-MSG1 bit 17; used only if both are set.
    r_dual: tuple = (True, True)  # R-MSG1 bits 13, 12: dual latency down, up.
    c_half_s: bool = False        # ATU-C supports S = 1/2 downstream (7.6.4, optional).
    r_half_s: bool = False        # R-MSG1 bit 14: ATU-R supports S = 1/2.
    ra_fractions: tuple = (1.0, 0.875, 0.75, 0.5)
    fixed_rates: bool = False         # Offer C-RATES1 unscaled in C-RATES-RA (as for STM).
    faults: frozenset = frozenset()   # Message names whose first bit is flipped.
    showtime_superframes: int = 3     # SHOWTIME superframes each receiver checks.
    eoc_script: tuple = ()            # ATU-C EOC procedures (oam.EocMaster).
    r_power_loss: int = None          # ATU-R transmit superframe of a loss of power.
    crc_fault: str = ""              # Invert the first populated SHOWTIME CRC.
    interference: tuple = ()          # Bench faults: (direction, superframe, bin, amplitude).
    outage: tuple = ()                # Bench faults: (direction, superframe, superframes).
    sync_outage: tuple = ()           # Same format, blanks only the sync symbols.
    impulses: tuple = ()              # (direction, superframe, sample offset, ((bin, coefficient), ...)).
    bit_swap: bool = True             # Receivers request bit swaps (11.2).
    stm_rates: tuple = ()             # STM: (direction, channel, kbit/s); others nominal.
    ntr_ppm: float = None             # ATU-C transports an NTR this far from its LTR.
    r_ntr: bool = True                # R-MSG1 bit 11: ATU-R reconstructs the NTR.
    tx_clip_db: float = None          # Bench D/A headroom: clip this far above data rms (7.13).
    rs_coding_gain_db: tuple = (0.0, 0.0)   # Loading credit (down, up) for the RS code.
    c_reduced_next: bool = False      # Check downstream against Figure A.2 (A.1.3).
    hybrid_echo: tuple = ()           # Bench near-end echo: ((delay samples, gain), ...) each side.
    c_echo_canceller: bool = False    # ATU-C cancels echo and overlaps downstream (10.1.2).
    r_echo_canceller: bool = False    # ATU-R cancels echo (C-MSG1/R-MSG1 bit 16, 10.6.4/10.7.6).
    c_clear_eoc: tuple = ()           # G.997.1 OAM frames the ATU-C sends over the clear EOC.
    r_clear_eoc: tuple = ()           # ... and the ATU-R (with EOC-Clear negotiated).
    clock_ppm: float = 0.0            # Free-running ATU-R sample clock relative to ATU-C.
    clock_recovery: bool = True       # False for a free-running control run.
    clock_start: str = "acquisition" # Apply drift from startup, or just during SHOWTIME.
    annex: str = "A"                 # G.dmt band plan after the G.hs handoff.
    ar7_up_descrambler_state: int = 0  # Explicit startup history for the AR7 firmware bench.
    atm_up_offset: int = 0           # Simulate loss of T-R byte alignment in framing mode 0.
    aal5_down: tuple = None          # Optional packets on the first downstream bearer (0/35).
    aal5_up: tuple = None            # Optional packets on the first upstream bearer (0/36).
    aal5_vci: int = None             # Override both first-bearer packet VCIs; VPI stays zero.


# --- Prefixed signals --------------------------------------------------------

def _scale_down(n_pcb):
    return PILOT_LEVEL / math.sqrt(2) * cutback_gain(n_pcb)


@lru_cache(maxsize=None)
def down_signal(kind, n_pcb, low=C_LOW_FDM, pilot=PILOT_BIN):
    return with_prefix({"reverb": c_reverb, "segue": c_segue}[kind](n_pcb, low, pilot))


@lru_cache(maxsize=None)
def up_signal(kind, annex="A"):
    return with_prefix({"reverb": r_reverb, "segue": r_segue}[kind](annex))


@lru_cache(maxsize=None)
def _prd_period():
    return prd()[:511]


@lru_cache(maxsize=None)
def _pru_period():
    return pru()[:63]


@lru_cache(maxsize=1024)
def medley_bins(direction, index, low=C_LOW_FDM, annex="A"):
    """10.6.6 / 10.7.8: the PRD or PRU stream continues across symbols.
    Downstream tones run from `low` (the lowest transmitted tone) to 255."""
    if direction == "down":
        period, width, bins = _prd_period(), N, range(low, 256)
    elif annex == "B":
        period, width, bins = _pru_period(), 128, annex_b.UPSTREAM
    else:
        period, width, bins = _pru_period(), 64, R_BINS
    start = width * index % len(period)
    bits = [period[(start + i) % len(period)] for i in range(width)]
    out = qam4_bins(bits, bins)
    if direction == "down":
        out[annex_b.PILOT if annex == "B" else PILOT_BIN] = complex(1, 1)
    return out


def c_medley(index, n_pcb, low=C_LOW_FDM, annex="A"):
    """C-MEDLEY symbol `index`; the PRD repeats every 511 symbols."""
    return _medley("down", index % 511, n_pcb, low, annex)


def r_medley(index, annex="A"):
    """R-MEDLEY symbol `index`; the PRU repeats every 63 symbols."""
    return _medley("up", index % 63, None, None, annex)


@lru_cache(maxsize=None)
def _medley(direction, index, n_pcb, low, annex):
    scale = _scale_down(n_pcb) if direction == "down" else 1 / 64
    bins = medley_bins(direction, index, low, annex)
    return with_prefix(synthesize(bins, scale))


def byte_bins(value, carriers):
    """10.8.9: two bits per carrier, LSBs on n1 and n2, Table 7-13 labelling."""
    bins = {}
    for i in range(4):
        x, y = (value >> 2 * i) & 1, (value >> 2 * i + 1) & 1
        for base in carriers:
            bins[base + i] = complex(1 - 2 * x, 1 - 2 * y)
    return bins


@lru_cache(maxsize=None)
def c_byte(value, n_pcb, annex="A"):
    bins = byte_bins(value, annex_b.C_MSG if annex == "B" else C_MSG_CARRIERS)
    bins[annex_b.PILOT if annex == "B" else PILOT_BIN] = complex(1, 1)
    return with_prefix(synthesize(bins, _scale_down(n_pcb)))


@lru_cache(maxsize=None)
def r_byte(value, annex="A"):
    return with_prefix(synthesize(byte_bins(value, annex_b.R_MSG if annex == "B" else R_MSG_CARRIERS), 1 / 64))


# --- Waveform path -----------------------------------------------------------

class _ClockedSources(ctypes.Structure):
    """native/src/adsl.rs Sources: the waveforms a clocked read samples."""
    _fields_ = [("count", ctypes.c_size_t)] + [
        (name, ctypes.c_void_p) for name in ("start", "length", "grid", "clip")]


class Link:
    """One direction of the loop: integer delay, flat gain and white noise.

    Noise is drawn only for samples a receiver reads; skipped samples are
    never observed, so the statistics of what is observed are unchanged.
    """
    def __init__(self, delay, gain, noise, seed):
        if delay < 0:
            raise ValueError("negative path delay")
        self.buf = [0.0] * delay
        self.pos = 0
        self.taken = 0              # Absolute index of the next sample.
        self.rng = random.Random(seed)
        self.gain, self.noise = gain, noise
        self.tones = []             # (start sample, bin, amplitude) interferers.
        self.outages = []           # (start sample, end sample) with no signal.
        self.sampler = None
        self.clock_training = False
        self.line_noise = ()        # ((bin, sigma), ...): per-tone noise, see set_line_noise.
        self.agc = 1.0              # Receiver gain stage ahead of the detectors.
        self.impulses = []          # (sample time, {bin: coefficient}) still to come.
        self._last_waveform = None
        self._waveforms = deque()

    def add_tone(self, start, bin_, amplitude):
        """Bench fault: a sinusoid at DMT bin `bin_` from sample `start` on."""
        self.tones.append((start, bin_, amplitude))

    def add_outage(self, start, length):
        """Bench fault: the far signal is lost for `length` samples."""
        self.outages = [(first, end) for first, end in self.outages if end > self.taken]
        self.outages.append((start, start + length))

    def set_line_noise(self, variances):
        """Noise with a given variance of each DFT coefficient (as `spectrum`
        reads it), for a loop and noise model taken tone by tone.

        Each read gets fresh blocks of N samples that repeat with a cyclic
        prefix, one per SYMBOL (or per N for unprefixed reads). Any N-sample
        window of a block is a cyclic shift of it, so every tone sees exactly
        its own variance, as behind a time-domain equalizer that fits the
        channel into the cyclic prefix.
        """
        self.line_noise = tuple((k, math.sqrt(v / 2)) for k, v in sorted(variances.items())
                                if v > 0)

    def add_impulse(self, time, bins):
        """Bench fault: an impulse whose DFT, starting at sample 0 of a
        block, is `bins`; it lands at `time` in the block read then."""
        self.impulses.append((time, dict(bins)))

    def _tone_noise(self, start, n):
        chunk = SYMBOL if n % SYMBOL == 0 else N
        gauss, out = self.rng.gauss, []
        while len(out) < n:
            bins = {k: complex(gauss(0, s), gauss(0, s)) for k, s in self.line_noise}
            first = start + len(out)
            for impulse in [i for i in self.impulses if first <= i[0] < first + chunk]:
                self.impulses.remove(impulse)
                shift = (impulse[0] - first - (chunk - N)) % N
                for k, z in impulse[1].items():
                    bins[k] = bins.get(k, 0j) + z * rotation(k, -shift)
            block = synthesize(bins, 1.0) if bins else (0.0,) * N
            out.extend(block[N - (chunk - N):] + block if chunk > N else block)
        return out[:n]

    def muted_until(self, now):
        return max((end for start, end in self.outages if start <= now < end), default=now)

    def write(self, samples):
        if self.clock_training and not isinstance(samples, clock_recovery.Waveform):
            if self._last_waveform is None or self._last_waveform.samples is not samples:
                self._last_waveform = clock_recovery.Waveform(samples, None, 1, None)
            samples = self._last_waveform
        if isinstance(samples, clock_recovery.Waveform):
            start = self.taken + len(self.buf) - self.pos
            self._waveforms.append((start, samples))
            samples = samples.samples
        self.buf.extend(samples)
        return len(samples)

    def _take(self, n):
        if self.pos + n > len(self.buf):
            raise RuntimeError("receiver overtook the transmitter")
        out = self.buf[self.pos:self.pos + n]
        self.pos += n
        self.taken += n
        while self._waveforms and self._waveforms[0][0] + len(self._waveforms[0][1].samples) <= self.taken:
            self._waveforms.popleft()
        if self.pos > 1 << 20:
            del self.buf[:self.pos]
            self.pos = 0
        return out

    def read_clocked(self, count, phase, rate, *, fft_only=False):
        """Sample the receive block on the receiver's clock and advance wire time."""
        start, step, consumed = self.sampler.window(phase, rate, count)
        window = self._read_clocked_native(start, step, count, fft_only)
        if window is not None:
            self._take(consumed)
            self.sampler.advance(start, step, consumed, count)
            return [0.0] * WINDOW + window + [0.0] * (CP - WINDOW) if fft_only else window
        waveforms = iter(self._waveforms)
        source = next(waveforms, None)
        window = []
        indices = range(WINDOW, WINDOW + N) if fft_only else range(count)
        for i in indices:
            offset = start + i * step
            at = self.taken + offset
            while source is not None and at >= source[0] + len(source[1].samples):
                source = next(waveforms, None)
            if source is not None and at >= source[0]:
                sample = source[1].sample(at - source[0])
            else:
                # Training and quiet segments use the nominal sample grid.
                index = math.floor(offset)
                x, y = self.buf[self.pos + index:self.pos + index + 2]
                sample = x + (y - x) * (offset - index)
            if any(a <= at < b for a, b in self.outages):
                sample = 0.0
            sample *= self.gain
            if self.noise:
                sample += self.rng.gauss(0, self.noise)
            for first, k, amplitude in self.tones:
                if at >= first:
                    sample += amplitude * math.cos(math.tau * k * at / N)
            window.append(self.agc * sample)
        self._take(consumed)
        self.sampler.advance(start, step, consumed, count)
        return [0.0] * WINDOW + window + [0.0] * (CP - WINDOW) if fft_only else window

    def _read_clocked_native(self, start, step, count, fft_only):
        """read_clocked's window from the native sampler (None: use Python)."""
        lib = dmt.native()
        if lib is None or self.tones:
            return None
        first, n = (WINDOW, N) if fft_only else (0, count)
        sources = list(self._waveforms)
        grids = [w.grid_array() for _, w in sources]
        keep = (array("d", (float(t) for t, _ in sources)),
                array("d", (float(len(w.samples)) for _, w in sources)),
                array("Q", map(dmt.address, grids)),
                array("d", (math.nan if w.clip_level is None else w.clip_level
                            for _, w in sources)))
        table = _ClockedSources(len(sources), *map(dmt.address, keep))
        need = min(len(self.buf) - self.pos, math.floor(start + (first + n) * step) + 3)
        buf = array("d", self.buf[self.pos:self.pos + max(need, 0)])
        outages = array("d", (float(v) for pair in self.outages for v in pair))
        raw = array("d", bytes(8 * n))
        weights = clock_recovery.interpolation_table()
        if lib.oa_clocked_samples(N, first, n, start, step, float(self.taken), ctypes.byref(table),
                                  dmt.address(weights), dmt.address(buf) if buf else None,
                                  len(buf), len(self.outages),
                                  dmt.address(outages) if outages else None, dmt.address(raw)):
            return None
        g, sigma = self.gain, self.noise
        if sigma:
            out = dmt.gauss_add(self.rng, raw, g, sigma)
            out = [x * g + self.rng.gauss(0, sigma) for x in raw] if out is None else out
        else:
            out = [x * g for x in raw]
        agc = self.agc
        return [agc * x for x in out]

    def skip_clocked(self, count, rate):
        start, step, consumed = self.sampler.window(0.0, rate, count)
        self._take(consumed)
        self.sampler.advance(start, step, consumed, count)

    def read(self, n):
        start = self.taken
        g, sigma, gauss = self.gain, self.noise, self.rng.gauss
        samples = self._take(n)
        for a, b in self.outages:
            if a < start + n and b > start:
                samples = [0.0 if a <= start + i < b else x for i, x in enumerate(samples)]
        if sigma:
            out = dmt.gauss_add(self.rng, samples, g, sigma)
            out = [g * x + gauss(0, sigma) for x in samples] if out is None else out.tolist()
        else:
            out = [g * x for x in samples]
        if self.line_noise or self.impulses:
            out = [a + b for a, b in zip(out, self._tone_noise(start, n))]
        for t0, k, amplitude in self.tones:
            if start + n > t0:
                w = 2 * math.pi * k / N
                for i in range(max(0, t0 - start), n):
                    out[i] += amplitude * math.cos(w * (start + i))
        if self.agc != 1.0:
            out = [self.agc * x for x in out]
        return out

    def skip(self, n):
        self._take(n)


# --- Receiver helpers --------------------------------------------------------

class Equalizer:
    """Frequency-domain equalizer and symbol timing from a REVERB tone mean.

    On the unprefixed block grid the far REVERB reads M_k = c_k S_k e^{-j2πkd/N},
    where d is the far symbol boundary within the block. The phase slope of
    M_k/S_k across adjacent tones gives d; removing it leaves c_k.
    """
    def __init__(self, mean, sent, bins, pilot=PILOT_BIN):
        self.pilot = pilot
        q = {k: mean[k] / sent[k] for k in bins}
        lag = sum(q[k + 1] * q[k].conjugate() for k in bins if k + 1 in q)
        self.boundary = round(-cmath.phase(lag) * N / (2 * math.pi)) % N
        self.gain = {k: q[k] * rotation(k, self.boundary) for k in bins}
        self.sent = sent
        # The prefixed window starts WINDOW samples into a 544-sample symbol.
        self.inverse = {k: 1 / (g * rotation(k, WINDOW - CP)) for k, g in self.gain.items()}
        ref = {k: self.gain[k] * sent[k] * rotation(k, WINDOW - CP)
               for k in bins if k != self.pilot}
        self.template = synthesize(ref, 1.0)
        self.energy = sum(x * x for x in self.template)
        self._sync_templates = {}

    def edge(self, block, before, after):
        """Absolute sample of a SEGUE1 reversal first seen in `block`.

        A block with REVERB on a fraction f of its samples scores about
        2f - 1, so the two scores place the edge to within a fraction of a
        block. The edge itself lies on the recovered symbol boundary.
        """
        estimate = (block - 1) * N + N * ((before + 1) + (after + 1)) / 2
        return self.boundary + N * round((estimate - self.boundary) / N)

    def score(self, symbol):
        """+1 for prefixed REVERB, -1 for SEGUE, near 0 otherwise."""
        window = symbol[WINDOW:WINDOW + N]
        return sum(x * y for x, y in zip(window, self.template)) / self.energy

    def add_tone(self, k, gain):
        """A tone measured later on the prefixed symbol grid (gain as
        MedleyMeter reads it: received / (sent x rotation(k, WINDOW - CP)))."""
        self.gain[k] = gain
        self.inverse[k] = 1 / (gain * rotation(k, WINDOW - CP))

    def sync_score(self, symbol, bins):
        """Correlation with the expected sync symbol: +1 when it arrives as sent."""
        key = tuple(sorted(bins.items()))
        cache = self._sync_templates
        if key not in cache:
            ref = {k: self.gain[k] * z * rotation(k, WINDOW - CP)
                   for k, z in bins.items() if k != self.pilot and k in self.gain}
            template = synthesize(ref, 1.0)
            cache[key] = template, sum(x * x for x in template)
        template, energy = cache[key]
        window = symbol[WINDOW:WINDOW + N]
        return sum(x * y for x, y in zip(window, template)) / energy if energy else 0.0

    def equalize(self, symbol, bins):
        coefficients = spectrum(symbol[WINDOW:WINDOW + N])
        return {k: coefficients[k] * self.inverse[k] for k in bins}

    def byte(self, symbol, carriers):
        """Maximum-ratio combine each carrier with its backup, then slice."""
        bins = [base + i for base in carriers for i in range(4)]
        z = self.equalize(symbol, bins)
        value = 0
        for i in range(4):
            weights = [abs(self.gain[base + i]) ** 2 for base in carriers]
            v = sum(w * z[base + i] for w, base in zip(weights, carriers)) / sum(weights)
            value |= (v.real < 0) << 2 * i | (v.imag < 0) << 2 * i + 1
        return value


def block_score(coefficients, reference):
    """Projection of a block onto the received REVERB tone vector."""
    norm = sum(abs(r) ** 2 for r in reference.values())
    return sum((coefficients[k] * r.conjugate()).real for k, r in reference.items()) / norm


class MedleyMeter:
    """Per-tone channel and noise estimate from known MEDLEY symbols."""
    def __init__(self, direction, bins, low=C_LOW_FDM, annex="A"):
        self.annex = annex
        self.direction, self.bins, self.low = direction, tuple(bins), low
        self.sum = dict.fromkeys(self.bins, 0j)
        self.square = dict.fromkeys(self.bins, 0.0)
        self.count = 0

    def push(self, equalizer, symbol, index):
        sent = medley_bins(self.direction, index, self.low, self.annex)
        coefficients = spectrum(symbol[WINDOW:WINDOW + N])
        for k in self.bins:
            x = sent.get(k)
            if x is None:
                x = complex(1, 1)  # Untransmitted tones: measure noise alone.
            z = coefficients[k] / (x * rotation(k, WINDOW - CP))
            self.sum[k] += z
            self.square[k] += abs(z) ** 2
        self.count += 1

    def result(self):
        """SNR in dB (None where nothing was received) and total power."""
        snr, power = {}, 0.0
        for k in self.bins:
            mean = self.sum[k] / self.count
            signal = abs(mean) ** 2
            noise = max(self.square[k] / self.count - signal, 1e-30)
            snr[k] = 10 * math.log10(signal / noise) if signal else None
            power += signal  # |X|^2 = 2, so tone power |mean X|^2/2 = |mean|^2.
        return snr, power


def dbm(power, psd, tone_power):
    return psd + 10 * math.log10(TONE_HZ) + 10 * math.log10(power / tone_power)


def best_option(options, direction, capacity, mode=3, dual=True, half=True):
    """Number of the highest-rate option this direction can carry, or None.

    `capacity` is in data bits per symbol (after any trellis overhead).
    Options that the framing structure or dual-latency support rule out
    are skipped.
    """
    fits = []
    for i, o in enumerate(options, 1):
        if o.dual(direction) and not dual:
            continue
        if direction == "down" and o.down.s == 0 and any(o.bi[:7]) and not half:
            continue
        try:
            if o.bits(direction, mode) <= capacity:
                fits.append(i)
        except ValueError:
            continue
    return max(fits, key=lambda i: (options[i - 1].kbps(direction), -i), default=None)


def table_data_bits(table, coded):
    """Data bits per symbol a B&G table carries (10.9.2.8)."""
    total = sum(e.bits for e in table)
    loaded = sum(1 for e in table if e.bits)
    return total - (bitloading.trellis_overhead(loaded) if coded else 0)


def transfer_limit_ms(buffer, name):
    """7.1.4, 7.2.2 (and 8.1/8.2): one-way payload delay limit in ms. Fast:
    2 ms. Interleaved: 4 + (S - 1)/4 + S x D/4, with S = 1/2 coded as 0."""
    if name == "fast":
        return 2.0
    s = 0.5 if buffer.s == 0 else buffer.s
    return 4 + (s - 1) / 4 + s * buffer.depth / 4


def transfer_delay(tx, rx):
    """Worst one-way delay from a frame's symbol leaving the transmitter (V)
    to its payload leaving the receiver's deframer (T), per buffer. The
    bench framer takes payload as its symbol is built, so V is that
    symbol's start; the wire delay is included."""
    out = {}
    starts = getattr(tx, "tx_frame_times", None)
    ends = getattr(rx, "rx_frame_times", None)
    if not starts or not ends:
        return out
    for name, frames in ends.items():
        delays = [end - starts[k] for k, end in frames.items() if k < len(starts)]
        if delays:
            limit = transfer_limit_ms(getattr(rx.rx_config, name), name)
            worst = max(delays) * 1000 / FS
            out[name] = {"max_ms": round(worst, 3), "limit_ms": limit, "ok": worst <= limit}
    return out


def test_payload(sequence):
    """Bench cell payload: a 32-bit sequence number and a derived pattern."""
    return sequence.to_bytes(4, "big") + bytes((sequence * 7 + i) & 0xFF for i in range(44))


def traffic(vci, packets):
    """Finite AAL5 traffic or an endless sequence of numbered test cells."""
    if packets is not None:
        for packet in packets:
            yield from aal5.segment(packet, vci)
        return
    head = atm.header(0, vci)
    sequence = 0
    while True:
        yield head, test_payload(sequence)
        sequence = (sequence + 1) & 0xffffffff


@dataclass
class NumberedCells:
    """Check a single test bearer without retaining the whole session."""
    expected: int = 0
    damaged: int = 0
    gaps: int = 0

    def push(self, cell):
        payload = cell[atm.HEADER:]
        sequence = int.from_bytes(payload[:4], "big")
        self.damaged += payload != test_payload(sequence)
        self.gaps += sequence != self.expected
        self.expected = (sequence + 1) & 0xffffffff


def streams(config):
    """(buffer, bearer index, bytes per frame) of each bearer carrying data."""
    return [(name, i, count) for name in ("fast", "interleaved")
            for i, count in enumerate(getattr(config, name).bearers) if count]


def flipped(bits, name, faults, at=0):
    """Bench fault injection: corrupt one message bit after its CRC is formed."""
    bits = list(bits)
    if name in faults:
        bits[at] ^= 1
    return bits


# --- Transceivers ------------------------------------------------------------

class Endpoint:
    side = ""
    exchange = None     # Live traffic: an iterator of cells to send, with `up` for those received.

    def __init__(self, profile, link_in, link_out, trace):
        self.profile = profile
        self.link_in, self.link_out = link_in, link_out
        p = profile or Profile()
        self.hybrid = echo_cancel.Hybrid(p.hybrid_echo)
        capable = p.c_echo_canceller if self.side == "C" else p.r_echo_canceller
        self.canceller = echo_cancel.Canceller() if capable else None
        # Overlapped spectrum: downstream tones from the lowest upstream tone.
        self.annex = p.annex
        self.isdn = self.annex == "B"
        self.phy = phy.for_annex(self.annex)
        self.pilot = self.phy.pilot
        self.up_bins = self.phy.upstream
        self.down_bins = self.phy.downstream
        self.cutback_bins = self.phy.cutback
        self.c_low = self.phy.overlap_low if self.side == "C" and capable else self.down_bins[0]
        self.c_msg_bins = annex_b.C_MSG if self.isdn else C_MSG_CARRIERS
        self.r_msg_bins = annex_b.R_MSG if self.isdn else R_MSG_CARRIERS
        self.trace = trace
        self._maintenance = None
        self.down_pilot_tolerance_db = 0.0
        self.stm = False            # STM rather than ATM transport (from G.hs).
        self.rx_pos = self.tx_time = 0
        self.rx_time = 0
        self.training_rate = 0.0
        self.final = self.reason = None
        self.showtime_exit = None
        self.power_lost = False
        self.done = False
        self.cp_tx = False
        self.far_segue1 = None
        self.rates = {}

    def sync_gain(self, table, *, downstream):
        if downstream and self.down_pilot_tolerance_db:
            return table[self.pilot - 1].gain / bitloading.UNITY
        return psd.gsync(table)

    def log(self, time, text):
        self.trace.append((time, text))

    def rx_dbm(self, power, psd, tone_power):
        """dBm at the U interface of a received power, before the AGC gain."""
        return dbm(power / self.link_in.agc ** 2, psd, tone_power)

    def train_canceller(self, block, name, observe=None):
        """Fit the echo canceller inside our own ECT signal (10.4.7, 10.5.4),
        while the far end is quiet (R-QUIET3) or sends its pilot (C-PILOT3)."""
        if observe:
            while self.rx_pos < block * N:
                period = self.rx_pos // N - self.start
                observe((yield ("read", N)), period)
        else:
            yield ("skip", block * N - self.rx_pos)
        start = self.rx_time
        received = yield ("read", EC_BLOCKS * N)
        if observe:
            for i in range(EC_BLOCKS):
                observe(received[i*N:(i+1)*N], block + i - self.start)
        self.canceller.fit(self.hybrid, start, received)
        self.log(self.rx_pos, f"trained echo canceller in {name} (window power "
                              f"{self.canceller.residual_db or 0:+.1f} dB after cancelling)")

    def leave_showtime(self, reason):
        """Annex D: SHOWTIME to C-SILENT1 / R-SILENT0 (10.1.4) to re-initialize.
        The transmitter goes quiet at its next superframe."""
        silent = "C-SILENT1" if self.side == "C" else "R-SILENT0"
        self.showtime_exit = (self.rx_pos, silent, reason)
        self.log(self.rx_pos, f"{silent}: {reason}")

    def reset(self, reason):
        if self.final is None:
            silent = "C-SILENT1" if self.side == "C" else "R-SILENT0"
            self.final, self.reason, self.done = silent, reason, True
            self.log(max(self.rx_pos, self.tx_time), f"{silent}: {reason}")

    def read_symbols(self, count):
        out = []
        for _ in range(count):
            out.append((yield ("read", SYMBOL)))
        return out

    def reverb_mean(self, count, bins, observe=None):
        """Acquire the sample rate on repeated REVERB, then measure channel phase."""
        acquire = self.link_in.clock_training and self.profile.clock_recovery
        if acquire:
            clock = clock_recovery.ReverbClock(bins)
            calibration = count // 2
            for _ in range(calibration):
                coefficients = spectrum((yield ("read", N)))
                if observe:
                    observe(coefficients)
                clock.observe(coefficients)
            self.training_rate = clock_recovery.bounded_rate(self.training_rate + clock.correction())
            count -= calibration
        sums = [0j] * (max(bins) + 1)
        for _ in range(count):
            coefficients = spectrum((yield ("read", N)))
            if observe:
                observe(coefficients)
            for k in range(1, len(sums)):
                sums[k] += coefficients[k]
        return {k: sums[k] / count for k in range(1, len(sums))}

    def watch_segue(self, equalizer, name, limit=None, observe=None):
        """Wait, symbol by symbol, for the first SEGUE of a 10-symbol segment."""
        waited = 0
        while True:
            start = self.rx_pos
            symbol = yield ("read", SYMBOL)
            score = equalizer.score(symbol)
            if observe:
                observe(score)
            if score < -0.5:
                self.log(start, f"detected {name}")
                return start
            waited += 1
            if limit is not None and waited > limit:
                self.reset(f"did not detect {name}")
                return None

    def bits_1(self, equalizer, symbols):
        return [int(equalizer.score(s) < 0) for s in symbols]

    def bytes_8(self, equalizer, symbols, carriers):
        return [bit for s in symbols for bit in bits_of(equalizer.byte(s, carriers), 8)]

    # SHOWTIME (7.4-7.11, 8.4-8.11) -------------------------------------------
    def send_data(self, config, table, scale, vci, coded, pilot=None, runtime=None):
        """Data frames 0..67 then the sync symbol, superframe after superframe.

        Each ATM bearer carries an independent stream (VCI vci, vci+2, ...).
        AAL5 can replace numbered cells on the first bearer. Overhead bytes
        (indicator bits, EOC, AOC) come from this modem's Maintenance state.
        """
        m = self.maintenance
        initial_table = table
        frames = runtime.frames if runtime else gdmt_data.FRAMES
        if runtime:
            config, coded = runtime.framing, runtime.coded
        m.start_transmit(table)
        monitor = self.tx_monitor = psd.TransmitMonitor(
            self.side, scale, self.n_pcb if self.side == "C" else 0, self.profile.tx_clip_db,
            reduced_next=self.side == "C" and self.profile.c_reduced_next, annex=self.annex)
        # The sync reference level is fixed at initialization (A.1.2.3.4).
        dsp = self.training_dsp if self.side == "C" and self.training_dsp and self.training_dsp.native_rbg else None
        if dsp:
            mapper = dsp.mapper_factors(table)
            monitor.g_sync = self.training_dsp.rbg_sync / bitloading.UNITY
        else:
            monitor.g_sync = self.sync_gain(table, downstream=self.side == "C")
        syncs = {}
        self.tx_frame_times = []        # Sample time each data frame's symbol starts.
        sampler = self.link_out.sampler
        framer = gdmt_data.Framer(config, overhead=m, interleaved_crc=dsp.framer.tx_crc if dsp else None)
        direction = "down" if self.side == "C" else "up"
        mux = None
        if self.stm:
            rates = {ch: kbps / 32 for d, ch, kbps in self.profile.stm_rates if d == direction}
            mux = stm.Mux(framer, rates, 4 if direction == "down" else 0)
            self.stm_mux = mux
        sources = []
        offset = self.profile.atm_up_offset if direction == "up" else 0
        packets = self.profile.aal5_down if direction == "down" else self.profile.aal5_up
        for n, (name, _, count) in enumerate(() if mux else streams(config)):
            user = packets if n == 0 else None
            channel = self.profile.aal5_vci if user is not None else None
            cells = (self.exchange if self.exchange and n == 0 else
                     traffic(vci + 2 * n if channel is None else channel, user))
            sources.append((name, count, atm.CellSource(lead_in=8, bit_offset=offset), cells))
        fast_waveform = (coded and sampler is None and monitor.clip_db is None
                         and dmt.native_float_fft(N) is not None)
        frame = 0
        while True:
            if self.showtime_exit:
                yield QUIET_CP, None
                continue
            if self.exchange:
                self.tx_frame_times.clear()
            table = m.tx_superframe_start()
            # Initial hardware coefficients no longer apply after a bit swap.
            factors = runtime.corrections if runtime and table == initial_table else None
            if dsp and table == initial_table:
                factors = mapper
            if self.side == "R" and m.tx_superframe == self.profile.r_power_loss:
                self.power_lost = True
                m.lose_power()
            if (self.side == "R" and self.profile.r_power_loss is not None
                    and m.tx_superframe > self.profile.r_power_loss
                    and not m.eoc_endpoint.gasps):
                yield QUIET_CP, "R-SILENT (loss of power)" if frame >= 0 else None
                frame = -1
                continue
            for _ in range(frames):
                if dsp and frame:
                    dsp.clock_tx()
                payload = {"fast": b"", "interleaved": b""}
                if mux:
                    payload["fast"], payload["interleaved"] = mux.frame()
                for name, count, source, cells in sources:
                    while self.final and len(source.queue) < count // atm.CELL + 2:
                        cell = next(cells, None)
                        if cell is None:
                            break
                        source.submit(*cell)
                    payload[name] += source.take(count)
                corrupt = frame == frames and self.profile.crc_fault in (direction, "both")
                if dsp and frame % frames == 0:
                    corrupt = dsp.crc_control(corrupt)
                line = framer.push(payload["fast"], payload["interleaved"], corrupt_crc=corrupt)
                if fast_waveform and not factors and not dsp:
                    samples = monitor.coded_symbol(line, table, pilot)
                else:
                    bins = (trellis.encode(line, table) if coded
                            else gdmt_data.map_frame(line, table))
                    if factors:
                        for k, factor in factors.items():
                            bins[k] *= factor
                    if pilot is not None:
                        amplitude = dsp.pilot_amplitude if dsp and table == initial_table else table[pilot - 1].gain / 512
                        bins[pilot] = complex(1, 1) * amplitude
                    samples = monitor.data_symbol(bins, table, with_prefix(synthesize(bins, scale)))
                    if sampler is not None:
                        samples = clock_recovery.Waveform(samples, bins, scale, monitor.clip_level(table))
                self.tx_frame_times.append(self.tx_time)
                yield samples, f"{self.side}-SHOWTIME" if frame == 0 else None
                frame += 1
            if dsp:
                dsp.clock_tx(sync=True)
            used = tuple(k for k, e in enumerate(table, 1) if e.gain)
            if used not in syncs:
                bins = (runtime.sync_bins(table, monitor.g_sync) if runtime and factors else
                        psd.sync_bins(self.side, table, monitor.g_sync, self.annex))
                syncs[used] = bins, with_prefix(synthesize(bins, scale))
            bins, sync = syncs[used]
            samples = monitor.sync_symbol(bins, sync)
            if sampler is not None:
                samples = clock_recovery.Waveform(samples, bins, scale, monitor.clip_level(table))
            yield samples, None
            m.tx_superframe_done()

    def receive_data(self, equalizer, config, table, coded, superframes, runtime=None):
        """Demodulate SHOWTIME and run the receive data path and maintenance."""
        m = self.maintenance
        initial_table = table
        frames = runtime.frames if runtime else gdmt_data.FRAMES
        if runtime:
            config, coded = runtime.framing, runtime.coded
        dsp = self.training_dsp if self.side == "C" and self.training_dsp and self.training_dsp.native_rbg else None
        m.start_receive(config, table)
        if dsp:
            m.on_indicators = dsp.receive_indicators
        rx_superframe_done = getattr(runtime, "rx_superframe_done", None)
        crc = dsp.framer.rx_crc if dsp else getattr(runtime, "interleaved_crc", None)
        seed = self.profile.ar7_up_descrambler_state if self.side == "C" else 0
        deframer = gdmt_data.Deframer(config, interleaved_crc=crc, descrambler_state=seed)
        self.rx_config = config
        self.rx_frame_times = {}        # {buffer: {frame: sample time it leaves the deframer}}
        demux = stm.Demux(config, 4 if self.side == "R" else 0) if self.stm else None
        pilot = self.pilot if self.side == "R" else None
        direction = "down" if self.side == "R" else "up"
        cells = m.cells
        numbered = []
        packet_mode = (self.profile.aal5_down is not None if direction == "down"
                       else self.profile.aal5_up is not None)
        if packet_mode:
            channel = self.profile.aal5_vci
            receiver = aal5.Reassembler(channel if channel is not None else (35 if direction == "down" else 36))
            packets = []

            def receive_packet_cell(cell):
                packet = receiver.push(cell)
                if packet is not None:
                    packets.append(packet)

        for n, (name, i, _) in enumerate(streams(config) if not self.stm else ()):
            if n == 0 and self.exchange:
                cells[name, i].on_cell = self.exchange.up
            elif n == 0 and packet_mode:
                cells[name, i].on_cell = receive_packet_cell
            else:
                sink = NumberedCells()
                cells[name, i].on_cell = sink.push
                numbered.append(sink)
        g_sync = self.sync_gain(table, downstream=self.side == "R")
        sampler = self.link_in.sampler
        timing = (clock_recovery.TimingLoop(rate=self.training_rate)
                  if sampler and self.profile.clock_recovery else None)
        displacement = sampler.displacement + sampler.fraction if sampler else 0.0

        def read_symbol():
            if sampler is None:
                return "read", SYMBOL
            return "clock", SYMBOL, timing.phase if timing else 0.0, timing.rate if timing else 0.0

        errors = []                     # Cumulative CRC errors and uncorrectable codewords.
        payload_errors = []             # The same, only in buffers carrying bearer bytes.
        for n in range(superframes):
            for d, at, bin_, amplitude in self.profile.interference:
                if d == direction and at == n:
                    self.link_in.add_tone(self.link_in.taken, bin_, amplitude)
                    self.log(self.rx_pos, f"bench: interferer on bin {bin_}")
            for d, at, offset, bins in self.profile.impulses:
                if d == direction and at == n:
                    self.link_in.add_impulse(self.link_in.taken + offset, bins)
            for d, at, length in self.profile.outage:
                if d == direction and at == n:
                    self.link_in.add_outage(self.link_in.taken, length * 69 * SYMBOL)
                    self.log(self.rx_pos, f"bench: {length}-superframe signal outage")
            if self.exchange:
                self.rx_frame_times.clear()
            table = m.rx_superframe_start()
            loaded = [k for k, e in enumerate(table, 1) if e.bits]
            bins = loaded + ([pilot] if pilot else [])
            # Under LOS, measure power on one symbol and advance the
            # deframer with erasures so it retains interleaver timing.
            blind = m.defects["los"]
            if blind:
                if timing:
                    timing.phase = 0.0
                symbol = yield read_symbol()
                m.observe_power(equalizer.equalize(symbol, bins), loaded, pilot)
                remaining = (frames - 1) * SYMBOL
                if dsp:
                    # The firmware is clocked by the line, so keep its 68+1
                    # symbol counter in step and discard its output.
                    dsp.data_rx(equalizer, symbol)
                    for _ in range(frames - 1):
                        dsp.data_rx(equalizer, (yield read_symbol()))
                elif sampler:
                    yield ("clock-skip", remaining, 0.0, timing.rate if timing else 0.0)
                else:
                    yield ("skip", remaining)
                for _ in range(frames):
                    for report in deframer.erase():
                        m.receive_report(report)
            for _ in range(0 if blind else frames):
                symbol = yield read_symbol()
                if dsp:
                    points = dsp.data_rx(equalizer, symbol)
                    if self.final is None:
                        self.final = "C-SHOWTIME"
                        self.log(self.rx_pos-SYMBOL, "D50 entered SHOWTIME")
                else:
                    points = equalizer.equalize(symbol, bins)
                if timing and pilot:
                    reference = {pilot: complex(1, 1) * table[pilot - 1].gain / 512}
                    error = timing.observe(points, reference)
                    # Correct the current FFT as well as steering later samples.
                    points = {k: z * rotation(k, -error) for k, z in points.items()}
                if coded:
                    line = trellis.decode(points, table)
                    decided = trellis.encode(line, table)
                else:
                    line = gdmt_data.unmap_frame(points, table)
                    decided = gdmt_data.map_frame(line, table)
                if timing and pilot is None:
                    timing.observe(points, decided)
                m.observe_symbol(points, decided, pilot)
                for report in deframer.push(line):
                    m.receive_report(report)
                    self.rx_frame_times.setdefault(report.buffer, {})[report.frame] = self.rx_pos
                    if demux and not report.erased:
                        demux.push(report)
            expected = (runtime.sync_bins(table, g_sync) if runtime and table == initial_table else
                        psd.sync_bins("C" if self.side == "R" else "R", table, g_sync, self.annex))
            if any(d == direction and start <= n < start + length
                   for d, start, length in self.profile.sync_outage):
                self.link_in.add_outage(self.link_in.taken, SYMBOL)
            symbol = yield read_symbol()
            if dsp:
                dsp.data_rx(equalizer, symbol, sync=True)
            score = equalizer.sync_score(symbol, expected)
            if timing and score > 0.5:
                timing.observe(equalizer.equalize(symbol, expected), expected)
            m.sync_symbol(score)
            if rx_superframe_done:
                rx_superframe_done(cells)
            errors.append(deframer.count("crc_errors") + deframer.count("uncorrectable"))
            payload_errors.append(sum(b.crc_errors + b.uncorrectable
                                      for b in deframer.buffers.values() if any(b.buffer.bearers)))
            persistent = m.monitor.persistent()
            if persistent or m.retrain_reason:
                # Annex D LOS/LOF or exhausted 11.2.6 swap retries.
                m.monitor.stop_showtime()
                self.leave_showtime(f"persistent {persistent}" if persistent else m.retrain_reason)
                superframes = n + 1
                break
        states = {d.state for d in cells.values()}
        total = sum(d.user_cells for d in cells.values())
        self.data = dict(
            frames=max(b.frame for b in deframer.buffers.values()),
            corrected=deframer.count("corrected"), uncorrectable=deframer.count("uncorrectable"),
            crc_checked=deframer.count("crc_checked"), crc_errors=deframer.count("crc_errors"),
            error_history=errors, payload_error_history=payload_errors,
            cells=total, idle_cells=sum(d.idle for d in cells.values()),
            hec_errors=sum(d.hec_errors for d in cells.values()),
            cell_state="SYNC" if states == {"SYNC"} else "/".join(sorted(states)),
            damaged_cells=sum(sink.damaged for sink in numbered),
            sequence_gaps=sum(sink.gaps for sink in numbered),
            streams={f"{name}:{i}": d.user_cells for (name, i), d in cells.items()})
        if packet_mode:
            self.data.update(aal5_packets=tuple(packets), aal5_errors=receiver.errors,
                             aal5_partial=bool(receiver.pending or receiver.discarding))
        if sampler:
            self.data["clock"] = {"enabled": timing is not None,
                                  "displacement_samples": sampler.displacement + sampler.fraction - displacement,
                                  **(timing.report() if timing else {})}
        if demux:
            channel_names = (["AS0", "AS1", "AS2", "AS3", "LS0", "LS1", "LS2"]
                             if self.side == "R" else ["LS0", "LS1", "LS2"])
            self.data.update(
                stm={channel_names[i]: {"bytes": s.received, "errors": s.errors}
                     for i, s in demux.sinks.items()},
                stm_errors=sum(s.errors for s in demux.sinks.values()),
                sync_actions=dict(demux.actions))
        carried = (f"{sum(s.received for s in demux.sinks.values())} STM bytes" if demux
                   else f"{total} cells")
        self.log(self.rx_pos, f"checked {superframes} SHOWTIME superframes: "
                              f"{carried}, {self.data['crc_errors']} CRC errors")
        self.done = True

    @property
    def maintenance(self):
        if self._maintenance is None:
            self._maintenance = self.make_maintenance()
        return self._maintenance


class Central(Endpoint):
    side = "C"

    def __init__(self, selection, *args):
        super().__init__(*args)
        self.training_dsp = None
        self.ack1 = bool(selection & AnnexA.R_ACK1)
        self.sync = self.n_pcb = self.upstream_dbm = None
        self.eq = None
        self.r_rates1 = self.r_msg1 = None
        self.snr_up = self.power_up = None
        self.upstream_mask = None
        self.r_ra = self.r_segue_ra = self.r_msg2 = self.r_bg = None
        self.c_rates_ra = None

    # ATU-C transmitter -------------------------------------------------------
    def transmit(self):
        for i in range(C_QUIET):
            yield SILENCE, "C-QUIET2" if i == 0 else None
        pilot = c_pilot(pilot=self.pilot)
        name = "C-PILOT1A" if self.ack1 else "C-PILOT1"
        first = True
        while self.sync is None:
            yield pilot, name if first else None
            first = False
        # Symbols from here are counted from the R-REVERB1 acquisition timer.
        for elapsed in range(self.tx_time // N - self.sync, C_SCHEDULE[0][0]):
            if self.ack1:
                yield SILENCE, "C-QUIET3A" if elapsed == 1 else None
            else:
                yield pilot, None
        # The 512-symbol measurement runs on the receive clock. A slower
        # sampler can deliver its final block just after this transmit tick.
        while self.n_pcb is None:
            yield SILENCE if self.ack1 else pilot, None
        for (start, name, kind), (end, _, _) in zip(C_SCHEDULE, C_SCHEDULE[1:]):
            if name == "C-PILOT3" and self.ack1:
                name, kind = "C-QUIET5", "quiet"
            if name == "C-ECT" and self.canceller:
                kind = "reverb"         # Vendor-defined (10.4.7): wideband for EC training.
            signal = {"reverb": c_reverb(self.n_pcb, self.c_low, self.pilot),
                      "segue": c_segue(self.n_pcb, self.c_low, self.pilot),
                      "pilot": c_pilot(self.n_pcb, self.pilot), "quiet": SILENCE}[kind]
            stage = name
            if name == "C-REVERB1":
                name = f"C-REVERB1 (nPCB={self.n_pcb})"
            for i in range(start, end):
                if self.training_dsp and kind in ("reverb", "segue") and stage != "C-ECT":
                    signal = self.training_dsp.transmit(stage, i-start, self.n_pcb)
                yield signal, name if i == start else None

        # Channel analysis (10.6), the first prefixed signals.
        self.cp_tx = True
        reverb, segue = down_signal("reverb", self.n_pcb, self.c_low, self.pilot), down_signal("segue", self.n_pcb, self.c_low, self.pilot)
        p = self.profile
        msg1 = C_MSG1.encode(margin=p.down_margin, framing=p.c_framing, trellis=int(p.c_trellis),
                             ntr=int(p.ntr_ppm is not None),
                             echo_cancel=int(self.canceller is not None),
                             psd=7 - self.n_pcb, max_bits=p.n_down_max)
        rates = encode_c_rates(p.c_rates1)
        if self.training_dsp:
            symbols = self.training_dsp.messages1(rates, bits_to_bytes(msg1), self.n_pcb, p.faults)
        else:
            bits = (flipped(prefixed(rates), "C-RATES1", p.faults, 32)
                    + flipped(with_crc(msg1), "C-MSG1", p.faults))
            symbols = (segue if bit else reverb for bit in bits)
        labels = {0: "C-RATES1", 992: "C-CRC1", 1008: "C-MSG1", 1056: "C-CRC2"}
        for i, symbol in enumerate(symbols):
            yield symbol, labels.get(i)
        symbols = (self.training_dsp.medley(MEDLEY, self.n_pcb) if self.training_dsp else
                   (c_medley(i, self.n_pcb, self.c_low, self.annex) for i in range(MEDLEY)))
        for i, symbol in enumerate(symbols):
            yield symbol, "C-MEDLEY" if i == 0 else None

        # Exchange (10.8).
        n = 0
        while self.r_ra is None:
            if self.final:
                return
            if n >= C_REVERB4_MAX:
                self.reset("C-REVERB4 timed out before R-CRC-RA2")
                return
            yield reverb, "C-REVERB4" if n == 0 else None
            n += 1
        for _ in range(80):
            yield reverb, None
        for i in range(SEGUE):
            yield segue, "C-SEGUE2" if i == 0 else None
        self.c_rates_ra = self.rate_adaptive_options()
        rates_ra = with_crc(bytes_to_bits(encode_c_rates(self.c_rates_ra, extended=True)))
        msg_ra = with_crc(C_MSG_RA.encode(margin=p.down_margin, min_margin=p.min_margin,
                                          max_margin=p.max_margin))
        yield from self.send_bytes(
            flipped(rates_ra, "C-RATES-RA", p.faults) + flipped(msg_ra, "C-MSG-RA", p.faults),
            {0: "C-RATES-RA", 120: "C-CRC-RA1", 122: "C-MSG-RA", 128: "C-CRC-RA2"})

        n = 0
        while self.r_msg2 is None:
            if self.final:
                return
            if self.r_segue_ra is None and n >= REVERB_WAIT_MAX:
                self.reset("C-REVERB-RA timed out before R-SEGUE-RA")
                return
            yield reverb, "C-REVERB-RA" if n == 0 else None
            n += 1
        for _ in range(80):
            yield reverb, None
        for i in range(SEGUE):
            yield segue, "C-SEGUE-RA" if i == 0 else None

        down = self.r_msg2["option"]
        code = bitloading.coding(self.coded, self.profile.rs_coding_gain_db[1])
        if self.training_dsp:
            dsp = self.training_dsp
            try:
                self.up_table, _ = dsp.fit_upstream(None, p.up_margin, self.r_msg1["max_bits"],
                                                    offers=self.c_rates_ra, mode=self.mode, **code)
            except MessageError as exc:
                # The firmware's reply for a failed scan is not modelled.
                self.reset(str(exc))
                return
            msg, bits = dsp.final_messages(self.r_rates2_pattern, p.faults)
            up = dsp.up_option
            self.rates.update(up_bmax=msg["bmax"], up_attenuation=msg["attenuation"]/2,
                              up_margin=msg["margin"])
        else:
            bmax, _, data = bitloading.loading(self.snr_up, margin_db=p.up_margin,
                                               max_bits=self.r_msg1["max_bits"], **code)
            up = best_option(self.c_rates_ra, "up", data, self.mode, self.r_msg1["dual_up"])
            pattern = select_pattern(down, up) if up else FAIL
            margin = 0
            if up:
                up_bits = self.c_rates_ra[up - 1].bits("up", self.mode)
                margin = round(bitloading.margin_for(self.snr_up, up_bits,
                                                     max_bits=self.r_msg1["max_bits"], **code))
            attenuation = (13.3 if self.isdn else UP_MAX_POWER) - self.rx_dbm(self.power_up, UP_PSD, UP_TONE_POWER)
            msg2 = C_MSG2.encode(attenuation=half_db(attenuation, 6), margin=min(31, margin),
                                 bmax=min(511, bmax))
            self.rates.update(up_bmax=bmax, up_attenuation=attenuation, up_margin=margin)
            bits = (flipped(with_crc(msg2), "C-MSG2", p.faults)
                    + flipped(with_crc(bits_of(pattern, 8)), "C-RATES2", p.faults))
        labels = {0: "C-MSG2", 4: "C-CRC3", 6: "C-RATES2", 7: "C-CRC4"}
        if up:
            self.r_msg2_up = up
            self.rates.update(down_option=down, up_option=up,
                              down_kbps=self.c_rates_ra[down - 1].kbps("down"),
                              up_kbps=self.c_rates_ra[up - 1].kbps("up"))
            self.rates.update(framing=self.mode, trellis=self.coded)
            if not self.training_dsp:
                keep = [k for k, s in self.snr_up.items() if s is not None and s > IN_BAND_SNR]
                self.up_table = bitloading.fit(
                    "c", self.snr_up, up_bits, margin_db=p.up_margin, annex=self.annex,
                    max_bits=self.r_msg1["max_bits"], keep=keep, **code)
                payload = bitloading.encode("c", self.up_table, annex=self.annex)
                bits += flipped(with_crc(bytes_to_bits(payload)), "C-B&G", p.faults)
            labels.update({9: "C-B&G", 9 + 2 * len(self.up_table): "C-CRC5"})
        yield from self.send_bytes(bits, labels)
        if not up:
            self.reset("no upstream option in C-RATES-RA can be implemented")
            return

        n = 0
        while self.r_bg is None:
            if self.final:
                return
            if n >= REVERB_WAIT_MAX:
                self.reset("C-REVERB5 timed out before R-B&G")
                return
            yield reverb, "C-REVERB5" if n == 0 else None
            n += 1
        dsp = self.training_dsp
        symbols = dsp.final_segue(self.n_pcb) if dsp else (segue,)*SEGUE
        for i, signal in enumerate(symbols):
            yield signal, "C-SEGUE3" if i == 0 else None
        if dsp and dsp.native_rbg:
            dsp.configure_frames(self.c_rates_ra, down, self.r_msg2_up, self.mode, self.coded)
            config, coded = dsp.tx_frame
            dsp.begin_data()
        else:
            self.final = "C-SHOWTIME"
            config, coded = self.c_rates_ra[down - 1].framing("down", self.mode), self.coded
        yield from self.send_data(config,
                                  self.down_table, _scale_down(self.n_pcb), 35,
                                  coded, pilot=self.pilot)

    def send_bytes(self, bits, labels):
        for i in range(0, len(bits), 8):
            yield c_byte(value_of(bits[i:i + 8]), self.n_pcb, self.annex), labels.get(i // 8)

    def rate_adaptive_options(self):
        """Bench C-RATES-RA policy: fractions of both measured capacities.

        Each option keeps the channel split and latency settings of the
        first C-RATES1 option that the negotiated framing structure and the
        R-MSG1 dual-latency bits allow, scaled to a fraction of the data
        bits per symbol each direction supports, with parity trimmed for
        small symbols.
        """
        def usable(o):
            if (o.dual("down") and not self.r_msg1["dual_down"]
                    or o.dual("up") and not self.r_msg1["dual_up"]):
                return False
            try:
                o.bits("down", self.mode), o.bits("up", self.mode)
            except ValueError:
                return False
            return True

        if self.stm or self.profile.fixed_rates:
            # STM bearer rates are fixed by the V-C interface: offer the
            # C-RATES1 options unscaled (C-RATES-RA as a copy of C-RATES1).
            return tuple(o if usable(o) else option(1, 1) for o in self.profile.c_rates1)
        template = next((o for o in self.profile.c_rates1 if usable(o)), option(1, 1))
        code = bitloading.coding(self.coded, self.profile.rs_coding_gain_db[1])
        up = bitloading.data_capacity(self.snr_up, margin_db=self.profile.up_margin,
                                      max_bits=self.r_msg1["max_bits"], **code)
        down = self.r_ra["bmax"] - (bitloading.trellis_overhead(self.r_ra["loaded"])
                                    if self.coded else 0)
        out = []
        for fraction in self.profile.ra_fractions:
            choice = scaled(template, {"down": fraction * down, "up": fraction * up}, self.mode,
                            self.profile.c_half_s and bool(self.r_msg1["half_s"]))
            out.append(choice or option(1, 1))
        return tuple(out)

    @property
    def mode(self):
        """Framing structure: the lower of C-MSG1's and R-MSG1's (10.6.4.4)."""
        return min(self.profile.c_framing, self.r_msg1["framing"])

    @property
    def coded(self):
        """Trellis coding is used if both C-MSG1 and R-MSG1 offer it (10.9.2.8)."""
        return self.profile.c_trellis and bool(self.r_msg1["trellis"])

    def make_maintenance(self):
        p = self.profile
        return maintenance.Maintenance(
            "C", eoc_script=p.eoc_script, target_margin=p.up_margin, coded=self.coded,
            gap_db=bitloading.coding(self.coded, self.profile.rs_coding_gain_db[1])["gap_db"],
            tx_max=p.n_down_max, rx_max=self.r_msg1["max_bits"], swap=p.bit_swap,
            attenuation=self.rates.get("up_attenuation", 0.0), stm=self.stm,
            ntr_ppm=p.ntr_ppm, clear_eoc_frames=p.c_clear_eoc if self.eoc_clear else None)

    # ATU-C receiver ----------------------------------------------------------
    def receive(self):
        yield ("skip", C_QUIET * N)
        detector = Detector("reverb", self.annex)
        limit = C_PILOT1A_MAX if self.ack1 else C_PILOT1_MAX
        while True:
            block = self.rx_pos // N
            if detector.push((yield ("read", N))):
                self.sync = block
                self.log(block * N, "detected R-REVERB1")
                break
            if block >= C_QUIET + limit:
                self.reset("C-PILOT1 timed out before R-REVERB1 acquisition")
                return

        # 512-symbol timer: measure R-REVERB1 for cut-back and timing.
        mean = yield from self.reverb_mean(C_SCHEDULE[0][0] - 1, self.up_bins)
        power = sum(abs(mean[k]) ** 2 / 2 for k in self.cutback_bins)
        self.upstream_dbm = self.rx_dbm(power, UP_PSD, UP_TONE_POWER)
        self.n_pcb = (annex_b.power_cutback if self.isdn else power_cutback)(self.upstream_dbm)
        self.eq = Equalizer(mean, r_reverb_bins(self.annex), self.up_bins, self.pilot)

        if self.training_dsp:
            for _ in range(512):
                self.training_dsp.receive((yield ("read", N)))

        # From C-REVERB3 on, watch for the R-REVERB2 to R-SEGUE1 reversal.
        if self.canceller:
            yield from self.train_canceller(self.sync + C_SCHEDULE[2][0] + EC_MARGIN, "C-ECT")
        yield ("skip", (self.sync + C_SCHEDULE[-3][0]) * N - self.rx_pos)
        reference = {k: mean[k] for k in self.cutback_bins}
        before = 1.0
        while True:
            block = self.rx_pos // N
            score = block_score(spectrum((yield ("read", N))), reference)
            if score < -0.5:
                self.far_segue1 = block
                self.log(block * N, "detected R-SEGUE1")
                break
            if block - self.sync > C_SCHEDULE[-1][0] + SEGUE_WAIT:
                self.reset("ATU-C did not detect R-SEGUE1")
                return
            before = score
        edge = self.eq.edge(block, before, score)
        yield ("skip", edge + SEGUE * N - self.rx_pos)
        self.log(self.rx_pos, "aligned to R-REVERB3 cyclic prefix")

        # R-REVERB3 (indefinite), then R-SEGUE2 and the 1-bit messages.
        eq = self.eq
        if (yield from self.watch_segue(eq, "R-SEGUE2")) is None:
            return
        yield ("skip", (SEGUE - 1) * SYMBOL)
        bits = self.bits_1(eq, (yield from self.read_symbols(464)))
        try:
            if bits_to_bytes(bits[:32]) != PREFIX:
                raise MessageError("R-RATES1 prefix error")
            self.r_rates1 = decode_r_rates1(bits_to_bytes(check_crc(bits[32:400], "R-CRC1")))
            self.r_msg1 = R_MSG1.decode(check_crc(bits[400:], "R-CRC2"), "R-MSG1")
        except MessageError as exc:
            self.reset(str(exc))
            return
        self.log(self.rx_pos, f"received R-RATES1/R-MSG1 (Nupmax={self.r_msg1['max_bits']})")

        # R-MEDLEY: estimate upstream SNR on the first MEDLEY_WINDOW symbols.
        window = 4096 if self.training_dsp else MEDLEY_WINDOW
        if self.training_dsp:
            for _ in range(window):
                self.training_dsp.measure_medley((yield ("read", SYMBOL)))
            self.snr_up, self.power_up = self.training_dsp.upstream_result(self.upstream_mask)
        else:
            meter = MedleyMeter("up", self.up_bins if self.isdn else range(1, 32), annex=self.annex)
            for i in range(MEDLEY_WINDOW):
                meter.push(eq, (yield ("read", SYMBOL)), i)
            self.snr_up, self.power_up = meter.result()
        if self.upstream_mask is not None:
            # Restrict offers and C-B&G together, without changing the
            # measured MEDLEY power used for attenuation reporting.
            self.snr_up = {k: s for k, s in self.snr_up.items() if k in self.upstream_mask}
        yield ("skip", (MEDLEY - window) * SYMBOL)

        # R-REVERB4, R-SEGUE3, R-MSG-RA .. R-CRC-RA2.
        if (yield from self.watch_segue(eq, "R-SEGUE3")) is None:
            return
        yield ("skip", (SEGUE - 1) * SYMBOL)
        bits = self.bytes_8(eq, (yield from self.read_symbols(15)), self.r_msg_bins)
        try:
            ra = R_MSG_RA.decode(check_crc(bits[:96], "R-CRC-RA1"), "R-MSG-RA")
            ra["option"] = parse_pattern(value_of(check_crc(bits[96:], "R-CRC-RA2")),
                                         allow_none=True)
        except MessageError as exc:
            self.reset(str(exc))
            return
        self.r_ra = ra
        self.log(self.rx_pos, f"received R-MSG-RA (Bmax={ra['bmax']}) / R-RATES-RA ({ra['option']})")

        start = yield from self.watch_segue(eq, "R-SEGUE-RA")
        if start is None:
            return
        self.r_segue_ra = start
        yield ("skip", (SEGUE - 1) * SYMBOL)
        bits = self.bytes_8(eq, (yield from self.read_symbols(9)), self.r_msg_bins)
        try:
            msg2 = R_MSG2.decode(check_crc(bits[:48], "R-CRC3"), "R-MSG2")
            self.r_rates2_pattern = value_of(check_crc(bits[48:], "R-CRC4"))
            msg2["option"] = parse_pattern(self.r_rates2_pattern)
        except MessageError as exc:
            self.reset(str(exc))
            return
        if msg2["option"] is None:
            self.reset("R-RATES2 reports that all options fail")
            return
        self.r_msg2 = msg2
        self.log(self.rx_pos, f"received R-MSG2 / R-RATES2 (option {msg2['option']})")

        if (yield from self.watch_segue(eq, "R-SEGUE4")) is None:
            return
        yield ("skip", (SEGUE - 1) * SYMBOL)
        symbols = yield from self.read_symbols(512)
        try:
            if self.training_dsp and self.training_dsp.native_rbg:
                table = self.training_dsp.receive_rbg(eq, symbols)
                self.check_down_table(table, firmware_sync=self.training_dsp.rbg_sync)
            else:
                bits = self.bytes_8(eq, symbols, self.r_msg_bins)
                table = bitloading.decode("r", bits_to_bytes(check_crc(bits, "R-CRC5")))
                self.check_down_table(table)
        except (MessageError, ValueError) as exc:
            self.reset(str(exc))
            return
        self.down_table = table
        self.r_bg = self.rx_pos
        self.log(self.rx_pos, "received R-B&G")

        dsp = self.training_dsp
        if dsp and dsp.native_rbg:
            dsp.prepare_transition(self.up_table)
            # R-REVERB6 continues while C-SEGUE3 owns the shared timer.
            waited = 0
            while dsp.data_control is None:
                if waited == SHOWTIME_WATCH:
                    self.reset("D50 did not start C-SEGUE3")
                    return
                yield ("read", SYMBOL)
                waited += 1
            status = 0
            for _ in range(dsp.field("RSEGUE5A", 12)):
                status = dsp.transition_rx("RSEGUE5A", eq, (yield ("read", SYMBOL)))
                if status:
                    break
            if status != 1:
                self.reset("D50 missed R-SEGUE5")
                return
            self.log(self.rx_pos-SYMBOL, "D50 detected R-SEGUE5")
            for _ in range(dsp.field("RSEGUE5B", 12)):
                if dsp.transition_rx("RSEGUE5B", eq, (yield ("read", SYMBOL))):
                    self.reset("D50 rejected R-SEGUE5")
                    return
        else:
            if (yield from self.watch_segue(eq, "R-SEGUE5", SHOWTIME_WATCH)) is None:
                self.done = True
                return
            yield ("skip", (SEGUE - 1) * SYMBOL)
        option = self.c_rates_ra[self.r_msg2_up - 1]
        config, coded = (dsp.rx_frame if dsp and dsp.native_rbg else
                         (option.framing("up", self.mode), self.coded))
        yield from self.receive_data(eq, config, self.up_table, coded, self.profile.showtime_superframes)

    def check_down_table(self, table, *, firmware_sync=None):
        loaded = [e for e in table if e.bits]
        target = self.c_rates_ra[self.r_msg2["option"] - 1].bits("down", self.mode)
        if table_data_bits(table, self.coded) != target:
            raise MessageError("R-B&G does not carry the selected downstream rate")
        if any(e.bits == 1 or e.bits > self.profile.n_down_max for e in table):
            raise MessageError("R-B&G exceeds the downstream constellation limits")
        expected = round(psd.gsync(table) * bitloading.UNITY)
        pilot = table[self.pilot - 1]
        if pilot.bits or not pilot.gain or not loaded or any(not e.gain for e in loaded):
            raise MessageError("R-B&G has an invalid pilot or data gain")
        # The firmware's own gsync is an extra check, never a substitute for
        # the pilot rule (b64 = 0, g64 = gsync, A.1.2.3.4).
        if firmware_sync is not None and abs(firmware_sync - expected) > 1:
            raise MessageError("D50 sync gain disagrees with loaded-tone RMS")
        if pilot.gain != expected:
            delta = 20 * math.log10(pilot.gain / expected)
            if abs(delta) > self.down_pilot_tolerance_db:
                raise MessageError("R-B&G pilot entry must be b=0, g=gsync")
            self.log(self.rx_pos, f"R-B&G interoperability: using advertised pilot gain "
                     f"{pilot.gain} (RMS {expected}, {delta:+.2f} dB)")


class Remote(Endpoint):
    side = "R"

    def __init__(self, *args):
        super().__init__(*args)
        self.pilot_detector = None
        self.first_reverb = None
        self.c_messages1_decoder = None
        self.c_adaptive_decoder = None
        self.c_final_decoder = None
        self.medley_readout = None
        self.rate_selector = None
        self.down_capacity = None
        self.down_allocate = None
        self.down_reply = None
        self.rate2_reply = None
        self.rate_ra_reply = None
        self.rate1_reply = None
        self.local_msg1 = None
        self.start = self.c_reverb_seen = self.eq = None
        self.downstream_psd = None
        self.c_rates1 = self.c_msg1 = None
        self.snr_down = self.power_down = None
        self.c_ra = self.c_msg_ra = self.c_rates_ra = None
        self.c_msg2 = self.c_bg = self.c_segue3 = None
        self.fail = None
        self.native_reset = False

    # ATU-R transmitter -------------------------------------------------------
    def transmit(self):
        device = getattr(self.pilot_detector, "sachem", None)
        if device is None:
            yield from self._transmit()
            return
        yield from device.transmit(self)
        if not self.final:
            yield from self._showtime(device)

    def _transmit(self):
        first = True
        while self.start is None or self.tx_time // N < self.start:
            yield SILENCE, "R-QUIET2" if first else None
            first = False
        for (start, name, kind), (end, _, _) in zip(R_SCHEDULE, R_SCHEDULE[1:]):
            if name == "R-ECT" and self.canceller:
                kind = "reverb"         # Vendor-defined (10.5.4): wideband for EC training.
            signal = {"reverb": r_reverb(self.annex), "segue": r_segue(self.annex), "quiet": SILENCE}[kind]
            if name == "R-REVERB1" and self.first_reverb is not None:
                signal = self.first_reverb
            for i in range(start, end):
                yield signal, name if i == start else None

        self.cp_tx = True
        reverb, segue = up_signal("reverb", self.annex), up_signal("segue", self.annex)
        p = self.profile
        n = 0
        while self.c_msg1 is None:
            if self.final:
                return
            if n >= R_REVERB3_MAX:
                self.reset("R-REVERB3 timed out before C-CRC2")
                return
            yield reverb, "R-REVERB3" if n == 0 else None
            n += 1
        for _ in range(20):
            yield reverb, None
        for i in range(SEGUE):
            yield segue, "R-SEGUE2" if i == 0 else None
        if self.rate1_reply is None:
            msg1 = R_MSG1.encode(framing=p.r_framing, trellis=int(p.r_trellis),
                                  dual_down=int(p.r_dual[0]), dual_up=int(p.r_dual[1]),
                                  half_s=int(p.r_half_s), ntr=int(p.r_ntr),
                                  echo_cancel=int(self.canceller is not None), max_bits=p.n_up_max)
            bits = prefixed(encode_r_rates1(self.c_rates1)) + with_crc(msg1)
        else:
            bits = bytes_to_bits(self.rate1_reply())
            self.local_msg1 = R_MSG1.decode(check_crc(bits[400:], "native R-CRC2"), "R-MSG1")
        bits = (flipped(bits[:400], "R-RATES1", p.faults, 32)
                + flipped(bits[400:], "R-MSG1", p.faults))
        labels = {0: "R-RATES1", 384: "R-CRC1", 400: "R-MSG1", 448: "R-CRC2"}
        for i, bit in enumerate(bits):
            yield segue if bit else reverb, labels.get(i)
        for i in range(MEDLEY):
            yield r_medley(i, self.annex), "R-MEDLEY" if i == 0 else None
        for i in range(128):
            yield reverb, "R-REVERB4" if i == 0 else None
        for i in range(SEGUE):
            yield segue, "R-SEGUE3" if i == 0 else None

        # R-MSG-RA from the downstream analysis, against the C-MSG1 margin.
        if self.snr_down is None:
            raise RuntimeError("downstream analysis is not complete")
        margin = self.c_msg1["margin"]
        _, loaded, data = self.loading(margin)
        data = 8 * (max(0, data) // 8)
        choice = (self.best_down(self.c_rates1, data) if self.rate_selector is None
                  else self.rate_selector("first", data))
        attenuation = ((19.9 if self.isdn else DOWN_MAX_POWER) - 2 * self.c_msg1["n_pcb"]
                       - self.rx_dbm(self.power_down, DOWN_PSD, DOWN_TONE_POWER))
        self.rates.update(down_attenuation=attenuation)
        if self.rate_ra_reply is None:
            selected = 0
            if choice:
                selected = round(bitloading.margin_for(
                    self.snr_without_pilot(), self.c_rates1[choice - 1].bits("down", self.mode),
                    max_bits=self.c_msg1["max_bits"], **self.code))
            bmax = data + (bitloading.trellis_overhead(loaded) if self.coded else 0)
            rsi = self.c_rates1[0].down.rsi
            k = max(0, data // 8 - rsi)
            msg_ra = R_MSG_RA.encode(r=rsi, k=min(511, k), loaded=min(255, loaded),
                                     attenuation=half_db(attenuation, 7), margin=min(31, selected),
                                     coding_gain=half_db(bitloading.TRELLIS_GAIN_DB
                                                         if self.coded else 0, 4),
                                     bmax=min(4095, bmax))
            pattern = select_pattern(choice) if choice else NO_SELECTION
            bits = with_crc(msg_ra) + with_crc(bits_of(pattern, 8))
        else:
            bits = bytes_to_bits(self.rate_ra_reply(margin, choice, half_db(attenuation, 7)))
        bits = (flipped(bits[:96], "R-MSG-RA", p.faults)
                + flipped(bits[96:], "R-RATES-RA", p.faults))
        yield from self.send_bytes(bits, {0: "R-MSG-RA", 10: "R-CRC-RA1",
                                          12: "R-RATES-RA", 13: "R-CRC-RA2"})

        if not (yield from self.wait(lambda: self.c_ra, "R-REVERB-RA", "C-CRC-RA2", 64)):
            return
        for i in range(SEGUE):
            yield segue, "R-SEGUE-RA" if i == 0 else None

        margin = self.c_msg_ra["margin"]
        bmax, _, data = self.loading(margin)
        choice = (self.best_down(self.c_rates_ra, data) if self.rate_selector is None
                  else self.rate_selector("adaptive", data))
        selected = 0
        if choice:
            down_bits = self.c_rates_ra[choice - 1].bits("down", self.mode)
            selected = round(bitloading.margin_for(self.snr_without_pilot(), down_bits,
                                                   max_bits=self.c_msg1["max_bits"],
                                                   **self.code))
        if self.rate2_reply is None:
            msg2 = R_MSG2.encode(attenuation=half_db(attenuation, 7), margin=min(31, selected),
                                 bmax=min(4095, bmax))
            bits = with_crc(msg2) + with_crc(bits_of(select_pattern(choice), 8))
        else:
            wire, report = self.rate2_reply(margin, choice, half_db(attenuation, 7))
            bits = bytes_to_bits(wire)
            bmax, selected = report["bmax"], report["margin"]
        self.rates.update(down_bmax=bmax, down_margin=selected)
        bits = (flipped(bits[:48], "R-MSG2", p.faults)
                + flipped(bits[48:], "R-RATES2", p.faults))
        yield from self.send_bytes(bits, {0: "R-MSG2", 4: "R-CRC3", 6: "R-RATES2", 7: "R-CRC4"})
        if not choice:
            self.reset("no downstream option in C-RATES-RA can be implemented")
            return
        self.down_option = choice

        if not (yield from self.wait(lambda: self.c_bg or self.fail, "R-REVERB5", "C-CRC5", 64)):
            return
        if self.fail:
            self.reset(self.fail)
            return
        for i in range(SEGUE):
            yield segue, "R-SEGUE4" if i == 0 else None
        self.rates.update(framing=self.mode, trellis=self.coded)
        if self.down_allocate is None:
            self.down_table = bitloading.fit(
                "r", self.snr_without_pilot(), down_bits, margin_db=margin, **self.code,
                max_bits=self.c_msg1["max_bits"], pilots={self.pilot: bitloading.UNITY},
                keep=[k for k, s in self.snr_without_pilot().items()
                      if s is not None and s > IN_BAND_SNR])
        else:
            self.down_table = self.down_allocate(down_bits, margin, self.coded)
        if self.down_reply is None:
            bg = with_crc(bytes_to_bits(bitloading.encode("r", self.down_table)))
        else:
            wire, self.down_table = self.down_reply(margin)
            bg = bytes_to_bits(wire)
        yield from self.send_bytes(flipped(bg, "R-B&G", p.faults), {0: "R-B&G", 510: "R-CRC5"})

        if not (yield from self.wait(lambda: self.c_segue3, "R-REVERB6", "C-SEGUE3", 0)):
            return
        for i in range(SEGUE):
            yield segue, "R-SEGUE5" if i == 0 else None
        yield from self._showtime()

    def _showtime(self, device=None):
        if device and device.tx_complete is None:
            raise RuntimeError("SACHEM did not complete the final SEGUE")
        option = self.c_rates_ra[self.c_msg2["option"][1] - 1]
        runtime = device.upstream if device else None
        data = self.send_data(option.framing("up", self.mode), self.up_table, 1 / 64,
                              36, self.coded, runtime=runtime)
        if device:
            while not device.online:
                yield next(data)
                device.tick(False)
            self.log(self.tx_time, "firmware approved showtime")
        self.final = "R-SHOWTIME"
        if device:
            for symbol in data:
                yield symbol
                device.tick(False)
                if device.line_reset:
                    self.native_reset = True
                    self.maintenance.monitor.stop_showtime()
                    self.leave_showtime("native modem reset")
                    return
        else:
            yield from data

    def wait(self, ready, name, awaited, extra):
        """Send REVERB until `ready`, then `extra` more symbols; 4000 at most."""
        reverb = up_signal("reverb", self.annex)
        n = 0
        while not ready():
            if self.final:
                return False
            if n >= REVERB_WAIT_MAX:
                self.reset(f"{name} timed out before {awaited}")
                return False
            yield reverb, name if n == 0 else None
            n += 1
        for _ in range(extra):
            yield reverb, name if n == 0 else None
            n += 1
        return True

    def send_bytes(self, bits, labels):
        for i in range(0, len(bits), 8):
            yield r_byte(value_of(bits[i:i + 8]), self.annex), labels.get(i // 8)

    def snr_without_pilot(self):
        return {k: s for k, s in self.snr_down.items() if k != self.pilot}

    def loading(self, margin):
        """(sum of b_i, loaded tones, data bits) at `margin` downstream."""
        if self.down_capacity is not None:
            return self.down_capacity(self.snr_without_pilot(), margin, self.coded)
        return bitloading.loading(self.snr_without_pilot(), margin_db=margin,
                                  max_bits=self.c_msg1["max_bits"], **self.code)

    def best_down(self, options, data):
        caps = self.local_msg1
        return best_option(options, "down", data, self.mode,
                           caps["dual_down"] if caps else self.profile.r_dual[0],
                           caps["half_s"] if caps else self.profile.r_half_s)

    @property
    def mode(self):
        framing = self.local_msg1["framing"] if self.local_msg1 else self.profile.r_framing
        return min(framing, self.c_msg1["framing"])

    @property
    def coded(self):
        trellis = self.local_msg1["trellis"] if self.local_msg1 else self.profile.r_trellis
        return bool(trellis and self.c_msg1["trellis"])

    @property
    def code(self):
        return bitloading.coding(self.coded, self.profile.rs_coding_gain_db[0])

    @property
    def up_max_bits(self):
        return self.local_msg1["max_bits"] if self.local_msg1 else self.profile.n_up_max

    def make_maintenance(self):
        """ATU-R maintenance state with the Table 9-3 data registers."""
        p = self.profile
        down = self.c_rates_ra[self.down_option - 1]
        up = self.c_rates_ra[self.c_msg2["option"][1] - 1]
        registers = remote_registers(down, up, self.rates.get("down_attenuation", 0),
                                     self.rates.get("down_margin", 0))
        return maintenance.Maintenance(
            "R", registers=registers, target_margin=self.c_msg_ra["margin"],
            coded=self.coded, gap_db=self.code["gap_db"], tx_max=self.up_max_bits,
            rx_max=self.c_msg1["max_bits"], swap=p.bit_swap,
            attenuation=self.rates.get("down_attenuation", 0.0), stm=self.stm,
            ntr=bool(self.c_msg1["ntr"]) and bool(self.local_msg1["ntr"] if self.local_msg1 else p.r_ntr),
            clear_eoc_frames=p.r_clear_eoc if self.eoc_clear else None)

    # ATU-R receiver ----------------------------------------------------------
    def receive(self):
        pilot = self.pilot_detector or Detector("pilot", self.annex)
        while True:
            block = self.rx_pos // N
            if pilot.push((yield ("read", N))):
                self.log(block * N, "detected C-PILOT1")
                advance = getattr(pilot, "advance_quiet", None)
                if advance is None:
                    self.start = block + R_WAIT
                else:
                    while self.rx_pos // N < C_QUIET + R_QUIET2_MAX:
                        yield ("skip", N)
                        if advance():
                            self.start = self.rx_pos // N
                            self.log(self.rx_pos, "pilot timer complete")
                            break
                    else:
                        self.reset("R-QUIET2 timed out waiting for pilot timer")
                        return
                break
            if block >= C_QUIET + R_QUIET2_MAX:
                self.reset("R-QUIET2 timed out before C-PILOT1 detection")
                return
        if self.start * N > self.rx_pos:
            yield ("skip", self.start * N - self.rx_pos)
        schedule = getattr(getattr(pilot, "sachem", None), "schedule", R_SCHEDULE)
        detector = getattr(pilot, "acquisition", None) or Detector("c-reverb", self.annex)
        while True:
            block = self.rx_pos // N
            if detector.push((yield ("read", N))):
                self.c_reverb_seen = block
                self.log(block * N, "detected C-REVERB1")
                break
            if block - self.start >= schedule[1][0]:
                self.reset("ATU-R did not acquire C-REVERB1 during R-REVERB1")
                return

        # 255 blocks well inside C-REVERB1 at any delay: level, timing, FEQ.
        observe = getattr(detector, "observe_reverb", None)
        mean = yield from self.reverb_mean(255, self.down_bins, observe)
        probe = self.down_bins[::16]
        power = sum(abs(mean[k]) ** 2 / 2 for k in probe) / len(probe)
        self.downstream_psd = DOWN_PSD + 10 * math.log10(power / DOWN_TONE_POWER)
        self.eq = Equalizer(mean, c_reverb_bins(self.down_bins[0], self.pilot), self.down_bins, self.pilot)

        # From R-REVERB2 on, watch for the C-REVERB3 to C-SEGUE1 reversal.
        observe_analysis = getattr(detector, "observe_analysis", None)
        if self.canceller:
            yield from self.train_canceller(self.start + schedule[2][0] + EC_MARGIN, "R-ECT", observe_analysis)
        if observe_analysis:
            while self.rx_pos // N < self.start + schedule[-3][0]:
                period = self.rx_pos // N - self.start
                observe_analysis((yield ("read", N)), period)
        else:
            yield ("skip", (self.start + schedule[-3][0]) * N - self.rx_pos)
        reference = {k: mean[k] for k in probe}
        before = 1.0
        while True:
            block = self.rx_pos // N
            score = block_score(spectrum((yield ("read", N))), reference)
            if score < -0.5:
                self.far_segue1 = block
                self.log(block * N, "detected C-SEGUE1")
                break
            if block - self.start > schedule[-1][0] + SEGUE_WAIT:
                self.reset("ATU-R did not detect C-SEGUE1")
                return
            before = score
        edge = self.eq.edge(block, before, score)
        yield ("skip", edge + SEGUE * N - self.rx_pos)
        self.log(self.rx_pos, "aligned to C-RATES1 cyclic prefix")

        eq = self.eq
        device = getattr(pilot, "sachem", None)
        try:
            if device:
                bits = yield from device.rx.read(self)
            else:
                symbols = yield from self.read_symbols(1072)
                bits = (self.bits_1(eq, symbols) if self.c_messages1_decoder is None
                        else self.c_messages1_decoder(eq, symbols))
            if bits_to_bytes(bits[:32]) != PREFIX:
                raise MessageError("C-RATES1 prefix error")
            self.c_rates1 = decode_c_rates(bits_to_bytes(check_crc(bits[32:1008], "C-CRC1")))
            msg1 = C_MSG1.decode(check_crc(bits[1008:], "C-CRC2"), "C-MSG1")
            if msg1["psd"] not in range(1, 8):
                raise MessageError("C-MSG1 reserved transmit PSD code")
            msg1["n_pcb"] = 7 - msg1["psd"]
        except MessageError as exc:
            self.reset(str(exc))
            return
        self.c_msg1 = msg1
        self.log(self.rx_pos, f"received C-RATES1/C-MSG1 (PSD -{40 + 2 * msg1['n_pcb']} dBm/Hz, "
                              f"margin {msg1['margin']} dB)")

        # The reference runs from tone 7, so an overlapped C-MEDLEY measures
        # there too; without it those tones read noise or echo alone.
        low = 33 if self.isdn else C_LOW_OVERLAP
        meter = MedleyMeter("down", range(low if self.isdn else 1, 256), low, self.annex)
        consumed = 0
        while meter.count < (getattr(device, "measurement_length", None) or MEDLEY_WINDOW):
            if consumed == MEDLEY:
                raise RuntimeError("receiver logger did not complete during C-MEDLEY")
            symbol = yield ("read", SYMBOL)
            if device is None or device.logging:
                meter.push(eq, symbol, consumed)
            consumed += 1
        self.snr_down, self.power_down = (meter.result() if self.medley_readout is None
                                         else self.medley_readout(meter))
        if device:
            device.measurement_ready(self.snr_without_pilot(), self.c_msg1["margin"], self.coded)
        # C-REVERB1 arrived under our own R-REVERB1 echo, so tones below the
        # FDM edge take their equalizer gain from C-MEDLEY, after R-ECT.
        for k in range(low, self.down_bins[0]):
            if k not in eq.gain and self.snr_down.get(k) is not None:
                eq.add_tone(k, meter.sum[k] / meter.count)
        if consumed < MEDLEY:
            yield ("skip", (MEDLEY - consumed) * SYMBOL)

        # C-REVERB4 runs until the ATU-C has our R-CRC-RA2; then C-SEGUE2.
        if (yield from self.watch_segue(eq, "C-SEGUE2")) is None:
            return
        yield ("skip", (SEGUE - 1) * SYMBOL)
        try:
            if device:
                bits = yield from device.rx.read(self)
            else:
                symbols = yield from self.read_symbols(130)
                bits = (self.bytes_8(eq, symbols, self.c_msg_bins) if self.c_adaptive_decoder is None
                        else self.c_adaptive_decoder(eq, symbols, self.c_msg_bins))
            rates = decode_c_rates(bits_to_bytes(check_crc(bits[:976], "C-CRC-RA1")),
                                   extended=True)
            msg_ra = C_MSG_RA.decode(check_crc(bits[976:], "C-CRC-RA2"), "C-MSG-RA")
        except MessageError as exc:
            self.reset(str(exc))
            return
        self.c_rates_ra, self.c_msg_ra = rates, msg_ra
        self.c_ra = self.rx_pos
        self.log(self.rx_pos, "received C-RATES-RA/C-MSG-RA")

        if (yield from self.watch_segue(eq, "C-SEGUE-RA")) is None:
            return
        yield ("skip", (SEGUE - 1) * SYMBOL)
        if device or self.c_final_decoder is not None:
            try:
                if device:
                    msg2, table = yield from device.rx.read(self)
                else:
                    msg2, table = self.c_final_decoder(
                        eq, (yield from self.read_symbols(73)), self.c_msg_bins, self.down_option)
            except MessageError as exc:
                self.reset(str(exc))
                return
            if msg2["option"] is None:
                self.fail = "C-RATES2 reports that all options fail"
                return
            self.c_msg2 = msg2
        else:
            bits = self.bytes_8(eq, (yield from self.read_symbols(9)), self.c_msg_bins)
            try:
                msg2 = C_MSG2.decode(check_crc(bits[:48], "C-CRC3"), "C-MSG2")
                msg2["option"] = parse_pattern(value_of(check_crc(bits[48:], "C-CRC4")),
                                               combined=True)
            except MessageError as exc:
                self.reset(str(exc))
                return
            if msg2["option"] is None:
                self.fail = "C-RATES2 reports that all options fail"
                self.log(self.rx_pos, "received C-RATES2: all options fail")
                return
            if msg2["option"][0] != self.down_option:
                self.reset("C-RATES2 changed the downstream option")
                return
            self.c_msg2 = msg2
            bits = self.bytes_8(eq, (yield from self.read_symbols(128 if self.isdn else 64)), self.c_msg_bins)
            try:
                table = bitloading.decode("c", bits_to_bytes(check_crc(bits, "C-CRC5")), annex=self.annex)
            except (MessageError, ValueError) as exc:
                self.reset(str(exc))
                return
        try:
            up = self.c_rates_ra[msg2["option"][1] - 1].bits("up", self.mode)
            if table_data_bits(table, self.coded) != up:
                raise MessageError("C-B&G does not carry the selected upstream rate")
            if any(e.bits == 1 or e.bits > self.up_max_bits for e in table):
                raise MessageError("C-B&G exceeds the upstream constellation limits")
        except (MessageError, ValueError) as exc:
            self.reset(str(exc))
            return
        self.up_table = table
        self.c_bg = self.rx_pos
        self.log(self.rx_pos, f"received C-MSG2/C-RATES2 {msg2['option']}/C-B&G")

        # C-SEGUE3: all ten symbols must be seen before R-SEGUE5.
        observe = device.rx_score if device else None
        if (yield from self.watch_segue(eq, "C-SEGUE3", observe=observe)) is None:
            return
        for _ in range(SEGUE - 1):
            score = eq.score((yield ("read", SYMBOL)))
            if observe:
                observe(score)
            if score >= -0.5:
                self.reset("C-SEGUE3 shorter than ten symbols")
                return
        self.c_segue3 = self.rx_pos
        self.log(self.rx_pos, "received all of C-SEGUE3")
        option = self.c_rates_ra[self.down_option - 1]
        runtime = device.downstream if device else None
        yield from self.receive_data(eq, option.framing("down", self.mode), self.down_table,
                                     self.coded, self.profile.showtime_superframes, runtime=runtime)


# --- Simulation --------------------------------------------------------------

@dataclass
class Result:
    trace: list
    central: str
    remote: str
    central_reason: str = None
    remote_reason: str = None
    measurements: Measurements = None
    rates: dict = field(default_factory=dict)
    down_table: tuple = None   # (ATU-C view, ATU-R view)
    up_table: tuple = None
    downstream: dict = None    # SHOWTIME receive counts at the ATU-R.
    upstream: dict = None      # SHOWTIME receive counts at the ATU-C.
    oam: dict = None           # Maintenance reports, keyed "C" and "R".
    transmit: dict = None      # SHOWTIME transmit PSD and clipping checks (psd.py).
    training_clock: dict = None # G.dmt REVERB estimates in ppm, by receiving endpoint.
    ghs_clock: dict = None      # G.hs estimates in ppm, by receiving endpoint.
    ghs_annex: str = None       # G.dmt annex the last G.hs session selected.
    showtime_exit: dict = None # Annex D (time, state, reason) of leaving SHOWTIME, by side.
    transfer_delay: dict = None  # 7.1.4 / 7.2.2 payload delay per direction and buffer.
    elapsed_samples: int = 0  # Physical duration of this G.dmt epoch.
    mute_remaining: dict = field(default_factory=dict)  # Per-direction samples still muted.
    power_lost: bool = False
    restart_attempts: int = 0
    previous_sessions: tuple = ()  # Completed G.dmt epochs before the last restart.

    @property
    def showtime(self):
        return self.central == "C-SHOWTIME" and self.remote == "R-SHOWTIME"

    @property
    def link_up(self):
        return self.showtime and not self.showtime_exit


def _simulate(c, r, stop, limit):
    rx = {c: c.receive(), r: r.receive()}
    tx = {c: c.transmit(), r: r.transmit()}
    pending = {e: next(rx[e]) for e in (c, r)}
    idle = ("skip", 64 * N)
    time = 0
    while not stop():
        events = []
        for order, e in enumerate((c, r)):
            request, n, *steering = pending[e]
            clocked = bool(steering) or e.link_in.clock_training
            count, lookahead = n, 0
            if clocked:
                phase, rate = steering or (0.0, e.training_rate)
                count = e.link_in.sampler.window(phase, rate, n)[2]
                lookahead = int(request == "read")
            events.append((e.rx_time + count + lookahead, 0, order, e))
            events.append((e.tx_time, 1, order, e))
        time, kind, _, e = min(events)
        if time > limit:
            raise RuntimeError("bench time limit reached")
        if kind == 0:
            request, n, *steering = pending[e]
            link = e.link_in
            if steering or link.clock_training:
                phase, rate = steering or (0.0, e.training_rate)
                if request in ("skip", "clock-skip"):
                    data = link.skip_clocked(n, rate)
                else:
                    data = link.read_clocked(n, phase, rate, fft_only=request == "clock")
            else:
                start = link.taken
                data = link.read(n) if request == "read" else link.skip(n)
                if request == "read" and (e.hybrid.taps or e.canceller):
                    # Near-end echo through the hybrid, then the canceller.
                    data = e.hybrid.add_echo(start, data)
                    if e.canceller:
                        data = e.canceller.cancel(e.hybrid, start, data)
            e.rx_time = link.taken
            e.rx_pos += n
            if e.final in ("C-SILENT1", "R-SILENT0"):
                pending[e] = idle
                continue
            try:
                pending[e] = rx[e].send(data)
            except StopIteration:
                pending[e] = idle
        else:
            samples, label = None, None
            if e.final not in ("C-SILENT1", "R-SILENT0"):
                try:
                    samples, label = next(tx[e])
                except StopIteration:
                    pass
            if samples is None:
                samples = QUIET_CP if e.cp_tx else SILENCE
            if label:
                e.log(e.tx_time, label)
            if e.hybrid.taps or e.canceller:
                e.hybrid.record(e.tx_time, getattr(samples, "samples", samples))
            e.tx_time += e.link_out.write(samples)
    return time


def initialize(selection=AnnexA.R_ACK2 | AnnexA.ATM, *, delay=774, reverse_delay=None,
               gain=1.0, reverse_gain=None, noise=0.0, profile=Profile(), until="showtime",
               clock_rates=None, mute_samples=None, line_noise=None, rx_agc=None,
               remote_pilot_factory=None, remote_first_reverb=None, remote_c_messages1=None,
               remote_c_adaptive=None, remote_medley_readout=None, remote_rate_selector=None,
               remote_down_capacity=None, remote_down_allocate=None, remote_c_final=None,
               remote_down_reply=None, down_pilot_tolerance_db=0.0, remote_rate2_reply=None,
               remote_rate_ra_reply=None, remote_rate1_reply=None, upstream_mask=None, central_training_dsp=None,
               central_exchange=None, remote_exchange=None):
    """Run G.992.1 initialization from QUIET2 to SHOWTIME or a reset.

    `delay` and `gain` describe the upstream path (ATU-R to ATU-C); the
    reverse_ values the downstream path. With until="training" the run stops
    at the boundary of the first prefixed signals, C-RATES1 and R-REVERB3.
    Optional remote hooks supply training-signal or message functions, a
    MEDLEY measurement adapter, and the downstream rate selector.
    A live ATM exchange is polled for outgoing (header, payload) pairs;
    its up(cell) method consumes incoming cells on the first bearer.
    """
    if profile.annex not in ("A", "B"):
        raise ValueError("initialization supports Annex A or B")
    training = selection & (AnnexA.R_ACK1 | AnnexA.R_ACK2)
    if training not in (AnnexA.R_ACK1, AnnexA.R_ACK2):
        raise ValueError("select exactly one of R-ACK1 and R-ACK2")
    if not isinstance(profile.atm_up_offset, int) or profile.atm_up_offset not in range(8):
        raise ValueError("ATM bit offset must be in 0..7")
    if profile.atm_up_offset:
        if selection & AnnexA.STM or min(profile.c_framing, profile.r_framing) != 0:
            raise ValueError("upstream bit offset requires ATM framing mode 0")
    if profile.aal5_vci is not None and (type(profile.aal5_vci) is not int or not 32 <= profile.aal5_vci <= 65535):
        raise ValueError("AAL5 user VCI must be in 32..65535")
    for packets in (profile.aal5_down, profile.aal5_up):
        if packets is not None:
            if selection & AnnexA.STM:
                raise ValueError("AAL5 requires ATM transport")
            if not isinstance(packets, tuple):
                raise ValueError("AAL5 traffic must be a tuple of packets")
            for packet in packets:
                aal5.validate(packet)
    trace = []
    ppm = profile.clock_ppm
    if profile.clock_start not in ("acquisition", "showtime"):
        raise ValueError("clock_start must be 'acquisition' or 'showtime'")
    up = Link(delay, gain, noise, 15)
    down = Link(delay if reverse_delay is None else reverse_delay,
                gain if reverse_gain is None else reverse_gain, noise, 72)
    paths = {"up": up, "down": down}
    for direction, length in (mute_samples or {}).items():
        paths[direction].add_outage(0, length)
    for direction, agc in (rx_agc or {}).items():
        paths[direction].agc = agc
    for direction, variances in (line_noise or {}).items():
        if ppm:
            raise ValueError("line_noise needs the nominal sample clock")
        paths[direction].set_line_noise(variances)
    if ppm:
        up.sampler = clock_recovery.Sampler(ppm, reciprocal=True)
        down.sampler = clock_recovery.Sampler(ppm)
        up.clock_training = down.clock_training = profile.clock_start == "acquisition"
    c = Central(selection, profile, up, down, trace)
    c.training_dsp = central_training_dsp
    c.upstream_mask = None if upstream_mask is None else frozenset(upstream_mask)
    r = Remote(profile, down, up, trace)
    c.exchange, r.exchange = central_exchange, remote_exchange
    if remote_pilot_factory is not None:
        r.pilot_detector = remote_pilot_factory()
    if remote_first_reverb is not None and len(remote_first_reverb) != N:
        raise ValueError("R-REVERB1 override requires one DMT symbol")
    r.first_reverb = remote_first_reverb
    r.c_messages1_decoder = remote_c_messages1
    r.c_adaptive_decoder = remote_c_adaptive
    r.c_final_decoder = remote_c_final
    r.medley_readout = remote_medley_readout
    r.rate_selector = remote_rate_selector
    r.down_capacity = remote_down_capacity
    r.down_allocate = remote_down_allocate
    r.down_reply = remote_down_reply
    r.rate2_reply = remote_rate2_reply
    r.rate_ra_reply = remote_rate_ra_reply
    r.rate1_reply = remote_rate1_reply
    if not 0 <= down_pilot_tolerance_db <= 1.0:
        raise ValueError("invalid simulated downstream pilot tolerance")
    c.down_pilot_tolerance_db = r.down_pilot_tolerance_db = down_pilot_tolerance_db
    if up.clock_training and profile.clock_recovery and clock_rates:
        for end in (c, r):
            end.training_rate = clock_rates[end.side]
    c.stm = r.stm = bool(selection & AnnexA.STM)
    c.eoc_clear = r.eoc_clear = bool(selection & AnnexA.EOC_CLEAR)
    if until == "training":
        def stop():
            if c.reason or r.reason:
                raise InitReset(c.reason or r.reason)
            return c.cp_tx and r.cp_tx and c.far_segue1 is not None and r.far_segue1 is not None
        limit = 12_000 * N
    elif until == "showtime":
        # Return control to the board bench as soon as it asserts modem reset.
        # The old receiver must not deliver samples or interrupts during upload.
        stop = lambda: r.native_reset or (c.done and r.done)
        limit = (80_000 + 69 * profile.showtime_superframes) * SYMBOL
    else:
        raise ValueError("until must be 'training' or 'showtime'")
    elapsed = _simulate(c, r, stop, limit)
    trace.sort(key=lambda event: event[0])
    measured = Measurements(c.upstream_dbm, c.n_pcb, r.downstream_psd)
    result = Result(trace, c.final or "incomplete", r.final or "incomplete",
                    c.reason, r.reason, measured, {**r.rates, **c.rates})
    result.elapsed_samples = elapsed
    result.mute_remaining = {name: link.muted_until(elapsed) - elapsed
                             for name, link in paths.items()}
    result.power_lost = r.power_lost
    if up.clock_training:
        result.training_clock = {e.side: clock_recovery.offset_ppm(e.training_rate)
                                 for e in (c, r)}
    if result.showtime:
        result.down_table = (c.down_table, r.down_table)
        result.up_table = (c.up_table, r.up_table)
        result.downstream = getattr(r, "data", None)
        result.upstream = getattr(c, "data", None)
        result.oam = {e.side: e._maintenance.report() for e in (c, r) if e._maintenance}
        result.showtime_exit = {e.side: e.showtime_exit for e in (c, r) if e.showtime_exit}
        result.transfer_delay = {"down": transfer_delay(c, r), "up": transfer_delay(r, c)}
        result.transmit = {e.side: e.tx_monitor.report() for e in (c, r)
                           if getattr(e, "tx_monitor", None)}
    return result


def _advance_mutes(mute, samples):
    return {path: length - samples for path, length in mute.items() if length > samples}


def run(delay_samples=387, gain=1.0, noise=0.0, reverse_gain=None, reverse_delay=None,
        *, remote_capabilities=None, central_capabilities=None, profile=Profile(),
        max_restarts=TRAIN_TRIES, mute_samples=None, ghs=None, **options):
    """Negotiate over G.hs PCM, then initialize in a 2.208 MS/s epoch.

    The ATU-C always offers both training sequences in CL (10.2.1); limit
    remote_capabilities to R_ACK1 to have the ATU-R select it.
    Capabilities may be ordered {annex: options} modes, as for
    ghs_pcm.simulate_negotiation. The annex G.hs selects replaces
    profile.annex. `ghs` supplies the (remote, central) modems of a
    negotiation already completed with these capabilities; restarts
    negotiate afresh.
    After persistent LOS or LOF, start a fresh handshake while any
    remaining line mute is still active. SHOWTIME fault schedules apply
    to the first epoch only.
    """
    from ghs_negotiation import DEFAULT_CAPABILITIES
    from ghs_pcm import NegotiationTimeout, simulate_negotiation
    if not isinstance(max_restarts, int) or max_restarts < 0:
        raise ValueError("max_restarts must be a non-negative integer")
    caps = DEFAULT_CAPABILITIES if remote_capabilities is None else remote_capabilities
    central = DEFAULT_CAPABILITIES if central_capabilities is None else central_capabilities
    ppm = profile.clock_ppm if profile.clock_start == "acquisition" else 0.0
    trace, sessions = [], []
    offset, mute = 0, mute_samples or {}
    for attempt in range(max_restarts + 1):
        if attempt:
            trace.append((offset, f"Annex D restart {attempt}: G.hs R-TONES-REQ"))
        try:
            if attempt or ghs is None:
                r, c = simulate_negotiation(
                    delay_samples, gain, noise, reverse_gain, reverse_delay,
                    remote_capabilities=caps, central_capabilities=central, annex=profile.annex,
                    clock_ppm=ppm, recover_clock=profile.clock_recovery,
                    mute_samples={path: (length + 1) // 2 for path, length in mute.items() if length})
            else:
                r, c = ghs
        except NegotiationTimeout as exc:
            if not attempt:
                raise
            elapsed = 2 * exc.elapsed_samples
            offset += elapsed
            mute = _advance_mutes(mute, elapsed)
            trace.append((offset, f"G.hs restart timed out: {exc}"))
            if attempt < max_restarts:
                continue
            result = Result(trace, "C-SILENT1", "R-SILENT0", str(exc), str(exc),
                            mute_remaining=mute)
            break
        if not (r.done and c.done and r.negotiation.selection == c.negotiation.selection):
            raise RuntimeError("no agreed post-cleardown handoff")
        annex = r.negotiation.annex
        if annex not in ("A", "B"):
            raise RuntimeError(f"G.hs selected Annex {annex}; initialize it with annex_c_bench.py")
        profile = replace(profile, annex=annex)
        elapsed = 2 * r.epoch_samples
        mute = _advance_mutes(mute, elapsed)
        if attempt:
            offset += elapsed
            trace.append((offset, "G.hs restart cleardown complete"))
        rates = {modem.startup.side.upper(): modem.rx.clock_rate for modem in (c, r)} if ppm else None
        result = initialize(c.negotiation.selection, delay=2 * delay_samples,
                            reverse_delay=None if reverse_delay is None else 2 * reverse_delay,
                            gain=gain, reverse_gain=reverse_gain, noise=noise, profile=profile,
                            clock_rates=rates, mute_samples=mute, **options)
        if rates:
            result.ghs_clock = {side: clock_recovery.offset_ppm(rate) for side, rate in rates.items()}
        result.ghs_annex = annex
        trace.extend((offset + sample, event) for sample, event in result.trace)
        needs_restart = result.showtime_exit or (attempt and not result.showtime)
        if not needs_restart or result.power_lost or attempt == max_restarts:
            break
        sessions.append(result)
        offset += result.elapsed_samples
        mute = result.mute_remaining
        profile = replace(profile, outage=(), sync_outage=(), interference=(), r_power_loss=None)
    result.trace = sorted(trace, key=lambda event: event[0])
    result.restart_attempts = attempt
    result.previous_sessions = tuple(sessions)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--annex", choices=("A", "B"), default="A")
    p.add_argument("--delay-samples", type=int, default=387, help="G.hs path samples")
    p.add_argument("--gain", type=float, default=1.0, help="upstream path gain")
    p.add_argument("--reverse-gain", type=float, default=None, help="downstream path gain")
    p.add_argument("--noise", type=float, default=0.005)
    p.add_argument("--r-ack1", action="store_true", help="negotiate the R-ACK1 sequence")
    p.add_argument("--framing", type=int, choices=range(4), default=3,
                   help="framing structure both ends offer (7.4)")
    p.add_argument("--no-trellis", action="store_true", help="ATU-R offers no trellis coding")
    p.add_argument("--dual-latency", action="store_true",
                   help="offer AS0/LS0 fast and AS1/LS1 interleaved (needs --framing 0-2)")
    p.add_argument("--stm", action="store_true",
                   help="STM transport: DS1 on AS0 and 16 kbit/s C-channels, framing 0")
    p.add_argument("--ntr-ppm", type=float, default=None,
                   help="ATU-C transports an NTR this many ppm from its sampling clock")
    p.add_argument("--half-s", action="store_true",
                   help="both ends support S = 1/2 downstream above ~8 Mbit/s (7.6.4)")
    p.add_argument("--superframes", type=int, default=Profile.showtime_superframes,
                   help="SHOWTIME superframes each receiver checks")
    p.add_argument("--eoc-read", type=int, action="append", default=[], metavar="REG",
                   help="ATU-C reads ATU-R EOC register REG (0-F, repeatable)")
    p.add_argument("--interferer", type=int, metavar="BIN",
                   help="add a downstream tone at BIN after 2 superframes (bit swap)")
    p.add_argument("--interferer-level", type=float, default=0.002)
    p.add_argument("--power-loss", type=int, metavar="SF",
                   help="ATU-R loses power at SHOWTIME superframe SF (dying gasp)")
    p.add_argument("--outage", type=int, nargs=2, metavar=("START", "LENGTH"),
                   help="blank both directions for LENGTH superframes starting at START")
    p.add_argument("--sync-outage", type=int, nargs=2, metavar=("START", "LENGTH"),
                   help="blank only the sync symbols for the specified superframes")
    p.add_argument("--restarts", type=int, default=TRAIN_TRIES, metavar="N",
                   help="limit automatic G.hs restart attempts (default: %(default)s)")
    p.add_argument("--tx-clip-db", type=float, metavar="DB",
                   help="clip the SHOWTIME transmit waveform DB above nominal data RMS")
    p.add_argument("--reduced-next", action="store_true",
                   help="check the downstream transmitter against the Figure A.2 PSD mask")
    p.add_argument("--mtpr", action="store_true",
                   help="measure multitone power ratio on the negotiated tones")
    p.add_argument("--clock-ppm", type=float, default=0.0, metavar="PPM",
                   help="free-running ATU-R sample-clock offset (±100 ppm)")
    p.add_argument("--clock-start", choices=("acquisition", "showtime"), default="acquisition",
                   help="start the offset at acquisition or only at SHOWTIME")
    p.add_argument("--no-clock-recovery", action="store_true",
                   help="leave the receive clocks free-running as a control")
    p.add_argument("--atm-up-offset", type=int, choices=range(8), default=0,
                   help="offset the upstream ATM stream by this many bits (framing 0)")
    p.add_argument("--aal5-vci", type=int, help="use VPI 0 and this user VCI for AAL5 packets in both directions")
    for direction in ("down", "up"):
        p.add_argument(f"--aal5-{direction}", action="append", metavar="FILE",
                       help="send one binary packet per file and verify delivery (repeatable)")
    a = p.parse_args()
    if a.atm_up_offset and (a.stm or a.framing != 0):
        p.error("--atm-up-offset requires --framing 0 and ATM transport")
    if a.superframes <= 0:
        p.error("--superframes must be positive")
    if a.aal5_vci is not None and not 32 <= a.aal5_vci <= 65535:
        p.error("--aal5-vci must be in 32..65535")
    packet_options = {"aal5_vci": a.aal5_vci}
    for direction in ("down", "up"):
        key = f"aal5_{direction}"
        paths = getattr(a, key)
        if not paths:
            continue
        if a.stm:
            p.error("AAL5 requires ATM transport")
        packets = []
        for path in paths:
            try:
                with open(path, "rb") as fh:
                    packet = fh.read(aal5.MAX_PACKET + 1)
                aal5.validate(packet)
            except (OSError, ValueError) as exc:
                p.error(f"{path}: {exc}")
            packets.append(packet)
        packet_options[key] = tuple(packets)
    if not math.isfinite(a.clock_ppm) or abs(a.clock_ppm) > clock_recovery.MAX_PPM:
        p.error(f"--clock-ppm must be within ±{clock_recovery.MAX_PPM} ppm")
    for flag, outage in (("--outage", a.outage), ("--sync-outage", a.sync_outage)):
        if outage and (outage[0] < 0 or outage[1] <= 0):
            p.error(f"{flag} requires a non-negative start and positive length")
    rates = Profile.c_rates1
    if a.dual_latency:
        rates = (dual(96, 96, 12, 12),) + rates[1:]
    stm_options = {}
    if a.stm:
        bf, bi = [0] * 10, [0] * 10
        bi[0], bf[4], bf[7], bi[8] = 48, 255, 255, 4
        rates = (RateOption(tuple(bf), tuple(bi), Latency(rsf=4, rsi=8, depth=16),
                            Latency(rsf=2, rsi=4, depth=4)),) * 4
        a.framing = 0
        stm_options = dict(stm_rates=(("down", 0, 1544),))
    profile = Profile(annex=a.annex, c_framing=a.framing, r_framing=a.framing, r_trellis=not a.no_trellis,
                      ntr_ppm=a.ntr_ppm, atm_up_offset=a.atm_up_offset, **stm_options, **packet_options,
                      c_rates1=rates, showtime_superframes=a.superframes,
                      c_half_s=a.half_s, r_half_s=a.half_s,
                      eoc_script=tuple(("read", r) for r in a.eoc_read),
                      r_power_loss=a.power_loss,
                      tx_clip_db=a.tx_clip_db, c_reduced_next=a.reduced_next,
                      clock_ppm=a.clock_ppm, clock_recovery=not a.no_clock_recovery,
                      clock_start=a.clock_start,
                      outage=tuple((d, *a.outage) for d in ("up", "down")) if a.outage else (),
                      sync_outage=tuple((d, *a.sync_outage) for d in ("up", "down"))
                      if a.sync_outage else (),
                      interference=(("down", 2, a.interferer, a.interferer_level),)
                      if a.interferer else ())
    transport = AnnexA.STM if a.stm else AnnexA.ATM
    caps = ((AnnexA.R_ACK1 if a.r_ack1 else AnnexA.R_ACK1 | AnnexA.R_ACK2) | transport
            if a.r_ack1 or a.stm else None)
    central = (AnnexA.R_ACK1 | AnnexA.R_ACK2 | AnnexA.ATM | AnnexA.STM) if a.stm else None
    try:
        result = run(a.delay_samples, a.gain, a.noise, a.reverse_gain, remote_capabilities=caps,
                     central_capabilities=central, profile=profile, max_restarts=a.restarts)
    except (ValueError, RuntimeError) as exc:
        p.exit(1, f"{exc}\n")
    for sample, event in result.trace:
        print(f"{sample / FS * 1000:9.2f} ms  {event}")
    if not a.no_clock_recovery:
        for stage, estimates in (("G.hs", result.ghs_clock),
                                 ("G.dmt training", result.training_clock)):
            for side, ppm in (estimates or {}).items():
                print(f"{stage} ATU-{side} clock: estimated offset {ppm:+.2f} ppm")
    if not result.showtime:
        p.exit(1, f"{result.central}: {result.central_reason}\n"
                  f"{result.remote}: {result.remote_reason}\n")
    if result.restart_attempts and result.link_up:
        print(f"SHOWTIME restored after {result.restart_attempts} G.hs restart attempt(s)")
    m, rates = result.measurements, result.rates
    print(f"nPCB={m.n_pcb}; downstream {rates['down_kbps']} kbit/s "
          f"(option {rates['down_option']}, margin {rates['down_margin']} dB, "
          f"attenuation {rates['down_attenuation']:.1f} dB); upstream {rates['up_kbps']} kbit/s "
          f"(option {rates['up_option']}, margin {rates['up_margin']} dB, "
          f"attenuation {rates['up_attenuation']:.1f} dB); framing structure "
          f"{rates['framing']}, trellis {'on' if rates['trellis'] else 'off'}")
    delivery_failed = False
    for name, counts, expected in (("downstream", result.downstream, profile.aal5_down),
                                   ("upstream", result.upstream, profile.aal5_up)):
        if expected is not None:
            received = (counts or {}).get("aal5_packets", ())
            errors = (counts or {}).get("aal5_errors", 0)
            partial = (counts or {}).get("aal5_partial", False)
            verified = received == expected and not errors and not partial
            delivery_failed |= not verified
            print(f"{name} AAL5: {len(received)}/{len(expected)} packets, "
                  f"{sum(map(len, received))} bytes, {errors} invalid, "
                  f"partial={partial}, {'verified' if verified else 'FAILED'}")
        if counts:
            print(f"{name} SHOWTIME: {counts['frames']} frames, {counts['cells']} cells, "
                  f"{counts['corrected']} RS corrections, {counts['uncorrectable']} uncorrectable, "
                  f"{counts['crc_errors']}/{counts['crc_checked']} CRC errors, "
                  f"{counts['hec_errors']} HEC errors, {counts['damaged_cells']} damaged cells")
            if "stm" in counts:
                print(f"{name} STM: {counts['stm']}, sync actions {counts['sync_actions']}")
            if "clock" in counts:
                timing = counts["clock"]
                tracked = (f"estimated offset {timing['estimated_ppm']:+.2f} ppm, "
                           f"peak tracking error {timing['peak_error_samples']:.3f} samples"
                           if timing["enabled"] else "free-running")
                print(f"{name} clock: {tracked}, "
                      f"sample displacement {timing['displacement_samples']:+.3f}")
    for side, report in sorted((result.transmit or {}).items()):
        if not report:
            continue
        name = "ATU-C" if side == "C" else "ATU-R"
        print(f"{name} transmit PSD: nominal {report['nominal_psd']:g} dBm/Hz, "
              f"peak data bin {report['max_psd']:g} dBm/Hz, "
              f"aggregate {report['aggregate_dbm']:g} dBm, "
              f"sync reference {report['sync_reference']:g} dBm/Hz, "
              f"clipped {report['clip_rate']:.2%}")
        for violation in report["violations"]:
            print(f"{name} transmit violation: {violation}")
        if a.mtpr:
            table = (result.down_table if side == "C" else result.up_table)[0]
            ratios = psd.mtpr(side, table, clip_db=a.tx_clip_db)
            failures = sum(measured < required for measured, required in ratios.values())
            print(f"{name} MTPR: {failures}/{len(ratios)} tones below their required ratio")
    for side, report in sorted((result.oam or {}).items()):
        name = "ATU-C" if side == "C" else "ATU-R"
        pm = report["pm"]
        counters = " ".join(f"{k}={v}" for k, v in pm.items() if k.endswith(("-L", "-LFE")))
        failed = [k for k, v in pm["failures"].items() if v]
        print(f"{name} G.997.1 over {pm['seconds']:.3f} s: {counters}, "
              f"active failures {failed or 'none'}")
        if side in (result.showtime_exit or {}):
            _, state, reason = result.showtime_exit[side]
            print(f"{name} left SHOWTIME for {state}: {reason} (Annex D)")
        print(f"{name} channel counters {pm['channel']}"
              + (f", ATM counters {pm['atm']}" if "atm" in pm else ""))
        if report.get("ntr") is not None:
            print(f"ATU-R NTR estimate {report['ntr']:+.1f} ppm from ib23-ib20")
        print(f"{name} near-end {report['near'] or 'clean'}; far-end {report['far'] or 'clean'}; "
              f"defects {[k for k, v in report['defects'].items() if v] or 'none'}")
        for role, event, superframe, detail in report["swaps"]:
            print(f"{name} bit swap {role} {event} at superframe {superframe}"
                  + (f": {detail}" if detail is not None else ""))
        if side == "C":
            for entry, outcome in report["eoc"]:
                print(f"ATU-C EOC {entry}: {outcome!r}")
            if report["lpr"]:
                print(f"ATU-C far-end LPR: {report['gasps']} dying gasp messages")
    if not result.link_up:
        p.exit(1, "Link ended in an Annex D silent state\n")
    if delivery_failed:
        p.exit(1, "AAL5 delivery failed. For incomplete transfers try more --superframes.\n")


if __name__ == "__main__":
    main()
