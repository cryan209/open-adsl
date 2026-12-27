"""SACHEM runtime framing registers and the 2230 superframe counters."""
from dataclasses import replace

from .training_tx import immediate


class RuntimePath:
    def __init__(self, supervisor, side, framing, coded, dsp=None):
        read = dsp.word if dsp else supervisor.irq.rd
        rx = side == "rx"
        self.dsp = dsp
        self.statistics = None
        if dsp:
            # Controller +0x158/+0x24a0 contain four register descriptors.
            inter = 0x900 if rx else 0xa00
            geometry_reg, fast_reg, control_reg = inter + 0x20, inter + 4, inter + 8
            monitor, count = 0xe04, 0xe02
        else:
            base = 0x700 if rx else 0x710
            geometry_reg, inter, fast_reg, control_reg = base, base + 4, base + 8, base + 12
            monitor, count = 0x728, 0x72a
        # 0xcd78/0xed0c select the inactive bank according to bits 2/3.
        control = read(control_reg)
        fast = read(fast_reg + (0 if control & 4 else 2))
        bank = 0 if control & 8 else 1
        interleaved = read(inter + 2 * bank)
        geometry = read(geometry_reg) >> (8 * bank)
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

        if rx and (not read(monitor) & 0x200 or read(count) != len(self.signs) * 64):
            raise RuntimeError("Nokia RX monitor disagrees with active carrier count")

    def sync_bins(self, table, gain):
        return {k: z * gain for k, z in self.signs.items() if table[k - 1].gain}

    def rx_superframe_done(self, cells):
        if self.dsp:
            def locked(name):
                states = [d.state for (buffer, _), d in cells.items() if buffer == name]
                return bool(states) and all(state == "SYNC" for state in states)

            self.dsp.set_rx_cell_sync(fast=locked("fast"), interleaved=locked("interleaved"))
        if self.statistics:
            self.statistics.superframe(cells)


class RuntimeStatistics:
    """Independent 2230 statistics IRQ probe.

    The hardware counter assignments are inferred.
    """

    def __init__(self, supervisor, period_ms=1000, boot=None):
        self.irq = irq = supervisor.irq
        self.samples = []
        self.boot = boot
        self.period_ms = period_ms
        self.elapsed_ms = 0
        self.sync_count = 0
        self.sample_syncs = []
        self.pending_errors = 0
        self.last_cells = (0, 0)
        self.started = False
        self._eoc = None
        read = boot.modem.dsp.word if boot else irq.rd
        self.routes = tuple(read(addr) for addr in (0x51e, 0x520, 0x522))
        if self.routes != (0x3248, 0x7fff, 0x3a):
            raise RuntimeError(f"unsupported SACHEM TX overhead program {self.routes}")
        if boot:
            return
        self.n = n = supervisor.n
        self.itf = itf = supervisor.itf
        with irq.installed(itf):
            self.stats = n._call(0x15928, 0, itf)
            n._w32(itf+0x80, self.stats)

    def start(self):
        if self.boot:
            self.boot.statistics_irq()
            self.started = True
            return
        # State 9 must already have subscribed the handler and set its inhibit.
        if not self.n.cpu.mem_read(self.stats + 0x71, 1)[0]:
            raise RuntimeError("missing Nokia statistics startup inhibit")
        with self.irq.installed(self.itf) as irq:
            irq.signal(0x148, 4, "statistics start", persistent=True)
        if self.n.cpu.mem_read(self.stats + 0x71, 1)[0]:
            raise RuntimeError("Nokia statistics interrupt did not clear inhibit")

        self.started = True

    def superframe(self, cells=None):
        """Clock the inferred PM interval at RX sync, including erased frames."""
        from performance import SUPERFRAME_MS

        if not self.started or (self.boot and self.boot.showtime_at is None):
            return
        self.sync_count += 1
        self.elapsed_ms += SUPERFRAME_MS
        # Keep the fractional interval across sync boundaries. SpeedTouch
        # Home counts one hardware second per accepted SACHEM PM callback.
        # R04's physical divider remains unknown.
        if self.elapsed_ms >= self.period_ms:
            rx_cells = (0, 0)
            if self.boot and cells is not None:
                totals = tuple(sum(d.delineated for (buffer, _), d in cells.items() if buffer == name)
                               for name in ("fast", "interleaved"))
                rx_cells = tuple(min(now - last, 0xffff) for now, last in zip(totals, self.last_cells))
                self.last_cells = totals
            self.sample(self.pending_errors, rx_cells=rx_cells)
            self.sample_syncs.append(self.sync_count)
            self.pending_errors = 0
            self.elapsed_ms -= self.period_ms

    def crc_command(self, opcode):
        """Inject a decoded EOC CRC command, bypassing wire transport."""
        if opcode not in (0x07, 0x08, 0x0b, 0x0d, 0xf0):
            raise ValueError("unsupported EOC CRC command")
        n = self.n
        with self.irq.installed(self.itf):
            if self._eoc is None:
                # The constructor registers its receiver at [itf+0xf8]+8.
                # Keep that registration local to this command probe.
                saved = n._r32(self.itf + 0xf8)
                try:
                    n._w32(self.itf + 0xf8, n._alloc(12))
                    self._eoc = n._call(0x31b70, 0, self.itf)
                finally:
                    n._w32(self.itf + 0xf8, saved)
            if n._call(0x31c58, self._eoc, opcode, 0):
                raise RuntimeError("Nokia EOC CRC command failed")

    def sample(self, count, *, rx_cells=(0, 0)):
        if self.boot:
            self.boot.statistics_irq(count, rx_cells=rx_cells)
            self.samples.append(self.boot.statistics_samples[-1])
            return
        # Supply a measured count for this interval, never a prebuilt IB byte.
        with self.irq.installed(self.itf):
            self.irq.wr(0x541a, int(count))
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

    def __init__(self, irq, statistics=None):
        self.statistics = statistics
        boot = statistics.boot if statistics else None
        self.read = boot.modem.dsp.word if boot else irq.rd
        self.pending = False
        self.data = bytearray()
        self.checked = self.errors = 0
        self.sent = []
        for base in (self.RX, self.TX):
            if self.routes(base) != self.PROGRAM:
                raise RuntimeError(f"unsupported SACHEM overhead at {base:#x}: {self.routes(base)}")

    def routes(self, base):
        return tuple(self.read(base+i) for i in (0, 2, 4))

    @property
    def corrupt_crc(self):
        # REQCOR/REQEND change both CRC generation bits together.
        return (self.read(0x502) & 3) == 3

    def update(self, data):
        self.data.extend(data)

    def finish(self):
        from gdmt_data import crc8
        value = crc8(self.data)
        self.data.clear()
        return value

    def check(self, received):
        # First selector is the CRC slot. Erasures call finish without check.
        if self.read(self.RX) & 7:
            raise RuntimeError("SACHEM interleaved CRC slot disabled")
        mismatch = self.finish() != received
        self.checked += 1
        self.errors += mismatch
        self.pending |= mismatch
        if self.statistics is not None:
            self.statistics.pending_errors += mismatch
        return mismatch

    def transmit(self, octets):
        # Slots 1, 34 and 35 use selector 1. IB8 is active low in slot 34.
        selector = (self.read(self.TX) >> 6) & 7
        if selector not in (1, 7):
            raise RuntimeError(f"unexpected SACHEM IB1 selector {selector}")
        active = selector == 1 and self.pending
        octets[1] = (octets[1] | 1) ^ int(active)
        self.sent.append(active)
        self.pending = False
