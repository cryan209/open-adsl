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
DSP_IDLE, DSP_ACTIVE, DSP_ATM_TC_SYNC, DSP_ATM_NO_TC_SYNC = 0, 3, 0x12, 0x13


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


class Host:
    """The part of the AU driver that empties the DSP's eight-slot reply ring.

    The DSP drops messages once seven are unread. As in the matched
    tiatm.o interrupt handler, only DSP_ATM_TC_SYNC marks the line connected.
    `line.connections` answers DSP_IDLE with HOST_ACTREQ, as the driver does.
    """

    def __init__(self, layout: Mailbox):
        self.layout = layout
        self.connected = False

    def poll(self, cpu) -> list:
        """Take every unread message, advancing the guest's dspOutInx."""
        control, taken = self.layout.control, []
        slot, end = (cpu.guest_byte(control + i) for i in (8, 12))
        if slot is None or end is None:
            raise ValueError("mailbox indices not known")
        slot &= 7
        while slot != end & 7:
            message = tuple(cpu.guest_byte(self.layout.response_ring + 4 * slot + i) for i in range(4))
            if None in message:
                raise ValueError("unknown DSP mailbox message")
            taken.append(bytes(message))
            if message[0] in (DSP_IDLE, DSP_ACTIVE, DSP_ATM_TC_SYNC, DSP_ATM_NO_TC_SYNC):
                self.connected = message[0] == DSP_ATM_TC_SYNC
            slot = (slot + 1) & 7
            cpu.ram_bytes[control + 8] = slot
        return taken


def activation_writes(layout: Mailbox, in_index: int, out_index: int) -> tuple:
    """Return the two writes in host commit order without touching guest state."""
    slot = in_index & 7
    next_slot = (slot + 1) & 7
    if next_slot == out_index & 7:
        raise ValueError("host command ring full")
    return ((layout.command_ring + slot * 4, bytes((HOST_ACTREQ, 0, 0, 0))),
            (layout.control, bytes((next_slot,))))
