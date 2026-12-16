"""Trace the AU Rev A 502T page-1 DMA and guest completion path.

The staged control parks at the foreground check. The continuous probe
returns from INT4 and enters the subsequent two interrupt vectors without
parking the PC. The interrupt timing, routing and input snapshot are modeled.
"""
from argparse import ArgumentParser
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .activation import overlay_requests, run
from .mailbox import inspect
from .tidsl import parse

DMA_ARMED = 0x80010424
DMA_PAGE = 0x80010428
DMA_WAITING = 0x8001042C
DMA_DESCRIPTORS = 0x80010430
POLL = 0xBFF0
NO_COMPLETION = 0xC094
AFTER_OVERLAY_END = 0xC04C
# These are the pointers the guest compares against on its second frame
# (0xfbc4 / 0xfbe8) with this AU reset snapshot. They are not hardware readings.
MATCHING_POINTERS = {0x0201045C: 0x8000D294, 0x0201085C: 0x8000DB14}


def word(cpu, address):
    return int.from_bytes(bytes(cpu.guest_byte(address + i) for i in range(4)), "little")


@dataclass(frozen=True)
class Transfer:
    page: int
    src: int
    dst: int
    window: int
    payload: bytes


def request(cpu):
    """Check the DMA request against its live descriptor and archive page."""
    requests = overlay_requests(cpu)
    if len(requests) != 1:
        raise ValueError("expected one overlay DMA request")
    _, src, dst, control, section = requests[0]
    page = word(cpu, DMA_PAGE)
    if section is None or page != section.page or page != 1:
        raise ValueError("DMA source is not the requested AU page 1")
    descriptor = word(cpu, DMA_DESCRIPTORS + 4 * page)
    d_src, d_words, d_dst = (word(cpu, descriptor + i) for i in (0, 4, 8))
    # Native helper constructs START | BURST4 | (word_count << 2).
    window = d_words * 4
    if ((src, dst) != (d_src, d_dst) or not 0 < window <= 0xFFFF
            or control != (0x80200000 | window)):
        raise ValueError("DMA registers disagree with the guest descriptor")
    next_src = min(s.address for s in cpu.image.sections
                   if s.kind == "overlay" and s.address > src)
    if section.size > window or src + window != next_src:
        raise ValueError("unexpected AU page-1 DMA geometry")
    if word(cpu, DMA_ARMED) != 1 or word(cpu, DMA_WAITING) != 1:
        raise ValueError("guest did not arm the overlay completion state")
    return Transfer(page, src, dst, window, cpu.image.payload(section))


def complete(cpu, transfer, deliver):
    """Use the foreground checkpoint on a disposable copy of post-request state."""
    checkpoint = deepcopy(cpu)
    # Park after the unfinished IRQ: this is not a simulated return from INT4.
    checkpoint.pc = POLL
    checkpoint.branch.clear()
    checkpoint.loads.clear()
    checkpoint.irp = checkpoint.active_irq = None
    checkpoint.csr |= 1
    if deliver:
        checkpoint.overlay_window = (transfer.dst, transfer.window, transfer.payload)
        drain_irq(checkpoint, 6)
        if checkpoint.pc != POLL or word(checkpoint, DMA_ARMED) != 2:
            raise ValueError("native completion handler did not set state 2")
    goal = AFTER_OVERLAY_END if deliver else NO_COMPLETION
    for _ in range(500):
        if checkpoint.pc == goal:
            break
        checkpoint.step()
    else:
        raise ValueError("guest did not reach the expected completion boundary")
    return checkpoint, mailbox_replies(checkpoint)


def drain_irq(cpu, irq):
    returned = cpu.irq_returns
    cpu.accept_probe_irq(irq)
    for _ in range(80):
        cpu.step()
        if cpu.irq_returns > returned:
            return
    raise ValueError(f"INT{irq} did not return")


def mailbox_replies(cpu):
    box = inspect(cpu.image)
    tail = cpu.guest_byte(box.control + 12)
    return tuple(bytes(cpu.guest_byte(box.response_ring + 4*j + i)
                       for i in range(4)) for j in range(tail & 7))


