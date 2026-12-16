"""Drive the original 502T acquisition code with phase-continuous bench PCM.

Neither this controlled stimulus nor its internal energy readings prove
carrier recognition. The AFE clock/routing is a bench hypothesis.
"""
from argparse import ArgumentParser
from copy import deepcopy
from dataclasses import dataclass
from math import cos, tau
from pathlib import Path
from struct import pack

from ghs import CARRIERS, FS

from .activation import run
from .overlay import (MATCHING_POINTERS, afe_config_readback, continuous, mailbox_replies,
                      next_frame, quiet_frames, request, timeout_reset, word)
from .tidsl import parse

BANK_SAMPLES = 544
STATE = 0x80007FFC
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
    if not wave or frame < 0 or onset < 0 or samples not in (272, BANK_SAMPLES):
        raise ValueError("expected a waveform and nonnegative frame indexes")
    if frame < onset:
        return (0,) * samples
    start = (frame - onset) * samples
    return tuple(wave[(start + i) % len(wave)] for i in range(samples))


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


def replay(initial_cpu, wave, frames, *, onset=0, samples=BANK_SAMPLES, budget=20000):
    """Apply samples before each INT4; never write DSP state or consume its mailbox."""
    if initial_cpu.pc != 0xF9B8 or initial_cpu.active_irq is not None:
        raise ValueError("need a returned frame")
    cpu = deepcopy(initial_cpu)
    transitions, replies = [], []
    last_state = cpu.guest_byte(STATE)
    last_replies = mailbox_replies(cpu)
    matching_reads = contribution_sum = rejected = accepted = completed = 0
    reason = "frame count reached"
    for frame in range(frames):
        del cpu.trace[:]
        del cpu.probe_reads[:]
        bank = next_frame(cpu)
        base = 0x8000CE54 + 1088 * (1 - bank)
        values = pcm_block(wave, frame, onset, samples)
        cpu.ram_bytes.update((base + i, v) for i, v in enumerate(pack(f"<{samples}h", *values)))
        returned = cpu.irq_returns
        try:
            for _ in range(budget):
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
        if state != last_state:
            transitions.append((frame + 1, last_state, state))
            last_state = state
        wire = mailbox_replies(cpu)
        if wire != last_replies:
            replies.append((frame + 1, wire))
            last_replies = wire
        if reason != "frame count reached":
            break
    return Result(completed, tuple(transitions), tuple(replies), matching_reads,
                  contribution_sum, rejected, accepted, cpu.pc, reason)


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
    args = p.parse_args()
    if not 1 <= args.frames <= 2000 or not 0 <= args.onset < args.frames:
        p.error("require 1–2000 frames and onset inside replay")
    cpu = boot(parse(args.image.read_bytes()))
    print("Original overlay ready at state 4, without skipped frames.", flush=True)
    for case in args.cases:
        result = replay(cpu, waveform(case, args.rate, args.level), args.frames, onset=args.onset,
                        samples=args.block_size)
        print(f"{case} at {args.rate} samples/s: {result}", flush=True)


if __name__ == "__main__":
    main()
