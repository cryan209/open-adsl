"""MEDLEY timer and logger completion at a prepared Annex A checkpoint."""
from struct import pack, unpack

from gdmt_training import PILOT_BIN
from .training_timers import MODEM_TASK, TIMER_TASK


def start_measurement(exchange):
    from unicorn import UC_HOOK_CODE

    pilot = exchange.pilot
    n = pilot.native
    itf, irq = exchange.itf, exchange.irq
    # 0xf9f8 uses the FEQ control and pilot descriptors, then 0x14ea4
    # updates the monitor. Keep the same FEQ for the completion IRQ.
    logger = exchange.logger = n._alloc(0xCA8)
    n._w32(logger + 4, itf)
    n.cpu.mem_write(logger + 0xC88, pack("<IIII", irq.bank, 0x300, irq.bank, 0x301))
    channel = n._r32(n._r32(pilot.training + 4) + 0x70)
    descriptor = n._r32(itf + 0xE4) + 0x54
    saved = bytes(n.cpu.mem_read(descriptor, 8))
    slots = [(itf + 0xD8, logger), (itf + 0x70, channel)]
    original = [(a, n._r32(a)) for a, _ in slots]
    hooks = []
    try:
        for a, value in slots:
            n._w32(a, value)
        n.cpu.mem_write(descriptor, pack("<II", irq.bank, 0x302))
        # Front-end acquisition is supplied by the wire's PCM meter.
        for pc in (0x2EF98, 0x2ED6C, 0xD658):
            hooks.append(n.cpu.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=pc, end=pc))
        pilot.supervisor.transmitted("R-RATES1 sent")
        if irq.rd(0x600) != 8 or irq.rd(0x602) != PILOT_BIN or not irq.rd(0x604) & 0x1000:
            raise RuntimeError("Nokia MEDLEY logger setup incomplete")
        if pilot.deadline is None or exchange.irq.rd(0x12A):
            raise RuntimeError("unexpected MEDLEY arm timer")
    finally:
        for a, value in original:
            n._w32(a, value)
        n.cpu.mem_write(descriptor, saved)
        for hook in hooks:
            n.cpu.hook_del(hook)


def arm_logger(exchange):
    pilot = exchange.pilot
    n, irq = pilot.native, exchange.irq
    control = n._alloc(4)
    descriptor = n._r32(exchange.itf + 0xE4) + 0x54
    saved = bytes(n.cpu.mem_read(descriptor, 8))

    # Run both native band getters, map construction and bus upload.
    mapper = pilot.reverb
    slots = [(exchange.itf + 0x74, mapper.channel), (exchange.itf + 0xDC, mapper.mapper)]
    original = [(a, n._r32(a)) for a, _ in slots]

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
            if irq.rd(0x600) != 8:
                raise RuntimeError("Nokia logger disabled before MEDLEY arm")
            pilot.dispatched.append("MEDLEY arm")
    finally:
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
    logger = pilot.exchange.logger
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
