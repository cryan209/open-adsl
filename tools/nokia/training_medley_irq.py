"""MEDLEY timer and logger completion at a prepared Annex A checkpoint."""
from struct import pack, unpack

from .training_timers import MODEM_TASK, TIMER_TASK


def start_measurement(exchange):
    from unicorn import UC_HOOK_CODE

    pilot = exchange.pilot
    n = pilot.native
    hooks = []
    try:
        # Front-end acquisition is supplied by the wire's PCM meter.
        for pc in (0x2EF98, 0x2ED6C, 0xF9F8, 0xD658):
            hooks.append(n.cpu.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=pc, end=pc))
        pilot.supervisor.transmitted("R-RATES1 sent")
        if pilot.deadline is None or exchange.irq.rd(0x12A):
            raise RuntimeError("unexpected MEDLEY arm timer")
    finally:
        for hook in hooks:
            n.cpu.hook_del(hook)


def arm_logger(exchange):
    from unicorn import UC_HOOK_CODE

    pilot = exchange.pilot
    n, irq = pilot.native, exchange.irq
    control = n._alloc(4)
    descriptor = n._r32(exchange.itf + 0xE4) + 0x54
    saved = bytes(n.cpu.mem_read(descriptor, 8))

    # Run both native band getters, map construction and bus upload.
    mapper = pilot.reverb
    slots = [(exchange.itf + 0x74, mapper.channel), (exchange.itf + 0xDC, mapper.mapper)]
    original = [(a, n._r32(a)) for a, _ in slots]

    def after_arm(cpu, *_):
        cpu.reg_write(n.arm.UC_ARM_REG_PC, 0x2B6E1)  # Skip the diagnostic delay, keep receiver selection.

    hook = n.cpu.hook_add(UC_HOOK_CODE, after_arm, begin=0x2B6BC, end=0x2B6BC)
    try:
        for a, value in slots:
            n._w32(a, value)
        with irq.installed(exchange.itf):
            n.cpu.mem_write(control, pack("<H", 0xA045))
            n.cpu.mem_write(descriptor, pack("<II", control, 0))
            pilot.deadline = None
            n._call(TIMER_TASK)
            n._call(MODEM_TASK, pilot.task)
            exchange.armed_control = unpack("<H", n.cpu.mem_read(control, 2))[0]
            if (irq.rd(0x12A) != 128 or exchange.armed_control != 0xA07B
                    or n.cpu.mem_read(exchange.owner + 0x1C, 1)[0]):
                raise RuntimeError("MEDLEY timer did not arm the measurement")
            irq.wr(0x600, 8)
            pilot.dispatched.append("MEDLEY arm")
    finally:
        n.cpu.hook_del(hook)
        n.cpu.mem_write(descriptor, saved)
        for a, value in original:
            n._w32(a, value)


def dispatch_measurement(probe):
    from unicorn import UC_HOOK_CODE

    pilot, n, itf = probe.dispatcher, probe.n, probe.itf
    vm = n.cpu
    irq = pilot.exchange.irq
    before = len(irq.events)
    if pilot.exchange.arm_symbol is None:
        raise RuntimeError("Nokia logger never armed during MEDLEY")
    probe.armed_control = pilot.exchange.armed_control
    logger = n._alloc(0xCA0)
    slots = [(itf + 0xD8, logger), (itf + 0x9C, probe.converter), (itf + 0x70, probe.channel)]
    saved = [(a, n._r32(a)) for a, _ in slots]
    hooks = []

    def before_reply(cpu, *_):
        # The guest took the adaptive branch after checking capability 18.
        # Resume coding gain and FIFO transmission on the bench wire clock.
        probe.adaptive_pending = True
        pilot.exchange.suspend(0x2B2FA)

    def unsupported(*_):
        raise RuntimeError("Nokia MEDLEY selected the non-adaptive path")

    probe.adaptive_pending = False
    try:
        with irq.installed(itf):
            for a, value in slots:
                n._w32(a, value)
            n._w32(logger + 0xC88, irq.bank)
            n._w32(logger + 0xC8C, 0x600 // 2)
            for pc, func in ((0x2B2FA, before_reply), (0x2B30C, unsupported)):
                hooks.append(vm.hook_add(UC_HOOK_CODE, func, begin=pc, end=pc))
            irq.poll()
            if pilot.message or irq.rd(0x600) != 8 or probe.supported is not None:
                raise RuntimeError("MEDLEY ran before the modeled logger completed")
            irq.poll(True)
            irq.deliver("MEDLEY complete")
            if not probe.adaptive_pending or irq.rd(0x600) & 8 or probe.supported is None:
                raise RuntimeError("MEDLEY listener failed to stop logging and compute capacity")
            irq.poll(True)
            if pilot.message:
                raise RuntimeError("masked MEDLEY interrupt posted a duplicate event")
            return len(irq.events) - before
    finally:
        for hook in hooks:
            vm.hook_del(hook)
        for a, value in saved:
            n._w32(a, value)
