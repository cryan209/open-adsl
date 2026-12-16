"""Deliver the guest's measurement-ready event in a prepared Annex A checkpoint."""
from struct import pack, unpack


def dispatch_measurement(probe):
    """Run IRQ 0x128:7's MEDLEY measurement-complete listener.

    The original start callback at 0x2b650 subscribes 0x2b2bd to this IRQ.
    The bench has already obtained the line measurement, so model completion,
    not the still-unmodeled ASIC acquisition. Stop at the next message builder
    boundary after the guest has shut off its logger and run native Bigi.
    """
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ

    n, itf = probe.n, probe.itf
    vm = n.cpu
    irq, aperture, exchange, os_queue, logger = (
        n._alloc(s) for s in (0xC20, 0x2000, 0x20, 4, 0xCA0))
    slots = (itf + 0x114, itf + 0xA8, itf + 0xD8, itf + 0x9C, itf + 0x70)
    saved = tuple((a, n._r32(a)) for a in slots)
    active = probe.caps + 0x301
    previous_active = bytes(vm.mem_read(active, 1))
    events = []
    reached = False
    hooks = []

    def wr(offset, word):
        vm.mem_write(aperture + offset, pack("<H", word))

    def rd(offset):
        return unpack("<H", vm.mem_read(aperture + offset, 2))[0]

    def post(cpu, _address, _size, _user):
        envelope = cpu.reg_read(n.arm.UC_ARM_REG_R1)
        events.append(n._r32(envelope + 8))
        n._return()

    def stop_at_reply(cpu, _address, _size, _user):
        nonlocal reached
        reached = True
        # The remainder switches TX, which this measurement checkpoint
        # does not model. Return through the original function epilogue.
        cpu.reg_write(n.arm.UC_ARM_REG_PC, 0x2B335)

    try:
        for a, value in zip(slots, (aperture, os_queue, logger, probe.converter, probe.channel)):
            n._w32(a, value)
        n._w32(irq + 4, itf)
        n._w32(exchange + 4, itf)
        n._w32(logger + 0xC88, aperture)
        n._w32(logger + 0xC8C, 0x600 // 2)
        wr(0x600, 8)  # modeled FEQ logger's running bit
        vm.mem_write(active, b"\1")
        for entry in (0x7024, 0x7030):
            hooks.append(vm.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=entry, end=entry))
        hooks.append(vm.hook_add(UC_HOOK_CODE, post, begin=0x6CB4, end=0x6CB4))
        hooks.append(vm.hook_add(UC_HOOK_CODE, stop_at_reply, begin=0x2B2E6, end=0x2B2E6))

        def acknowledge(*_):
            wr(0x104, 0)

        hooks.append(vm.hook_add(UC_HOOK_MEM_READ, acknowledge,
                                 begin=aperture + 0x128, end=aperture + 0x129))
        n._call(0x11914, irq, 0x128, 7, exchange, stack=(0x2B2BD, 4))
        if rd(0x12A) != 128:
            raise RuntimeError("MEDLEY interrupt was not enabled")
        n._call(0x11A28, irq)
        if events or rd(0x600) != 8 or probe.supported is not None:
            raise RuntimeError("MEDLEY ran before the modeled logger completed")
        wr(0x104, 16)
        wr(0x128, 128)
        n._call(0x11A28, irq)
        if len(events) != 1 or rd(0x12A) & 128:
            raise RuntimeError("MEDLEY interrupt did not deliver one deferred event")
        event = events[0]
        n._call(n._r32(n._r32(event) + 4), event, instruction_limit=100_000_000)
        if not reached or rd(0x600) & 8 or probe.supported is None:
            raise RuntimeError(f"MEDLEY listener: reached={reached}, logger={rd(0x600)}, capacity={probe.supported}")
        wr(0x104, 16)
        n._call(0x11A28, irq)
        if len(events) != 1:
            raise RuntimeError("masked MEDLEY interrupt posted a duplicate event")
        return len(events)
    finally:
        for h in hooks:
            vm.hook_del(h)
        for a, value in saved:
            n._w32(a, value)
        vm.mem_write(active, previous_active)
