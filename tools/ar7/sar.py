"""The AR7's ATM segmentation and reassembly unit at 0x03000000.

The real one runs microcode that the driver loads; this models what the driver
sees, from TI's cpsar.c and cppi_cpaal5.c: 16 channels with two transmit queues
and a receive queue each, whose descriptors live in RAM. Rates are not enforced.

The maintenance cells follow the microcode itself, which is PRU code: it sends
and answers loopback cells, answers an alarm (AIS) with RDI, and hands cells of
unknown circuits to the channel that the driver names for them. How the unit
looks up a path (F4) is not in the microcode. Here the paths of open circuits
are known, as the driver tests F4 on a circuit's channel.
"""
import struct
from collections import deque

import aal5
import atm

from . import atm_oam

SOP, EOP, OWN, EOQ = 1 << 31, 1 << 30, 1 << 29, 1 << 28
BAD_CRC, BAD_LENGTH = 1 << 16, 1 << 17
AAL5, PLAIN, OAM, TRANSPARENT = range(4)
TORN_DOWN = 0xFFFFFFFC
READY = 0x80000000
HEAD = {0x00: 0, 0x04: 16, 0x28: 32}        # Queue registers of a channel: interrupt bit of channel 0.
DONE = {0x40: 0, 0x44: 16, 0x48: 32}
REQUEST, TAG, RESULT, ANSWERED_F5, ANSWERED_F4, UNKNOWN = 0x20, 0x24, 0x28, 0x2C, 0x30, 0x34
OWN_ID, TARGET_ID, TIMEOUT = 0x83C0, 0x83D0, 0x85B4
RESULT_FLAG = 1 << 26                       # In the flags at 0x0c and their mask at 0x10.
RESULT_CODE = 0x1A << 12 | 1 << 27          # What the interrupt vector says then.
FLOWS = {0x1000: (False, True), 0x2000: (True, True), 0x4000: (False, False), 0x8000: (True, False)}
HANDLED = 0x100                             # Of a channel's 0x70: the unit handles its OAM cells.
PATHS = 0x80D0                              # The same for whole paths, which the driver sets for all at once.
CLOCK = 50_000_000                          # What the driver takes the unit's clock to be ("SarFreq").
RDI_EVERY, ALARM_ENDS = 1.0, 2.5            # Seconds, from the driver's timer settings.


