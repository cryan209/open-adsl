"""Drive the original 502T acquisition code with phase-continuous bench PCM.

Neither this controlled stimulus nor its internal energy readings prove
carrier recognition. The AFE clock/routing is a bench hypothesis.
"""
from argparse import ArgumentParser
from copy import deepcopy
from dataclasses import dataclass
from math import cos, sin, tau
from pathlib import Path
from struct import pack

from dmt import python_fft
from ghs import CARRIERS, FLAG, FS, GALF, SPS, Signal, frame as frame_ghs
from ghs_negotiation import DEFAULT_CAPABILITIES, Negotiation
from ghs_pcm import Receiver

from .activation import run
from .overlay import (MATCHING_POINTERS, afe_config_readback, continuous, mailbox_replies,
                      next_frame, quiet_frames, request, timeout_reset, word)
from .tidsl import parse

BANK_SAMPLES = 544
STATE = 0x80007FFC
PHASE_CASES = ("steady", "invert", "galf", "drop")
TX_COPY = 0x4EC
TX_LIMIT = (0x8000CC34, 0x8000CE54)
PULSE_READS = frozenset((0x1B3E8, 0x1B3EC, 0x1B40C, 0x1B414))
CASES = {"quiet": (), "c-tones": CARRIERS["c"], "offset": (39, 55, 63),
         "pilot": (64,)}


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


def fft_bank(values):
    """Candidate receive adapter: one 512-sample period to signed I/Q pairs.

    Scale the unnormalised FFT by 1/128, then pack DC through bin 255.
    This is bench reconstruction, not verified hardware gain or byte order.
    """
    if len(values) != 512:
        raise ValueError("expected one full 512-sample FFT period")
    transformed = python_fft(values)
    return tuple(max(-32768, min(32767, round(y / 128)))
                 for z in transformed[:256] for y in (z.real, z.imag)) + (0,) * 32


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


class CapabilityPeer(PostSilencePeer):
    """Respond to independently validated G.hs messages, on flag boundaries."""

    def __init__(self, flag_delay_blocks):
        super().__init__("duplex", flag_delay_blocks)
        self.negotiation = Negotiation("c", DEFAULT_CAPABILITIES)
        self.wire = bytearray()
        self.phase_signs = []
        self.last_octet = 0
        self.negotiation.start(0)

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


def replay(initial_cpu, wave, frames, *, onset=0, samples=BANK_SAMPLES, budget=20000,
           phase_case="steady", phase_after=0, rate=FS, respond_to_tx=False,
           handshake=None, fft_input=False, flag_delay_blocks=0, negotiate=False):
    """Apply samples before each INT4; never write DSP state or consume its mailbox."""
    if initial_cpu.pc != 0xF9B8 or initial_cpu.active_irq is not None:
        raise ValueError("need a returned frame")
    if fft_input and (samples != BANK_SAMPLES or rate != 2 * FS):
        raise ValueError("FFT input needs 544-sample banks at the 2.208-MS/s bench rate")
    cpu = deepcopy(initial_cpu)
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
    peer = (CapabilityPeer(flag_delay_blocks) if negotiate else
            PostSilencePeer(handshake, flag_delay_blocks) if handshake else None)
    for frame in range(frames):
        del cpu.trace[:]
        del cpu.probe_reads[:]
        bank = next_frame(cpu)
        base = 0x8000CE54 + 1088 * (1 - bank)
        use_fft = fft_input and last_state in (9, 10, 11)
        width = 512 if use_fft else samples
        values = phase_block((0,) * width if effective_onset is None
                             else pcm_block(wave, frame, effective_onset, width),
                             frame, phase_case, phase_after, rate)
        if peer is not None:
            values = peer.emit(values, frame, rate)
        if use_fft:
            values = fft_bank(values)
        cpu.ram_bytes.update((base + i, v) for i, v in enumerate(pack(f"<{samples}h", *values)))
        returned = cpu.irq_returns
        try:
            for _ in range(budget):
                if cpu.pc == 0x1F218:  # Return from the guest's phase decoder.
                    octet = cpu.reg[0][4]
                    if octet is not None and 0 <= octet <= 255:
                        native_octets.append((frame + 1, octet))
                cpu.step()
                if cpu.irq_returns != returned:
                    completed += 1
                    break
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
        emitted = tx_copy_samples(cpu.trace)
        observed = upstream.observe(frame + 1, emitted)
        if peer is not None and effective_onset is not None:
            peer.observe(frame + 1, observed)
            if negotiate and upstream.receiver.segment is not None:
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
            if negotiate and peer.wire and last_state in (9, 10, 11) and state not in (9, 10, 11):
                reason = "guest left the G.hs FFT states"
            last_state = state
        wire = mailbox_replies(cpu)
        if wire != last_replies:
            replies.append((frame + 1, wire))
            last_replies = wire
        if reason != "frame count reached":
            break
    return Result(completed, tuple(transitions), tuple(replies), matching_reads,
                  contribution_sum, rejected, accepted, cpu.pc, reason, tx_samples, tx_nonzero, first_tx_bins,
                  tuple(flips), first_silence, first_restart,
                  0 if effective_onset is None else effective_onset + 1, tuple(upstream.events), tuple(peer.events) if peer else (),
                  tuple(upstream.segments), tuple(native_octets),
                  tuple(peer.negotiation.trace) if negotiate else ())


def boot(image):
    """Uninterrupted AU reset through first state-4 entry; no seeded counter."""
    cpu, _, _, _ = run(image, quiet=True)
    transfer = request(cpu)
    cpu, _, reason = continuous(cpu, transfer, pointers=MATCHING_POINTERS)
    if reason != "after native OVERLAY_END":
        raise ValueError(f"overlay not acknowledged: {reason}")
    cpu, _, _, _ = quiet_frames(cpu, transfer, 100)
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
                   help="probe the G.hs decoder with packed RX FFT pairs in states 9–11")
    p.add_argument("--flag-delay-blocks", default=0, type=int, choices=range(65),
                   metavar="0–64", help="hold GALF across additional blocks before C-FLAG")
    p.add_argument("--negotiate", action="store_true",
                   help="reply to CRC-valid G.hs capability messages")
    args = p.parse_args()
    if not 1 <= args.frames <= 2600 or not 0 <= args.onset < args.frames or not 0 <= args.phase_after < args.frames:
        p.error("require 1–2600 frames with onset and phase change inside replay")
    if args.handshake and (not args.respond_to_tx or args.phase_case != ["steady"]):
        p.error("a handshake needs --respond-to-tx without scripted phase changes")
    if args.negotiate and (args.handshake != "duplex" or not args.fft_input):
        p.error("--negotiate needs --handshake duplex and --fft-input")
    cpu = boot(parse(args.image.read_bytes()))
    print("Original overlay ready at state 4, without skipped frames.", flush=True)
    for case in args.cases:
        for phase_case in args.phase_case:
            result = replay(cpu, waveform(case, args.rate, args.level), args.frames,
                            onset=args.onset, samples=args.block_size, phase_case=phase_case,
                            phase_after=args.phase_after, rate=args.rate,
                            respond_to_tx=args.respond_to_tx, handshake=args.handshake,
                            fft_input=args.fft_input, flag_delay_blocks=args.flag_delay_blocks,
                            negotiate=args.negotiate)
            print(f"{case}/{phase_case} at {args.rate} samples/s: {result}", flush=True)


if __name__ == "__main__":
    main()