def continuous(cpu, transfer, *, pointers=None, deliver=True):
    """Advance real PC flow across the first IRQ return, DMA and next frame."""
    if cpu.pc != 0xF9B8 or cpu.irq_returns != 1 or cpu.active_irq is not None:
        raise ValueError("need an uninterrupted activation IRQ return")
    cpu = deepcopy(cpu)
    if deliver:
        cpu.overlay_window = (transfer.dst, transfer.window, transfer.payload)
        drain_irq(cpu, 6)
        if word(cpu, DMA_ARMED) != 2 or cpu.pc != 0xF9B8:
            raise ValueError("completion did not return to the real foreground")
    if pointers is not None:
        cpu.irq_status.update(pointers)
    cpu.accept_probe_irq(4)
    stop = None
    start_returns = cpu.irq_returns
    try:
        for _ in range(16000):
            if cpu.pc == AFTER_OVERLAY_END:
                stop = "after native OVERLAY_END"
                break
            cpu.step()
            if cpu.irq_returns > start_returns:
                stop = "returned from next frame"
                break
    except ValueError as err:
        stop = str(err)
    return cpu, mailbox_replies(cpu), stop or "step budget"


def dispatch_targets(cpu, state):
    """Decode the two handler slots read by the AU dispatch at 0xb9bc."""
    descriptor = 0x80009ED4 + 12 * state
    second, flags, first = (cpu.guest_byte(descriptor + i) for i in (8, 9, 10))
    if not flags & 0x80:
        first = second
    table = 0x80009D80
    return tuple(word(cpu, table + 4 * index) for index in (first, second))


def quiet_frames(cpu, transfer, frames, budget=16000):
    """Run beyond OVERLAY_END with no new PCM and an advancing pointer fixture.

    The FIFO pointer is chosen to match the guest's observed bank selector.
    No ready bits, page padding, host messages, or signal samples are added.
    """
    if cpu.pc != AFTER_OVERLAY_END or cpu.active_irq != 4:
        raise ValueError("need the active frame after the native overlay acknowledgement")
    cpu = deepcopy(cpu)
    completed = 0
    first_overlay = None
    stop = "frame count reached"
    page_end = transfer.dst + len(transfer.payload)
    for frame in range(frames):
        if frame:
            bank = (cpu.guest_byte(0x8000DF6A) |
                    (cpu.guest_byte(0x8000DF6B) << 8))
            if bank not in (0, 1):
                raise ValueError(f"unexpected audio ring bank {bank}")
            base = 0x8000CC34 + 1088 * bank
            cpu.irq_status.update({0x0201045C: base + 544, 0x0201085C: base + 2720})
            cpu.accept_probe_irq(4)
        returned = cpu.irq_returns
        try:
            for _ in range(budget):
                pc = cpu.pc
                cpu.step()
                if first_overlay is None and transfer.dst <= pc < page_end:
                    first_overlay = (pc, cpu.program(pc, 4))
                    stop = "executed original overlay instruction"
                    break
                if cpu.irq_returns > returned:
                    completed += 1
                    break
            else:
                stop = "per-frame step budget"
        except ValueError as err:
            stop = str(err)
        if stop != "frame count reached":
            break
        del cpu.trace[:-64]
        del cpu.probe_reads[:-64]
    return cpu, completed, first_overlay, stop


