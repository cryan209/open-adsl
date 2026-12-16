"""Deliver the guest's measurement-ready event in a prepared Annex A checkpoint."""
from dataclasses import dataclass
from struct import pack, unpack


@dataclass(frozen=True)
class Acquisition:
    delay_ticks: int
    initial_control: int
    armed_control: int
    next_pc: int


def arm_measurement(probe, exchange, irq, queue, read_irq_mask):
    """Run the real timer wrapper and expiry handler from a prepared checkpoint.

    The real caller passes this timer after RX initialization and logger start.
    At this boundary the board RX pipeline is not modeled. Only OS timer
    delivery and the register descriptor backing are supplied here.
    """
    from unicorn import UC_HOOK_CODE

    n, vm, itf = probe.n, probe.n.cpu, probe.itf
    before, armed = 0xA045, 0xA07B   # unrelated register bits must survive
    control = n._alloc(4)
    stats = n._r32(itf + 0xE4)
    slots = (itf + 4, stats + 0x54, stats + 0x58)
    saved = tuple(n._r32(a) for a in slots)
    posted = []
    stopped = False

    def timer(cpu, *_):
        a = n.arm
        posted.append((cpu.reg_read(a.UC_ARM_REG_R2), cpu.reg_read(a.UC_ARM_REG_R3)))
        n._return()

    def boundary(cpu, *_):
        nonlocal stopped
        stopped = True
        cpu.emu_stop()

    hooks = []
    try:
        for a, v in zip(slots, (irq, control, 0)):
            n._w32(a, v)
        vm.mem_write(control, pack("<H", before))
        n._w32(queue, queue)  # modeled OS queue handle
        n._w32(exchange + 0x10, itf)  # timer subobject holds its own interface pointer
        hooks.append(vm.hook_add(UC_HOOK_CODE, timer, begin=0x6E50, end=0x6E50))
        hooks.append(vm.hook_add(UC_HOOK_CODE, boundary, begin=0x2B688, end=0x2B688))
        n._call(0x1975C, exchange + 0xC, exchange, 0x2B651, 280)
        if len(posted) != 1 or read_irq_mask() or stopped:
            raise RuntimeError(f"MEDLEY timer: posted={posted}, mask={read_irq_mask():#x}, stopped={stopped}")
        ticks, event = posted[0]
        if ticks != 280 or n._r32(event + 0x8) != exchange or n._r32(event + 0xC) != 0x2B651:
            raise RuntimeError("unexpected native MEDLEY timer object")
        if bytes(vm.mem_read(control, 2)) != pack("<H", before):
            raise RuntimeError("MEDLEY control changed before timer expiry")
        vm.mem_write(exchange + 0x1C, b"\1")  # caller's pending flag at 0x2b622
        callback = n._r32(n._r32(event) + 4)
        try:
            n._call(callback, event)
        except RuntimeError as err:
            if not stopped or str(err) != f"call {callback:#x} did not return":
                raise
        after = unpack("<H", vm.mem_read(control, 2))[0]
        if not stopped or read_irq_mask() != 128 or after != armed or vm.mem_read(exchange + 0x1C, 1)[0]:
            raise RuntimeError(f"MEDLEY didn't arm through its timer: mask={read_irq_mask():#x}, control={after:#x}")
        return Acquisition(ticks, before, after, 0x2B688)
    finally:
        for h in hooks:
            vm.hook_del(h)
        for a, v in zip(slots, saved):
            n._w32(a, v)


def dispatch_measurement(probe):
    """Run IRQ 0x128:7's MEDLEY measurement-complete listener.

    The original start callback at 0x2b650 subscribes 0x2b2bd to this IRQ.
    The bench supplies the line measurements and models completion, not the
    ASIC acquisition. Stop at the next message builder after the guest
    shuts off its logger and runs native Bigi.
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
        probe.acquisition = arm_measurement(probe, exchange, irq, os_queue, lambda: rd(0x12A))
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
