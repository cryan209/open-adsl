"""Isolated R04 SCC2 Ethernet port. Frames never leave the emulator."""
from collections import deque
from struct import pack, unpack
from zlib import crc32


class Ethernet:
    """One descriptor per frame, with a simulated CPM source 29."""

    EVENT = 0x2200a30
    MASK = 0x2200a34
    RX = 0x2202c80
    TX = 0x2202c00

    def __init__(self, vm):
        from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        if vm.mem_read(0x2203d00, 4) != bytes.fromhex("0c800c00"):
            raise RuntimeError("unexpected R04 Ethernet descriptor bases")
        self.rx = self.RX
        self.tx = self.TX
        self.incoming = deque()
        self.outgoing = deque()
        self.events = 0
        self.received = self.sent = 0
        vm.hook_add(UC_HOOK_MEM_READ, self._read, begin=self.EVENT, end=self.EVENT)
        vm.hook_add(UC_HOOK_MEM_WRITE, self._clear, begin=self.EVENT, end=self.EVENT)

    def _read(self, vm, access, address, width, value, data):
        vm.mem_write(address, pack(">H", self.events))

    def _clear(self, vm, access, address, width, value, data):
        self.events &= ~value

    def send(self, frame):
        """Queue a frame from the bench, without preamble or FCS."""
        if not 14 <= len(frame) <= 1514:
            raise ValueError("expected a 14..1514 byte Ethernet frame")
        frame = bytes(frame).ljust(60, b"\0")
        self.incoming.append(frame + pack("<I", crc32(frame)))

    def service(self, vm):
        enabled = vm.mem_read(0x2200a23, 1)[0]
        if enabled & 0x10:
            flags, size, buf = unpack(">HHI", vm.mem_read(self.tx, 8))
            if flags & 0x8000:
                if not flags & 0x800 or not 14 <= size <= 1514:
                    raise RuntimeError("unsupported SCC2 transmit descriptor")
                frame = bytes(vm.mem_read(buf, size))
                self.outgoing.append(frame.ljust(60, b"\0") if flags & 0x4000 else frame)
                vm.mem_write(self.tx, pack(">H", flags & 0x7fff))
                self.tx = self.TX if flags & 0x2000 else self.tx + 8
                self.sent += 1
                if flags & 0x1000:
                    self.events |= 2
        if enabled & 0x20 and self.incoming:
            flags, _, buf = unpack(">HHI", vm.mem_read(self.rx, 8))
            if flags & 0x8000:
                wire = self.incoming.popleft()
                status = (flags & 0x3000) | 0xc00
                if wire[:6] == b"\xff" * 6:
                    status |= 0x80
                elif wire[0] & 1:
                    status |= 0x40
                vm.mem_write(buf, wire)
                vm.mem_write(self.rx, pack(">HH", status, len(wire)))
                self.rx = self.RX if flags & 0x2000 else self.rx + 8
                self.received += 1
                if flags & 0x1000:
                    self.events |= 8
        return bool(self.events & int.from_bytes(vm.mem_read(self.MASK, 2), "big")
                    and vm.mem_read(0x2200948, 1)[0] & 0x20)
