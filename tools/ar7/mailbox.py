"""Read the original AR7 host interface and prepare a mailbox record.

Offsets match dslhal_support_writeHostMailbox in the AU V1 tiatm.o.
Preparation alone does not deliver an interrupt or emulate a line.
"""
from dataclasses import dataclass
from struct import unpack

from .tidsl import Image

OAM_PTR = 0x80000000
CONTROL_OFFSET = 0x3C
HOST_ACTREQ = 0


@dataclass(frozen=True)
class Mailbox:
    interface: int
    control: int
    command_ring: int
    response_ring: int
    text_ring: int


def inspect(image: Image) -> Mailbox:
    interface, = unpack("<I", image.read_resident(OAM_PTR, 4))
    control, = unpack("<I", image.read_resident(interface + CONTROL_OFFSET, 4))
    command, response, text = unpack("<3I", image.read_resident(control + 24, 12))
    for pointer in (interface, control, command, response, text):
        if pointer & 3 or not 0x80000000 <= pointer < 0x80020000:
            raise ValueError(f"unexpected mailbox address {pointer:#x}")
    image.read_resident(command, 32)
    image.read_resident(response, 32)
    return Mailbox(interface, control, command, response, text)


def activation_writes(layout: Mailbox, in_index: int, out_index: int) -> tuple:
    """Return the two writes in host commit order without touching guest state."""
    slot = in_index & 7
    next_slot = (slot + 1) & 7
    if next_slot == out_index & 7:
        raise ValueError("host command ring full")
    return ((layout.command_ring + slot * 4, bytes((HOST_ACTREQ, 0, 0, 0))),
            (layout.control, bytes((next_slot,))))
