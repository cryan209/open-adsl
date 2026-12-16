"""C-REVERB-FR confirmation from PCM logger windows."""
from struct import pack

from gdmt_training import coefficient, reference
from .training import ADC_SCALE
from .training_irq import Interrupt


class ReverbAcquisition:
    def __init__(self, pilot):
        self.pilot = pilot
        self.irq = Interrupt(pilot)
        # State 2 follows C-RECOV. The guest checks three fixed tones plus
        # three from the supplied Annex A monitoring list.
        extra = (72, 88, 104)
        self.refs = {k: reference(k) for k in (40, 56, 64, *extra)}
        self.window = []
        self.decisions = []
        n = pilot.native
        self.itf = n._r32(pilot.training + 4)
        self.owner = n._alloc(0x30)
        n._w32(self.owner + 4, self.itf)
        tones = n._alloc(12)
        n._w32(self.owner + 0x10, 2)
        n._w32(self.owner + 0x14, tones)
        n._w32(tones + 4, n._alloc(6))
        n.cpu.mem_write(n._r32(tones + 4), pack("<3H", *extra))
        n.cpu.mem_write(tones + 8, bytes([len(extra)]))
        n._w32(pilot.monitor + 4, self.itf)
        self.confirmed = False

    def push(self, samples):
        self.window.append(samples)
        if not self.decisions and len(self.window) == 1:
            # Initial arm from 0x2ac4e. Subsequent arms come from the
            # acquisition listener at 0x2aeda.
            self.pilot.native._call(0x14EA4, self.pilot.monitor, 5, 2, 3)
        if len(self.window) < 1 << ((self.pilot.monitor_writes[-1] >> 7) & 15):
            return False
        for k, refs in self.refs.items():
            z = [coefficient(block, refs) * ADC_SCALE for block in self.window]
            self.pilot.publish_tone(k, sum(z), sum(abs(x)**2 for x in z) / 8)
        self.window.clear()
        accepted = self._interrupt()
        if accepted and hasattr(self.pilot, "supervisor"):
            self.pilot.supervisor.advance(2)
        return accepted

    def _interrupt(self):
        from unicorn import UC_HOOK_CODE

        n, irq = self.pilot.native, self.irq

        def boundary(cpu, address, *_):
            if address == 0x2ADCE:
                self.decisions.append(cpu.reg_read(n.arm.UC_ARM_REG_R0))
            elif address == 0x2ADD8:
                self.confirmed = True
                # Stop before board-specific AGC and clock setup.
                cpu.reg_write(n.arm.UC_ARM_REG_PC, 0x2AEDF)

        hooks = []
        try:
            before = len(self.pilot.monitor_writes)
            for pc in (0x2ADCE, 0x2ADD8):
                hooks.append(n.cpu.hook_add(UC_HOOK_CODE, boundary, begin=pc, end=pc))
            with irq.installed(self.itf):
                if not self.decisions:
                    irq.subscribe(self.owner, 0x2ADAD, 8)
                irq.poll(True)
                irq.deliver("C-REVERB1", persistent=True)

                if not self.confirmed and len(self.pilot.monitor_writes) != before + 1:
                    raise RuntimeError("Nokia failed to rearm the REVERB logger")
                return self.confirmed
        finally:
            for hook in hooks:
                n.cpu.hook_del(hook)
