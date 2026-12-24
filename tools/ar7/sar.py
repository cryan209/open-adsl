"""The AR7's ATM segmentation and reassembly unit at 0x03000000.

The real one runs microcode that the driver loads; this models what the driver
sees, from TI's cpsar.c and cppi_cpaal5.c: 16 channels with two transmit queues
and a receive queue each, whose descriptors live in RAM. Rates are not enforced.
"""
import struct
from collections import deque

import aal5
import atm

SOP, EOP, OWN, EOQ = 1 << 31, 1 << 30, 1 << 29, 1 << 28
BAD_CRC, BAD_LENGTH = 1 << 16, 1 << 17
AAL5, PLAIN, OAM, TRANSPARENT = range(4)
TORN_DOWN = 0xFFFFFFFC
READY = 0x80000000
HEAD = {0x00: 0, 0x04: 16, 0x28: 32}        # Queue registers of a channel: interrupt bit of channel 0.
DONE = {0x40: 0, 0x44: 16, 0x48: 32}


class Sar:
    BASE, SIZE = 0x03000000, 0x10000

    def __init__(self, ram, interrupt):
        self.ram, self.interrupt = ram, interrupt
        self.registers = {}
        self.done, self.pending = {}, 0     # Interrupt bits: transmit high 0-15, low 16-31, receive 32-47.
        self.cells = deque()                # (header, payload) towards the line.
        self.setup, self.circuits, self.partial = 0, {}, {}
        self.dropped = 0

    def words(self, at):
        return struct.unpack_from("<6I", self.ram, at & 0xFFFFFF)

    def update(self):
        self.interrupt(bool(self.vector()))

    def enabled(self):
        mask = self.registers.get(0x718, 0) | self.registers.get(0x798, 0) << 32
        return self.pending & mask

    def vector(self):
        pending = self.enabled()
        return (bool(pending & 0xFFFF) << 24 | bool(pending >> 16 & 0xFFFF) << 25 | bool(pending >> 32) << 26)

    def read(self, offset, size):
        if offset in (0x90, 0x9C):
            return self.registers.get(offset, 0) | READY
        if offset == 0x70C:
            return self.vector()
        if offset in (0x710, 0x790):
            return self.enabled() >> (32 if offset == 0x790 else 0) & 0xFFFFFFFF
        if offset in (0x714, 0x794):
            return self.pending >> (32 if offset == 0x794 else 0) & 0xFFFFFFFF
        return self.registers.get(offset, 0)

    def write(self, offset, size, value):
        channel, register = offset - 0x8000 >> 8, offset & 0xFF
        if offset in (0x71C, 0x79C):
            self.registers[offset - 4] = self.registers.get(offset - 4, 0) & ~value
        elif offset in (0x718, 0x798):
            self.registers[offset] = self.registers.get(offset, 0) | value
        elif offset == 0x708:               # End of interrupt: raise it again for what is left.
            self.interrupt(False)
        elif offset == 0x90:
            self.setup = value
        elif offset == 0x94:
            self.circuits[value >> 4 & 0xFFFFFF] = self.setup & 0xFF, self.setup >> 24 & 3
        elif offset == 0x9C:
            gone = value & 0xFF
            self.circuits = {k: v for k, v in self.circuits.items() if v[0] != gone}
            self.partial.pop(gone, None)
            self.finish(0x8000 + gone * 256 + 0x28, TORN_DOWN)
        elif offset == 0x704:
            queue = 4 if value & 0x10000 or value & 0x10 else 0
            self.finish(0x8000 + (value & 0xF) * 256 + queue, TORN_DOWN)
        elif 0 <= channel < 16 and register in DONE:
            if value == self.registers.get(offset):
                self.pending &= ~(1 << DONE[register] + channel)
        else:
            self.registers[offset] = value
            if 0 <= channel < 16 and register in (0, 4) and value:
                self.send(offset, value)
        self.update()

    def finish(self, head, descriptor):
        """Complete a queue up to `descriptor`; `head` is its queue register."""
        self.registers[head] = 0 if descriptor == TORN_DOWN else self.registers.get(head, 0)
        at = {0x00: 0x40, 0x04: 0x44, 0x28: 0x48}[head & 0xFF]
        self.registers[(head & ~0xFF) + at] = descriptor
        self.pending |= 1 << HEAD[head & 0xFF] + (head - 0x8000 >> 8)

    def send(self, head, at):
        first, packet, last = at, b"", at
        while at:
            following, data, buffer, mode, header, kind = self.words(at)
            if mode & SOP:
                first, packet, start = at, b"", (header, kind, mode & 0xFFFF)
            data = (data & 0xFFFFFF) + (buffer >> 16)
            packet += self.ram[data:data + (buffer & 0xFFFF)]
            if mode & EOP:
                self.release(first, at, following)
                self.segment(*start, packet)
            last, at = at, following
        self.registers[head] = 0
        self.finish(head, last)

    def release(self, first, end, following):
        struct.pack_into("<I", self.ram, (first & 0xFFFFFF) + 12, self.words(first)[3] & ~OWN)
        if not following:
            struct.pack_into("<I", self.ram, (end & 0xFFFFFF) + 12, self.words(end)[3] | EOQ)

    def segment(self, header, kind, size, packet):
        vpi, vci = header >> 20 & 0xFF, header >> 4 & 0xFFFF
        if kind >> 16 & 3 == AAL5:
            self.cells.extend(aal5.segment(packet[:size], vci, vpi))
            return
        for i in range(0, len(packet), 48):
            self.cells.append((atm.header(vpi, vci, pti=header >> 1 & 7), packet[i:i + 48].ljust(48, b"\0")))

    def receive(self, cell):
        """Take a 53-byte cell from the line."""
        word = int.from_bytes(cell[:4], "big")
        channel, kind = self.circuits.get(word >> 4 & 0xFFFFFF, (None, None))
        if channel is None or word & 8 or kind != AAL5:     # No circuit, or an OAM cell.
            self.dropped += 1
            return
        data = self.partial.setdefault(channel, bytearray())
        data += cell[5:]
        if len(data) > aal5.MAX_PDU:
            data.clear()
        elif word & 2:
            self.deliver(channel, word, bytes(data))
            data.clear()

    def deliver(self, channel, header, pdu):
        size = int.from_bytes(pdu[-6:-4], "big")
        flags = (0 if aal5.crc32(pdu[:-4]) == int.from_bytes(pdu[-4:], "big") else BAD_CRC)
        flags |= 0 if 0 <= len(pdu) - 8 - size < 48 else BAD_LENGTH
        head = 0x8000 + channel * 256 + 0x28
        at, left, used = self.registers.get(head, 0), pdu, []
        while left and at:
            following, data, buffer, *_ = self.words(at)
            part, left = left[:buffer & 0xFFFF], left[buffer & 0xFFFF:]
            used.append((at, data, buffer, part, following))
            at = following
        if left:
            self.dropped += 1
            return
        for index, (at, data, buffer, part, following) in enumerate(used):
            data = (data & 0xFFFFFF) + (buffer >> 16)
            self.ram[data:data + len(part)] = part
            last = index + 1 == len(used)
            mode = (size | flags | SOP if not index else 0) | EOP * last | EOQ * (last and not following)
            struct.pack_into("<4I", self.ram, (at & 0xFFFFFF) + 8, buffer & 0xFFFF0000 | len(part), mode,
                             header, AAL5 << 16 | pdu[-8] << 8 | pdu[-7])
        self.registers[head] = used[-1][4]
        self.finish(head, used[-1][0])
        self.update()
