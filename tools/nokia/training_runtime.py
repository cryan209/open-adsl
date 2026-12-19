"""SACHEM runtime framing registers and the 2230 superframe counters."""
from dataclasses import replace

from .training_tx import immediate


class RuntimePath:
    def __init__(self, supervisor, side, framing, coded):
        read = supervisor.irq.rd
        rx = side == "rx"
        base = 0x700 if rx else 0x710
        # 0xcd78/0xed0c select the inactive bank according to bits 2/3.
        control = read(base + 12)
        fast = read(base + 8 + (0 if control & 4 else 2))
        bank = 0 if control & 8 else 1
        interleaved = read(base + 4 + 2 * bank)
        geometry = read(base) >> (8 * bank)
        s = geometry & 15
        depth = 1 << ((geometry >> 4) & 15)
        s = 0 if s == 15 else 1 << s
        if rx and read(0x60C) != (depth * s if s else depth // 2):
            raise RuntimeError("Nokia RX deinterleaver span disagrees with framing")
        # The firmware packs K and R per RS codeword. Retain bearer routing
        # from the peer, but use the uploaded parity and delay geometry.
        f, i = framing.fast, framing.interleaved
        if ((fast & 255) != f.k or (interleaved & 255) != (i.k * s if s else i.k // 2)
                or fast >> 8 != f.parity or interleaved >> 8 != i.parity
                or (s, depth) != (i.s, i.depth)):
            raise RuntimeError(f"Nokia {side} framing disagrees with negotiated rates")
        self.framing = replace(framing, fast=replace(f, parity=fast >> 8),
                               interleaved=replace(i, parity=interleaved >> 8, s=s, depth=depth))
        # 0xdb3c and 0x12514 enable the two trellis engines separately.
        self.coded = bool(read(0x402) & 0x8000) if rx else bool(read(0xF00) & 1)
        if self.coded != coded:
            raise RuntimeError(f"Nokia {side} trellis enable disagrees with negotiated coding")
        self.frames = immediate(supervisor.programs[side][17 if rx else 15])
        self.corrections = None
        self.signs = {}
        for word in supervisor.maps[side]:
            if 2 <= word >> 10 <= 15 or word >> 10 in (0x15, 0x3C):
                self.signs[word & 255] = complex(1 - 2 * ((word >> 9) & 1), 1 - 2 * ((word >> 8) & 1))

        if rx and (not read(0x728) & 0x200 or read(0x72A) != len(self.signs) * 64):
            raise RuntimeError("Nokia RX monitor disagrees with active carrier count")

    def sync_bins(self, table, gain):
        return {k: z * gain for k, z in self.signs.items() if table[k - 1].gain}


class RuntimeStatistics:
    """Independent 2230 statistics IRQ probe.

    The hardware counter assignments are inferred.
    """

    def __init__(self, supervisor):
        self.irq = irq = supervisor.irq
        self.n = n = supervisor.n
        self.itf = itf = supervisor.itf
        self.samples = []
        self.routes = tuple(irq.rd(addr) for addr in (0x51e, 0x520, 0x522))
        if self.routes != (0x3248, 0x7fff, 0x3a):
            raise RuntimeError(f"unsupported SACHEM TX overhead program {self.routes}")
        with irq.installed(itf):
            self.stats = n._call(0x15928, 0, itf)
            n._w32(itf+0x80, self.stats)
            n._call(0x159c8, self.stats)
            # The initial callback clears the firmware's startup inhibit.
            irq.signal(0x148, 4, "statistics start", persistent=True)

    def receive(self, report):
        if report.buffer != "interleaved" or report.crc_error is None:
            return
        # Supply a measured count for this interval, never a prebuilt IB byte.
        with self.irq.installed(self.itf):
            self.irq.wr(0x541a, int(report.crc_error))
            self.irq.signal(0x148, 4, "statistics", persistent=True)
            self.irq.wr(0x541a, 0)
        self.samples.append(int.from_bytes(self.n.cpu.mem_read(self.stats+0x6c, 2), "little"))


class RuntimeIndicators:
    """Inferred SACHEM mode-3 CRC comparator and upstream indicator mux.

    The ROM programs matching three-bit selectors in both directions.
    Restrict the interpretation to the observed interleaved profile.
    The comparator latch is internal, with no assumed MMIO address.
    """

    RX = 0x61a
    TX = 0x51e
    PROGRAM = (0x3248, 0x7fff, 0x3a)

    def __init__(self, irq):
        self.irq = irq
        self.pending = False
        self.data = bytearray()
        self.checked = self.errors = 0
        self.sent = []
        for base in (self.RX, self.TX):
            if self.routes(base) != self.PROGRAM:
                raise RuntimeError(f"unsupported SACHEM overhead at {base:#x}: {self.routes(base)}")

    def routes(self, base):
        return tuple(self.irq.rd(base+i) for i in (0, 2, 4))

    def update(self, data):
        self.data.extend(data)

    def finish(self):
        from gdmt_data import crc8
        value = crc8(self.data)
        self.data.clear()
        return value

    def check(self, received):
        # First selector is the CRC slot. Erasures call finish without check.
        if self.irq.rd(self.RX) & 7:
            raise RuntimeError("SACHEM interleaved CRC slot disabled")
        mismatch = self.finish() != received
        self.checked += 1
        self.errors += mismatch
        self.pending |= mismatch
        return mismatch

    def transmit(self, octets):
        # Slots 1, 34 and 35 use selector 1. IB8 is active low in slot 34.
        selector = (self.irq.rd(self.TX) >> 6) & 7
        if selector not in (1, 7):
            raise RuntimeError(f"unexpected SACHEM IB1 selector {selector}")
        active = selector == 1 and self.pending
        octets[1] = (octets[1] | 1) ^ int(active)
        self.sent.append(active)
        self.pending = False
