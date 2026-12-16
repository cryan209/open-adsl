"""SACHEM demapper FIFO and the original 2230 RX queue interrupt."""
from struct import pack, unpack


class Receiver:
    def __init__(self, device):
        self.device = device
        self.irq = device.irq
        self.n = n = device.pilot.native
        self.itf = itf = device.pilot.exchange.itf
        self.queue = queue = n._alloc(0x28)
        self.control = n._alloc(4)
        clock = n._alloc(0xA4)
        n._w32(itf + 0xBC, clock)
        n._w32(itf + 0xF0, queue)
        n._w32(queue + 4, itf)
        n._w32(queue + 8, self.control)
        n._w32(queue + 0x10, self.control + 2)
        timer = n._r32(itf + 0xC0)
        n._w32(timer + 4, itf)
        for descriptor, offset in ((clock + 0x98, 0x610), (timer + 0xBC, 0x612)):
            n.cpu.mem_write(descriptor, pack("<IIHH", self.irq.bank, offset // 2, 0, 0xFFFF))
        # The exchange task selects each receiver through these slots.
        pilot = device.pilot
        n._w32(itf + 0x44, pilot.messages.message)
        n._w32(itf + 0x54, pilot.medley.ra)
        n._w32(itf + 0x48, pilot.final_messages.create_receiver())
        self.transfers = []
        self.adaptive_delay = None
        self.pending = None

    def read(self, remote):
        """Clock the selected guest receiver from the equalized wire."""
        n, irq = self.n, self.irq
        pilot = self.device.pilot
        receiver = n._r32(self.queue + 0x18)
        if not receiver or self.pending:
            raise RuntimeError("Nokia RX queue is not ready")
        callback = n._r32(n._r32(receiver) + 0x18) & ~1
        name = {0x29FB8: "C-MESSAGES1", 0x2A8E0: "C-MESSAGES-RA", 0x2A3D8: "C-MESSAGES2"}[callback]
        words = []
        batches = []
        while True:
            remaining, = unpack("<H", n.cpu.mem_read(self.queue + 0x1C, 2))
            if not remaining:
                raise RuntimeError(f"empty Nokia {name} queue")
            # The handler at 0x180a2 switches to a final threshold when
            # fewer than 27 words remain. Its clock command includes 3 ticks.
            final = n.cpu.mem_read(self.queue + 0x24, 1)[0]
            count = irq.rd(0x610) - 3 if final else min(16, remaining)
            if final and count != remaining:
                raise RuntimeError("Nokia RX tail threshold disagrees with queue")
            symbols = yield from remote.read_symbols(count)
            if receiver == pilot.messages.message:
                batch = pilot.messages.votes(remote.eq, symbols)
            else:
                batch = pilot.medley.bank_words(remote.eq, symbols, remote.c_msg_bins)
            self._push(batch, name)
            words.extend(batch)
            batches.append(count)
            if bool(pilot.message) != bool(final):
                raise RuntimeError(f"unexpected {name} completion at word {len(words)}")
            if final:
                break
        if receiver == pilot.medley.ra:
            # 0x17ffc reads the symbol counter, adds the guest request,
            # and programs the next compare through 0x1a370.
            self.adaptive_delay = (irq.rd(0x612) - irq.rd(0x214)) & 0xFFFF
            if not 0 < self.adaptive_delay <= 4000:
                raise RuntimeError("invalid adaptive RX compare")
        self.transfers.append((name, tuple(batches)))
        self.pending = receiver, callback, name
        if receiver == pilot.messages.message:
            return pilot.messages.payload(words)
        if receiver == pilot.medley.ra:
            return pilot.medley.decode_adaptive(words)
        return pilot.final_messages.decode(words, remote.down_option)

    def _push(self, batch, name):
        from unicorn import UC_HOOK_MEM_READ

        n, irq = self.n, self.irq
        pos = 0

        def read(cpu, kind, addr, size, value, user):
            nonlocal pos
            if pos >= len(batch) or size != 2:
                raise RuntimeError("SACHEM RX underflow")
            cpu.mem_write(addr, pack("<H", batch[pos]))
            pos += 1
            if pos == len(batch):
                cpu.mem_write(self.control, pack("<H", 2))

        with irq.installed(self.itf):
            irq.wr(0x214, self.device.symbols & 0xFFFF)
            n.cpu.mem_write(self.control, bytes(2))
            hook = n.cpu.hook_add(UC_HOOK_MEM_READ, read, begin=self.control + 2, end=self.control + 3)
            try:
                irq.post(0x118, 2, name)
            finally:
                n.cpu.hook_del(hook)
        if pos != len(batch):
            raise RuntimeError(f"{name} RX stalled after {pos} words")

    def deliver(self, receiver, callback):
        if not self.pending or self.pending[:2] != (receiver, callback):
            raise RuntimeError("unexpected Nokia demapper callback")
        name = self.pending[2]
        self.pending = None
        with self.irq.installed(self.itf):
            self.irq.deliver(name, status=0x118, mask=4, persistent=True)
