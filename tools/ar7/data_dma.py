"""Read an observed AR7 state-116 data interrupt's DMA arms.

This is a trace boundary, not an ATM/framing model. In particular an arm
does not mean a transfer completed or that the remote decoded the bytes.
"""
from dataclasses import dataclass

TX_POINTER, TX_ARM = 0x02090080, 0x02090084
RX_POINTER, RX_ARM = 0x02090180, 0x02090184
ARM = 1 << 31


@dataclass(frozen=True)
class Buffer:
    address: int
    octets: int


def armed_buffers(frame_writes, *, require_both=True):
    """Return the upstream and downstream arms from one frame's MMIO log.

    Each arm needs its own pointer and matching unarmed count in this
    frame. Repeated or inconsistent setup is not a transfer. When
    require_both is false, an absent arm yields None only in its own
    direction: the other direction can still have a valid descriptor.
    """
    order = ((TX_POINTER, TX_ARM), (RX_POINTER, RX_ARM))
    pointers, counts, out = {}, {}, {}
    for _, address, value in frame_writes:
        for direction, (pointer, arm) in enumerate(order):
            if address == pointer:
                if direction in out:
                    raise ValueError("data DMA pointer rewritten after arm")
                pointers[direction] = value
                counts.pop(direction, None)
            elif address == arm:
                if direction in out:
                    raise ValueError("data DMA armed twice")
                if not value & ARM:
                    counts[direction] = value
                    continue
                count = value & (ARM - 1)
                start = pointers.get(direction)
                if start is None or counts.get(direction) != count:
                    raise ValueError("data DMA arm lacks same-frame pointer/count")
                if not count or not 0x80000000 <= start < start + count <= 0x80020000:
                    raise ValueError("data DMA buffer outside shared RAM")
                out[direction] = Buffer(start, count)
    if require_both and len(out) != len(order):
        raise ValueError("missing upstream or downstream data DMA arm")
    return out.get(0), out.get(1)


@dataclass(frozen=True)
class DataComparison:
    expected_octets: int
    observed_octets: int
    mismatches: tuple


def compare_payload(expected, observed):
    """Compare a data descriptor without concealing missing/extra bytes."""
    return DataComparison(
        len(expected),
        len(observed),
        tuple(i for i in range(max(len(expected), len(observed)))
              if expected[i:i + 1] != observed[i:i + 1]),
    )
