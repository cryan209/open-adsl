"""Drive the original 502T acquisition code with phase-continuous bench PCM.

Neither this controlled stimulus nor its internal energy readings prove
carrier recognition. The AFE clock/routing is a bench hypothesis.
"""
import os
import pickle
from argparse import ArgumentParser
from copy import copy, deepcopy
from dataclasses import dataclass
from hashlib import sha256
from math import cos, sin, sqrt, tau
from pathlib import Path
from random import Random
from struct import pack, unpack, unpack_from

from dmt import float_fft, gauss_add, spectrum
from gdmt_init import MEDLEY_WINDOW, Equalizer, MedleyMeter
from gdmt_training import r_reverb_bins
from ghs import CARRIERS, FLAG, FS, GALF, SPS, Signal, frame as frame_ghs
from ghs_negotiation import AnnexA, DEFAULT_CAPABILITIES, Negotiation
from ghs_pcm import Receiver

from .activation import run
from .atm_tc import AtmTc, firmware_counts
from .corrector import Corrector
from .loop import (CANCELLER, CANCELLER_CONTROL, CLOCK_RANGE, FFT_SCALE, FILTER, HYBRID, Cable, Clock, Crosstalk, Fault, Pair, Resampler,
                   Upstream, noise_snr, parse_crosstalk, parse_loop, steering, train_equalizer, up_gain)
from .mailbox import DSP_IDLE, Host, inspect
from .native import accelerate, plain
from .overlay import (DMA_ARMED, deliver_overlay, MATCHING_POINTERS, afe_config_readback, continuous, mailbox_replies,
                      next_frame, quiet_frames, request, timeout_reset, word)
from .tidsl import parse

BANK_SAMPLES = 544
STATE = 0x80007FFC
IDLE_LOOP = 0xF9B8
FRAME_RATE = 4000 * 69 / 68  # Interrupts a second, sync symbols included.
SLIPS = 64  # Samples that the 502T's clock may gain or lose before its symbols are counted wrong.
DSP_MHZ = 200  # Assumed. The longest frame handler needs at least 160.
PHASE_CASES = ("steady", "invert", "galf", "drop")
TX_COPY = 0x4EC
SECOND = 0x880       # From the first receive path's bank to the second's.
RX_FFT = 0x02010478  # 1: the receive bank holds FFT bins. 0: raw samples, while the firmware sets its receive gain.
TX_LIMIT = (0x8000CC34, 0x8000CE54)
DMA_START = 0x02000548  # After its source and destination: start, and the size in bytes.
PULSE_READS = frozenset((0x1B3E8, 0x1B3EC, 0x1B40C, 0x1B414))
CASES = {"quiet": (), "c-tones": CARRIERS["c"], "offset": (39, 55, 63),
         "pilot": (64,)}
MMIO_LOG = 1 << 19                       # Register writes kept before the log is trimmed.


