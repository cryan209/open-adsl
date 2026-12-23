"""SACHEM demapper FIFO and the original 2230 RX queue interrupt."""
from struct import pack, unpack


class Receiver:
    def __init__(self, device):
        self.device = device
        self.irq = device.irq
        self.transfers = []
        self.adaptive_delay = None
        if device.pilot.boot_receiver:
            return
        self.n = n = device.pilot.native
        self.itf = itf = device.pilot.exchange.itf
        self.queue = queue = n._alloc(0x28)
        self.control = n._alloc(4)
        n._w32(itf + 0xF0, queue)
        n._w32(queue + 4, itf)
        n._w32(queue + 8, self.control)
        n._w32(queue + 0x10, self.control + 2)
        # The exchange task selects each receiver through these slots.
        pilot = device.pilot
        n._w32(itf + 0x44, pilot.messages.message)
        n._w32(itf + 0x54, pilot.medley.ra)
        n._w32(itf + 0x48, pilot.final_messages.create_receiver())
        self.pending = None

    def _boot_read(self, remote, boot):
        from gdmt_messages import MessageError, bytes_to_bits
        from .training_final import ANNEX_A_SYMBOLS
        from .training_medley import NativeMedley
        pilot = self.device.pilot
        adaptive = not boot.rate2
        name, size, slot = (("C-MESSAGES-RA", 130, 0x54) if adaptive else
                            ("C-MESSAGES2", ANNEX_A_SYMBOLS, 0x48))
        words, batches = [], []
        while len(words) < size:
            count = boot.rx_count(slot)
            if len(words) + count > size:
                raise RuntimeError(f"booted {name} queue exceeds Annex A message length")
            symbols = yield from remote.read_symbols(count)
            batch = NativeMedley.bank_words(remote.eq, symbols, remote.c_msg_bins)
            if adaptive:
                boot.adaptive_message(batch, self.device.symbols)
            else:
                boot.final_message(batch, self.device.symbols, pilot.rms_pilot)
            words.extend(batch)
            batches.append(count)
        self.transfers.append((name, tuple(batches)))
        if adaptive:
            if not boot.modem.dsp.tx_fifo:
                raise MessageError("Nokia firmware rejected C-RATES-RA/C-MSG-RA")
            self.adaptive_delay = (self.device.read(0x21e) - self.device.read(0x214)) & 255
            return bytes_to_bits(boot.adaptive_payload)
        return pilot.final_messages.booted(boot, words, remote.down_option)

    def _boot_first(self, remote, boot):
        from gdmt_messages import bytes_to_bits, MessageError
        from .training_messages import NativeMessages1, SYMBOL_COUNT

        receiver = boot.pointer(boot.interface + 0x44)
        received = 0
        while received < SYMBOL_COUNT:
            count = boot.rx_count(0x44)
            symbols = yield from remote.read_symbols(count)
            batch = NativeMessages1.votes(remote.eq, symbols)
            boot.message1(batch, remote.rx_pos - remote.start * 512)
            received += count
        self.transfers.append(("C-MESSAGES1", tuple(boot.rate1_batches)))
        if not boot.modem.dsp.tx_fifo:
            raise MessageError("Nokia firmware rejected C-RATES1/C-MSG1")
        boot.first_payload = bytes(boot.modem.cpu.mem_read(receiver + 0x14, SYMBOL_COUNT // 8))
        return bytes_to_bits(boot.first_payload)

    def read(self, remote):
        """Clock the selected guest receiver from the equalized wire."""
        pilot = self.device.pilot
        boot = self.device.boot_medley
        if boot:
            return (yield from self._boot_read(remote, boot))
        if pilot.boot_receiver:
            return (yield from self._boot_first(remote, pilot.boot_receiver))
        n, irq = self.n, self.irq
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
            count = (irq.rd(0x258) & 0xff) - 3 if final else min(16, remaining)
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
            # 0x17ffc adds the requested delay to the TX sync count.
            # 0x1a370 writes only the low byte of the compare at 0x21e.
            self.adaptive_delay = (irq.rd(0x21E) - irq.rd(0x214)) & 0xFF
            if not self.adaptive_delay:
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
            # Training symbol position stands in for the TX sync counter.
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