def timeout_reset(cpu):
    """Explicit diagnostic ready event after the quiet-run poll is observed."""
    if cpu.active_irq != 4 or not 0xE21C <= cpu.pc < 0xE254:
        raise ValueError("need the native post-timeout ready poll")
    cpu = deepcopy(cpu)
    last = next((v for _, a, v in reversed(cpu.mmio) if a == 0x02030010), None)
    if last is None:
        raise ValueError("controller config was never written by the guest")
    cpu.irq_status.update({0x02010400: 2, 0x02010800: 2, 0x02030010: last})
    prior = cpu.irq_returns
    mark = len(cpu.mmio)
    for _ in range(16000):
        cpu.step()
        if cpu.irq_returns > prior:
            return cpu, tuple(v for _, a, v in cpu.mmio[mark:] if a == 0x02000600)
    raise ValueError("ready probe did not return from the frame")


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("image", type=Path)
    p.add_argument("--continuous", action="store_true",
                   help="honor actual returns and run the second INT4 with modeled pointers")
    p.add_argument("--quiet-frames", type=int, default=0,
                   help="continue up to this many native frame returns after OVERLAY_END")
    p.add_argument("--timeout-ready-probe", action="store_true",
                   help="after a reproduced ready poll, model both ready bits and read back last config")
    a = p.parse_args()
    if a.timeout_ready_probe and not a.quiet_frames:
        p.error("--timeout-ready-probe needs --quiet-frames")
    if not 0 <= a.quiet_frames <= 2000 or a.quiet_frames and not a.continuous:
        p.error("--quiet-frames needs --continuous and a count from 0 to 2000")
    cpu, _, original, stop = run(parse(a.image.read_bytes()), quiet=True)
    transfer = request(cpu)
    print(f"INT4 frontier {cpu.pc:08x}: {stop}")
    print(f"DMA page {transfer.page}, {transfer.src:08x} -> {transfer.dst:08x}, "
          f"window={transfer.window}, backed={len(transfer.payload)}, "
          f"unknown={transfer.window-len(transfer.payload)}")
    print(f"Backed bytes SHA-256: {sha256(transfer.payload).hexdigest()}")
    if a.continuous:
        missing, missing_replies, missing_reason = continuous(cpu, transfer)
        print(f"No pointer snapshot: stopped {missing.pc:08x}: {missing_reason}")
        if missing_replies != original or missing_reason != "unmodeled read 0201045c (4 bytes)":
            raise SystemExit("strict missing-pointer control changed")
        before, no_event, _ = continuous(cpu, transfer, pointers=MATCHING_POINTERS, deliver=False)
        after, done, reason = continuous(cpu, transfer, pointers=MATCHING_POINTERS)
        if reason != "after native OVERLAY_END":
            raise SystemExit(f"continuous probe stopped at {after.pc:08x}: {reason}")
    else:
        before, no_event = complete(cpu, transfer, False)
        after, done = complete(cpu, transfer, True)
    expected = bytes((13, transfer.page, 0, 0))
    if no_event != original or done != (*original, expected):
        raise SystemExit("native overlay completion messages differ from expectation")
    print(f"No event: state={word(before, DMA_ARMED)}, mailbox unchanged")
    print(f"Modeled INT6: state={word(after, DMA_ARMED)}, guest replied {done[-1].hex()}")
    if not a.quiet_frames:
        print(f"Stopped before post-overlay work at {after.pc:08x}; no line training")
        return
    after, count, fetched, reason = quiet_frames(after, transfer, a.quiet_frames)
    state = after.guest_byte(0x80007FFC)
    print(f"After acknowledgement: {count} frame returns, guest state={state}, "
          f"stop={after.pc:08x}: {reason}")
    print("Additional mailbox data:", [r.hex() for r in mailbox_replies(after)[len(done):]])
    for dispatch_state in (1, 2):
        targets = ", ".join(f"{target:08x}" for target in dispatch_targets(after, dispatch_state))
        print(f"State {dispatch_state} dispatch: {targets}")
    if 0xE21C <= after.pc < 0xE254 and reason == "per-frame step budget":
        print(f"Guest frame counter {word(after, 0x80008004)}: "
              "native poll requires bit 1 set at both 02010400 and 02010800")
    if fetched is None:
        print("No backed overlay instruction executed")
    else:
        print(f"First backed overlay instruction: {fetched[0]:08x} {fetched[1].hex()}")
    if a.timeout_ready_probe:
        reset, writes = timeout_reset(after)
        if writes != (0xF3F, 0xFFF) or mailbox_replies(reset) != mailbox_replies(after):
            raise SystemExit("modeled timeout reset diverged")
        print(f"Ready probe: guest wrote PRCR {[hex(v) for v in writes]} and returned "
              f"to {reset.pc:08x}, with no new mailbox reply")


if __name__ == "__main__":
    main()