def waveform(case, rate, level):
    """A fixed DAC-count amplitude at either plausible bench sample clock."""
    if rate not in (FS, 2 * FS) or not 0 <= level <= 32767:
        raise ValueError("expected a supported clock hypothesis and non-clipping level")
    period = 256 * (rate // FS)
    tones = CASES[case]
    return tuple(round(level * sum(cos(tau * k * i / period) for k in tones) / 3)
                 for i in range(period))


def pcm_block(wave, frame, onset=0, samples=BANK_SAMPLES):
    if not wave or frame < 0 or onset < 0 or samples not in (272, 512, BANK_SAMPLES):
        raise ValueError("expected a waveform and nonnegative frame indexes")
    if frame < onset:
        return (0,) * samples
    start = (frame - onset) * samples
    return tuple(wave[(start + i) % len(wave)] for i in range(samples))


def octet_phase(values, start, rate, octet):
    """Repeated differential octets on the continuous input grid."""
    if rate not in (FS, 2 * FS) or start < 0 or not 0 <= octet < 256:
        raise ValueError("expected a sample offset, bench rate and octet")
    symbol_samples = SPS * (rate // FS)
    period = []
    phase = 1
    for bit in range(8):
        if octet & (1 << bit):
            phase = -phase
        period.append(phase)
    if phase < 0:
        period += [-x for x in period]
    return tuple(v * period[((start + i) // symbol_samples) % len(period)]
                 for i, v in enumerate(values))


def phase_block(values, frame, case, after, rate):
    """Change only peer PCM, aligned to the continuous sample clock."""
    if case not in PHASE_CASES or not 0 <= after or rate not in (FS, 2 * FS):
        raise ValueError("expected a known phase probe, frame and sample clock")
    if frame < after or case == "steady":
        return values
    if case == "invert":
        return tuple(-v for v in values)
    if case == "drop":
        return (0,) * len(values)
    return octet_phase(values, (frame - after) * len(values), rate, GALF)


def fill(cpu, address, values):
    """Store signed halfwords, as the receive DMA does."""
    data = pack(f"<{len(values)}h", *values)
    if hasattr(cpu.ram_bytes, "write"):
        cpu.ram_bytes.write(address, data)
    else:
        cpu.ram_bytes.update((address + i, v) for i, v in enumerate(data))


def fft_bank(values, scale=128, dither=None):
    """Candidate receive adapter: one 512-sample period to signed I/Q pairs.

    Scale the unnormalised FFT by 1/128, then pack DC through bin 255.
    This is bench reconstruction, not verified hardware gain or byte order.
    Behind a copper pair the scale is 1/32: see loop.FFT_SCALE. A `dither`
    generator there turns the rounding error into noise. Otherwise a weak tone
    that repeats a few points, as in MEDLEY, always rounds the same way, looks
    noise-free and draws more bits than its data can carry.
    """
    if len(values) != 512:
        raise ValueError("expected one full 512-sample FFT period")
    transformed = float_fft(values)
    if dither:
        fraction = dither.random
        return tuple(max(-32768, min(32767, round(y / scale + fraction() - 0.5)))
                     for z in transformed[:256] for y in (z.real, z.imag)) + (0,) * 32
    return tuple(max(-32768, min(32767, round(y / scale)))
                 for z in transformed[:256] for y in (z.real, z.imag)) + (0,) * 32


DOWN_TONE = 10 ** (108.2 / 20)  # Unnormalised 512-point FFT of one C-MEDLEY tone, receive counts.
UP_TONE = 4595 * sqrt(2 / 25) / 8192  # Mean R-MEDLEY tone amplitude at the central receiver.


@dataclass(frozen=True)
class Noise:
    """White Gaussian receiver noise, by the SNR it leaves each MEDLEY tone.

    None is a silent line. The loop is flat and lossless, so an SNR of x dB
    stands for noise x dB below the transmit PSD. Downstream that PSD is 12 dB
    under nominal: the peer cuts back its power (nPCB=6) on so short a loop.
    Every frame has its own
    seed: a resumed run hears what an uninterrupted one did.

    `crosstalk` lists (service, pairs) that share the cable, for a copper pair.
    """
    down_db: float | None = None
    up_db: float | None = None
    seed: int = 1
    crosstalk: tuple = ()

    def coupled(self, network, way, seed, rate=2 * FS):
        """This way's crosstalk, in the units of `sigma_down`, `sigma_up` or the G.hs tap."""
        if not self.crosstalk:
            return None
        unit = Noise(*noise_snr(0))
        sigma = (unit.sigma_down() if way == "down" else unit.sigma_up() if rate == 2 * FS
                 else unit.sigma_up() * 8192 / 2)
        return Crosstalk(self.crosstalk, network, way, sigma, seed, rate)

    def sigma_down(self):
        """In counts, each 2.208-MS/s sample at the 502T."""
        return 0.0 if self.down_db is None else DOWN_TONE / sqrt(512) / 10 ** (self.down_db / 20)

    def sigma_up(self):
        """In G.dmt peer units, each 2.208-MS/s sample at the central end."""
        return 0.0 if self.up_db is None else UP_TONE * sqrt(512) / 2 / 10 ** (self.up_db / 20)

    def add(self, values, sigma, frame, way):
        if not sigma or not values:
            return values
        rng = Random(f"{self.seed}/{way}/{frame}")
        out = gauss_add(rng, values, 1.0, sigma)
        return tuple(round(v) for v in ([v + rng.gauss(0, sigma) for v in values] if out is None else out))

    def line(self, values, frame):
        """The same noise at the end of a copper pair, ahead of the converter."""
        if self.down_db is None:
            return values
        rng, sigma = Random(f"{self.seed}/down/{frame}"), self.sigma_down()
        out = gauss_add(rng, values, 1.0, sigma)
        return [v + rng.gauss(0, sigma) for v in values] if out is None else out

    def down(self, values, frame, clip=True):
        out = self.add(values, self.sigma_down(), frame, "down")
        return tuple(max(-32768, min(32767, v)) for v in out) if clip else out

    def handshake_up(self, values, frame):
        """The same noise density in the 552-kS/s tap that G.hs decoding uses."""
        return self.add(values, self.sigma_up() * 8192 / 2, frame, "up")


def tx_copy_samples(trace):
    """Observe the identified native copy, not the RX bank filled by the bench."""
    samples = []
    for pc, _, op in trace:
        if pc == TX_COPY and op.startswith("STH ["):
            dst = int(op[5:13], 16)
            if TX_LIMIT[0] <= dst < TX_LIMIT[1]:
                raw = int(op[15:], 16) & 0xffff
                samples.append(raw if raw < 0x8000 else raw - 0x10000)
    return tuple(samples)


def tx_buffer(cpu):
    """What the transmitter sends next: the copy's output, or what the firmware put over its silence.

    It trains the echo canceller with single impulses, written straight to the buffer.
    """
    samples = tx_copy_samples(cpu.trace)
    if not samples or any(samples):
        return samples
    start = next(int(op[5:13], 16) for pc, _, op in cpu.trace if pc == TX_COPY and op.startswith("STH [")
                 and TX_LIMIT[0] <= int(op[5:13], 16) < TX_LIMIT[1])
    data = bytes(cpu.guest_byte(start + i) for i in range(2 * len(samples)))
    return unpack(f"<{len(samples)}h", data)


def canceller_load(cpu, writes):
    """The taps that a DMA transfer among `writes` takes to the echo canceller, or None."""
    regs = {}
    for _, address, value in writes:
        regs[address] = value
        if address == DMA_START and regs.get(DMA_START - 4) == CANCELLER:
            source, size = regs[DMA_START - 8], value & 0xFFFF
            return unpack(f"<{size // 2}h", bytes(cpu.guest_byte(source + i) for i in range(size)))


def tx_tone_bins(samples, count=3):
    """Rank bins over a native 128-sample output block (one candidate grid period)."""
    if len(samples) != 128 or not any(samples):
        return ()
    def energy(k):
        real = sum(v * cos(tau * k * i / 128) for i, v in enumerate(samples))
        imag = sum(v * sin(tau * k * i / 128) for i, v in enumerate(samples))
        return real * real + imag * imag
    return tuple(sorted(sorted(range(1, 64), key=energy, reverse=True)[:count]))


class UpstreamMonitor:
    """Classify candidate A43 output as a measured signal, not a DSP state."""

    def __init__(self):
        self.receiver = Receiver("r", annex="A")
        self.latest = None
        self.framing = False
        self.events = []
        self.segments = []

    def observe(self, frame, samples):
        if len(samples) != 128:
            # Missing copy is unknown, not a block of silence or a contiguous
            # sample history through which the detector can keep its lock.
            self.receiver = Receiver("r", annex="A")
            self.latest = None
            self.framing = False
            return None
        # The tap spans one candidate 552-kS/s grid period, without the DMA
        # guard interval. Convert within that period; do not assume its wall
        # clock duration or carry interpolation across a reversal.
        lifted = tuple(y for i, x in enumerate(samples)
                       for y in (x / 8192, (x + samples[(i + 1) % 128]) / 16384))
        signal = self.receiver.receive(lifted)
        if signal is Signal.R_FLAG:
            self.framing = True
        elif signal is Signal.SILENCE:
            self.framing = False
        elif signal is Signal.R_TONE and self.framing:
            # Data containing long zero runs also has no phase reversals.
            # Do not interpret it as a new startup tone without silence.
            signal = None
        if self.receiver.segment is not None:
            self.segments.append((frame, self.receiver.segment.hex()))
        if signal != self.latest and signal is not None:
            self.events.append((frame, signal.value))
        self.latest = signal
        return signal


class PostSilencePeer:
    """After early acquisition, reply only to signals on the observed TX tap."""

    def __init__(self, mode, flag_delay_blocks=0):
        if not 0 <= flag_delay_blocks <= 64 or mode not in ("duplex", "half-duplex"):
            raise ValueError("unknown startup procedure")
        self.mode = mode
        self.flag_delay_blocks = flag_delay_blocks
        self.previous_galf = 0
        self.quiet_seen = False
        self.signal = Signal.C_TONES
        self.changed = 0
        self.events = []

    def observe(self, next_frame, upstream):
        response = None
        if self.signal is Signal.C_TONES:
            if upstream is Signal.SILENCE:
                self.quiet_seen = True
            elif self.quiet_seen and self.mode == "duplex" and upstream is Signal.R_TONE:
                response = Signal.C_GALF
            elif self.quiet_seen and self.mode == "half-duplex" and upstream is Signal.R_FLAG:
                response = Signal.SILENCE
        elif self.signal is Signal.C_GALF and upstream is Signal.R_FLAG:
            response = Signal.C_FLAG
        if response is not None:
            if response is Signal.C_FLAG:
                self.previous_galf = self.changed
                next_frame += self.flag_delay_blocks
            self.signal, self.changed = response, next_frame
            self.events.append((next_frame + 1, response.value))

    def emit(self, values, frame, rate):
        if self.signal is Signal.C_FLAG and frame < self.changed:
            return octet_phase(values, (frame - self.previous_galf) * len(values), rate, GALF)
        if self.signal is Signal.SILENCE:
            return (0,) * len(values)
        octet = {Signal.C_GALF: GALF, Signal.C_FLAG: FLAG}.get(self.signal)
        if octet is None:
            return values
        return octet_phase(values, (frame - self.changed) * len(values), rate, octet)


def disturb(faults, symbol, values, way, scale=1.0):
    """Apply the faults due; `scale` converts the upstream noise's units."""
    for fault in faults:
        if fault.hits(symbol, way):
            noise = None if fault.floor is None else Noise(*noise_snr(fault.floor))
            sigma = noise and scale * (noise.sigma_down() if way == "down" else noise.sigma_up())
            values = fault.apply(values, sigma, f"{way}/{symbol}")
    return values


SPANS = dict(down=(2, 4, 8), up=(2, 4))   # Symbols per Reed-Solomon codeword, besides 1.


def spread_options(central):
    """C-RATES-RA options whose codewords span as many symbols as pays best.

    With S = 1 the check bytes are sent anew in each symbol: 16 downstream and
    8 upstream, 512 and 256 kbit/s whatever the pair carries. A longer codeword
    shares them out. The interleaver's depth falls as S grows, so that the delay
    stays the same; a burst that it can mend is then shorter.
    """
    from dataclasses import replace
    from gdmt_init import Latency, option
    plain = type(central).rate_adaptive_options
    options, profile = plain(central), central.profile
    if central.stm or profile.fixed_rates:
        return options
    try:
        for direction, parity, delay in (("down", 16, 32), ("up", 8, 8)):
            for s in SPANS[direction]:
                latency = Latency(rsi=parity // s, s=s, depth=delay // s)
                # One small option: it is scaled up, and must itself fit in a codeword.
                central.profile = replace(profile, c_rates1=(option(1, 1, **{direction: latency}),))
                # A codeword over 255 bytes comes back with a smaller S and too little parity.
                options = tuple(
                    replace(old, bi=new.bi[:7] + old.bi[7:] if direction == "down" else old.bi[:7] + new.bi[7:],
                            **{direction: latency})
                    if getattr(new, direction) == latency and new.kbps(direction) > old.kbps(direction) else old
                    for old, new in zip(options, plain(central)))
    finally:
        central.profile = profile
    return options


class TrainingPeer:
    """Clock the G.dmt central endpoint from native 502T symbols."""

    def __init__(self, selection, noise=Noise(), network=None):
        from gdmt_init import C_SCHEDULE, Central, Link, Profile
        # The AU firmware starts its upstream scrambler from history 1.
        seed = 15 if noise.seed == 1 else f"{noise.seed}/up"
        self.up = Link(0, 1, 0 if network else noise.sigma_up(), seed)
        self.down = Link(0, 1, 0, 72)
        self.central = Central(selection, Profile(ar7_up_descrambler_state=1), self.up, self.down, [])
        self.central.eoc_clear = bool(selection & AnnexA.EOC_CLEAR)
        self.central.stm = bool(selection & AnnexA.STM)
        # The AU 502T advertises unity (512) for a measured RMS of 509.
        # Use its advertised gain within 0.1 dB, retaining all CRC and
        # bit allocation checks. Other modems keep the strict default.
        self.central.down_pilot_tolerance_db = 0.1
        self.tx = self.central.transmit()
        self.rx = self.central.receive()
        self.request = next(self.rx)
        self.written = 0
        self.observed = bytearray()  # Packed native TX, enough to rebuild this peer.
        self.cables = (Cable(network), Upstream(network, noise.sigma_up(), seed, noise.coupled(network, "up", seed))
                       ) if network else None
        if network:
            self.up.agc = 1 / up_gain(network)
            self.central.reverb_mean = self.reverb_mean
            self.central.rate_adaptive_options = lambda: spread_options(self.central)
        starts = {name: at for at, name, _ in C_SCHEDULE}
        self.reverb2 = starts["C-REVERB2"], starts["C-PILOT3"]
        self.reverb3 = starts["C-REVERB3"]  # R-REVERB2 runs beside it.
        self.medley = MedleyMeter("up", self.central.up_bins)
        self.again, self.late = [], []      # Spectra of R-REVERB2, and samples still to be cut in blocks.
        self.clock = Clock()
        self.down_sampler, self.up_sampler = Resampler(128), Resampler(32)
        self.up_sampler.held += [0.0] * 34      # The samples to come, for the first block.
        self.pulled = 0                     # Samples of the pair clocked in.
        self.showtime_at = None
        self.faults = ()                    # Set by replay.
        self.symbol = None                  # On a redial, set by replay: the faults' clock.

    def emit(self, *, wide_showtime_pcm=False):
        """Return the full FFT period; optionally widen the software intermediate.

        The replay FFT still packs signed sixteen-bit I/Q outputs. This option
        removes an earlier, artificial time-domain clamp during SHOWTIME
        without changing training, pilot calibration, or the FFT gain.
        """
        c = self.central
        if c.tx_time == self.down.taken:
            samples, label = next(self.tx)
            if label:
                c.log(c.tx_time, label)
            c.tx_time += self.down.write(samples)
        # Strip the 32-sample prefix before packing the 512-bin RX FFT.
        # Match the bench's 4000-count single-tone pilot.
        period = self.down.read(544 if c.cp_tx else 512)[-512:]
        counts = (round(x * 16000) for x in period)
        if wide_showtime_pcm and c.final == "C-SHOWTIME":
            return tuple(counts)
        return tuple(max(-32768, min(32767, x)) for x in counts)

    def pull(self, length, ppm=0.0):
        """Clock `length` samples off a copper pair, in receive counts.

        The 502T's clock is `ppm` faster than the central end's in this frame.
        """
        c, sampler = self.central, self.down_sampler
        self.clock.run(length, ppm)
        while sampler.missing(length):
            samples, label = next(self.tx)
            if label:
                c.log(c.tx_time, label)
            if c.final == "C-SHOWTIME" and self.showtime_at is None:
                self.showtime_at = c.tx_time
            c.tx_time += self.down.write(samples)
            sent = self.down.read(c.tx_time - self.down.taken)
            self.cables[1].transmit(sent)
            sampler.held += self.cables[0].push([x * 16000 for x in sent])
        used = length + self.clock.slip
        out = sampler.take(length, self.clock.at, self.clock.end, used)
        self.pulled += used
        self.observed += pack("<Hd", length, ppm)
        return self.disturb(out, "down")

    def disturb(self, values, way):
        """Apply the faults due in the symbol just clocked in."""
        symbol = self.symbol
        if symbol is None:
            if self.showtime_at is None:
                return values
            symbol = (self.pulled - self.showtime_at + SLIPS) // 544
        return disturb(self.faults, symbol, values, way)

    @property
    def showtime_heard(self):
        """Whether the last window clocked in is C-SEGUE3's last, or later."""
        return self.showtime_at is not None and self.pulled - 512 + SLIPS >= self.showtime_at - 544

    def reverb_mean(self, count, bins, observe=None):
        """Train the central end's equaliser on the first half of R-REVERB1, measure on the rest."""
        c, blocks = self.central, []
        for _ in range(count // 2):
            blocks.append((yield ("read", 512)))
        self.cables[1].taps = train_equalizer(blocks)
        c.log(self.up.taken, "trained the upstream equaliser")
        yield ("skip", 2 * 512)     # Heard before it, or as it filled.
        # `remeasure` changes these before the central end recognises signals by them.
        self.mean = yield from type(c).reverb_mean(c, count - count // 2 - 2, bins, observe)
        return self.mean

    def cancel_echo(self):
        """Train the central end's canceller in C-REVERB2, while the 502T is silent."""
        c = self.central
        if c.sync is None or self.cables[1].canceller:
            return
        block = self.written // 512 - c.sync
        if self.cables[1].quiet is None and block >= self.reverb2[0] + 8:
            self.cables[1].listen()
        elif self.cables[1].quiet and block >= self.reverb2[1] - 8:
            self.cables[1].learn()
            c.log(self.written, "trained the echo canceller")

    def remeasure(self, heard):
        """Measure the upstream again in R-REVERB2, for the central end's equaliser and symbol timing.

        Since R-REVERB1 the 502T's samples have moved. It ran without a pilot for a
        while, and then tried out its clock: 100 frames at another speed. The
        central end waits for this before it looks for R-SEGUE1.
        """
        c = self.central
        if c.eq is None or self.again is None:
            return
        self.late += heard
        while len(self.late) >= 512:
            block, start = self.late[:512], self.written - len(self.late)
            if start % 512:         # Align to the central end's blocks.
                del self.late[:512 - start % 512]
                continue
            del self.late[:512]
            at = start // 512 - c.sync - self.reverb3
            if 8 <= at < 72:        # It starts a few blocks early.
                self.again.append(spectrum(block))
            elif at >= 72:
                n, scale = len(self.again), self.up.agc
                self.mean.update({k: sum(b[k] for b in self.again) * scale / n for k in self.mean})
                c.eq, self.again, self.late = Equalizer(self.mean, r_reverb_bins(c.annex), c.up_bins, c.pilot), None, []
                c.log(self.written, "measured the upstream again")
                return

    def refine(self, symbol):
        """Refine the central end's equaliser on R-MEDLEY.

        The 502T takes a new reference for its clock when the prefix starts, after
        R-REVERB2. That is a fraction of a sample, but dense tones need better.
        """
        c = self.central
        if c.r_msg1 is None or c.eq is None or len(symbol) != 544 or self.medley is None:
            return
        self.medley.push(c.eq, symbol, self.medley.count)
        if self.medley.count == MEDLEY_WINDOW:
            for k in c.up_bins:
                c.eq.add_tone(k, self.medley.sum[k] / MEDLEY_WINDOW)
            self.medley = None

    def observe(self, samples):
        if len(samples) not in (128, 136):
            raise ValueError("missing native training TX block")
        self.observed += pack(f"<H{len(samples)}h", len(samples), *samples)
        if self.cables:
            self.cancel_echo()
        # Same periodic interpolation and gain as the G.hs tap, now at 2.208 MHz.
        # Preserve the prefix on the receive clock, wrapping to the first
        # payload sample for interpolation at the end of the period.
        following = samples[1:] + samples[-128:-127]
        fine = [((4 - j) * x + j * y) / 32768
                for x, y in zip(samples, following) for j in range(4)]
        if self.cables:
            sampler, clock = self.up_sampler, self.clock
            sampler.held += fine
            fine = sampler.take(len(fine) + clock.slip, -clock.at, -clock.end, len(fine))
            fine = self.cables[1].push(fine, lambda heard: self.disturb(heard, "up"))
        self.written += self.up.write(fine)
        if self.cables:
            self.remeasure(fine)
        c = self.central
        while self.request is not None:
            kind, count, *steering = self.request
            if steering or kind not in ("skip", "read"):
                raise ValueError("unsupported clocked training request")
            if self.written - self.up.taken < count or self.cables and c.eq and self.again is not None:
                break
            data = self.up.read(count) if kind == "read" else self.up.skip(count)
            if self.cables and kind == "read":
                self.refine(data)
            c.rx_time = c.rx_pos = self.up.taken
            try:
                self.request = self.rx.send(data)
            except StopIteration:
                self.request = None


def rebuild(selection, observed, noise=Noise(), network=None):
    """Recreate a peer, whose generators cannot be pickled, from recorded TX."""
    peer = TrainingPeer(selection, noise, network)
    at = 0
    while at < len(observed):
        if network:
            peer.pull(*unpack_from("<Hd", observed, at))
            at += 10
        size, = unpack_from("<H", observed, at)
        if not network:
            peer.emit()
        peer.observe(unpack_from(f"<{size}h", observed, at + 2))
        at += 2 + 2 * size
    return peer


def save_checkpoint(path, key, frame, state, held):
    """Write an atomic snapshot at a returned frame. state[0:2] are CPU and peer."""
    cpu, peer = copy(plain(state[0])), copy(state[1])
    cpu.trace, cpu.probe_reads, cpu.fetched = [], [], {}
    observed = None
    if peer.training is not None:
        observed, peer.training = bytes(peer.training.observed), None
    partial = path.with_name(path.name + ".tmp")
    with partial.open("wb") as f:
        pickle.dump((key, frame, (cpu, peer, *state[2:]), observed, held), f, pickle.HIGHEST_PROTOCOL)
        f.flush()
        os.fsync(f.fileno())
    partial.replace(path)


def load_checkpoint(path, key):
    """Read a snapshot from save_checkpoint. Pickle: open only your own files."""
    saved, frame, state, observed, held = pickle.loads(path.read_bytes())
    if saved != key:
        raise ValueError("checkpoint belongs to another image or replay setup")
    if observed is not None:
        pair = state[1].pair
        state[1].training = rebuild(state[1].negotiation.selection, observed, state[1].noise,
                                    pair and pair.network)
    return frame, state, held


class CapabilityPeer(PostSilencePeer):
    """Respond to independently validated G.hs messages, on flag boundaries."""

    def __init__(self, flag_delay_blocks, noise=Noise(), network=None):
        super().__init__("duplex", flag_delay_blocks)
        self.noise = noise
        # Equal densities give the ratio between the two directions' units.
        unit = Noise(*noise_snr(0))
        self.pair = Pair(network, unit.sigma_down() / unit.sigma_up() / 8192) if network else None
        # Pickled with the peer, so a resumed run hears the same.
        self.crosstalk = [noise.coupled(network, way, noise.seed, rate)
                          for way, rate in (("down", 2 * FS), ("up", FS // 2))]
        self.negotiation = Negotiation("c", DEFAULT_CAPABILITIES)
        self.wire = bytearray()
        self.phase_signs = []
        self.last_octet = 0
        self.clear_at = None
        self.training = None
        self.negotiation.start(0)

    def observe(self, next_frame, upstream, galf=False):
        if self.training is not None:
            return
        super().observe(next_frame, upstream)
        if self.negotiation.state != "wait_cleardown":
            return
        if next_frame < self.changed + 64 * len(self.wire):
            return
        if self.clear_at is None and (galf or upstream is Signal.SILENCE):
            event = "R-GALF2" if galf else "silence"
            self.negotiation.trace.append((next_frame, "rx", event))
            # Continue flags for one octet and finish on an octet boundary.
            self.clear_at = self.changed + 64 * ((next_frame - self.changed + 63) // 64 + 1)
        if self.clear_at is not None and next_frame >= self.clear_at:
            self.negotiation.trace.append((next_frame, "local", "cleardown complete"))
            self.training = TrainingPeer(self.negotiation.selection, self.noise,
                                         self.pair and self.pair.network)

    def receive_segment(self, next_frame, segment, heard):
        if self.signal is not Signal.C_FLAG or next_frame < self.changed:
            return
        self.negotiation.heard = heard
        # In the packed 512-sample path, one G.hs octet spans 64 grid blocks.
        slot = (next_frame - self.changed + 63) // 64
        self.last_octet = max(slot, self.last_octet)
        for reply in self.negotiation.receive(next_frame, segment):
            self.wire.extend(bytes([FLAG]) * (self.last_octet - len(self.wire)))
            self.wire.extend(frame_ghs(reply))
            self.last_octet = len(self.wire)
        phase = self.phase_signs[-1] if self.phase_signs else 1
        for octet in self.wire[len(self.phase_signs) // 8:]:
            for bit in range(8):
                if octet & (1 << bit):
                    phase = -phase
                self.phase_signs.append(phase)

    def emit(self, values, frame, rate):
        if self.training is not None:
            return self.training.emit()
        if not self.wire or self.signal is not Signal.C_FLAG or frame < self.changed:
            return super().emit(values, frame, rate)
        if len(values) != 512 or rate != 2 * FS:
            raise ValueError("G.hs transaction transmission needs packed FFT timing")
        symbol = (frame - self.changed) // 8
        if symbol < len(self.phase_signs):
            phase = self.phase_signs[symbol]
        else:
            bit = (symbol - len(self.phase_signs)) % 8
            phase = self.phase_signs[-1] * (-1 if sum((FLAG >> b) & 1 for b in range(bit + 1)) % 2 else 1)
        return values if phase > 0 else tuple(-v for v in values)


class Showtime:
    """AU 502T mode 3. Service one ATM DMA per data symbol in each direction."""

    def __init__(self, central, count):
        from dataclasses import replace
        import atm
        from gdmt_init import traffic
        self.central = central
        central.profile = replace(central.profile, showtime_superframes=count)
        self.count = count
        self.previous = None
        self.symbols = self.rx_frames = self.tx_frames = 0
        self.source = atm.CellSource(lead_in=8)
        self.cells = traffic(36, None)
        self.reference = atm.CellSource(lead_in=8)
        self.expected = traffic(35, None)
        self.receiver = atm.Delineator()
        self.receiver.on_cell = self.check_cell
        self.errors = self.damaged = 0
        self.sequence = None
        # The ATM hardware hears every byte delivered, including the
        # interleaver's fill.
        self.tc = AtmTc(self.source)
        self.corrector = Corrector()
        self.live = False       # Set when a driver supplies and takes the cells.
        self.pair = False       # Set behind a copper pair.
        self.faults = False     # Set when errors, or losing the link, are expected.
        self.left = None        # The symbol in which the firmware left SHOWTIME.
        self.history = [0]      # Byte errors at the end of each superframe.
        self.down_bytes = self.up_bytes = self.depth = None  # From the agreed rates.
        self.up_span = 1        # Upstream symbols per codeword.

    def check_cell(self, cell):
        import atm
        from gdmt_init import test_payload
        seq = int.from_bytes(cell[5:9], "big")
        self.damaged += (cell != atm.header(0, 35) + test_payload(seq) or
                         self.sequence is not None and seq != self.sequence)
        self.sequence = (seq + 1) & 0xffffffff

    @staticmethod
    def take(source, cells, size):
        import atm
        while len(source.queue) < size // atm.CELL + 2:
            cell = next(cells, None)
            if cell is None:
                break               # A live driver has nothing more to send now.
            source.submit(*cell)
        return source.take(size)

    def input(self, cpu, values, heard=None):
        if not (self.central.final == "C-SHOWTIME" if heard is None else heard):
            self.previous = values
            return values
        if not self.symbols:
            if self.previous is None or self.central.stm or self.central.mode != 3:
                raise ValueError("need the mode 3 ATM handoff from C-SEGUE3")
            rates = self.central.rates
            self.down_bytes, self.up_bytes = rates["down_kbps"] // 32, rates["up_kbps"] // 32
            latency = self.central.c_rates_ra[rates["down_option"] - 1].down
            up = self.central.c_rates_ra[rates["up_option"] - 1].up
            self.up_span = up.s
            block = 0xeba8 + up.s * (self.up_bytes + 1)
            self.depth = latency.depth * latency.s  # Symbols the interleaver spans.
            # A status input and uninitialized scratch observed on this image.
            cpu.irq_status.setdefault(0x02000308, 0)
            self.tc.attach(cpu)
            self.corrector.attach(cpu)
            for start, end in ((0x3530, 0x3534), (0x3538, 0x3540), (0x3598, 0x3599),
                               (0x4704, 0x4714), (0xe018, 0xe024), (0xe458, 0xe45c),
                               (0xe468, 0xe470), (0xe8fe, 0xe900),
                               # One byte past the upstream block, whatever its size.
                               (block, block + 1),
                               # A codeword of several blocks is interleaved from the first
                               # symbol on, and its first block is filled from the second.
                               *(((0xeba8, block + up.s * up.rsi + 1),) if up.s > 1 else ()),
                               (0xf0e8, 0xf0ea), (0xf584, 0xf58c),
                               # Past the block in the two receive buffers: at
                               # 352 kbit/s it is read, and 0 or 255 changes nothing.
                               (0xeca8, 0xed00), (0xeea8, 0xef00),
                               # Padding of the EOC receiver's flags: 0x1db5c masks it off.
                               (0x11862, 0x11864),
                               # "Previous message": the first EOC message is compared with it.
                               (0x11868, 0x1186c)):
                for offset in range(start, end):
                    cpu.sparse_ram.setdefault(0x80000000 + offset, 0)
        # State 115 consumes one more segue. The first RX DMA follows a
        # symbol later, then the firmware skips every 69th FFT for sync.
        self.symbols += 1
        self.tc.present(cpu)
        # On a copper pair that late symbol comes from the frame clock instead.
        if heard is None:
            values, self.previous = self.previous, values
        return values

    def service(self, cpu, writes, state):
        if not self.symbols:
            return
        self.corrector.service(cpu, writes)
        if self.symbols % 69 == 0:
            self.history.append(self.errors)
        if self.left is not None:
            return
        if state != (115 if self.symbols <= 10 else 116):
            if not self.faults:
                raise ValueError("502T lost Showtime state")
            self.left = self.symbols
            return
        self.tc.settle(cpu.mmio)
        pending = {}
        for _, addr, value in writes:
            if addr in (0x02090080, 0x02090180):
                pending[addr] = value
            if addr in (0x02090084, 0x02090184) and value & 0x80000000:
                ptr = pending.pop(addr - 4, None)
                if (ptr, value) == (0x8000e901, 0x80000000 | self.up_bytes) and addr == 0x02090084:
                    data = self.take(self.source, self.cells, self.up_bytes)
                    cpu.ram_bytes.update((ptr + i, b) for i, b in enumerate(data))
                    self.tx_frames += 1
                elif (ptr, value) == (0x8000e951, 0x80000000 | self.down_bytes) and addr == 0x02090184:
                    self.rx_frames += 1
                    block = [cpu.guest_byte(ptr + i) for i in range(self.down_bytes)]
                    if None in block:
                        raise ValueError("unknown 502T RX DMA byte")
                    self.tc.delineator.push(bytes(block))
                    self.receive(bytes(block))
                else:
                    raise ValueError(f"unexpected 502T ATM DMA descriptor {ptr or 0:#x}, {value:#x} at {addr:#x}")
        for elapsed, actual in ((self.symbols - 1, self.rx_frames),
                                (max(0, self.symbols - 10), self.tx_frames)):
            if actual != elapsed - elapsed // 69:
                raise ValueError("502T ATM DMA cadence lost")

    def receive(self, data):
        # The interleaved receive pipeline (D=32 at S=1) needs two passes before all lanes are valid.
        if self.rx_frames <= self.depth or self.live:
            return
        expected = self.take(self.reference, self.expected, self.down_bytes)
        if self.rx_frames > 2 * self.depth:
            self.errors += sum(a != b for a, b in zip(data, expected))
            self.receiver.push(data)

    def report(self):
        return dict(rx_frames=self.rx_frames, tx_frames=self.tx_frames,
                    cells=self.receiver.user_cells, hec_errors=self.receiver.hec_errors,
                    damaged_cells=self.damaged, byte_errors=self.errors,
                    corrected=self.corrector.corrected, uncorrectable=self.corrector.failed,
                    cell_state=self.receiver.state)

    def outcome(self):
        up = getattr(self.central, "data", None)
        down = self.report()
        # A copper pair and its equalisers put the upstream end up to two symbols later.
        late = self.symbols - (10 + 69 * self.count)
        if self.central.showtime_exit or not up or not 0 <= late <= 2 * self.pair:
            return "incomplete Showtime"
        if self.faults:
            return ("502T left Showtime" if self.left is not None else
                    "recovered" if self.history[-1] == self.history[-3] and down["cell_state"] == "SYNC"
                    and up["cell_state"] == "SYNC" else "still in error")
        for stats in (up, down):
            if (not stats["cells"] or stats["cell_state"] != "SYNC" or
                    stats["hec_errors"] or stats["damaged_cells"]):
                return "ATM verification failed"
        # With S > 1 the 502T's scrambler and CRC leave out its first frame, which is stale
        # memory. The first superframe never checks, and after a redial, when the memory
        # holds the last connection's data, neither does the first codeword.
        stale = self.up_span > 1
        if (self.errors or up["sequence_gaps"] or up["uncorrectable"] > stale or
                up["crc_checked"] != self.count - 1 or
                up["crc_errors"] != stale or
                up["error_history"][1] != up["crc_errors"] + up["uncorrectable"] or
                self.central.maintenance._sync_hits < self.count):
            return "Showtime verification failed"
        return "sustained Showtime"


@dataclass(frozen=True)
class Result:
    frames: int
    transitions: tuple
    replies: tuple
    matching_reads: int
    native_contribution_sum: int
    no_candidate: int
    candidate: int
    pc: int
    reason: str
    state7_tx_samples: int
    state7_tx_nonzero: int
    first_tx_bins: tuple
    tx_flips: tuple
    first_tx_silence: int
    first_tx_restart: int
    peer_onset: int
    upstream_events: tuple
    downstream_events: tuple
    upstream_segments: tuple
    native_rx_octets: tuple
    transaction_events: tuple
    training_events: tuple = ()
    downstream_kbps: int = 0
    upstream_kbps: int = 0
    downstream_data: dict | None = None
    upstream_data: dict | None = None
    host_messages: tuple = ()
    connected: bool = False
    cell_counts: dict | None = None
    superframe_errors: tuple = ()  # Downstream bytes in error in each SHOWTIME superframe.
    left_showtime: int | None = None  # Symbol in which the firmware gave up on the link.
    training: dict | None = None  # Rates, margins and bit loading as the central end knows them.


def replay(initial_cpu, wave, frames, *, onset=0, samples=BANK_SAMPLES, budget=40000,
           phase_case="steady", phase_after=0, rate=FS, respond_to_tx=False,
           handshake=None, fft_input=False, flag_delay_blocks=0, negotiate=False,
           progress=None, showtime_superframes=0, checkpoint=None, interval=128,
           on_pcm=None, frame_cycles=0, noise=Noise(), network=None,
           faults=(), receiver=None, elapsed=None, ended=None, await_idle=False,
           watch=None, driver=None, clock_ppm=0.0):
    """Apply samples before each INT4; never write DSP state or consume its mailbox.

    A redial starts from an idle CPU, with the converter's registers in
    `receiver` and `elapsed` symbols after the first connection's SHOWTIME, the
    clock that `faults` keep. `ended(cpu, pair, bench)` gets what the replay leaves.
    With `await_idle`, the central end falls silent after a failed start
    and the replay goes on until the firmware gives up too. `watch(cpu, messages)`
    is called after each frame with the firmware's new mailbox messages.
    `driver`, a modem.LiveDriver, takes the place of the modelled host and test traffic.
    On a copper pair the 502T's crystal is `clock_ppm` faster than the central end's
    before the firmware steers it.

    With `frame_cycles`, the foreground program runs between frames for the
    cycles that the interrupt handler left over. Without, it stays parked.
    """
    if initial_cpu.active_irq is not None or receiver is None and initial_cpu.pc != 0xF9B8:
        raise ValueError("need a returned frame")
    if fft_input and (samples != BANK_SAMPLES or rate != 2 * FS):
        raise ValueError("FFT input needs 544-sample banks at the 2.208-MS/s bench rate")
    if showtime_superframes and (not negotiate or showtime_superframes < 3):
        raise ValueError("data verification needs negotiation and at least three superframes")
    if clock_ppm and not network:
        raise ValueError("two clocks need a copper pair")
    if abs(clock_ppm) > CLOCK_RANGE:
        raise ValueError("the clocks are too far apart")
    if network and (not negotiate or not showtime_superframes):
        raise ValueError("a copper pair needs negotiation and data verification")
    if noise.crosstalk and not network:
        raise ValueError("crosstalk needs a copper pair")
    if faults and not network:
        raise ValueError("faults need a copper pair")
    if checkpoint and not negotiate:
        raise ValueError("checkpoints need the negotiating peer")
    bench = held = failed = None
    cpu = accelerate(deepcopy(initial_cpu))
    transitions, replies = [], []
    last_state = cpu.guest_byte(STATE)
    last_replies = mailbox_replies(cpu)
    matching_reads = contribution_sum = rejected = accepted = completed = 0
    tx_samples = tx_nonzero = first_silence = first_restart = 0
    first_tx_bins = previous = ()
    flips, native_octets = [], []
    effective_onset = None if respond_to_tx else onset
    reason = "frame count reached"
    upstream = UpstreamMonitor()
    if negotiate and (handshake != "duplex" or not fft_input):
        raise ValueError("transaction peer requires duplex FFT input")
    peer = (CapabilityPeer(flag_delay_blocks, noise, network) if negotiate else
            PostSilencePeer(handshake, flag_delay_blocks) if handshake else None)
    host, messages = (driver or Host(inspect(cpu.image)) if negotiate else None), []
    seen = {}
    start = 0
    if checkpoint:
        key = sha256(initial_cpu.image.data + repr((
            wave, onset, samples, phase_case, phase_after, rate, respond_to_tx,
            flag_delay_blocks) + ((frame_cycles,) if frame_cycles else ()) +
            ((noise,) if noise != Noise() else ()) + ((network, "clocks", clock_ppm) if network else ())).encode()).hexdigest()
        if checkpoint.exists():
            start, state, held = load_checkpoint(checkpoint, key)
            (cpu, peer, upstream, transitions, replies, last_state, last_replies,
             matching_reads, contribution_sum, rejected, accepted, completed,
             tx_samples, tx_nonzero, first_silence, first_restart, first_tx_bins,
             previous, flips, native_octets, effective_onset, host, messages) = state
            cpu = accelerate(cpu)
            if progress:
                progress("resume", start, last_state)
    pair = peer.pair if negotiate else None
    if receiver:
        pair.receiver = receiver
    elif pair and not start:    # Set during the boot.
        pair.receiver.program([w for w in cpu.mmio if w[1] in (HYBRID, CANCELLER_CONTROL) or FILTER <= w[1] < FILTER + 24])
    for frame in range(start, frames):
        if progress and frame % 64 == 0:
            progress("heartbeat", frame, last_state, completed, f"0x{cpu.pc:x}")
        del cpu.trace[:]
        del cpu.probe_reads[:]
        bank = next_frame(cpu)
        base = 0x8000CE54 + 1088 * (1 - bank)
        training = peer.training if negotiate else None
        use_fft = fft_input and cpu.last_mmio_write(RX_FFT) != 0
        width = 512 if use_fft else samples
        values = phase_block((0,) * width if effective_onset is None
                             else pcm_block(wave, frame, effective_onset, width),
                             frame, phase_case, phase_after, rate)
        if training:
            training.faults = faults    # Checkpoints end before SHOWTIME, so they never hold any.
            training.symbol = None if elapsed is None else elapsed + frame
        if peer is not None:
            try:
                # Verification needs the crest headroom the training clamp removes.
                values = ((0.0,) * (pair.receiver.next_length() if training else width) if failed
                          else training.pull(pair.receiver.next_length(), clock_ppm + steering(cpu)) if training and pair
                          else training.emit(wide_showtime_pcm=True) if training and showtime_superframes
                          else peer.emit(values, frame, rate))
            except StopIteration:
                if not (await_idle and pair and training.central.final == "C-SILENT1"):
                    reason = "central transmitter finished"
                    break
                failed = training.central.reason
                # The interrupted frame's length is already taken.
                values = (0.0,) * pair.receiver.length
        if pair:
            if not training:
                values = pair.handshake_down(values, clock_ppm + steering(cpu))
                if elapsed is not None:
                    values = disturb(faults, elapsed + frame, values, "down")
            line_samples = values
            values = noise.line(values, frame)
            if peer.crosstalk[0]:
                values = peer.crosstalk[0].add(values)
            values = pair.receiver.convert(values, bool(training))
        if training and showtime_superframes:
            if bench is None:
                bench = Showtime(training.central, showtime_superframes)
                bench.previous, bench.pair = held, pair is not None
                if driver:
                    bench.live, bench.cells = True, driver.upstream
                    bench.tc.delineator.on_cell = driver.downstream
                    training.central.exchange = driver.exchange
                # A redial after the last fault has to be free of errors.
                bench.faults = bool(driver) or any(elapsed is None or f.start + f.length > elapsed + frame
                                                   for f in faults)
            try:
                values = bench.input(cpu, values, training.showtime_heard if pair else None)
            except ValueError as exc:
                reason = str(exc)
                break
        # The adapter's wide data-mode samples stay unclipped; see TrainingPeer.emit.
        if not pair:
            values = line_samples = noise.down(values, frame, clip=not (training and training.central.final))
        mmio_start, frame_start = len(cpu.mmio), cpu.cycles
        if use_fft:
            values = (fft_bank(values, FFT_SCALE, Random(f"{noise.seed}/fft/{frame}")) if pair
                      else fft_bank(values))
        elif pair:
            values = tuple(max(-32768, min(32767, round(v))) for v in values)
            values += values[:samples - len(values)]
        elif len(values) < samples:             # Training symbols, one period long.
            values = values + values[:samples - len(values)]
        fill(cpu, base, values)
        if pair:
            other = pair.receiver.other
            if cpu.last_mmio_write(RX_FFT + 0x400) == 0:
                other = tuple(max(-32768, min(32767, round(v))) for v in other)
                other += other[:samples - len(other)]
            else:
                other = fft_bank(other[-512:], FFT_SCALE, Random(f"{noise.seed}/fft/second/{frame}"))
            fill(cpu, base + SECOND, other)

        def decoded():  # Return from the guest's phase decoder.
            octet = cpu.reg[0][4]
            if octet is not None and 0 <= octet <= 255:
                native_octets.append((frame + 1, octet))
                if progress:
                    progress("DSP-octet", frame + 1, f"0x{octet:02x}")
        try:
            if cpu.run_to_return(budget, 0x1F218, decoded):
                completed += 1
                if (training is not None or receiver) and word(cpu, DMA_ARMED) == 1:
                    page = deliver_overlay(cpu)
                    if training:
                        training.central.log(training.central.tx_time, f"502T overlay {page}")
            else:
                reason = "frame step budget"
        except ValueError as exc:
            reason = str(exc)
        for pc, _, op in cpu.trace:
            if pc in PULSE_READS and op.startswith("LDH ["):
                addr, raw = int(op[5:13], 16), int(op[15:], 16)
                if base <= addr < base + 2 * samples and raw == values[(addr - base) // 2] & 0xffffffff:
                    matching_reads += 1
            elif pc == 0x1B44C and op.startswith("STW ["):
                raw = int(op[15:], 16)
                contribution_sum += raw if raw < 0x80000000 else raw - 0x100000000
            elif pc == 0x1C708:
                rejected += op == "CMPEQ A1=00000001"
                accepted += op == "CMPEQ A1=00000000"
        state = cpu.guest_byte(STATE)
        if pair:
            pair.receiver.program(cpu.mmio[mmio_start:])
            taps = canceller_load(cpu, cpu.mmio[mmio_start:])
            if taps:
                pair.receiver.load_canceller(taps)
        emitted = tx_buffer(cpu)
        if pair:
            pair.receiver.echo.push(emitted)
        if on_pcm:
            on_pcm(frame + 1, emitted, line_samples)
        observed = None
        if training is None:
            heard = pair.handshake_up(emitted) if pair else emitted
            if elapsed is not None and heard:
                heard = disturb(faults, elapsed + frame, heard, "up", 8192 / 2)
            heard = noise.handshake_up(heard, frame)
            if pair and heard and peer.crosstalk[1]:
                heard = peer.crosstalk[1].add(heard)
            observed = upstream.observe(frame + 1, pair.level(heard) if pair else heard)
        if peer is not None and effective_onset is not None:
            if training is not None and reason != "frame count reached":
                break
            if failed:
                pass
            elif training is not None:
                try:
                    if bench:
                        bench.service(cpu, cpu.mmio[mmio_start:], state)
                    training.observe(emitted)
                except ValueError as exc:
                    reason = str(exc)
                if training.central.final and reason == "frame count reached":
                    if bench and training.central.final == "C-SHOWTIME":
                        if training.central.done:
                            reason = bench.outcome()
                            if reason == "sustained Showtime" and not host.connected:
                                reason = "502T did not report ATM sync"
                            counts = firmware_counts(cpu)
                            if reason == "sustained Showtime" and any(
                                    counts[k] != bench.tc.collected[k] for k in counts):
                                reason = "502T cell counts disagree with the hardware"
                    elif await_idle and pair and training.central.final == "C-SILENT1":
                        failed = training.central.reason
                    else:
                        reason = training.central.reason or training.central.final
            elif negotiate:
                peer.observe(frame + 1, observed, upstream.receiver.galf)
                if peer.training is not None:
                    # AU copy/FFT pipeline tails and uninitialized CRC cells.
                    # Preserve unknown data until the firmware writes it.
                    for start, end in ((0x800055E8, 0x80005770), (0x80005DE8, 0x80005DF4),
                                       (0x80006DE8, 0x80006F70), (0x8001120E, 0x80011220),
                                       (0x80017808, 0x80017820), (0x8000CA24, 0x8000CA30),
                                       (0x80004DE2, 0x80004DE6), (0x800034D8, 0x800034DC)):
                        for addr in range(start, end):
                            cpu.sparse_ram.setdefault(addr, None)
            else:
                peer.observe(frame + 1, observed)
            if negotiate and not failed and peer.training is None and upstream.receiver.segment is not None:
                peer.receive_segment(frame + 1, upstream.receiver.segment, upstream.receiver.heard)
        if any(emitted):
            if first_silence and not first_restart:
                first_restart = frame + 1
            if not first_tx_bins:
                first_tx_bins = tx_tone_bins(emitted)
            if previous and len(emitted) == len(previous):
                if sum(x * y for x, y in zip(previous, emitted)) < 0:
                    flips.append(frame + 1)
                    if effective_onset is None and first_tx_bins == CARRIERS["r"]:
                        effective_onset = frame + 1
            previous = emitted
        elif emitted and previous:
            if not first_silence:
                first_silence = frame + 1
            previous = ()
        if last_state == 7:
            tx_samples += len(emitted)
            tx_nonzero += sum(v != 0 for v in emitted)
        if state != last_state:
            transitions.append((frame + 1, last_state, state))
            if progress:
                progress("state", frame + 1, last_state, state)
            if negotiate and peer.training is None and peer.wire and last_state in (9, 10, 11) and state not in (9, 10, 11):
                if await_idle and state == 117:
                    failed = failed or "G.hs abandoned"
                else:
                    reason = "guest left the G.hs FFT states"
            last_state = state
        left = frame_cycles - (cpu.cycles - frame_start)
        if frame_cycles and left > 0 and cpu.active_irq is None and reason == "frame count reached":
            try:
                cpu.run_foreground(left, IDLE_LOOP)
            except ValueError as exc:
                reason = f"foreground: {exc}"
        if driver:
            driver.service(cpu.mmio[mmio_start:])
        if len(cpu.mmio) > MMIO_LOG:
            if bench:
                bench.tc.settle(cpu.mmio)
            cpu.trim_mmio()
            if bench:
                bench.tc.seen = len(cpu.mmio)
        if host:
            arrived = host.poll(cpu)
            if watch:
                watch(cpu, arrived)
            for message in arrived:
                messages.append((frame + 1, message))
                if progress:
                    progress("mailbox", frame + 1, message.hex(), "connected" if host.connected else "down")
                if message[0] == DSP_IDLE and (receiver or failed or bench and bench.left is not None):
                    reason = ("502T dropped the link" if bench and bench.left is not None else
                              f"502T gave up in state {message[2]}" + (f" ({failed})" if failed else ""))
            if driver and driver.stopped:
                reason = "the driver stopped the DSP"
        else:
            wire = mailbox_replies(cpu)
            if wire != last_replies:
                replies.append((frame + 1, wire))
                last_replies = wire
        if progress:
            logs = {"signal-rx": upstream.events}
            if peer is not None:
                logs["signal-tx"] = peer.events
            if negotiate:
                logs["G.hs"] = peer.negotiation.trace
                if peer.training is not None:
                    logs["G.dmt"] = peer.training.central.trace
            for name, log in logs.items():
                for event in log[seen.get(name, 0):]:
                    progress(name, *event)
                seen[name] = len(log)
        if reason != "frame count reached":
            if progress:
                progress("stop", frame + 1, f"0x{cpu.pc:x}", reason)
            break
        # Showtime's traffic generators are not saved; resume before that point.
        if checkpoint and (frame + 1) % interval == 0 and not (
                peer.training and peer.training.central.final):
            save_checkpoint(checkpoint, key, frame + 1, (
                cpu, peer, upstream, transitions, replies, last_state, last_replies,
                matching_reads, contribution_sum, rejected, accepted, completed,
                tx_samples, tx_nonzero, first_silence, first_restart, first_tx_bins,
                previous, flips, native_octets, effective_onset, host, messages),
                bench and bench.previous)
    if ended:
        ended(cpu, pair, bench)
    central = peer.training.central if negotiate and peer.training else None
    rates = central.rates if central and central.final == "C-SHOWTIME" else {}
    return Result(completed, tuple(transitions), tuple(replies), matching_reads,
                  contribution_sum, rejected, accepted, cpu.pc, reason, tx_samples, tx_nonzero, first_tx_bins,
                  tuple(flips), first_silence, first_restart,
                  0 if effective_onset is None else effective_onset + 1, tuple(upstream.events), tuple(peer.events) if peer else (),
                  tuple(upstream.segments), tuple(native_octets),
                  tuple(peer.negotiation.trace) if negotiate else (),
                  tuple(central.trace) if central else (),
                  rates.get("down_kbps", 0), rates.get("up_kbps", 0),
                  bench.report() if bench else None, getattr(central, "data", None) if bench else None,
                  tuple(messages), bool(host and host.connected),
                  firmware_counts(cpu) if bench and bench.symbols else None,
                  tuple(b - a for a, b in zip(bench.history, bench.history[1:])) if bench else (),
                  bench.left if bench else None,
                  dict(central.rates) if central else None)


def connections(initial_cpu, wave, frames, redials, *, showtime_superframes, faults=(), checkpoint=None,
                driver=None, **setup):
    """Replay, then redial each time the firmware goes idle, like the AU driver.

    The driver answers every DSP_IDLE with HOST_ACTREQ. It also reloads the
    overlay pages into the memory it freed; the bench never freed them.
    `frames` limits each connection. Returns one Result for each.
    """
    left = []
    # The central end must outlast the 21 missed syncs and the 16000 symbols of state 117.
    longest = max([showtime_superframes] + [f.start // 69 + 260 for f in faults if f.length > 20 * 69])
    results = [replay(initial_cpu, wave, frames, faults=faults, showtime_superframes=longest,
                      checkpoint=checkpoint, ended=lambda *state: left.append(state), await_idle=True,
                      driver=driver, **setup)]
    elapsed = None              # Until a connection reaches SHOWTIME.
    while len(results) <= redials and results[-1].reason.startswith(("502T dropped", "502T gave up")):
        cpu, pair, bench = left.pop()
        if elapsed is not None:
            elapsed += results[-1].frames
        elif bench and bench.symbols:
            elapsed = bench.symbols
        if not driver:
            cpu.queue_activation(inspect(cpu.image))
        elif not driver.redial(cpu):
            break
        results.append(replay(cpu, wave, frames, faults=faults, receiver=pair.receiver, elapsed=elapsed,
                              showtime_superframes=longest if elapsed is None else showtime_superframes,
                              await_idle=True, driver=driver,
                              ended=lambda *state: left.append(state), **setup))
    return results


def boot(image):
    """Uninterrupted AU reset through first state-4 entry; no seeded counter."""
    cpu, _, _, _ = run(image, quiet=True)
    transfer = request(cpu)
    cpu, _, reason = continuous(cpu, transfer, pointers=MATCHING_POINTERS)
    if reason != "after native OVERLAY_END":
        raise ValueError(f"overlay not acknowledged: {reason}")
    cpu, _, _, _ = quiet_frames(accelerate(cpu), transfer, 100)
    cpu, _ = timeout_reset(cpu)
    cpu, _ = afe_config_readback(cpu)
    cpu, count, fetched, stop = quiet_frames(cpu, transfer, 910, resume=True,
                                             stop_on_overlay=False)
    if count != 910 or not fetched or cpu.guest_byte(STATE) != 4 or word(cpu, 0x80008004) != 0:
        raise ValueError(f"native state-4 entry not reached: {count} returns, {stop}")
    return cpu


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("image", type=Path)
    p.add_argument("--frames", default=120, type=int)
    p.add_argument("--level", default=4500, type=int)
    p.add_argument("--rate", default=FS, type=int, choices=(FS, 2 * FS))
    p.add_argument("--onset", default=0, type=int)
    p.add_argument("--block-size", default=BANK_SAMPLES, type=int, choices=(272, BANK_SAMPLES))
    p.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES)[:3])
    p.add_argument("--phase-after", default=0, type=int,
                   help="number of replay frames before changing the peer waveform")
    p.add_argument("--phase-case", nargs="+", choices=PHASE_CASES, default=["steady"])
    p.add_argument("--respond-to-tx", action="store_true",
                   help="hold quiet until native candidate upstream tones reverse phase")
    p.add_argument("--handshake", choices=("duplex", "half-duplex"),
                   help="after the request, respond only to classified upstream signals")
    p.add_argument("--fft-input", action="store_true",
                   help="supply packed RX FFT pairs whenever the firmware enables them")
    p.add_argument("--flag-delay-blocks", default=0, type=int, choices=range(65),
                   metavar="0–64", help="hold GALF across additional blocks before C-FLAG")
    p.add_argument("--live", action="store_true", help="flush state, signals and frame progress as they occur")
    p.add_argument("--negotiate", action="store_true",
                   help="negotiate G.hs and start G.dmt training after cleardown")
    p.add_argument("--showtime-superframes", type=int, default=0,
                   help="check numbered ATM cells for at least 3 superframes (0 stops at training)")
    p.add_argument("--checkpoint", type=Path,
                   help="save training progress here every 128 frames and resume from it if present")
    p.add_argument("--dsp-mhz", type=float, default=DSP_MHZ,
                   help="assumed DSP clock; with --negotiate, the time left in each frame runs the firmware's "
                        "foreground program (default %(default)s, 0 keeps it parked)")
    p.add_argument("--down-snr", type=float, metavar="DB",
                   help="add white noise at the 502T, this far below each C-MEDLEY tone (default: silent)")
    p.add_argument("--up-snr", type=float, metavar="DB",
                   help="add white noise at the central end, this far below each R-MEDLEY tone")
    p.add_argument("--noise-seed", type=int, default=1)
    p.add_argument("--loop", metavar="METRES[/AWG]|NAME",
                   help="put a copper pair between the two ends: a length of 24 or 26 AWG cable (default 26), "
                        "or a G.996.1 test loop such as T#7")
    p.add_argument("--noise-floor", type=float, default=-140, metavar="DBM/HZ",
                   help="with --loop, the noise at both ends (default %(default)s)")
    p.add_argument("--crosstalk", action="append", default=[], metavar="KIND:N",
                   help="with --loop, add crosstalk from N other pairs in the cable (1 to 49), by G.996.1; "
                        "KIND is adsl, dsl (ISDN), hdsl or t1; repeatable")
    p.add_argument("--drop", action="append", default=[], metavar="START:LENGTH[:WAY]",
                   help="with --loop, lose the signal for LENGTH symbols (4059 a second), START symbols into "
                        "SHOWTIME; WAY is down (default), up or both; repeatable")
    p.add_argument("--burst", action="append", default=[], metavar="START:LENGTH:DBM/HZ[:WAY]",
                   help="the same with a burst of white noise in place of the dropout")
    p.add_argument("--redials", type=int, default=0, metavar="N",
                   help="after a dropped link or a failed training, ask the firmware to connect again, up to N times")
    p.add_argument("--clock-ppm", type=float, default=0.0, metavar="PPM",
                   help="on a copper pair, how much faster the 502T's crystal is than the central end's")
    args = p.parse_args()
    if args.clock_ppm and not args.loop:
        p.error("--clock-ppm requires --loop")
    if abs(args.clock_ppm) > CLOCK_RANGE:
        p.error(f"--clock-ppm must be within {CLOCK_RANGE} of 0")
    try:
        faults = tuple([Fault.parse(t, False) for t in args.drop] + [Fault.parse(t, True) for t in args.burst])
    except ValueError as exc:
        p.error(f"--drop/--burst: {exc}")
    try:
        crosstalk = tuple(map(parse_crosstalk, args.crosstalk))
    except ValueError as exc:
        p.error(f"--crosstalk: {exc}")
    if crosstalk and not args.loop:
        p.error("--crosstalk needs --loop")
    if faults and not args.loop:
        p.error("--drop and --burst need --loop")
    if args.redials < 0 or args.redials and not args.loop:
        p.error("--redials needs --loop and a count of at least 0")
    network, noise = None, Noise(args.down_snr, args.up_snr, args.noise_seed)
    if args.loop:
        if not args.showtime_superframes:
            p.error("--loop needs --showtime-superframes")
        if args.down_snr is not None or args.up_snr is not None:
            p.error("with --loop, set the noise with --noise-floor")
        if not -160 <= args.noise_floor <= -60:
            p.error("--noise-floor must be between -160 and -60 dBm/Hz")
        try:
            network = parse_loop(args.loop)
        except ValueError as exc:
            p.error(f"--loop: {exc}")
        noise = Noise(*noise_snr(args.noise_floor), args.noise_seed, crosstalk)
    for snr in (args.down_snr, args.up_snr):
        if snr is not None and not (args.negotiate and 0 <= snr <= 100):
            p.error("--down-snr and --up-snr need --negotiate and 0 to 100 dB")
    if not 0 <= args.dsp_mhz <= 1000:
        p.error("--dsp-mhz must be between 0 and 1000")
    if args.checkpoint and (not args.negotiate or len(args.cases) != 1):
        p.error("--checkpoint requires --negotiate and a single case")
    if args.showtime_superframes and (not args.negotiate or args.showtime_superframes < 3):
        p.error("--showtime-superframes requires --negotiate and a count of at least 3")
    if not 1 <= args.frames <= 100000 or not 0 <= args.onset < args.frames or not 0 <= args.phase_after < args.frames:
        p.error("require 1–100000 frames with onset and phase change inside replay")
    if args.handshake and (not args.respond_to_tx or args.phase_case != ["steady"]):
        p.error("a handshake needs --respond-to-tx without scripted phase changes")
    if args.negotiate and (args.handshake != "duplex" or not args.fft_input):
        p.error("--negotiate needs --handshake duplex and --fft-input")
    progress = (lambda *event: print(*event, flush=True)) if args.live else None
    if progress:
        progress("reset", "starting native firmware")
    cpu = boot(parse(args.image.read_bytes()))
    print("Original overlay ready at state 4, without skipped frames.", flush=True)
    for case in args.cases:
        for phase_case in args.phase_case:
            setup = dict(onset=args.onset, samples=args.block_size, phase_case=phase_case,
                         phase_after=args.phase_after, rate=args.rate,
                         respond_to_tx=args.respond_to_tx, handshake=args.handshake,
                         fft_input=args.fft_input, flag_delay_blocks=args.flag_delay_blocks,
                         negotiate=args.negotiate, progress=progress,
                         showtime_superframes=args.showtime_superframes,
                         checkpoint=args.checkpoint,
                         frame_cycles=round(args.dsp_mhz * 1e6 / FRAME_RATE) if args.negotiate else 0,
                         noise=noise, network=network, faults=faults, clock_ppm=args.clock_ppm)
            wave = waveform(case, args.rate, args.level)
            results = (connections(cpu, wave, args.frames, args.redials, **setup) if args.redials else
                       [replay(cpu, wave, args.frames, **setup)])
            for result in results:
                print(f"{case}/{phase_case} at {args.rate} samples/s: {result}", flush=True)


if __name__ == "__main__":
    main()
