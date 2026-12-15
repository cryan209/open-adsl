"""Reproducible AU 2004 INT4 mailbox probe with separate negative controls."""
from argparse import ArgumentParser
from pathlib import Path

from .mailbox import inspect
from .reset import CPU
from .tidsl import parse

# Hypothetical quiet-board snapshot, *not* measured hardware values.
QUIET_STATUS = dict.fromkeys((
    0x02010400, 0x02010800, 0x02030000, 0x02030008, 0x0203000C,
    0x02031000, 0x02040018, 0x02000304, 0x02020008,
), 0)
# This unbacked counter is explicitly initialized for the probe alone.
COUNTER_BYTES = dict.fromkeys(range(0x80011870, 0x80011874), 0)


def run(image, irq=4, queued=True, quiet=False, steps=6000):
    box = inspect(image)
    cpu = CPU(image, trace_mmio=True, probe_0300=0, probe_308c=0,
              irq_status=QUIET_STATUS if quiet else None,
              sparse_ram=COUNTER_BYTES if quiet else None)
    for _ in range(20_000):
        if cpu.pc == 0xf9b8:
            break
        cpu.step()
    else:
        raise ValueError("AU foreground entry was not reached")
    if queued:
        cpu.queue_activation(box)
    if irq is not None:
        cpu.accept_probe_irq(irq)
    stop = "step budget"
    try:
        for _ in range(steps):
            cpu.step()
            if cpu.irq_returns:
                stop = "returned from interrupt"
                break
    except ValueError as exc:
        stop = str(exc)
    positions = tuple(cpu.guest_byte(box.control + i) for i in (0, 4, 8, 12))
    replies = tuple(bytes(cpu.guest_byte(box.response_ring + 4*j + k) for k in range(4))
                    for j in range(positions[3] & 7))
    return cpu, positions, replies, stop


def overlay_requests(cpu):
    """Correlate native DMA programming with actual overlay payloads."""
    events = []
    registers = {}
    by_source = {sec.address: sec for sec in cpu.image.sections if sec.kind == "overlay"}
    for pc, address, value in cpu.mmio:
        if address not in (0x02000500, 0x02000504, 0x02000508):
            continue
        registers[address] = value
        if address == 0x02000508 and len(registers) == 3:
            source, dest, control = (registers[a] for a in (0x02000500, 0x02000504, 0x02000508))
            events.append((pc, source, dest, control, by_source.get(source)))
            registers.clear()
    return events


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("image", type=Path)
    p.add_argument("--irq", type=int, choices=(4, 5, 6), default=4)
    p.add_argument("--no-irq", action="store_true")
    p.add_argument("--no-request", action="store_true")
    p.add_argument("--quiet-snapshot", action="store_true")
    p.add_argument("--trace-tail", type=int, default=8)
    args = p.parse_args()
    cpu, positions, replies, stop = run(parse(args.image.read_bytes()),
                                        irq=None if args.no_irq else args.irq,
                                        queued=not args.no_request,
                                        quiet=args.quiet_snapshot)
    for pc, word, name in cpu.trace[-args.trace_tail:] if args.trace_tail else ():
        print(f"{pc:08x} {word:08x} {name}")
    print(f"Mailbox {positions}; DSP replies {[reply.hex() for reply in replies]}")
    for pc, src, dst, control, sec in overlay_requests(cpu):
        page = f"page {sec.page} ({sec.size} archive bytes)" if sec else "unmatched"
        print(f"DMA at {pc:08x}: {src:08x} -> {dst:08x}, control {control:08x}; {page}")
    print(f"STOP {cpu.pc:08x}: {stop}")


if __name__ == "__main__":
    main()
