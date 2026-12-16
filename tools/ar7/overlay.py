"""Stage the AU Rev A 502T page-1 DMA and verify the guest completion path.

The normal INT4 run is still stopped inside the native FFT. This separate
probe freezes its post-request memory and resumes at the foreground
completion check. Interrupt routing and the time to transfer are hypotheses.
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
        checkpoint.accept_probe_irq(6)
        for _ in range(80):
            checkpoint.step()
            if checkpoint.irq_returns:
                break
        else:
            raise ValueError("INT6 did not return")
        if checkpoint.pc != POLL or word(checkpoint, DMA_ARMED) != 2:
            raise ValueError("native completion handler did not set state 2")
    goal = AFTER_OVERLAY_END if deliver else NO_COMPLETION
    for _ in range(500):
        if checkpoint.pc == goal:
            break
        checkpoint.step()
    else:
        raise ValueError("guest did not reach the expected completion boundary")
    box = inspect(checkpoint.image)
    tail = checkpoint.guest_byte(box.control + 12)
    replies = tuple(bytes(checkpoint.guest_byte(box.response_ring + 4*j + i)
                          for i in range(4)) for j in range(tail & 7))
    return checkpoint, replies


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("image", type=Path)
    a = p.parse_args()
    cpu, _, original, stop = run(parse(a.image.read_bytes()), quiet=True)
    transfer = request(cpu)
    print(f"INT4 frontier {cpu.pc:08x}: {stop}")
    print(f"DMA page {transfer.page}, {transfer.src:08x} -> {transfer.dst:08x}, "
          f"window={transfer.window}, backed={len(transfer.payload)}, "
          f"unknown={transfer.window-len(transfer.payload)}")
    print(f"Backed bytes SHA-256: {sha256(transfer.payload).hexdigest()}")
    before, no_event = complete(cpu, transfer, False)
    after, done = complete(cpu, transfer, True)
    expected = bytes((13, transfer.page, 0, 0))
    if no_event != original or done != (*original, expected):
        raise SystemExit("native overlay completion messages differ from expectation")
    print(f"No event: state={word(before, DMA_ARMED)}, mailbox unchanged")
    print(f"Modeled INT6: state={word(after, DMA_ARMED)}, guest replied {done[-1].hex()}")
    print(f"Stopped before post-overlay work at {after.pc:08x}; no line training")


if __name__ == "__main__":
    main()