class Sar:
    BASE, SIZE = 0x03000000, 0x10000

    def __init__(self, ram, interrupt, clock=lambda: 0.0):
        self.ram, self.interrupt, self.clock = ram, interrupt, clock    # `clock` gives seconds.
        self.registers = {}
        self.done, self.pending = {}, 0     # Interrupt bits: transmit high 0-15, low 16-31, receive 32-47.
        self.cells = deque()                # (header, payload) towards the line.
        self.setup, self.circuits, self.partial = 0, {}, {}
        self.dropped = 0
        self.flags = 0
        self.asked = None                   # The loopback under way: (flow, tag, when it fails).
        self.alarms = {}                    # (channel, flow): [last AIS, next RDI]

    def words(self, at):
        return struct.unpack_from("<6I", self.ram, at & 0xFFFFFF)

    def update(self):
        self.interrupt(bool(self.vector()))

    def enabled(self):
        mask = self.registers.get(0x718, 0) | self.registers.get(0x798, 0) << 32
        return self.pending & mask

    def vector(self):
        pending = self.enabled()
        return (bool(pending & 0xFFFF) << 24 | bool(pending >> 16 & 0xFFFF) << 25 | bool(pending >> 32) << 26
                | (RESULT_CODE if self.flags & self.registers.get(0x10, 0) & RESULT_FLAG else 0))

    def read(self, offset, size):
        if offset in (0x90, 0x9C):
            return self.registers.get(offset, 0) | READY
        if offset == 0x0C:
            return self.flags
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
        elif offset == 0x0C:
            self.flags &= ~value
        elif offset == REQUEST:
            self.ask(value)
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
        flow = atm_oam.flow(word)
        if flow and flow[0]:
            channel = min((c for circuit, (c, k) in self.circuits.items()
                           if circuit >> 16 == word >> 20 & 0xFF and k != TRANSPARENT), default=None)
        if channel is None:
            unknown = self.registers.get(UNKNOWN, 0)
            if unknown >> 31:
                self.place(unknown & 0xF, word, cell[5:], 48, 0, TRANSPARENT << 16)
            else:
                self.dropped += 1
        elif flow:
            self.maintain(channel, flow, cell[5:])
        elif kind != AAL5:
            self.dropped += 1
        else:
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
        self.place(channel, header, pdu, size, flags, AAL5 << 16 | pdu[-8] << 8 | pdu[-7])

    def place(self, channel, header, content, size, flags, kind):
        """Put what arrived for a channel into its receive buffers."""
        head = 0x8000 + channel * 256 + 0x28
        at, left, used = self.registers.get(head, 0), content, []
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
            struct.pack_into("<4I", self.ram, (at & 0xFFFFFF) + 8, buffer & 0xFFFF0000 | len(part), mode, header, kind)
        self.registers[head] = used[-1][4]
        self.finish(head, used[-1][0])
        self.update()

    # Maintenance cells.
    def identity(self, at):
        return b"".join(self.registers.get(at + i, 0).to_bytes(4, "big") for i in range(0, 16, 4))

    def emit(self, channel, flow, data):
        """Send a maintenance cell on a channel, ahead of waiting packets: the real unit has no long queue of cells."""
        path, whole = flow
        word = self.registers.get(0x8000 + channel * 256 + (0x90 if path else 0x68), 0)
        self.cells.appendleft((atm_oam.header(word >> 20 & 0xFF, word >> 4 & 0xFFFF, path, whole), data))

    def ask(self, value):
        """The driver starts a loopback: a channel, and one bit for the flow."""
        flow = next((FLOWS[bit] for bit in (0x8000, 0x4000, 0x2000, 0x1000) if value & bit), None)
        if flow:
            tag = self.registers.get(TAG, 0)
            self.asked = flow, tag, self.clock() + self.registers.get(TIMEOUT, 0) / CLOCK
            self.emit(value & 0xF, flow,
                      atm_oam.loopback(True, tag, self.identity(TARGET_ID), self.identity(OWN_ID)))

    def answer(self, result):
        """Tell the driver how its loopback went."""
        self.asked, self.registers[RESULT] = None, result
        self.flags |= RESULT_FLAG
        self.update()

    def maintain(self, channel, flow, data):
        """A maintenance cell on an open channel."""
        own = self.identity(OWN_ID)
        mode = PATHS if flow[0] else 0x8070 + channel * 256
        if not self.registers.get(mode, 0) & HANDLED or not atm_oam.valid(data):
            self.dropped += 1
        elif data[0] == atm_oam.AIS:
            now = self.clock()
            self.alarms.setdefault((channel, flow), [now, now])[0] = now
        elif data[0] == atm_oam.LOOPBACK:
            asking, tag, location, source = atm_oam.parts(data)
            if asking and location in (own, atm_oam.EVERYONE, bytes(16)):
                count = ANSWERED_F4 if flow[0] else ANSWERED_F5
                self.registers[count] = self.registers.get(count, 0) + 1
                self.emit(channel, flow, atm_oam.loopback(False, tag, own, source))
            elif not asking and self.asked and self.asked[:2] == (flow, tag) and source == own:
                self.answer(1)
            else:
                self.dropped += 1

    def poll(self):
        """Do what is due: give up on a loopback, and repeat RDI while an alarm lasts."""
        if not self.asked and not self.alarms:
            return
        now = self.clock()
        if self.asked and now >= self.asked[2]:
            self.answer(0)
        for (channel, flow), alarm in list(self.alarms.items()):
            if now >= alarm[0] + ALARM_ENDS:
                del self.alarms[channel, flow]
            elif now >= alarm[1]:
                alarm[1] = now + RDI_EVERY
                self.emit(channel, flow, atm_oam.payload(atm_oam.RDI))
