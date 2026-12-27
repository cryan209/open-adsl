"""R04 MPC8xx CPM ATM/AAL5 descriptors and completion ring.

The PPC uploads the SAR microcode. This models the queue interface it uses,
not the CPM instruction set, UTOPIA pin timing, or ATM traffic shaping.
"""
from collections import deque
from struct import pack, unpack

import aal5
import atm

CPCR = 0x022009c0
CHANNEL = 0x02203f1c
SOURCE = 21
EVENT, MASK = 0x02200910, 0x02200914
CPM_MASK = 0x02200948
TX = 0x004d00b0
RX_BASE = 0x004d0938
VC = 0x004000c6
ACTIVE = 0x004000c5
COMPLETION = 0x004cf0b0
VC_OFFSET = 0x540
RINGS, SLOTS, STRIDE = 8, 16, 12
READY, WRAP, IRQ, LAST = 0x8000, 0x2000, 0x1000, 0x0800
COMPLETION_WRAP, TX_DONE, RX_DONE = 0x4000, 2, 8
QUEUE_EVENT = 4
MAX_PACKET = 1536  # 1600-byte RX buffer with 64 bytes' headroom.


class Sar:
    """One AAL5 RX and TX ring for each of the eight ordinary VCCs.

    R04 configures the PVCs at 0x28124, kicks TX at 0x29320, and
    processes both kinds of completion in the ISR at 0x29b80.
    """

    def __init__(self, vm):
        from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        self.vm = vm
        self.rx = [0] * RINGS
        self.tx = [0] * RINGS
        self.pending_tx = set()
        self.reassembly = {}
        self.completion = self.events = 0
        self.outgoing = deque()
        self.incoming = deque()
        self.sent = self.received = self.dropped = 0
        self.aal5_errors = 0
        vm.hook_add(UC_HOOK_MEM_WRITE, self._command, begin=CPCR, end=CPCR)
        vm.hook_add(UC_HOOK_MEM_READ, self._read_event, begin=EVENT, end=EVENT)
        vm.hook_add(UC_HOOK_MEM_WRITE, self._clear_event, begin=EVENT, end=EVENT)

    def _command(self, vm, access, address, width, value, data):
        if width != 2 or value not in (0x0fc1, 0x1fc1):
            return
        channel = int.from_bytes(vm.mem_read(CHANNEL, 2), "big") - 1
        if not 0 <= channel < RINGS:
            return
        if value == 0x0fc1:
            self.pending_tx.add(channel)
        else:
            self.pending_tx.discard(channel)
            self.tx[channel] = self.rx[channel] = 0
            self.reassembly.pop(channel, None)

    def _read_event(self, vm, access, address, width, value, data):
        vm.mem_write(address, bytes((self.events,)))

    def _clear_event(self, vm, access, address, width, value, data):
        self.events &= ~value

    def _circuit(self, channel):
        up, vpi, vci = unpack(">BBH", self.vm.mem_read(VC + channel * 4, 4))
        return (vpi, vci) if up == 1 else None

    def line_reset(self):
        """Discard cells and partial PDUs from the old DSL bearer.

        The PPC retains ownership of its descriptors, completion queue and
        channel configuration; only the wire-side queues lose continuity.
        """
        self.outgoing.clear()
        self.incoming.clear()
        self.reassembly.clear()

    def __iter__(self):
        return self

    def __next__(self):
        if not self.outgoing:
            raise StopIteration  # The line polls again on the next data frame.
        return self.outgoing.popleft()

    @property
    def enabled(self):
        return self.vm.mem_read(ACTIVE, 1) == b"\x01"

    def up(self, cell):
        """Accept a cell from the DSL TC after delineation and descrambling."""
        if len(cell) != atm.CELL:
            raise ValueError("expected a complete ATM cell")
        if not self.enabled:
            return
        word = int.from_bytes(cell[:4], "big")
        if word & 8 or atm.is_idle(cell):
            return
        address = (word >> 20 & 255, word >> 4 & 65535)
        for channel in range(RINGS):
            if self._circuit(channel) == address:
                entry = self.reassembly.get(channel)
                if entry is None or entry[0] != address:
                    entry = self.reassembly[channel] = (address, aal5.Reassembler(address[1], address[0]))
                # Reassembly failures are packet losses, even though no
                # complete PDU is returned. Keep a cumulative count across
                # channel close and retrain, when reassemblers are discarded.
                previous_errors = entry[1].errors
                packet = entry[1].push(cell)
                errors = entry[1].errors - previous_errors
                self.aal5_errors += errors
                self.dropped += errors
                if packet is not None:
                    if len(packet) <= MAX_PACKET and len(self.incoming) < 32:
                        self.incoming.append((channel, address, packet))
                    else:
                        self.dropped += 1
                return
        self.dropped += 1

    @staticmethod
    def _descriptor(base, channel, slot):
        return base + (channel * SLOTS + slot) * STRIDE

    @staticmethod
    def _next(slot, flags):
        following = 0 if flags & WRAP else slot + 1
        if following >= SLOTS:
            raise RuntimeError("R04 ATM descriptor did not wrap")
        return following

    def _tx_packet(self, channel, address):
        slot = self.tx[channel]
        parts, used = [], []
        for _ in range(SLOTS):
            desc = self._descriptor(TX, channel, slot)
            flags, size, buffer = unpack(">HHI", self.vm.mem_read(desc, 8))
            if not flags & READY:
                return False  # The guest is still preparing the ring.
            if not 0 < size <= MAX_PACKET or not 0 < buffer <= 0x800000 - size:
                raise RuntimeError("unsupported R04 ATM transmit descriptor")
            parts.append(bytes(self.vm.mem_read(buffer, size)))
            used.append((desc, flags))
            slot = self._next(slot, flags)
            if flags & LAST:
                break
        else:
            raise RuntimeError("R04 ATM transmit packet has no final descriptor")
        packet = b"".join(parts)
        if len(packet) > MAX_PACKET:
            raise RuntimeError("R04 ATM transmit packet exceeds one receive buffer")
        self.outgoing.extend(aal5.segment(packet, address[1], address[0]))
        for desc, flags in used:
            self.vm.mem_write(desc, pack(">H", flags & ~READY))
        self.tx[channel] = slot
        self.sent += 1
        return True

    def _rx_packet(self, channel, packet):
        base = int.from_bytes(self.vm.mem_read(RX_BASE, 4), "big")
        if base != 0x02203000:
            raise RuntimeError("unexpected R04 ATM receive ring base")
        slot = self.rx[channel]
        desc = self._descriptor(base, channel, slot)
        flags, _, buffer = unpack(">HHI", self.vm.mem_read(desc, 8))
        if not flags & READY:
            return False
        if not 0 < buffer <= 0x800000 - len(packet):
            raise RuntimeError("invalid R04 ATM receive buffer")
        self.vm.mem_write(buffer, packet)
        self.vm.mem_write(desc, pack(">HH", flags & (WRAP | IRQ) | LAST, len(packet)))
        self.rx[channel] = self._next(slot, flags)
        self.received += 1
        return True

    def _interrupt(self, channel, event):
        # The ISR identifies the VCC by a 64-byte parameter RAM offset,
        # not by the ATM address carried in the cell header.
        entry = COMPLETION + self.completion * 4
        flags = int.from_bytes(self.vm.mem_read(entry, 2), "big")
        if flags & READY:
            raise RuntimeError("R04 ATM completion ring full")
        wrap = flags & COMPLETION_WRAP
        self.vm.mem_write(entry, pack(">HH", READY | wrap | event, VC_OFFSET + 64 * channel))
        self.completion = (self.completion + 1) % 1024
        self.events |= QUEUE_EVENT

    def service(self):
        vm = self.vm
        if not self.enabled:
            return False
        if not self.events:
            # Let the line clock drain the cells before accepting more guest TX work.
            if len(self.outgoing) < 32:
                for channel in sorted(self.pending_tx):
                    address = self._circuit(channel)
                    if address is not None and self._tx_packet(channel, address):
                        self._interrupt(channel, TX_DONE)
                        break
                    self.pending_tx.discard(channel)
            if self.incoming and not self.events:
                channel, address, packet = self.incoming.popleft()
                if self._circuit(channel) == address and self._rx_packet(channel, packet):
                    self._interrupt(channel, RX_DONE)
                else:
                    self.dropped += 1
        enabled = int.from_bytes(vm.mem_read(CPM_MASK, 4), "big")
        return bool(enabled & (1 << SOURCE) and self.events & vm.mem_read(MASK, 1)[0])
