"""Exercise the guest's R-RATES1 timer interrupt and deferred callback."""
from dataclasses import dataclass

from .ghs import STACK, RETURN


@dataclass(frozen=True)
class Rate1Expiry:
    symbol: int
    posted_events: int
    counter_command: int


def expire_rate1_timer(exchange, itf, timer, compare):
    """Deliver the first compare from the modeled symbol counter.

    The state machine itself has not been cold-booted. Use its documented
    timer subscription from 0x2b536, then run the real dispatcher and the
    native queued work item's virtual method. This checkpoint models the
    fixed-pilot branch (the peer did not request pilot relocation).
    """
    pilot, irq = exchange.pilot, exchange.irq
    n = pilot.native
    bank, rd = irq.bank, irq.rd
    vm = n.cpu
    force_counter_port = 0x130
    caps = n._r32(itf + 8)
    relocation = n._call(0xBCF0, caps + 0x10, 24)
    before = len(irq.events)
    saved_bytes = [(relocation, bytes(vm.mem_read(relocation, 16))),
                   (timer + 0xE4, bytes(vm.mem_read(timer + 0xE4, 8)))]
    try:
        n._w32(timer + 0xE4, bank)
        n._w32(timer + 0xE8, force_counter_port // 2)
        n._call(0xBDDC, relocation)
        with irq.installed(itf):
            if irq.rd(0x12A) != 128:
                raise RuntimeError("Nokia exchange did not arm the first-rate timer")
            irq.poll(True)
            irq.deliver("R-RATES1 compare")
            command = rd(force_counter_port)
            if command != 0x8000:
                raise RuntimeError("Nokia timer callback did not request a counter reload")
            irq.poll(True)
            if pilot.message:
                raise RuntimeError("masked timer posted a duplicate event")
            return Rate1Expiry(compare, len(irq.events) - before, command)
    finally:
        for a, buf in saved_bytes:
            vm.mem_write(a, buf)


class RateExchange:
    """Resume the guest exchange state machine when the wire is ready for TX."""

    def __init__(self, pilot, itf):
        from .training_irq import Interrupt
        self.pilot = pilot
        self.irq = Interrupt(pilot)
        self.itf = itf
        n = pilot.native
        self.owner = n._call(0x2B044, 0, itf)
        n._w32(itf + 0x24, self.owner)
        self.states = []
        self.pending = None
        self.resumed = []
        self.sending = False
        self.arm_symbol = None

    def suspend(self, pc):
        """Yield the modem task at the ROM's own call until the peer is ready."""
        n = self.pilot.native
        if self.pending is not None:
            raise RuntimeError("Nokia modem task already waiting to transmit")
        sp = n.cpu.reg_read(n.arm.UC_ARM_REG_SP)
        if not STACK - 0x10000 <= sp < STACK:
            raise RuntimeError("unexpected Nokia modem task stack")
        self.pending = pc, n.cpu.context_save(), sp, bytes(n.cpu.mem_read(sp, STACK - sp))
        n.cpu.reg_write(n.arm.UC_ARM_REG_PC, RETURN | 1)

    def _resume(self, builder):
        if self.pending is None:
            raise RuntimeError("Nokia transmission without a pending firmware callback")
        pc, context, sp, stack = self.pending
        self.pending = None
        n = self.pilot.native
        n.cpu.context_restore(context)
        n.cpu.mem_write(sp, stack)
        self.resumed.append((pc, builder))
        n.cpu.emu_start(pc | 1, RETURN, count=2_000_000)
        if n.cpu.reg_read(n.arm.UC_ARM_REG_PC) != RETURN:
            raise RuntimeError("Nokia modem task did not return to the queue")

    def send(self, builder, reply):
        from unicorn import UC_HOOK_CODE

        n = self.pilot.native
        # Enter the same routine for all three received message completions.
        # Its own state selects the next reply. The bench has already applied
        # parameters and chosen the offer, and owns the subsequent DSP setup.
        slot = self.itf + {0x2DDB4: 0x4C, 0x2E1F4: 0x58, 0x2E030: 0x50, 0x2DC80: 0x64}[builder]
        original = n._r32(slot)
        hooks = []
        reached = []

        def resume(cpu, address, *_):
            if address == builder:
                reached.append(cpu.reg_read(n.arm.UC_ARM_REG_R0))
            elif address == 0x2B4B0:
                self.states.append(n._r32(self.owner + 8))
            else:
                cpu.reg_write(n.arm.UC_ARM_REG_PC, jumps[address] | 1)

        # Skip board setup between subscription and capability check, already
        # completed selection/setup, and the post-send DSP transitions.
        jumps = {0x2B54E: 0x2B56E, 0x2B582: 0x2B58C, 0x2B596: 0x2B59E,
                 0x2B5AA: 0x2B5B2,
                 0x2B4C6: 0x2B4DC}
        try:
            n._w32(slot, reply)
            for pc in (*jumps, builder, 0x2B4B0):
                hooks.append(n.cpu.hook_add(UC_HOOK_CODE, resume, begin=pc, end=pc))
            with self.pilot.supervisor.services():
                self.sending = True
                try:
                    self._resume(builder)
                finally:
                    self.sending = False
            if reached != [reply]:
                raise RuntimeError(f"Nokia exchange did not select {builder:#x}: {self.states}")
        finally:
            n._w32(slot, original)
            for hook in hooks:
                n.cpu.hook_del(hook)
