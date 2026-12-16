"""Exercise the guest's R-RATES1 timer interrupt and deferred callback."""
from dataclasses import dataclass
from struct import pack, unpack


@dataclass(frozen=True)
class Rate1Expiry:
    symbol: int
    posted_events: int
    counter_command: int


def expire_rate1_timer(n, itf, timer, timer_fields, serialized_symbols):
    """Deliver the first compare from the modeled symbol counter.

    The state machine itself has not been cold-booted. Use its documented
    timer subscription from 0x2b536, then run the real dispatcher and the
    native queued work item's virtual method. This checkpoint models the
    fixed-pilot branch (the peer did not request pilot relocation).
    """
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ

    vm = n.cpu
    chip_summary, irq_status, irq_mask = 0x104, 0x128, 0x12A
    force_counter_port = 0x130  # logical backing slot, not claimed board address
    bit, group = 1 << 7, 1 << 4
    caps = n._r32(itf + 8)
    relocation = n._call(0xBCF0, caps + 0x10, 24)
    saved_bytes = [(caps + 0x301, bytes(vm.mem_read(caps + 0x301, 1))),
                   (relocation, bytes(vm.mem_read(relocation, 16))),
                   (timer + 0xE4, bytes(vm.mem_read(timer + 0xE4, 8)))]
    saved_slots = [(a, n._r32(a)) for a in (itf + 0xA8, itf + 0x114)]
    irq, bank, task, queue = (n._alloc(s) for s in (0xC20, 0x2000, 0x20, 4))
    events = []

    def wr(off, value):
        vm.mem_write(bank + off, pack("<H", value))

    def rd(off):
        return unpack("<H", vm.mem_read(bank + off, 2))[0]

    def acknowledge(cpu, _access, _addr, _size, _value, _user):
        cpu.mem_write(bank + chip_summary, b"\0\0")

    def post(cpu, _address, _size, _user):
        envelope = cpu.reg_read(n.arm.UC_ARM_REG_R1)
        events.append(n._r32(envelope + 8))
        n._return()

    hooks = []
    try:
        for a, val in ((irq + 4, itf), (task + 4, itf), (itf + 0xA8, queue),
                       (itf + 0x114, bank), (timer + 0xE4, bank),
                       (timer + 0xE8, force_counter_port // 2)):
            n._w32(a, val)
        vm.mem_write(caps + 0x301, b"\1")  # receive subsystem active at this checkpoint
        n._call(0xBDDC, relocation)
        for a in (0x7024, 0x7030):  # host RTOS lock/unlock
            hooks.append(vm.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=a, end=a))
        hooks.append(vm.hook_add(UC_HOOK_CODE, post, begin=0x6CB4, end=0x6CB4))
        hooks.append(vm.hook_add(UC_HOOK_MEM_READ, acknowledge,
                                 begin=bank + irq_status, end=bank + irq_status + 1))
        n._call(0x11914, irq, irq_status, 7, task, stack=(0x2B409, 4))
        if rd(irq_mask) != bit:
            raise RuntimeError("Nokia timer IRQ did not arm")
        low, high, _limit = unpack("<3H", vm.mem_read(timer_fields, 6))
        compare = (high << 7) | low

        # There is one bit per R-RATES1/R-MSG1 symbol. The drained
        # words give a logical cursor; the bench is not clocking the DSP.
        if not 0 < serialized_symbols < compare:
            raise RuntimeError("Nokia timer compare is not after the first reply")
        for symbol in range(serialized_symbols, compare + 1):
            if symbol == compare:
                wr(chip_summary, group)
                wr(irq_status, bit)
            n._call(0x11A28, irq)
            if symbol < compare and (events or rd(force_counter_port)):
                raise RuntimeError("Nokia timer fired before its programmed compare")
        if len(events) != 1 or rd(force_counter_port) or rd(irq_mask) & bit:
            raise RuntimeError("Nokia timer IRQ did not defer exactly one masked event")
        event = events[0]
        n._call(n._r32(n._r32(event) + 4), event)
        command = rd(force_counter_port)
        if command != 0x8000:
            raise RuntimeError("Nokia timer callback did not request a counter reload")
        wr(chip_summary, group)
        n._call(0x11A28, irq)
        if len(events) != 1:
            raise RuntimeError("a masked Nokia timer posted a second event")
        return Rate1Expiry(compare, len(events), command)
    finally:
        for hook in hooks:
            vm.hook_del(hook)
        for a, val in saved_slots:
            n._w32(a, val)
        for a, buf in saved_bytes:
            vm.mem_write(a, buf)
