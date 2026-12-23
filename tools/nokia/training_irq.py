"""SACHEM completion interrupt and deferred work on the 2230 modem task."""
from contextlib import contextmanager
from struct import pack, unpack

from .training_timers import MODEM_TASK


class Interrupt:
    def __init__(self, pilot):
        self.pilot = pilot
        self.n = pilot.native
        self.irq = self.n._alloc(0xC20)
        # SACHEM map RAM extends through the TX window at 0x3800.
        # Include the runtime program ports and the statistics bank at 0x5400.
        self.bank = self.n._alloc(0x5500)
        self.events = []
        self.main_mask_installed = False

    def init_main_mask(self, itf):
        # Dispatcher constructor 0x117c4 and reset call at 0x17762.
        # The training checkpoint already has live subscriptions.
        self.n._call(0x17100, self.irq + 0x9C8, itf, 0x102)
        self.n._call(0x11BE0, self.irq, 0xC7C)
        self.main_mask_installed = True

    def wr(self, offset, word):
        self.n.cpu.mem_write(self.bank + offset, pack("<H", word))

    def rd(self, offset):
        return unpack("<H", self.n.cpu.mem_read(self.bank + offset, 2))[0]

    @contextmanager
    def installed(self, itf):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ

        n = self.n
        n._w32(self.irq + 4, itf)
        slots = [(itf + 4, self.irq), (itf + 0x114, self.bank), (itf + 0xA8, self.pilot.queue)]
        saved = [(a, n._r32(a)) for a, _ in slots]
        hooks = []
        try:
            for a, value in slots:
                n._w32(a, value)
            for entry in (0x7024, 0x7030):  # RTOS lock/unlock
                hooks.append(n.cpu.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=entry, end=entry))
            hooks.append(n.cpu.hook_add(UC_HOOK_MEM_READ, lambda *_: self.wr(0x104, 0),
                                        begin=self.bank + 0x110, end=self.bank + 0x169))
            yield self
        finally:
            for hook in hooks:
                n.cpu.hook_del(hook)
            for a, value in saved:
                n._w32(a, value)

    def subscribe(self, owner, callback, mode=4):
        self.n._call(0x11914, self.irq, 0x128, 7, owner, stack=(callback | 1, mode))
        if self.rd(0x12A) != 128:
            raise RuntimeError("Nokia completion IRQ did not arm")

    def _raise_group(self, status, name):
        group = (status - 0x108) // 8
        source = 1 << {10: 12, 12: 10}.get(group, group)
        if self.main_mask_installed and not self.rd(0x102) & source:
            raise RuntimeError(f"masked Nokia {name} interrupt group")
        self.wr(0x104, source)

    def poll(self, ready=False):
        if ready:
            self._raise_group(0x128, "completion")
            self.wr(0x128, 128)
        self.n._call(0x11A28, self.irq)
        self.wr(0x128, 0)

    def post(self, status, bit, name):
        mask = 1 << bit
        if not self.rd(status + 2) & mask or self.pilot.message is not None:
            raise RuntimeError(f"unarmed Nokia {name}")
        self._raise_group(status, name)
        self.wr(status, mask)
        self.n._call(0x11A28, self.irq)
        self.wr(status, 0)

    def signal(self, status, bit, name, *, persistent=False):
        self.post(status, bit, name)
        self.deliver(name, status=status, mask=1 << bit, persistent=persistent)

    def deliver(self, name, *, persistent=False, status=0x128, mask=128):
        if self.pilot.message is None or bool(self.rd(status + 2) & mask) != persistent:
            raise RuntimeError(f"{name} did not post a masked completion")
        self.n._call(MODEM_TASK, self.pilot.task, instruction_limit=100_000_000)
        if self.pilot.message is not None:
            raise RuntimeError(f"{name} was not consumed")
        self.pilot.dispatched.append(name)
        self.events.append(name)
